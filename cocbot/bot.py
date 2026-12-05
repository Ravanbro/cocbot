"""The farming loop: home -> attack -> deploy -> return home -> train.

The loop is template driven. `cocbot calibrate` records each button once; the
state machine below only presses what it can see, and stops instead of tapping
blindly when the screen becomes unfamiliar.
"""
from __future__ import annotations

import json
import logging
import random
import subprocess
import time
from pathlib import Path

import numpy as np

from . import config as config_mod
from . import reading
from . import vision
from .device import BaseDevice, make_device
from .vision import Match, TemplateSet

log = logging.getLogger("cocbot")

GAME_PACKAGE = "com.supercell.clashofclans"

# Templates the attack loop cannot work without.
REQUIRED = [
    "attack_button",
    "find_match",
    "attack_now",
    "end_battle",
    "surrender",
    "surrender_confirm",
    "ok_button",
]

# Optional: training, extra dialogs, builder menu.
OPTIONAL = [
    "next_button",
    "reload",
    "maintenance",
    "try_again",
    "skip_button",
    "chest",
    "troop_slot",
    "army_icon",
    "cookbook_tab",
    "use_button",
    "build_button",
    "rec_panel",
    "suggested_row",
    "upgrade_button",
    "confirm_button",
    "gem_button",
    "gem_icon",
    "gold_icon",
    "close_x",
    "builder_icon",
    "move",
    "place_confirm",
    "place_cancel",
]


class BotStuck(RuntimeError):
    pass


