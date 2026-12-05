"""Read game numbers (loot, damage, balances) with tesseract.

The reference bot calibrates a region per number and runs a digit classifier.
This port keeps the same idea but is deliberately conservative: every reader
returns ``None`` when the crop is unreadable, so a bad read can never look like
zero loot or a finished attack. Regions are fractions of the screen, so they
survive the phone's resolution (the reference values are 1280x720 profiles).
"""
from __future__ import annotations

import re

import numpy as np

from . import vision

# Enemy loot panel on the scouting screen, as fractions of (x, y, w, h).
# Defaults are the reference profile's 1280x720 regions converted to fractions.
DEFAULT_SCOUT = {
    "gold": (0.0484, 0.1250, 0.1172, 0.0361),
    "elixir": (0.0484, 0.1764, 0.1172, 0.0361),
    "dark": (0.0484, 0.2306, 0.1172, 0.0361),
}
# Damage percentage in battle (bottom-right of the reference HUD).
DEFAULT_DAMAGE = (0.9141, 0.7250, 0.0742, 0.0500)
# Resource bars on the home HUD.
DEFAULT_BALANCES = {
    "gold": (0.8125, 0.0361, 0.1391, 0.0361),
    "elixir": (0.8125, 0.1028, 0.1391, 0.0361),
    "dark": (0.8125, 0.1694, 0.1391, 0.0361),
}

_NUMBER = re.compile(r"\d[\d,.\s]*")


def crop_fraction(image: np.ndarray, region) -> np.ndarray | None:
    """Crop a fractional (x, y, w, h) region, returning None when empty."""
    if image is None or region is None:
        return None
    h, w = image.shape[:2]
    fx, fy, fw, fh = (float(v) for v in region)
    x0 = max(0, min(w - 1, int(w * fx)))
    y0 = max(0, min(h - 1, int(h * fy)))
    x1 = max(x0 + 1, min(w, int(w * (fx + fw))))
    y1 = max(y0 + 1, min(h, int(h * (fy + fh))))
    return image[y0:y1, x0:x1]


def _prepare(patch: np.ndarray) -> np.ndarray | None:
    """Grayscale, upscale and binarise a small text crop for OCR."""
    import cv2

    if patch is None or patch.size == 0:
        return None
    if patch.ndim == 3:
        gray = cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY)
    else:
        gray = patch
    # Invert first when the background is dark and the digits are light.
    if float(gray.mean()) < 110:
        gray = cv2.bitwise_not(gray)
    gray = cv2.resize(gray, None, fx=3.0, fy=3.0, interpolation=cv2.INTER_CUBIC)
    gray = cv2.GaussianBlur(gray, (3, 3), 0)
    _, binary = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    return binary


def read_number(patch: np.ndarray | None) -> int | None:
    """OCR a single integer from a crop, or None when unreadable."""
    prepared = _prepare(patch)
    if prepared is None:
        return None
    text = vision.ocr_text(
        prepared,
        psm="7",
        extra=("-c", "tessedit_char_whitelist=0123456789"),
    )
    if not text:
        return None
    match = _NUMBER.search(text.replace("\n", " "))
    if not match:
        return None
    digits = re.sub(r"\D", "", match.group(0))
    if not digits or len(digits) > 12:
        return None
    return int(digits)


def read_percent(patch: np.ndarray | None) -> int | None:
    value = read_number(patch)
    if value is None or value < 0 or value > 100:
        return None
    return value


def read_scout_loot(screen: np.ndarray, layout: dict | None = None) -> dict:
    """Read the enemy's gold/elixir/dark offer: values are int or None."""
    regions = dict(DEFAULT_SCOUT)
    for key, value in (layout or {}).items():
        if key in regions:
            regions[key] = value
    return {
        key: read_number(crop_fraction(screen, region))
        for key, region in regions.items()
    }


def read_damage(screen: np.ndarray, region=None) -> int | None:
    return read_percent(crop_fraction(screen, region or DEFAULT_DAMAGE))


def read_balances(screen: np.ndarray, layout: dict | None = None) -> dict:
    regions = dict(DEFAULT_BALANCES)
    for key, value in (layout or {}).items():
        if key in regions:
            regions[key] = value
    return {
        key: read_number(crop_fraction(screen, region))
        for key, region in regions.items()
    }


def loot_passes(
    loot: dict,
    minimum_gold: int = 0,
    minimum_elixir: int = 0,
    minimum_dark: int = 0,
) -> bool:
    """True when the offer meets every configured minimum.

    An unreadable value only fails a non-zero minimum, because attacking an
    unknown base is better than skipping forever.
    """
    checks = (
        (minimum_gold, loot.get("gold")),
        (minimum_elixir, loot.get("elixir")),
        (minimum_dark, loot.get("dark")),
    )
    for minimum, value in checks:
        if minimum and minimum > 0:
            if value is None or value < minimum:
                return False
    return True


def find_word(screen: np.ndarray, word: str, region=None) -> tuple[int, int] | None:
    """Locate a word on screen via OCR and return its tap point.

    Used for buttons such as "Collect" that have no calibrated template
    (punctuation and case are ignored).
    """
    import csv
    import io

    patch = screen
    offset_x = offset_y = 0
    if region is not None:
        h, w = screen.shape[:2]
        fx, fy, fw, fh = (float(v) for v in region)
        x0, y0 = int(w * fx), int(h * fy)
        x1, y1 = int(w * (fx + fw)), int(h * (fy + fh))
        patch = screen[y0:y1, x0:x1]
        offset_x, offset_y = x0, y0
    if patch is None or patch.size == 0:
        return None
    target = word.strip().lower()
    raw = vision.ocr_text(patch, psm="11", extra=("tsv",))
    best = None
    for row in csv.DictReader(io.StringIO(raw), delimiter="\t"):
        if row.get("level") != "5":
            continue
        text = (row.get("text") or "").strip().lower()
        if text != target:
            continue
        left = int(row.get("left") or 0) + offset_x
        top = int(row.get("top") or 0) + offset_y
        width = int(row.get("width") or 0)
        height = int(row.get("height") or 0)
        if width <= 0 or height <= 0:
            continue
        best = (left + width // 2, top + height // 2)
        break
    return best
