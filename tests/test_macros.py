"""Macro runner test against a fake device. Run: python3 tests/test_macros.py"""
from __future__ import annotations

import pathlib
import sys
import tempfile

import numpy as np

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from cocbot import config as config_mod
from cocbot import macros
from cocbot.bot import Bot
from cocbot.device import FakeDevice
from cocbot.vision import TemplateSet


def main() -> int:
    cfg = config_mod.load()
    cfg["safety"].update({"jitter_px": 0, "delay_scale": 0.0, "screenshot_interval": 0.0})
    dev = FakeDevice(cfg, {"home": np.zeros((1280, 720, 3), np.uint8)})
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="cocbot-macro-"))
    bot = Bot(cfg, device=dev, templates=TemplateSet(tmp / "templates"))
    bot.pause = lambda *_: None
    bot.shot()

    steps = [
        {"tap_frac": [0.5, 0.5]},
        {"repeat": 3, "steps": [{"tap_frac": [0.1, 0.2]}]},
        {"sleep": 0},
        {"key": "KEYCODE_BACK"},
    ]
    macros.run(bot, steps)
    assert len(dev.taps) == 4, dev.taps

    for bad in ([{"bogus": 1}], [{"place": True}]):
        try:
            macros.run(bot, bad)
        except macros.MacroError:
            pass
        else:
            raise AssertionError(f"expected MacroError for {bad}")

    print("PASS macros")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
