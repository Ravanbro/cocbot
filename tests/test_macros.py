"""Macro runner test against a fake device. Run: python3 tests/test_macros.py"""
from __future__ import annotations

import pathlib
import sys
import tempfile
from unittest import mock

import numpy as np

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from cocbot import config as config_mod
from cocbot import macros
from cocbot.bot import Bot, Match
from cocbot.device import FakeDevice
from cocbot.vision import TemplateSet


def make_bot() -> tuple[Bot, FakeDevice]:
    cfg = config_mod.load()
    cfg["safety"].update({"jitter_px": 0, "delay_scale": 0.0, "screenshot_interval": 0.0})
    # Screen is 1280x720 (width x height), so numpy array is (720, 1280, 3)
    dev = FakeDevice(cfg, {"home": np.zeros((720, 1280, 3), np.uint8)})
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="cocbot-macro-"))
    bot = Bot(cfg, device=dev, templates=TemplateSet(tmp / "templates"))
    bot.pause = lambda *_: None
    bot.shot()
    return bot, dev


def main() -> int:
    # Basic tap, repeat, sleep, key
    bot, dev = make_bot()
    steps = [
        {"tap_frac": [0.5, 0.5]},
        {"repeat": 3, "steps": [{"tap_frac": [0.1, 0.2]}]},
        {"sleep": 0},
        {"key": "KEYCODE_BACK"},
    ]
    macros.run(bot, steps)
    assert len(dev.taps) == 4, dev.taps

    # Nested repeat
    bot, dev = make_bot()
    steps = [
        {"repeat": 2, "steps": [
            {"repeat": 2, "steps": [{"tap_frac": [0.1, 0.2]}]},
            {"tap_frac": [0.3, 0.4]},
        ]},
    ]
    macros.run(bot, steps)
    assert len(dev.taps) == 6, dev.taps  # 2 * (2 + 1) = 6

    # if/else when template exists (mock find to return a match)
    bot, dev = make_bot()
    with mock.patch.object(bot, "find", return_value=Match("test", 0.9, 0, 0, 20, 20)):
        steps = [{"if": "test_exists", "then": [{"tap_frac": [0.5, 0.5]}], "else": [{"tap_frac": [0.9, 0.9]}]}]
        macros.run(bot, steps)
    assert len(dev.taps) == 1
    assert dev.taps[0] == (640, 360)  # center of 0.5, 0.5

    # if/else when template missing (mock find to return None)
    bot, dev = make_bot()
    with mock.patch.object(bot, "find", return_value=None):
        steps = [{"if": "missing_template", "then": [{"tap_frac": [0.5, 0.5]}], "else": [{"tap_frac": [0.9, 0.9]}]}]
        macros.run(bot, steps)
    assert len(dev.taps) == 1
    assert dev.taps[0] == (1152, 648)  # 0.9, 0.9 on 1280x720

    # wait step success (mock wait_for to return a match)
    bot, dev = make_bot()
    with mock.patch.object(bot, "wait_for", return_value=Match("wait_target", 0.9, 0, 0, 20, 20)):
        steps = [{"wait": "wait_target", "timeout": 1}]
        macros.run(bot, steps)  # Should not raise

    # wait step timeout (mock wait_for to return None)
    bot, dev = make_bot()
    with mock.patch.object(bot, "wait_for", return_value=None):
        steps = [{"wait": "missing_template", "timeout": 0.001}]
        try:
            macros.run(bot, steps)
        except macros.MacroError as e:
            assert "timeout" in str(e).lower()
        else:
            raise AssertionError("expected MacroError on wait timeout")

    # tap step with missing template (mock wait_for to return None)
    bot, dev = make_bot()
    with mock.patch.object(bot, "wait_for", return_value=None):
        steps = [{"tap": "missing_template", "timeout": 0.001}]
        try:
            macros.run(bot, steps)
        except macros.MacroError as e:
            assert "not found" in str(e).lower()
        else:
            raise AssertionError("expected MacroError on tap missing template")

    # Invalid step types
    for bad in ([{"bogus": 1}], [{"place": True}]):
        bot, dev = make_bot()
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
