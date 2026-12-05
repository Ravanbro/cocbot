"""Offline smoke test: fake CoC screens, real engine.

Run: python3 tests/test_smoke.py
"""
from __future__ import annotations

import sys
import tempfile
import zlib
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from cocbot import config as config_mod
from cocbot import reading
from cocbot import vision
from cocbot.bot import Bot
from cocbot.device import FakeDevice, parse_touch_devices
from cocbot.vision import TemplateSet

W, H = 720, 1280

BUTTONS = {
    "attack_button": (40, 1100, 170, 130),
    "find_match": (240, 860, 250, 120),
    "attack_now": (520, 1040, 160, 120),
    "end_battle": (560, 40, 120, 110),
    "surrender": (40, 40, 110, 100),
    "surrender_confirm": (250, 600, 220, 100),
    "return_home": (230, 180, 260, 120),
    "ok_button": (270, 40, 180, 100),
    "move": (560, 640, 140, 110),
    "place_confirm": (560, 1080, 140, 110),
    "next_button": (60, 900, 120, 100),
}


def frame(bg: tuple[int, int, int], seed: int, keys: list[str]) -> np.ndarray:
    rng = np.random.default_rng(seed)
    image = np.full((H, W, 3), bg, np.uint8)
    image = cv2.add(image, rng.integers(0, 6, (H, W, 3), dtype=np.uint8))
    for key in keys:
        x, y, w, h = BUTTONS[key]
        cv2.rectangle(image, (x, y), (x + w, y + h), (30, 30, 30), -1)
        cv2.rectangle(image, (x, y), (x + w, y + h), (255, 255, 255), 4)
        # Deterministic blob pattern: unique per key, survives rescaling.
        blob = np.random.default_rng(zlib.crc32(key.encode()))
        for _ in range(6):
            cx = int(x + 10 + blob.random() * (w - 20))
            cy = int(y + 10 + blob.random() * (h - 20))
            radius = int(min(w, h) * (0.08 + blob.random() * 0.16))
            color = tuple(int(v) for v in blob.integers(0, 255, 3))
            cv2.circle(image, (cx, cy), radius, color, -1)
        cv2.putText(
            image,
            key[:6],
            (x + 8, y + h - 14),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.8,
            (255, 255, 255),
            2,
            cv2.LINE_AA,
        )
    return image


def build_frames() -> dict[str, np.ndarray]:
    return {
        "home": frame((35, 90, 45), 1, ["attack_button"]),
        "attack_menu": frame((40, 40, 70), 2, ["find_match"]),
        "army": frame((45, 70, 55), 5, ["attack_now"]),
        "scout": frame((45, 70, 55), 8, ["attack_now", "next_button"]),
        "battle": frame((70, 55, 30), 3, ["end_battle", "surrender", "surrender_confirm"]),
        "result": frame((25, 25, 25), 4, ["return_home", "ok_button"]),
        "home_move": frame((52, 84, 40), 6, ["move"]),
        "place": frame((44, 46, 88), 7, ["place_confirm"]),
    }


class ScriptDevice(FakeDevice):
    def __init__(self, cfg, frames):
        super().__init__(cfg, frames)
        self.frame = "home"
        self.deploy_taps = 0

    def package_installed(self, package: str) -> bool:
        return True

    def start(self, package: str) -> None:
        self.frame = "home"

    def key(self, code: str) -> None:
        pass

    def on_tap(self, x: int, y: int) -> None:
        if self.frame == "home" and hit(x, y, "attack_button"):
            self.frame = "attack_menu"
        elif self.frame == "attack_menu" and hit(x, y, "find_match"):
            self.frame = "army"
        elif self.frame == "army" and hit(x, y, "attack_now"):
            self.frame = "battle"
            self.deploy_taps = 0
        elif self.frame == "battle":
            self.deploy_taps += 1
            if self.deploy_taps > 8:
                self.frame = "result"
        elif self.frame == "result" and hit(x, y, "return_home"):
            self.frame = "home"
            self.deploy_taps = 0


def hit(x: int, y: int, key: str) -> bool:
    bx, by, bw, bh = BUTTONS[key]
    return bx - 6 <= x <= bx + bw + 6 and by - 6 <= y <= by + bh + 6


def near(point, target, tolerance=12) -> bool:
    return abs(point[0] - target[0]) <= tolerance and abs(point[1] - target[1]) <= tolerance


def center(key: str) -> tuple[int, int]:
    x, y, w, h = BUTTONS[key]
    return x + w // 2, y + h // 2


class PlaceDevice(FakeDevice):
    """Home with a Move button that opens placement mode."""

    def __init__(self, cfg, frames):
        super().__init__(cfg, frames)
        self.frame = "home_move"

    def on_tap(self, x: int, y: int) -> None:
        if self.frame == "home_move" and hit(x, y, "move"):
            self.frame = "place"
        elif self.frame == "place" and hit(x, y, "place_confirm"):
            self.frame = "home_move"


