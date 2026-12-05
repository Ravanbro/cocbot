"""Strategic-rush upgrade selection test (OCR stubbed). Run: tests/test_upgrade.py"""
from __future__ import annotations

import pathlib
import sys
import tempfile
from unittest import mock

import numpy as np

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from cocbot import config as config_mod
from cocbot.bot import Bot
from cocbot.device import FakeDevice
from cocbot.vision import TemplateSet


def make_bot(cfg) -> Bot:
    dev = FakeDevice(cfg, {"home": np.zeros((1080, 2340, 3), np.uint8)})
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="cocbot-up-"))
    bot = Bot(cfg, device=dev, templates=TemplateSet(tmp / "templates"))
    bot.pause = lambda *_: None
    bot.shot()
    return bot


def main() -> int:
    cfg = config_mod.load()
    cfg["vision"]["threshold"] = 0.95
    cfg["upgrade"].update(
        {"enabled": True, "allow_defense": False, "priority": ["army camp", "town hall"]}
    )
    bot = make_bot(cfg)
    width, height = bot.width, bot.height
    y0 = int(0.14 * height)

    rows = [("Army Camp", 100), ("Town Hall", 300), ("Archer Tower", 500)]
    with mock.patch("cocbot.vision.ocr_lines", return_value=rows):
        match = bot.pick_upgrade_row()
    assert match is not None, "army camp should be selected"
    assert match.cy == y0 + 100, (match.cy, y0)
    assert match.cx == int(0.81 * width), match.cx

    # Gem-priced Builder Hut is never chosen.
    rows = [("Builder Hut", 40), ("Town Hall", 300)]
    with mock.patch("cocbot.vision.ocr_lines", return_value=rows):
        match = bot.pick_upgrade_row()
    assert match is not None and match.cy == y0 + 300, match

    # No priority row and no defence allowed -> skip this cycle.
    rows = [("Archer Tower", 50), ("Cannon", 90)]
    with mock.patch("cocbot.vision.ocr_lines", return_value=rows):
        assert bot.pick_upgrade_row() is None

    # allow_defense falls back to the suggested-row template (absent here).
    bot.cfg["upgrade"]["allow_defense"] = True
    with mock.patch("cocbot.vision.ocr_lines", return_value=rows):
        assert bot.pick_upgrade_row() is None

    # Walls are skipped unless allow_walls is on *and* priority asks for one.
    wall_rows = [("Wall", 120)]
    bot.cfg["upgrade"].update(
        {"allow_defense": False, "priority": ["wall"], "allow_walls": False}
    )
    with mock.patch("cocbot.vision.ocr_lines", return_value=wall_rows):
        assert bot.pick_upgrade_row() is None, "wall chosen with allow_walls off"
    bot.cfg["upgrade"]["allow_walls"] = True
    with mock.patch("cocbot.vision.ocr_lines", return_value=wall_rows):
        match = bot.pick_upgrade_row()
    assert match is not None and match.cy == y0 + 120, match
    bot.cfg["upgrade"]["priority"] = ["army camp"]
    with mock.patch("cocbot.vision.ocr_lines", return_value=wall_rows):
        assert bot.pick_upgrade_row() is None, "wall chosen without wall priority"

    print("PASS upgrade rush")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
