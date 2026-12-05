"""Vision helpers test: loot-side scoring and change detection.

Run: python3 tests/test_vision.py
"""
from __future__ import annotations

import pathlib
import sys

import cv2
import numpy as np

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from cocbot import vision  # noqa: E402


def main() -> int:
    img = np.zeros((1280, 720, 3), np.uint8)
    # Gold storage on the left (small), bigger elixir storage on the right.
    cv2.rectangle(img, (60, 400), (180, 520), (0, 170, 255), -1)
    cv2.rectangle(img, (520, 400), (700, 620), (180, 0, 180), -1)

    scores = vision.loot_side_scores(img)
    assert scores["right"] > scores["left"] > 0, scores
    assert vision.top_loot_sides(img, 2)[0] == "right"

    # No storages visible -> stable fallback.
    blank = np.zeros((1280, 720, 3), np.uint8)
    assert vision.top_loot_sides(blank, 2) == ["left", "right"]

    a = np.zeros((12, 12, 3), np.uint8)
    b = a.copy()
    assert vision.changed(a, b) is False
    b[0:6, 0:6] = 255
    assert vision.changed(a, b) is True

    print("PASS vision")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