def calibrate_templates(directory: Path, frames: dict[str, np.ndarray]) -> TemplateSet:
    templates = TemplateSet(directory)
    for name, source in (
        ("attack_button", "home"),
        ("find_match", "attack_menu"),
        ("attack_now", "army"),
        ("end_battle", "battle"),
        ("surrender", "battle"),
        ("surrender_confirm", "battle"),
        ("return_home", "result"),
        ("ok_button", "result"),
        ("move", "home_move"),
        ("place_confirm", "place"),
        ("next_button", "scout"),
    ):
        x, y, w, h = BUTTONS[name]
        crop = frames[source][y : y + h, x : x + w]
        templates.save(name, crop, W, [x, y, w, h])
    return templates


def main() -> int:
    temp = Path(tempfile.mkdtemp(prefix="cocbot-test-"))
    frames = build_frames()
    templates = calibrate_templates(temp / "templates", frames)

    cfg = config_mod.load()
    cfg["safety"].update(
        {"jitter_px": 0, "delay_scale": 0.0, "screenshot_interval": 0.0,
         "max_unknown_steps": 100}
    )
    cfg["farm"].update({"attacks_before_break": 0, "battle_max_seconds": 15, "require_full_army": False})
    cfg["history"]["enabled"] = False
    cfg["vision"]["threshold"] = 0.95

    device = ScriptDevice(cfg, frames)
    bot = Bot(cfg, device=device, templates=templates)
    bot.pause = lambda *_: None
    stats = bot.run(max_minutes=0.05)

    assert stats["attacks"] >= 1, f"no attacks happened: {stats}"
    assert device.taps, "bot never tapped"
    assert any(near(tap, center("attack_button")) for tap in device.taps), "attack button missed"
    assert any(near(tap, center("find_match")) for tap in device.taps), "find match missed"
    assert any(near(tap, center("attack_now")) for tap in device.taps), "attack now missed"
    assert any(near(tap, center("return_home")) for tap in device.taps), "return home missed"

    # Resolution independence: same templates, 1.5x screen.
    big = {name: cv2.resize(img, (int(W * 1.5), int(H * 1.5))) for name, img in frames.items()}
    match = templates.find("attack_button", big["home"], 0.9)
    assert match is not None, "scaled match failed"
    assert 0.9 <= match.score, f"scaled score too low: {match.score:.3f}"

    # Reward chest overlay: tap chest, then Skip.
    chest_bg = frame((60, 75, 90), 9, [])
    cv2.rectangle(chest_bg, (200, 700), (500, 940), (40, 120, 220), -1)
    cv2.circle(chest_bg, (350, 810), 60, (230, 200, 60), -1)
    cv2.rectangle(chest_bg, (560, 1100), (680, 1160), (25, 25, 25), -1)
    cv2.putText(chest_bg, "Skip", (580, 1145), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (255, 255, 255), 2)
    templates.save("chest", chest_bg[700:940, 200:500], W, [200, 700, 300, 240])
    templates.save("skip_button", chest_bg[1100:1160, 560:680], W, [560, 1100, 120, 60])

    chest_frames = dict(frames, chest=chest_bg)
    chest_device = ScriptDevice(cfg, chest_frames)
    chest_device.frame = "chest"
    chest_bot = Bot(cfg, device=chest_device, templates=templates)
    chest_bot.pause = lambda *_: None
    assert chest_bot.step() == "chest", "chest screen not handled"
    assert any(near(tap, (350, 820), 30) for tap in chest_device.taps), "chest not tapped"
    assert any(near(tap, (620, 1130), 20) for tap in chest_device.taps), "skip not tapped"

    # Placement: enter move mode, drop at the target, confirm.
    pcfg = config_mod.load()
    pcfg["vision"]["threshold"] = 0.95
    pcfg["placement"].update({"enabled": True, "target": [0.5, 0.62]})
    pcfg["safety"].update(
        {"jitter_px": 0, "delay_scale": 0.0, "screenshot_interval": 0.0}
    )
    pdev = PlaceDevice(pcfg, frames)
    pbot = Bot(pcfg, device=pdev, templates=templates)
    pbot.pause = lambda *_: None
    assert pbot.place_building(), "placement not performed"
    assert any(near(t, center("move")) for t in pdev.taps), "move not tapped"
    assert any(near(t, center("place_confirm")) for t in pdev.taps), "confirm not tapped"

    # Reactive placement: step() finishes an already-open placement screen.
    pdev.frame = "place"
    assert pbot.step() == "place", "placement screen not handled"

    # Strategic rush: no defence fallback when the priority list has no match.
    pbot.shot()
    pbot.cfg["upgrade"].update({"allow_defense": False, "priority": ["army camp"]})
    assert pbot.pick_upgrade_row() is None, "rush fell back to a defence"

    # --- deploy geometry: red line, ground filter, touch parser (offline) ---
    parsed = parse_touch_devices(
        """
add device 1: /dev/input/event6
  name:     "sec_touchscreen"
  events:
    ABS (0003): ABS_MT_POSITION_X : value 0, min 0, max 32767, fuzz 0, flat 0, resolution 0
                ABS_MT_POSITION_Y : value 0, min 0, max 32767, fuzz 0, flat 0, resolution 0
add device 2: /dev/input/event2
  name:     "gpio-keys"
"""
    )
    assert parsed == [("/dev/input/event6", 32767, 32767)], parsed

    # A synthetic base with a big red boundary must be detected.
    synth = np.full((720, 1280, 3), (40, 120, 40), np.uint8)
    cv2.rectangle(synth, (300, 150), (980, 560), (40, 40, 230), 6)
    red_box = vision.deploy_forbidden_box(synth)
    assert red_box is not None, "red deploy boundary not detected"
    assert abs(red_box[0] - 300) <= 8 and abs(red_box[2] - 980) <= 8, red_box
    assert abs(red_box[1] - 150) <= 8 and abs(red_box[3] - 560) <= 8, red_box

    # Real battle frame: grass is deployable, red line/roof is not.
    battle = vision.imread(ROOT / "logs" / "battle_live.png")
    if battle is not None:
        bh, bw = battle.shape[:2]
        assert vision.deploy_point_ok(battle, 442, 162), "grass rejected"
        assert not vision.deploy_point_ok(battle, 2246, 723), "red accepted"

        geo = Bot(cfg, device=ScriptDevice(cfg, frames), templates=templates)
        geo.width, geo.height = bw, bh
        geo.screen = battle
        box = (600, 300, 1700, 760)
        points = geo._field_points(["top", "bottom"], 9, box)
        flat = [p for pts in points.values() for p in pts]
        assert flat, "no deploy points generated"
        bx0, by0, bx1, by1 = box
        inside = [p for p in flat if bx0 < p[0] < bx1 and by0 < p[1] < by1]
        assert not inside, f"deploy points inside base: {inside}"
        assert all(0 <= x < bw and 0 <= y < bh for x, y in flat), flat

    # --- loot gating + history (offline) --------------------------------
    scout = np.full((720, 1280, 3), (30, 30, 30), np.uint8)
    for key, (x, y, w, h), value in (
        ("gold", (62, 90, 150, 26), "250000"),
        ("elixir", (62, 127, 150, 26), "180000"),
        ("dark", (62, 166, 150, 26), "3200"),
    ):
        cv2.putText(
            scout, value, (x + 2, y + h - 5), cv2.FONT_HERSHEY_SIMPLEX,
            0.62, (255, 255, 255), 2, cv2.LINE_AA,
        )
    loot = reading.read_scout_loot(scout)
    assert loot == {"gold": 250000, "elixir": 180000, "dark": 3200}, loot
    assert reading.loot_passes(loot, 100000, 100000, 1000), "good offer rejected"
    assert not reading.loot_passes(loot, 300000, 0, 0), "poor offer accepted"
    assert reading.read_number(None) is None, "None crop should be unreadable"

    # The scouting state machine must press Next on a below-minimum offer.
    scfg = config_mod.load()
    scfg["history"]["enabled"] = False
    scfg["farm"].update({"minimum_gold": 10**9, "max_searches": 5})
    scfg["safety"].update(
        {"jitter_px": 0, "delay_scale": 0.0, "screenshot_interval": 0.0}
    )
    sdev = FakeDevice(scfg, {"home": frames["scout"]})
    sbot = Bot(scfg, device=sdev, templates=templates)
    sbot.pause = lambda *_: None
    label = sbot.step()
    assert label == "skip_base", f"loot gate did not skip: {label}"
    assert any(near(t, center("next_button")) for t in sdev.taps), "Next not tapped"
    assert sbot.searches == 1 and sbot.stats["skipped"] == 1, sbot.stats

    from cocbot.history import History

    db = temp / "history.db"
    with History(db) as hist:
        sid = hist.start_session()
        hist.record_attack(sid, 1, {"gold": 1000, "elixir": 500, "dark": 20})
        hist.record_attack(sid, 2, {"gold": 9000}, skipped=True)
        hist.record_wall(sid, "gold", 50000)
        hist.finish_session(sid)
        row = hist.sessions()[0]
        assert row["attacks"] == 1, row
        assert row["skipped"] == 1, row
        assert row["loot_gold"] == 1000, row
        assert row["walls"] == 1, row
        detail = hist.session_detail(int(row["id"]))
        assert len(detail["attacks"]) == 2 and detail["session"], detail

    print(
        f"PASS attacks={stats['attacks']} taps={len(device.taps)} "
        f"scaled_score={match.score:.3f} chest=ok placement=ok rush=ok "
        f"redline=ok ground=ok touch=ok loot=ok history=ok gate=ok"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
