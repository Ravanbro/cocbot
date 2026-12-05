"""Config loading for cocbot.

Config lives at <project>/config.json. Missing keys fall back to DEFAULTS so
older config files keep working after upgrades.
"""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "config.json"
TEMPLATE_DIR = ROOT / "templates"
LOG_DIR = ROOT / "logs"

DEFAULTS = {
    "device": {
        # auto | rish | adb
        "backend": "auto",
        "rish": "rish",
        "adb": "adb",
        "adb_serial": "",
        # Shared-storage scratch dir used to move screenshots from shell to app.
        "sdcard": "/sdcard/cocbot",
        "command_timeout": 30,
        # Multitouch device used for pinch-to-zoom (sendevent).
        "touch_device": "/dev/input/event6",
    },
    "vision": {
        "threshold": 0.86,
        "ref_width": 0,
    },
    "farm": {
        "attacks_before_break": 12,
        "break_minutes": [8, 20],
        "battle_max_seconds": 210,
        # Give up on a battle this many seconds after the first drop (0 = wait
        # for battle_max_seconds). Mirrors the reference bot's surrender_after.
        "surrender_after_seconds": 0,
        # Surrender once the damage readout reaches this % (0 = never).
        "surrender_damage": 0,
        "deploy_sides": 2,
        "require_full_army": True,
        "train_each_attack": True,
        # Skip bases below these loot offers before attacking (0 = accept all).
        "minimum_gold": 0,
        "minimum_elixir": 0,
        "minimum_dark": 0,
        # Stop searching after this many skips in one session (0 = unlimited).
        "max_searches": 0,
        # OCR the home base for a "Collect" button and tap it when found.
        "collect_resources": False,
    },
    # Battle deployment of every troop / hero / spell slot in the bottom bar.
    "deploy": {
        # Pinch the map out before deploying so the whole base is visible.
        "zoom_out": True,
        # Swipe the camera to centre the base before arming a troop.
        "auto_pan": True,
        # Detect the per-base red deploy line and place troops just outside it.
        "detect_red_line": True,
        # After this fraction of slots, zoom in to drop the rest near the core
        # (0 disables the second wave).
        "zoom_in_after": 0.0,
        # Field points per edge (spread of the dump).
        "columns": 9,
        # How long to press on the field per slot (ms); longer dumps more troops.
        "hold_ms": 600,
        # Gap between the red line and the first troop, fraction of min(W,H).
        "box_margin": 0.03,
        # Keep taps off the screen border, top HUD and bottom troop tray.
        "safe_x": 0.03,
        "safe_top": 0.10,
        "safe_bottom": 0.82,
        # Skip candidate points that land on buildings/grey ground.
        "require_ground": True,
        # Battle-bar geometry, used when troop_slot is not calibrated/visible.
        "bar_y": 0.93,
        "slot_pitch": 0.76,
        "bar_xmax": 0.97,
    },
    # OCR regions, as fractions (x, y, w, h) so any resolution works.
    # Defaults come from the reference bot's 1280x720 profile.
    "reading": {
        "scout": {
            "gold": [0.0484, 0.1250, 0.1172, 0.0361],
            "elixir": [0.0484, 0.1764, 0.1172, 0.0361],
            "dark": [0.0484, 0.2306, 0.1172, 0.0361],
        },
        "damage": [0.9141, 0.7250, 0.0742, 0.0500],
        "collect": [0.0, 0.12, 1.0, 0.55],
    },
    "safety": {
        "max_runtime_minutes": 180,
        "max_unknown_steps": 10,
        # Restart attempts before giving up on a wedged session.
        "max_recoveries": 3,
        "screenshot_interval": 0.35,
        "jitter_px": 5,
        "delay_scale": 1.0,
    },
    "upgrade": {
        "enabled": False,
        "dry_run": True,
        # Strategic rush: offence, heroes and Town Hall only; never defence.
        "strategy": "rush",
        "allow_defense": False,
        "allow_walls": False,
        "attempt_every_attacks": 4,
        "max_per_run": 2,
        "priority": [
            "army camp",
            "laboratory",
            "dark barracks",
            "barracks",
            "spell factory",
            "clan castle",
            "archer queen",
            "barbarian king",
            "town hall",
        ],
    },
    "placement": {
        "enabled": False,
        # Template that opens move/placement mode, and the green confirm tick.
        "move": "move",
        "confirm": "place_confirm",
        "cancel": "place_cancel",
        # Where to drop the building on the base (fractions of the screen).
        "target": [0.5, 0.62],
        "attempts_per_run": 3,
    },
    "history": {
        # SQLite log of attacks, loot, walls and resource readings.
        "enabled": True,
        "path": "logs/history.db",
    },
    "logs": {
        # Keep only the newest failure screenshots; rotate bot.log past max size.
        "keep_fail": 40,
        "max_log_mb": 5,
    },
}


def _merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = value
    return out


def load(path: Path | None = None) -> dict:
    path = path or CONFIG_PATH
    if not path.exists():
        return copy.deepcopy(DEFAULTS)
    with path.open("r", encoding="utf-8") as fh:
        user = json.load(fh)
    return _merge(DEFAULTS, user)


