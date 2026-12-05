"""Template-check command test. Run: python3 tests/test_template_check.py"""
from __future__ import annotations

import io
import pathlib
import sys
import tempfile
from argparse import Namespace
from contextlib import redirect_stdout
from unittest import mock

import cv2
import numpy as np

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from cocbot import cli
from cocbot import config as config_mod
from cocbot.vision import TemplateSet


def main() -> int:
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="cocbot-tc-"))
    (tmp / "templates").mkdir()
    # Create a dummy template
    img = np.zeros((100, 100, 3), np.uint8)
    cv2.imwrite(str(tmp / "templates" / "attack_button.png"), img)

    with mock.patch.object(config_mod, "TEMPLATE_DIR", tmp / "templates"):
        with mock.patch.object(config_mod, "LOG_DIR", tmp):
            # Create a test screenshot
            screen = np.zeros((1080, 2340, 3), np.uint8)
            # Draw something that might match
            cv2.rectangle(screen, (500, 500), (600, 600), (255, 255, 255), -1)
            cv2.imwrite(str(tmp / "screen.png"), screen)

            # Test template-check command
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = cli.cmd_template_check(
                    Namespace(image=str(tmp / "screen.png"), limit=5)
                )
            assert rc == 0
            output = buf.getvalue()
            assert "screen 2340x1080" in output
            assert "threshold" in output

    print("PASS template-check")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())