class Bot:
    def __init__(
        self,
        cfg: dict | None = None,
        device: BaseDevice | None = None,
        templates: TemplateSet | None = None,
        dry_run: bool = False,
    ):
        self.cfg = cfg or config_mod.load()
        self.device = device or make_device(self.cfg)
        self.templates = templates or TemplateSet()
        self.dry_run = dry_run
        self.threshold = float(self.cfg["vision"]["threshold"])
        self.pause = time.sleep
        self.screen: np.ndarray | None = None
        self.unknown_steps = 0
        self.attacks = 0
        self.attacks_since_break = 0
        self.fail_dir = config_mod.LOG_DIR / "fail"
        self.fail_dir.mkdir(parents=True, exist_ok=True)
        self.width = self.height = 0
        self.blank_steps = 0
        self.upgrades_done = 0
        self.placements_done = 0
        self.last_train = 0.0
        self.started_at = time.time()
        self.searches = 0
        self.pending_loot: dict | None = None
        self.last_collect = -1
        self.history = None
        self.session_id: int | None = None
        self.stats: dict = {
            "attacks": 0,
            "sessions": 0,
            "unknown_screens": 0,
            "started_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        }

    # -- primitives ------------------------------------------------------
    def attach(self) -> None:
        self.width, self.height = self.device.probe()
        # wm size reports the physical portrait size; the screenshot is the
        # real (game) surface, so trust it for all coordinate math.
        self.shot()
        self.templates.reload()
        log.info(
            "backend=%s screen=%dx%d templates=%d",
            self.device.name,
            self.width,
            self.height,
            len(self.templates.names),
        )

    def shot(self):
        self.screen = self.device.screencap()
        self.height, self.width = self.screen.shape[:2]
        return self.screen

    def missing_templates(self) -> list[str]:
        return [name for name in REQUIRED if not self.templates.has(name)]

    def find(self, names: list[str], region=None) -> Match | None:
        if self.screen is None:
            self.shot()
        assert self.screen is not None, "shot() must set self.screen"
        return self.templates.find_any(list(names), self.screen, self.threshold, region)

    def _jitter(self, x: float, y: float) -> tuple[int, int]:
        jitter = int(self.cfg["safety"].get("jitter_px", 5))
        tx = int(x + random.uniform(-jitter, jitter))
        ty = int(y + random.uniform(-jitter, jitter))
        tx = max(1, min(tx, max(1, self.width - 2)))
        ty = max(1, min(ty, max(1, self.height - 2)))
        return tx, ty

    def tap(self, x: float, y: float) -> None:
        tx, ty = self._jitter(x, y)
        if self.dry_run:
            log.info("dry-run tap %d,%d", tx, ty)
            return
        self.device.tap(tx, ty)

    def tap_frac(self, fx: float, fy: float) -> None:
        self.tap(self.width * fx, self.height * fy)

    def tap_match(self, match: Match) -> None:
        self.tap(match.cx, match.cy)

    def pause_random(self, low: float, high: float) -> None:
        duration = random.uniform(low, high) * float(
            self.cfg["safety"].get("delay_scale", 1.0)
        )
        if duration > 0:
            self.pause(duration)

    def wait_for(
        self,
        names: list[str],
        timeout: float,
        interval: float | None = None,
    ) -> Match | None:
        interval = interval or float(
            self.cfg["safety"].get("screenshot_interval", 0.35)
        )
        deadline = time.time() + timeout
        while True:
            self.shot()
            match = self.find(names)
            if match:
                return match
            if time.time() >= deadline:
                return None
            self.pause(interval)

    # -- history / readings ---------------------------------------------
    def start_history(self) -> None:
        """Open the local SQLite log unless the config disables it."""
        from .history import History

        hcfg = self.cfg.get("history", {}) or {}
        if not hcfg.get("enabled", True):
            return
        path = Path(str(hcfg.get("path", "logs/history.db")))
        if not path.is_absolute():
            path = config_mod.ROOT / path
        try:
            self.history = History(path)
            self.session_id = self.history.start_session()
            log.info("history: %s (session %s)", path, self.session_id)
        except Exception as exc:  # a logging failure must never stop farming
            log.warning("history disabled: %s", exc)
            self.history = None

    def finish_history(self, status: str = "done") -> None:
        if self.history is None:
            return
        try:
            self.history.finish_session(self.session_id, status)
        except Exception as exc:
            log.warning("history close failed: %s", exc)
        finally:
            self.history.close()
            self.history = None

    def scout_loot(self) -> dict:
        """Read the enemy loot panel on the scouting screen."""
        self.shot()
        assert self.screen is not None, "screen not captured"
        layout = (self.cfg.get("reading", {}) or {}).get("scout")
        return reading.read_scout_loot(self.screen, layout)

    def loot_minimums(self) -> tuple[int, int, int]:
        farm = self.cfg["farm"]
        return (
            int(farm.get("minimum_gold", 0) or 0),
            int(farm.get("minimum_elixir", 0) or 0),
            int(farm.get("minimum_dark", 0) or 0),
        )

    def loot_gate_enabled(self) -> bool:
        return any(self.loot_minimums())

    def can_search(self) -> bool:
        limit = int(self.cfg["farm"].get("max_searches", 0) or 0)
        return limit <= 0 or self.searches < limit

    def skip_base(self, loot: dict | None) -> bool:
        """Press Next on a base below the loot minimums."""
        next_match = self.find(["next_button"])
        if not next_match:
            return False
        self.tap_match(next_match)
        self.searches += 1
        self.stats["skipped"] = int(self.stats.get("skipped", 0)) + 1
        if self.history is not None:
            self.history.record_attack(
                self.session_id,
                self.attacks + self.searches,
                loot=loot,
                skipped=True,
            )
        log.info(
            "skipping base (loot below minimum, search #%d): %s",
            self.searches,
            loot,
        )
        self.pause_random(1.0, 2.0)
        return True

    def collect_resources(self) -> bool:
        """Tap a "Collect" button on the home base when OCR finds one."""
        self.shot()
        assert self.screen is not None, "screen not captured"
        region = (self.cfg.get("reading", {}) or {}).get(
            "collect", [0.0, 0.12, 1.0, 0.55]
        )
        point = reading.find_word(self.screen, "Collect", region)
        if not point:
            return False
        log.info("collecting resources at (%d,%d)", point[0], point[1])
        self.tap(*point)
        self.pause_random(0.6, 1.2)
        return True

    # -- actions ---------------------------------------------------------
    def open_game(self) -> None:
        if self.dry_run:
            return
        if not self.device.package_installed(GAME_PACKAGE):
            raise BotStuck(
                f"{GAME_PACKAGE} is not installed on the controlled device"
            )
        self.device.start(GAME_PACKAGE)

    def keep_awake(self) -> None:
        """Screen must stay on or screencap returns the lock screen."""
        for command in (
            "svc power stayon true",
            "input keyevent KEYCODE_WAKEUP",
            "wm dismiss-keyguard",
        ):
            try:
                self.device.shell(command)
            except (OSError, subprocess.SubprocessError) as exc:  # non fatal, e.g. fake device
                log.debug("keep_awake %r: %s", command, exc)

    def dismiss_dialog(self) -> bool:
        match = self.find(["ok_button"])
        if match:
            self.tap_match(match)
            self.pause_random(0.8, 1.6)
            return True
        return False

    def do_attack(self, battle_match: Match) -> None:
        """Deploy, wait for the result screen, then go home."""
        start = time.time()
        self.deploy()
        farm = self.cfg["farm"]
        max_seconds = float(farm.get("battle_max_seconds", 210))
        surrender_after = float(farm.get("surrender_after_seconds", 0) or 0)
        damage_target = int(farm.get("surrender_damage", 0) or 0)
        damage_region = (self.cfg.get("reading", {}) or {}).get("damage")
        interval = 3.0
        deadline = time.time() + max_seconds
        damage_reads: list[int] = []
        result: Match | None = None
        surrendered = False
        while time.time() < deadline:
            self.shot()
            assert self.screen is not None, "screen not captured"
            result = self.find(["return_home", "attack_button"])
            if result:
                break
            if damage_target > 0:
                damage = reading.read_damage(self.screen, damage_region)
                if damage is not None:
                    damage_reads = (damage_reads + [damage])[-2:]
                    # Two consecutive reads: one noisy frame cannot end a battle.
                    if len(damage_reads) == 2 and min(damage_reads) >= damage_target:
                        log.info(
                            "damage %d%% reached (%d%% target), surrendering",
                            min(damage_reads),
                            damage_target,
                        )
                        self.surrender()
                        surrendered = True
                        break
            if surrender_after > 0 and time.time() - start >= surrender_after:
                log.info("surrender_after_seconds reached, ending battle")
                self.surrender()
                surrendered = True
                break
            self.pause(interval)

        if surrendered:
            result = self.wait_for(
                ["return_home", "attack_button"], timeout=30, interval=1.0
            )
        elif not result:
            log.warning("battle did not end in %.0fs, surrendering", max_seconds)
            self.surrender()
            result = self.wait_for(
                ["return_home", "attack_button"], timeout=20, interval=1.0
            )
        if result and result.name == "return_home":
            self.tap_match(result)
            self.pause_random(1.2, 2.4)
        self.attacks += 1
        self.attacks_since_break += 1
        self.stats["attacks"] = self.attacks
        if self.history is not None:
            self.history.record_attack(
                self.session_id,
                self.attacks,
                loot=self.pending_loot,
                skipped=False,
            )
        self.pending_loot = None
        log.info("attack #%d finished in %.0fs", self.attacks, time.time() - start)

    def _battle_bar_slots(self) -> tuple[list[int], int]:
        """X centres of every selectable slot across the bottom battle bar.

        `troop_slot` (the first troop card) anchors the row and its pitch, so a
        sweep hits troops, then heroes, siege and spells further right without
        needing a template per card.
        """
        dep = self.cfg.get("deploy", {}) or {}
        slot = self.find(["troop_slot"])
        if slot:
            y = slot.cy
            x0 = slot.cx
            width = slot.w
        else:
            y = int(self.height * float(dep.get("bar_y", 0.93)))
            x0 = int(self.width * 0.16)
            width = int(self.width * 0.07)
        pitch = max(24, int(width * float(dep.get("slot_pitch", 0.76))))
        xmax = int(self.width * float(dep.get("bar_xmax", 0.97)))
        xs: list[int] = []
        x = x0
        while x < xmax:
            xs.append(int(x))
            x += pitch
        return xs, y

    def zoom(self, direction: str) -> bool:
        """Pinch the camera in/out. Best effort: never fail an attack."""
        if self.dry_run:
            return False
        try:
            if direction == "in":
                self.device.zoom_in(self.width, self.height)
            else:
                self.device.zoom_out(self.width, self.height)
        except Exception as exc:  # sendevent is best-effort, never fatal
            log.debug("zoom %s skipped: %s", direction, exc)
            return False
        self.pause_random(0.4, 0.9)
        self.shot()
        return True

    def zoom_out(self) -> bool:
        return self.zoom("out")

    def zoom_in(self) -> bool:
        return self.zoom("in")

    def center_base(self, max_pans: int = 2) -> None:
        """Swipe the battlefield so the enemy base sits in the middle.

        The red deploy line is only drawn once a troop is armed, but red-roofed
        buildings already reveal roughly where the village is. Panning before
        arming is safe (a drag with no troop selected only moves the camera).
        """
        dep = self.cfg.get("deploy", {}) or {}
        if not dep.get("auto_pan", True):
            return
        for attempt in range(max_pans + 1):
            self.shot()
            assert self.screen is not None, "screen not captured"
            box = vision.deploy_forbidden_box(self.screen)
            if not box:
                if attempt < max_pans and not self.dry_run:
                    # Small search pan: bases are rarely more than one screen
                    # away, and the next frame usually reveals the village.
                    self.device.pan(int(self.width * 0.12), int(self.height * 0.08))
                    self.pause_random(0.5, 0.9)
                    continue
                return
            bx = (box[0] + box[2]) // 2
            by = (box[1] + box[3]) // 2
            dx = self.width // 2 - bx
            dy = self.height // 2 - by
            if (
                abs(dx) < 0.08 * self.width
                and abs(dy) < 0.08 * self.height
            ):
                return
            if self.dry_run:
                return
            log.info("panning camera to centre the base (%+d,%+d)", dx, dy)
            self.device.pan(dx, dy)
            self.pause_random(0.5, 0.9)

    def _field_points(
        self,
        edges: list[str],
        columns: int,
        box: tuple[int, int, int, int] | None,
    ) -> dict[str, list[tuple[int, int]]]:
        """Deploy coordinates just *outside* the red line on each chosen edge.

        When the per-base boundary is detected, points hug it (troops reach the
        loot immediately). Otherwise the fixed outer ring is used. Points are
        clamped away from the HUD/troop tray and, where possible, checked to be
        open ground rather than a building.
        """
        dep = self.cfg.get("deploy", {}) or {}
        width, height = self.width, self.height
        safe_x = float(dep.get("safe_x", 0.03))
        sx0, sx1 = int(width * safe_x), int(width * (1 - safe_x))
        sy0 = int(height * float(dep.get("safe_top", 0.10)))
        sy1 = int(height * float(dep.get("safe_bottom", 0.82)))
        margin = int(min(width, height) * float(dep.get("box_margin", 0.03)))
        require_ground = bool(dep.get("require_ground", True))

        result: dict[str, list[tuple[int, int]]] = {}
        for edge in edges:
            points: list[tuple[int, int]] = []
            if box:
                bx0, by0, bx1, by1 = box
                for i in range(columns):
                    t = (i + 0.5) / columns
                    if edge == "left":
                        x, y = bx0 - margin, by0 + (by1 - by0) * t
                    elif edge == "right":
                        x, y = bx1 + margin, by0 + (by1 - by0) * t
                    elif edge == "top":
                        x, y = bx0 + (bx1 - bx0) * t, by0 - margin
                    else:  # bottom
                        x, y = bx0 + (bx1 - bx0) * t, by1 + margin
                    points.append((int(x), int(y)))
            else:
                for fx, fy in self._edge_points(edge, columns):
                    points.append((int(width * fx), int(height * fy)))

            points = [
                (vision.clamp(x, sx0, sx1), vision.clamp(y, sy0, sy1))
                for x, y in points
            ]
            if box:
                # Clamping can push a point back over the red line; drop those.
                bx0, by0, bx1, by1 = box
                inset = max(1, margin // 2)
                points = [
                    (x, y)
                    for x, y in points
                    if not (bx0 + inset < x < bx1 - inset and by0 + inset < y < by1 - inset)
                ]
            if require_ground and self.screen is not None and points:
                ground = [p for p in points if vision.deploy_point_ok(self.screen, *p)]
                if len(ground) >= 2:
                    points = ground
            result[edge] = points
        return result

    def deploy(self) -> None:
        """Select every bar slot (troops, heroes, spells) and dump it fast.

        The camera is zoomed out and panned onto the base first, then each slot
        is tapped and press-held just outside the detected red line on the two
        loot-richest sides. Each slot is one adb call, so the army lands
        together instead of one slow troop at a time.
        """
        farm = self.cfg["farm"]
        dep = self.cfg.get("deploy", {}) or {}
        sides = int(farm.get("deploy_sides", 2))
        columns = int(dep.get("columns", 9))

        self.wait_battle_start()
        if dep.get("zoom_out", True):
            self.zoom_out()
        self.center_base()

        # Only the two loot-richest sides (never all four); richest first.
        edges = self.loot_edges(sides)
        slots, bar_y = self._battle_bar_slots()

        # Arm the first troop so CoC draws the red deploy boundary, then read
        # where the base/red line is for *this* base. Panning already happened,
        # so a swipe here would deploy: nothing between arm and screenshot.
        armed = False
        if slots and not self.dry_run:
            try:
                self.device.tap(slots[0], bar_y)
                armed = True
            except Exception as exc:  # non-fatal; fall back to the outer ring
                log.debug("could not arm troop: %s", exc)
            self.pause_random(0.25, 0.5)
            self.shot()

        box = None
        if dep.get("detect_red_line", True) and self.screen is not None:
            box = vision.deploy_forbidden_box(self.screen)
            if box:
                log.info(
                    "red deploy line: x[%.0f-%.0f] y[%.0f-%.0f]",
                    box[0], box[2], box[1], box[3],
                )

        per_edge = [
            (edge, pts)
            for edge, pts in self._field_points(edges, columns, box).items()
            if pts
        ]
        if not per_edge:
            log.warning("no deployable ground found, using outer ring")
            per_edge = [
                (edge, [
                    (int(self.width * fx), int(self.height * fy))
                    for fx, fy in self._edge_points(edge, columns)
                ])
                for edge in edges
            ]

        field: list[tuple[int, int]] = []
        # Interleave the two sides column-by-column so troops split between them.
        longest = max(len(pts) for _edge, pts in per_edge)
        for column in range(longest):
            for _edge, points in per_edge:
                field.append(points[column % len(points)])
        log.info(
            "deploying on loot edges %s (%d field points, red-line=%s)",
            ", ".join(edges),
            len(field),
            "yes" if box else "no",
        )

        hold = int(dep.get("hold_ms", 600))
        zoom_after = float(dep.get("zoom_in_after", 0) or 0)
        zoomed = False
        for index, card_x in enumerate(slots):
            # Optional versatility: move to the remaining slots zoomed in so
            # the second wave lands closer to the core.
            if (
                zoom_after > 0
                and not zoomed
                and slots
                and index >= int(len(slots) * zoom_after)
            ):
                zoomed = True
                if self.zoom_in():
                    self.shot()
                    closer = vision.deploy_forbidden_box(self.screen) if (
                        dep.get("detect_red_line", True) and self.screen is not None
                    ) else None
                    new_edge = self._field_points(edges, columns, closer)
                    rebuilt = [
                        (edge, pts) for edge, pts in new_edge.items() if pts
                    ]
                    if rebuilt:
                        per_edge = rebuilt
                        field = []
                        longest = max(len(pts) for _edge, pts in per_edge)
                        for column in range(longest):
                            for _edge, points in per_edge:
                                field.append(points[column % len(points)])
            field_x, field_y = field[index % len(field)]
            if self.dry_run:
                log.info("dry-run deploy x=%d -> (%d,%d)", card_x, field_x, field_y)
            else:
                field_pt = self._jitter(field_x, field_y)
                if index == 0 and armed:
                    # Slot 0 is already selected: hold without re-tapping.
                    self.device.deploy_hold(field_pt, hold)
                else:
                    card = self._jitter(card_x, bar_y)
                    self.device.deploy_select(card, field_pt, hold)
            # Battle can end mid-deploy (army wiped); stop tapping the map then.
            self.shot()
            if self.find(["return_home", "attack_button"]):
                return
            self.pause_random(0.05, 0.15)

    def wait_battle_start(self, timeout: float = 45.0) -> None:
        """The scouting screen counts down and ignores troop taps."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            if not self.find(["next_button"]):
                return
            self.pause(1.0)
            self.shot()

    def army_ready(self) -> bool:
        """True when the army screen shows a full army (or can't be read)."""
        if not self.cfg["farm"].get("require_full_army", True):
            return True
        assert self.screen is not None, "screen not captured"
        full = vision.army_full(self.screen)
        if full is False:
            log.info("army not full, waiting for training")
            self.pause_random(20.0, 35.0)
            self.shot()
            assert self.screen is not None, "screen not captured after wait"
            return vision.army_full(self.screen) is not False
        return True

    def loot_edges(self, count: int = 2) -> list[str]:
        """Return the screen edges with the most loot storage, richest first."""
        self.shot()
        assert self.screen is not None, "screen not captured"
        scores = vision.loot_side_scores(self.screen)
        if any(scores.values()):
            log.info(
                "loot scores: %s",
                ", ".join(f"{k}={int(v)}" for k, v in sorted(scores.items())),
            )
        return vision.top_loot_sides(self.screen, count)

    @staticmethod
    def _edge_points(edge: str, columns: int) -> list[tuple[float, float]]:
        """Fixed fractions along one screen edge, ordered along the base."""
        points = []
        for column in range(columns):
            t = (column + 0.5) / columns
            if edge == "left":
                points.append((0.04, 0.28 + 0.54 * t))
            elif edge == "right":
                points.append((0.96, 0.28 + 0.54 * t))
            elif edge == "top":
                points.append((0.15 + 0.70 * t, 0.15))
            else:  # bottom
                points.append((0.15 + 0.70 * t, 0.80))
        return points

    def surrender(self) -> None:
        flag = self.find(["surrender", "end_battle"])
        if not flag:
            return
        self.tap_match(flag)
        self.pause_random(0.8, 1.4)
        confirm = self.wait_for(["surrender_confirm"], timeout=4)
        if confirm:
            self.tap_match(confirm)
            self.pause_random(1.0, 1.8)

    def train(self) -> bool:
        """Fill the army from the first Cookbook recipe: elixir only, no gems."""
        if not (self.templates.has("cookbook_tab") and self.templates.has("use_button")):
            return False
        tab = self.find(["cookbook_tab"])
        if not tab:
            return False
        self.tap_match(tab)
        self.pause_random(1.0, 1.8)
        self.shot()
        use = self.find(["use_button"])
        if not use:
            log.info("no cookbook recipe to use")
            return False
        self.tap_match(use)
        log.info("training army from cookbook recipe")
        self.pause_random(1.5, 2.5)
        self.shot()
        ok = self.find(["ok_button"])
        if ok:
            self.tap_match(ok)
            self.pause_random(0.8, 1.5)
        self.close_overlay()
        return True

    def pick_upgrade_row(self) -> Match | None:
        """Pick the suggested row that best fits the strategic priority list.

        Strategic rush: only offence, heroes and the Town Hall are upgraded
        (the order is `upgrade.priority`). Defences and walls are left alone
        unless `upgrade.allow_defense` is set. When OCR is unavailable or no
        priority row is visible the game's own first suggestion is used only
        for non-rush (allow_defense) setups.
        """
        up = self.cfg.get("upgrade", {})
        priority = [str(k).lower() for k in up.get("priority", [])]
        allow_defense = bool(up.get("allow_defense", False))
        allow_walls = bool(up.get("allow_walls", False))
        if priority and self.screen is not None:
            height, width = self.screen.shape[:2]
            # Suggested-upgrades panel sits on the right edge of the base view.
            # Fractions keep this working at any resolution (the calibration
            # screenshots are 2340x1080, not every phone).
            x0, x1 = int(0.70 * width), int(0.99 * width)
            y0 = int(0.14 * height)
            panel = self.screen[y0:height, x0:x1]
            lines = vision.ocr_lines(panel)
            best = None
            best_rank = len(priority)
            for text, cy in lines:
                low = text.lower().replace(" ", "")
                if "builder" in low and "hut" in low:
                    continue  # gem-priced, never auto-buy
                if "wall" in low:
                    if not allow_walls:
                        continue  # walls are never part of a rush
                    # With allow_walls, a "Wall" row only matches when the
                    # priority list asks for it (e.g. "wall").
                for rank, key in enumerate(priority):
                    if key.replace(" ", "") in low and rank < best_rank:
                        best_rank = rank
                        best = (text, cy)
                        break
            if best:
                log.info("upgrade target: %s", best[0])
                y = y0 + best[1]
                return Match("priority_row", 1.0, int(0.81 * width), y, 0, 0)
            if not allow_defense:
                # Nothing on the priority list is suggested; skip this cycle
                # rather than spend a builder on a defence.
                return None
        return self.find(["suggested_row"])

    def maybe_upgrade(self) -> bool:
        """Start one gold upgrade from the Suggested upgrades list.

        Never taps a gem price: the confirm dialog is skipped when a gem
        button or gem icon is visible, and only gold costs are confirmed.
        """
        up = self.cfg.get("upgrade", {})
        if not up.get("enabled"):
            return False
        needed = (
            "build_button", "rec_panel", "suggested_row", "upgrade_button",
            "confirm_button", "gold_icon", "gem_icon",
        )
        if not all(self.templates.has(name) for name in needed):
            return False
        every = int(up.get("attempt_every_attacks", 4))
        if every <= 0 or self.attacks == 0 or self.attacks % every:
            return False
        if self.upgrades_done >= int(up.get("max_per_run", 2)):
            return False
        self.shot()
        build = self.find(["build_button"])
        if not build:
            return False
        self.tap_match(build)
        self.pause_random(1.2, 2.0)
        # From here the screen has changed, so every exit reports True: the
        # state machine then re-detects the screen instead of tapping the
        # attack button over an open upgrade panel.
        self.shot()
        if not self.find(["rec_panel"]):
            log.info("upgrade panel did not open")
            return True
        row = self.pick_upgrade_row()
        if not row:
            log.info("no suggested upgrade")
            self.close_overlay()
            return True
        self.tap_match(row)
        self.pause_random(1.0, 1.8)
        self.shot()
        button = self.find(["upgrade_button"])
        if not button:
            log.info("no upgrade button for suggestion")
            self.close_overlay()
            return True
        self.tap_match(button)
        self.pause_random(1.2, 2.0)
        self.shot()
        if self.find(["gem_button"]) or self.find(["gem_icon"]):
            log.info("upgrade costs gems, skipping")
            self.close_overlay()
            return True
        if not self.find(["gold_icon"]):
            log.info("upgrade cost is not gold, skipping")
            self.close_overlay()
            return True
        confirm = self.find(["confirm_button"])
        if not confirm:
            log.info("no confirm button, skipping")
            self.close_overlay()
            return True
        if self.dry_run or up.get("dry_run", True):
            log.info("dry run: would confirm gold upgrade")
            self.close_overlay()
            return True
        self.tap_match(confirm)
        self.pause_random(1.5, 2.5)
        self.upgrades_done += 1
        log.info("upgrade started (#%d this run)", self.upgrades_done)
        return True

    def placement_cfg(self) -> dict:
        return self.cfg.get("placement", {}) or {}

    def placement_ready(self) -> bool:
        """Placement is enabled and its confirm template is calibrated."""
        cfg = self.placement_cfg()
        return bool(cfg.get("enabled")) and self.templates.has(
            str(cfg.get("confirm", "place_confirm"))
        )

    def handle_placement(self) -> bool:
        """Finish a placement/move screen the game already opened."""
        if not self.placement_ready():
            return False
        confirm_name = str(self.placement_cfg().get("confirm", "place_confirm"))
        self.shot()
        if not self.find([confirm_name]):
            return False
        return self._drop_and_confirm(confirm_name)

    def place_building(self) -> bool:
        """Enter move/placement mode (if needed), drop the building, confirm."""
        if not self.placement_ready():
            return False
        cfg = self.placement_cfg()
        if self.placements_done >= int(cfg.get("attempts_per_run", 3)):
            return False
        confirm_name = str(cfg.get("confirm", "place_confirm"))
        self.shot()
        if not self.find([confirm_name]):
            move_name = str(cfg.get("move", "move"))
            if not self.templates.has(move_name):
                return False
            move = self.find([move_name])
            if not move:
                return False
            self.tap_match(move)
            self.pause_random(1.0, 2.0)
            self.shot()
            if not self.find([confirm_name]):
                log.info("entered placement mode but no confirm button")
                self.cancel_placement()
                return True
        return self._drop_and_confirm(confirm_name)

    def _drop_and_confirm(self, confirm_name: str) -> bool:
        target = self.placement_cfg().get("target", [0.5, 0.62])
        self.tap_frac(float(target[0]), float(target[1]))
        self.pause_random(0.6, 1.2)
        self.shot()
        confirm = self.find([confirm_name])
        if not confirm:
            log.info("placement not accepted (maybe an invalid spot), cancelling")
            self.cancel_placement()
            return True
        self.tap_match(confirm)
        self.pause_random(1.0, 2.0)
        self.placements_done += 1
        log.info("building placed (#%d this run)", self.placements_done)
        return True

    def cancel_placement(self) -> None:
        cancel_name = str(self.placement_cfg().get("cancel", "place_cancel"))
        if self.templates.has(cancel_name):
            self.shot()
            cancel = self.find([cancel_name])
            if cancel:
                self.tap_match(cancel)
                self.pause_random(0.6, 1.2)
                return
        self.device.key("KEYCODE_BACK")
        self.pause_random(0.6, 1.2)

    def close_overlay(self) -> None:
        self.shot()
        close = self.find(["close_x"])
        if close:
            self.tap_match(close)
        else:
            self.device.key("KEYCODE_BACK")
        self.pause_random(0.6, 1.2)

    # -- state machine ---------------------------------------------------
    def step(self) -> str:
        """Detect the current screen and do the matching action."""
        self.shot()
        assert self.screen is not None, "shot() must set self.screen"

        # Black frame = cold start splash, screen off, or CoC's own
        # "disconnected due to inactivity" dialog (which screencap renders as
        # pure black). Wake and wait, and reload the game if it stays black:
        # a stuck dialog never turns into a known screen on its own.
        if int(self.screen.max()) < 25:
            self.blank_steps += 1
            log.debug("blank frame %d (loading, screen off or disconnect dialog)", self.blank_steps)
            self.keep_awake()
            if self.blank_steps % 6 == 0:
                log.info("screen still blank, reloading game")
                self.open_game()
            self.pause(5.0)
            return "blank"
        self.blank_steps = 0

        # Server disconnect modal freezes the battle behind it; every tap hits
        # the dialog instead. Tap through it before reading the screen.
        retry = self.find(["try_again"])
        if retry:
            log.info("connection lost, tapping Try again")
            self.tap_match(retry)
            self.pause_random(2.0, 3.0)
            return "retry"

        # Loot chest reward screen: tap the chest, then Skip if it shows.
        chest = self.find(["chest"])
        if chest:
            log.info("opening reward chest")
            self.tap_match(chest)
            self.pause_random(1.5, 2.5)
            self.shot()
            skip = self.find(["skip_button"])
            if skip:
                self.tap_match(skip)
                self.pause_random(1.0, 2.0)
            return "chest"

        # Loot chest / cutscene overlay after a battle: Skip sits bottom-right.
        # The position guard keeps a stray "Skip" match from stealing taps.
        skip = self.find(["skip_button"])
        if skip and skip.cx > self.width * 0.7 and skip.cy > self.height * 0.7:
            log.info("dismissing reward screen")
            self.tap_match(skip)
            self.pause_random(1.0, 2.0)
            return "skip"

        # CoC is always landscape. A portrait frame means the game lost the
        # foreground (launcher, dialog, other app): taps would go nowhere.
        if self.device.name != "fake" and self.height > self.width:
            log.warning("game not in foreground (portrait frame), restarting")
            self.open_game()
            self.pause_random(3.0, 5.0)
            return "restart"

        if self.handle_placement():
            self.unknown_steps = 0
            return "place"

        match = self.find(["return_home"])
        if match:
            self.tap_match(match)
            self.pause_random(1.0, 2.2)
            self.unknown_steps = 0
            return "return_home"

        match = self.find(["attack_button"])
        if match:
            if (
                self.cfg["farm"].get("collect_resources", False)
                and self.last_collect != self.attacks
            ):
                self.last_collect = self.attacks
                if self.collect_resources():
                    return "collect"
            if self.maybe_upgrade():
                return "upgrade"
            self.tap_match(match)
            if not self.wait_for(["find_match"], timeout=12):
                log.warning("attack menu did not open")
            self.unknown_steps = 0
            return "attack_button"

        match = self.find(["end_battle"])
        if match:
            self.unknown_steps = 0
            self.do_attack(match)
            return "attack"

        # A battle left running (crash, timeout, manual mess) shows a
        # different button: SURRENDER. End it instead of calling it unknown.
        match = self.find(["surrender"])
        if match:
            self.surrender()
            self.unknown_steps = 0
            return "surrender"

        match = self.find(["attack_now"])
        if match:
            # Scouting screen: the Next arrow is visible next to Attack.
            # Skip bases below the configured loot minimums before attacking.
            if self.loot_gate_enabled() and self.find(["next_button"]):
                loot = self.scout_loot()
                self.pending_loot = loot
                if loot and any(v is not None for v in loot.values()):
                    log.info("scout loot: %s", loot)
                if not reading.loot_passes(loot, *self.loot_minimums()):
                    if self.can_search() and self.skip_base(loot):
                        self.unknown_steps = 0
                        return "skip_base"
                    log.info(
                        "loot below minimum but search limit reached; attacking anyway"
                    )
            if not self.army_ready():
                if self.cfg["farm"].get("train_each_attack", True) and time.time() - self.last_train > 120:
                    self.last_train = time.time()
                    try:
                        self.train()
                    except (BotStuck, OSError, subprocess.SubprocessError) as exc:
                        log.debug("train skipped: %s", exc)
                return "waiting_army"
            self.tap_match(match)
            self.pause_random(1.5, 3.0)
            battle = self.wait_for(["end_battle"], timeout=45, interval=1.0)
            self.unknown_steps = 0
            if battle:
                # Already scouting: deploy in the next step so one loop = one attack.
                return "match_found"
            return "attack_now"

        match = self.find(["find_match"])
        if match:
            self.tap_match(match)
            self.pause_random(1.5, 3.0)
            self.unknown_steps = 0
            return "find_match"

        if self.dismiss_dialog():
            self.unknown_steps = 0
            return "dialog"

        self.unknown_steps += 1
        self.stats["unknown_screens"] = self.stats.get("unknown_screens", 0) + 1
        assert self.screen is not None, "screen not captured"
        path = self.fail_dir / f"unknown_{int(time.time())}.png"
        vision.imwrite(path, self.screen)
        log.warning("unknown screen (step %d), saved %s", self.unknown_steps, path)
        self.pause_random(1.0, 2.0)
        return "unknown"

    def recover(self) -> None:
        """Restart CoC and wait until a known screen shows up."""
        log.info("recovering: restarting game")
        self.open_game()
        deadline = time.time() + 150
        while time.time() < deadline:
            self.shot()
            if self.find(["attack_button", "find_match", "return_home"]):
                log.info("recovered")
                return
            if self.dismiss_dialog():
                continue
            skip = self.find(["skip_button"])
            if skip and skip.cx > self.width * 0.7 and skip.cy > self.height * 0.7:
                self.tap_match(skip)
                continue
            chest = self.find(["chest"])
            if chest:
                self.tap_match(chest)
                continue
            self.pause(3.0)
        raise BotStuck("could not recover to the home screen")

    # -- main loop -------------------------------------------------------
    def run(self, max_minutes: float | None = None) -> dict:
        problems = config_mod.validate(self.cfg)
        if problems:
            raise BotStuck("invalid config: " + "; ".join(problems))
        missing = self.missing_templates()
        if missing:
            raise BotStuck(
                "missing templates: "
                + ", ".join(missing)
                + " - run `python -m cocbot calibrate`"
            )
        # Keep the phone's storage from filling with old failure shots.
        config_mod.prune_fail_screenshots(self.cfg)
        # Startup can hit a sleeping Shizuku; the connection usually returns.
        for attempt in range(4):
            try:
                self.attach()
                self.keep_awake()
                self.open_game()
                break
            except Exception as exc:
                if attempt == 3:
                    raise
                log.warning("startup failed (%s), retrying in 20s", exc)
                time.sleep(20.0)
        self.pause_random(3.0, 6.0)

        minutes = (
            float(max_minutes)
            if max_minutes is not None
            else float(self.cfg["safety"].get("max_runtime_minutes", 180))
        )
        deadline = time.time() + minutes * 60
        max_unknown = int(self.cfg["safety"].get("max_unknown_steps", 10))
        break_every = int(self.cfg["farm"].get("attacks_before_break", 12))
        break_range = self.cfg["farm"].get("break_minutes", [8, 20])
        self.stats["sessions"] = int(self.stats.get("sessions", 0)) + 1
        log.info("bot started for up to %.0f minutes", minutes)
        self.start_history()
        recoveries = 0
        max_recoveries = int(self.cfg["safety"].get("max_recoveries", 3) or 0)
        status = "done"

        try:
            while time.time() < deadline:
                try:
                    label = self.step()
                except BotStuck:
                    raise
                except (OSError, subprocess.SubprocessError) as exc:  # transient device hiccup
                    log.warning("step failed: %s", exc)
                    self.pause(5.0)
                    continue

                if label == "unknown" and self.unknown_steps >= max_unknown:
                    recoveries += 1
                    if max_recoveries and recoveries > max_recoveries:
                        raise BotStuck(
                            f"gave up after {max_recoveries} recovery attempts"
                        )
                    self.recover()
                    self.unknown_steps = 0
                    continue

                if break_every > 0 and self.attacks_since_break >= break_every:
                    self.attacks_since_break = 0
                    self.take_break(break_range)
        except KeyboardInterrupt:
            status = "cancelled"
            raise
        finally:
            self.finish_battle()
            self.write_stats()
            self.finish_history(status)

        return self.stats

    def finish_battle(self) -> None:
        """A run must not end with a battle running: it would count as unknown."""
        try:
            self.shot()
            if self.find(["attack_button"]):
                return
            result = self.find(["return_home"])
            if result:
                log.info("leaving result screen before exit")
                self.tap_match(result)
                self.pause_random(1.0, 2.0)
                return
            if self.find(["surrender", "end_battle"]):
                log.info("ending battle before exit")
                self.surrender()
        except (OSError, subprocess.SubprocessError) as exc:  # device hiccup while shutting down
            log.debug("finish_battle skipped: %s", exc)

    def take_break(self, break_range) -> None:
        values = list(break_range) + [10, 20]
        minutes = random.uniform(float(values[0]), float(values[1]))
        log.info("taking a %.0f minute break", minutes)
        end = time.time() + minutes * 60
        while time.time() < end:
            self.pause(max(0.0, min(60.0, end - time.time())))
        log.info("break over")

    def write_stats(self) -> Path:
        self.stats["ended_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        self.stats["runtime_seconds"] = int(time.time() - self.started_at)
        self.stats["attacks_per_hour"] = round(
            self.attacks / max(1e-6, (time.time() - self.started_at) / 3600.0), 2
        )
        path = config_mod.LOG_DIR / "stats.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", encoding="utf-8") as fh:
            json.dump(self.stats, fh, indent=2)
            fh.write("\n")
        return path
