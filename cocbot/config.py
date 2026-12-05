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
    },
    "vision": {
        "threshold": 0.86,
        "ref_width": 0,
    },
    "farm": {
        "attacks_before_break": 12,
        "break_minutes": [8, 20],
        "battle_max_seconds": 210,
        "deploy_columns": 7,
        "deploy_sides": 2,
        "troop_repeat": 4,
        "require_full_army": True,
        "train_each_attack": True,
    },
    "safety": {
        "max_runtime_minutes": 180,
        "max_unknown_steps": 10,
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