def validate(cfg: dict) -> list[str]:
    """Return a list of human-readable config problems (empty means valid)."""
    problems: list[str] = []

    def value(section: str, key: str, default=None):
        return (cfg.get(section) or {}).get(key, default)

    def number(section: str, key: str, default, lo=None, hi=None, cast=float):
        raw = value(section, key, default)
        try:
            num = cast(raw)
        except (TypeError, ValueError):
            problems.append(f"{section}.{key} must be a number, got {raw!r}")
            return
        if lo is not None and num < lo:
            problems.append(f"{section}.{key} must be >= {lo}, got {num}")
        if hi is not None and num > hi:
            problems.append(f"{section}.{key} must be <= {hi}, got {num}")

    number("vision", "threshold", 0.86, 0.0, 1.0)
    number("farm", "deploy_sides", 2, 1, 4, cast=int)
    number("farm", "battle_max_seconds", 210, 1)
    number("farm", "surrender_after_seconds", 0, 0)
    number("farm", "surrender_damage", 0, 0, 100, cast=int)
    number("farm", "attacks_before_break", 12, 0, cast=int)
    number("farm", "minimum_gold", 0, 0, cast=int)
    number("farm", "minimum_elixir", 0, 0, cast=int)
    number("farm", "minimum_dark", 0, 0, cast=int)
    number("farm", "max_searches", 0, 0, cast=int)
    number("safety", "max_runtime_minutes", 180, 1)
    number("safety", "max_unknown_steps", 10, 1, cast=int)
    number("safety", "max_recoveries", 3, 0, cast=int)
    number("safety", "screenshot_interval", 0.35, 0.0)
    number("safety", "jitter_px", 5, 0, cast=int)
    number("safety", "delay_scale", 1.0, 0.0)
    number("deploy", "columns", 9, 1, cast=int)
    number("deploy", "hold_ms", 600, 60, cast=int)
    number("deploy", "box_margin", 0.03, 0.0, 0.2)
    number("deploy", "safe_x", 0.03, 0.0, 0.2)
    number("deploy", "safe_top", 0.10, 0.0, 0.4)
    number("deploy", "safe_bottom", 0.82, 0.5, 1.0)
    number("deploy", "zoom_in_after", 0.0, 0.0, 1.0)
    number("upgrade", "attempt_every_attacks", 4, 0, cast=int)
    number("upgrade", "max_per_run", 2, 0, cast=int)
    number("placement", "attempts_per_run", 3, 0, cast=int)
    number("logs", "keep_fail", 40, 0, cast=int)
    number("logs", "max_log_mb", 5, 0)

    target = value("placement", "target", [0.5, 0.62])
    if not (
        isinstance(target, (list, tuple))
        and len(target) == 2
        and all(isinstance(v, (int, float)) and 0.0 <= float(v) <= 1.0 for v in target)
    ):
        problems.append(
            f"placement.target must be two fractions 0..1, got {target!r}"
        )

    priority = value("upgrade", "priority", [])
    if not (isinstance(priority, list) and all(isinstance(k, str) for k in priority)):
        problems.append("upgrade.priority must be a list of strings")

    history_path = value("history", "path", "logs/history.db")
    if not isinstance(history_path, (str, Path)) or not str(history_path):
        problems.append("history.path must be a non-empty path")

    break_minutes = value("farm", "break_minutes", [8, 20])
    if not (
        isinstance(break_minutes, (list, tuple))
        and len(break_minutes) == 2
        and all(isinstance(v, (int, float)) and float(v) >= 0 for v in break_minutes)
        and float(break_minutes[0]) <= float(break_minutes[1])
    ):
        problems.append(
            f"farm.break_minutes must be [min, max] >= 0, got {break_minutes!r}"
        )

    backend = str(value("device", "backend", "auto")).lower()
    if backend not in ("auto", "rish", "adb"):
        problems.append(f"device.backend must be auto/rish/adb, got {backend!r}")

    return problems


def write_default(path: Path | None = None) -> Path:
    path = path or CONFIG_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        return path
    with path.open("w", encoding="utf-8") as fh:
        json.dump(DEFAULTS, fh, indent=2)
        fh.write("\n")
    return path


def ensure_dirs() -> None:
    for directory in (TEMPLATE_DIR, LOG_DIR, LOG_DIR / "fail"):
        os.makedirs(directory, exist_ok=True)


def prune_fail_screenshots(cfg: dict | None = None, log_dir: Path | None = None) -> int:
    """Delete all but the newest `logs.keep_fail` failure screenshots."""
    cfg = cfg or load()
    keep = max(0, int(cfg.get("logs", {}).get("keep_fail", 40)))
    fail = Path(log_dir or LOG_DIR) / "fail"
    if not fail.is_dir():
        return 0
    shots = [
        path
        for path in fail.iterdir()
        if path.is_file() and path.suffix.lower() in (".png", ".jpg", ".jpeg")
    ]
    shots.sort(key=lambda path: path.stat().st_mtime, reverse=True)
    removed = 0
    for old in shots[keep:]:
        try:
            old.unlink()
            removed += 1
        except OSError:
            pass
    return removed


def rotate_log(cfg: dict | None = None, log_dir: Path | None = None) -> bool:
    """Move an oversized bot.log aside so it does not grow without bound."""
    cfg = cfg or load()
    max_bytes = max(0.0, float(cfg.get("logs", {}).get("max_log_mb", 5))) * 1024 * 1024
    log = Path(log_dir or LOG_DIR) / "bot.log"
    if not log.is_file() or log.stat().st_size <= max_bytes:
        return False
    backup = log.with_name("bot.log.1")
    try:
        if backup.exists():
            backup.unlink()
        log.rename(backup)
        return True
    except OSError:
        return False
