"""Template matching and the template index.

Templates are PNG crops taken during calibration at a known screen width
(`ref_width`). At runtime they are rescaled to the width of the current
screenshot, so one calibration works on other resolutions of the same aspect
ratio and roughly works across aspect ratios too.
"""
from __future__ import annotations

import json
import logging
import math
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .config import TEMPLATE_DIR

log = logging.getLogger("cocbot")
_ocr_warned = False

INDEX_PATH = TEMPLATE_DIR / "index.json"


@dataclass
class Match:
    name: str
    score: float
    x: int
    y: int
    w: int
    h: int

    @property
    def cx(self) -> int:
        return self.x + self.w // 2

    @property
    def cy(self) -> int:
        return self.y + self.h // 2

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<{self.name} {self.score:.3f} @({self.cx},{self.cy})>"


def imread(path: str | Path) -> np.ndarray | None:
    import cv2

    path = str(path)
    try:
        data = np.fromfile(path, dtype=np.uint8)
    except OSError:
        return None
    if data.size == 0:
        return None
    return cv2.imdecode(data, cv2.IMREAD_COLOR)


def imwrite(path: str | Path, image: np.ndarray) -> bool:
    import cv2

    ext = Path(str(path)).suffix or ".png"
    ok, encoded = cv2.imencode(ext, image)
    if not ok:
        return False
    Path(str(path)).parent.mkdir(parents=True, exist_ok=True)
    encoded.tofile(str(path))
    return True


def _to_gray(image: np.ndarray) -> np.ndarray:
    import cv2

    if image.ndim == 2:
        return image
    if image.shape[2] == 4:
        image = cv2.cvtColor(image, cv2.COLOR_BGRA2BGR)
    return cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)


class TemplateSet:
    def __init__(self, directory: Path | None = None):
        self.directory = Path(directory or TEMPLATE_DIR)
        self.ref_width = 0
        self.index: dict[str, dict] = {}
        self._cache: dict[tuple[str, int], np.ndarray] = {}
        self.reload()

    def reload(self) -> None:
        self.index = {}
        self.ref_width = 0
        path = self.directory / "index.json"
        if path.exists():
            with path.open("r", encoding="utf-8") as fh:
                data = json.load(fh)
            self.ref_width = int(data.get("ref_width") or 0)
            self.index = dict(data.get("templates") or {})
        else:
            # Accept a bare folder of PNGs as a fallback.
            for png in sorted(self.directory.glob("*.png")):
                if png.name in ("screen.png", "index.png"):
                    continue
                self.index[png.stem] = {"file": png.name, "box": [0, 0, 0, 0]}

    @property
    def names(self) -> list[str]:
        return sorted(self.index)

    def has(self, name: str) -> bool:
        return name in self.index

    def path_of(self, name: str) -> Path:
        entry = self.index.get(name) or {}
        return self.directory / str(entry.get("file") or f"{name}.png")

    def get(self, name: str) -> np.ndarray | None:
        path = self.path_of(name)
        if not path.exists():
            return None
        return imread(path)

    def save(self, name: str, crop: np.ndarray, ref_width: int, box=None) -> None:
        safe = "".join(ch for ch in name if ch.isalnum() or ch in "_-")
        if not safe:
            raise ValueError("template name must contain letters, digits, - or _")
        crop = crop.copy()
        imwrite(self.directory / f"{safe}.png", crop)
        self.index[safe] = {
            "file": f"{safe}.png",
            "box": [int(v) for v in box] if box else [0, 0, int(crop.shape[1]), int(crop.shape[0])],
        }
        if ref_width:
            self.ref_width = int(ref_width)
        self._cache.clear()
        self._write_index()

    def remove(self, name: str) -> None:
        entry = self.index.pop(name, None)
        if entry:
            path = self.directory / str(entry.get("file") or f"{name}.png")
            try:
                path.unlink()
            except OSError:
                pass
            self._cache.clear()
            self._write_index()

    def _write_index(self) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        payload = {
            "ref_width": int(self.ref_width),
            "templates": {
                k: {"file": v["file"], "box": [int(x) for x in v.get("box", [0,0,0,0])]}
                for k, v in self.index.items()
            },
        }
        with (self.directory / "index.json").open("w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2, sort_keys=True)
            fh.write("\n")

    # -- matching --------------------------------------------------------
    def scaled(self, name: str, screen_width: int, scale_override: float | None = None) -> np.ndarray | None:
        import cv2

        image = self.get(name)
        if image is None:
            return None
        if scale_override is not None:
            scale = scale_override
        elif self.ref_width > 0 and screen_width > 0:
            scale = screen_width / float(self.ref_width)
        else:
            scale = 1.0
        key = (name, max(1, round(scale * 1000)))
        if key in self._cache:
            return self._cache[key]
        if abs(scale - 1.0) > 0.01:
            new_w = max(4, round(image.shape[1] * scale))
            new_h = max(4, round(image.shape[0] * scale))
            interp = cv2.INTER_AREA if scale < 1 else cv2.INTER_LINEAR
            image = cv2.resize(image, (new_w, new_h), interpolation=interp)
        self._cache[key] = image
        return image

    def find(
        self,
        name: str,
        screen: np.ndarray,
        threshold: float,
        region: tuple[int, int, int, int] | None = None,
        scale_override: float | None = None,
    ) -> Match | None:
        base = self.scaled(name, screen.shape[1], scale_override)
        if base is None:
            return None
        best: Match | None = None
        for factor in self._scale_factors(scale_override, screen.shape[1]):
            candidate = base
            if abs(factor - 1.0) > 0.001:
                import cv2

                candidate = cv2.resize(
                    base,
                    (
                        max(4, round(base.shape[1] * factor)),
                        max(4, round(base.shape[0] * factor)),
                    ),
                    interpolation=cv2.INTER_AREA if factor < 1 else cv2.INTER_LINEAR,
                )
            match = match_template(screen, candidate, name, region)
            if match and (best is None or match.score > best.score):
                best = match
        if best and best.score >= threshold:
            return best
        return None

    def _scale_factors(self, scale_override: float | None, screen_width: int) -> list[float]:
        if scale_override is not None:
            return [1.0]
        if self.ref_width <= 0:
            return [1.0]
        ratio = screen_width / float(self.ref_width)
        if abs(ratio - 1.0) < 0.02:
            return [1.0]
        return [0.97, 1.0, 1.03]

    def find_any(
        self,
        names: list[str],
        screen: np.ndarray,
        threshold: float,
        region=None,
    ) -> Match | None:
        best: Match | None = None
        for name in names:
            match = self.find(name, screen, threshold, region)
            if match and (best is None or match.score > best.score):
                best = match
        return best


def match_template(
    screen: np.ndarray,
    template: np.ndarray,
    name: str,
    region: tuple[int, int, int, int] | None = None,
) -> Match | None:
    """Normalized correlation of one template against the screen (or a region)."""
    import cv2

    gray = _to_gray(screen)
    tpl = _to_gray(template)
    if tpl.shape[0] < 3 or tpl.shape[1] < 3:
        return None
    offset_x = offset_y = 0
    if region:
        x, y, w, h = region
        x = max(0, min(x, gray.shape[1] - 1))
        y = max(0, min(y, gray.shape[0] - 1))
        w = max(1, min(w, gray.shape[1] - x))
        h = max(1, min(h, gray.shape[0] - y))
        gray = gray[y : y + h, x : x + w]
        offset_x, offset_y = x, y
    if gray.shape[0] < tpl.shape[0] or gray.shape[1] < tpl.shape[1]:
        return None

    flat = float(tpl.std()) < 2.0
    if flat:
        result = cv2.matchTemplate(gray, tpl, cv2.TM_SQDIFF_NORMED)
        score_matrix: np.ndarray = 1.0 - result
    else:
        result = cv2.matchTemplate(gray, tpl, cv2.TM_CCOEFF_NORMED)
        score_matrix = result

    _, max_val, _, max_loc = cv2.minMaxLoc(score_matrix)
    h, w = tpl.shape[:2]
    return Match(
        name=name,
        score=float(max_val),
        x=int(max_loc[0]) + offset_x,
        y=int(max_loc[1]) + offset_y,
        w=int(w),
        h=int(h),
    )


def changed(a: np.ndarray, b: np.ndarray, threshold: float = 6.0) -> bool:
    """True when two screenshots differ enough to count as a new screen."""
    if a.shape != b.shape:
        return True
    diff = np.abs(a.astype(np.int16) - b.astype(np.int16))
    return float(diff.mean()) > threshold


def hex_to_bgr(value: str) -> tuple[int, int, int]:  # pragma: no cover - helper
    value = value.lstrip("#")
    r, g, b = (int(value[i : i + 2], 16) for i in (0, 2, 4))
    return b, g, r


# Loot-storage colours in HSV (OpenCV ranges: H 0-179, S/V 0-255).
# Tight ranges so grass (hue 35-40) and terrain do not match.
LOOT_HSV = [
    (np.array([16, 170, 180]), np.array([30, 255, 255])),    # gold
    (np.array([145, 130, 130]), np.array([172, 255, 255])),  # elixir (magenta/pink)
]

# Storage-sized blobs only; smaller matches are decorations or texture.
_MIN_LOOT_AREA = 1200


def loot_side_scores(screen: np.ndarray) -> dict[str, float]:
    """Score loot storage toward each edge of the base area.

    Each storage-sized gold/elixir blob counts once, assigned to the side its
    centre is closest to (left/right/top/bottom of the base). Bigger blobs
    score higher. The HUD bars and troop tray are excluded from the ROI.

    shortcut: colour+size heuristic, not object detection. It can miss a
    storage whose colour is dimmed by shadow or a shield, and grass/terrain
    hues must stay out of the two HSV ranges. Upgrade to a trained detector
    if it picks the wrong side on real bases.
    """
    import cv2

    h, w = screen.shape[:2]
    x0, x1 = int(0.05 * w), int(0.95 * w)
    y0, y1 = int(0.10 * h), int(0.78 * h)
    roi = screen[y0:y1, x0:x1]
    if roi.size == 0:
        return {"left": 0.0, "right": 0.0, "top": 0.0, "bottom": 0.0}
    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
    mask = np.zeros(hsv.shape[:2], dtype=np.uint8)
    for low, high in LOOT_HSV:
        mask |= cv2.inRange(hsv, low, high)
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))

    n, _labels, stats, centroids = cv2.connectedComponentsWithStats(mask)
    rh, rw = mask.shape
    scores = {"left": 0.0, "right": 0.0, "top": 0.0, "bottom": 0.0}
    for i in range(1, n):
        area = float(stats[i, cv2.CC_STAT_AREA])
        if area < _MIN_LOOT_AREA:
            continue
        cx, cy = centroids[i]
        # Assign to the nearest edge by distance from the blob centre.
        distances = {
            "left": cx,
            "right": rw - cx,
            "top": cy,
            "bottom": rh - cy,
        }
        side = min(distances, key=lambda k: distances[k])
        scores[side] += area
    return scores


def top_loot_sides(screen: np.ndarray, count: int = 2) -> list[str]:
    """Return the `count` edges with the most loot, richest first."""
    scores = loot_side_scores(screen)
    if not any(scores.values()):
        # No storages visible: fall back to the two wide horizontal sides.
        return ["left", "right"][: max(1, count)]
    order = sorted(scores, key=lambda k: scores[k], reverse=True)
    return order[: max(1, count)]


# Bright, saturated red: the deploy boundary CoC draws around the enemy base
# once a troop is armed, plus the red-roofed buildings that sit inside it.
_RED_RANGES = (
    (np.array([0, 120, 110]), np.array([10, 255, 255])),
    (np.array([170, 120, 110]), np.array([180, 255, 255])),
)


def red_mask(screen: np.ndarray) -> np.ndarray:
    import cv2

    hsv = cv2.cvtColor(screen, cv2.COLOR_BGR2HSV)
    mask = np.zeros(hsv.shape[:2], dtype=np.uint8)
    for low, high in _RED_RANGES:
        mask |= cv2.inRange(hsv, low, high)
    return mask


def deploy_forbidden_box(
    screen: np.ndarray,
) -> tuple[int, int, int, int] | None:
    """Bounding box of the enemy base (inside the red deploy line).

    The red line changes with every base, so it is detected from the live
    frame. Deployable ground is *outside* this box. The HUD, the troop tray and
    the red End-Battle button are excluded so they cannot skew the box. Returns
    None when no convincing boundary/base is visible (then the caller uses its
    fixed outer-ring fallback).
    """
    import cv2

    h, w = screen.shape[:2]
    mask = red_mask(screen)
    keep = np.zeros_like(mask)
    x0, x1 = int(0.05 * w), int(0.99 * w)
    y0, y1 = int(0.07 * h), int(0.85 * h)
    keep[y0:y1, x0:x1] = 255
    keep[int(0.62 * h) :, : int(0.20 * w)] = 0  # End Battle / Surrender button
    mask = cv2.bitwise_and(mask, keep)
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))

    n, _labels, stats, _cents = cv2.connectedComponentsWithStats(mask)
    boxes = []
    for i in range(1, n):
        if int(stats[i, cv2.CC_STAT_AREA]) < 120:
            continue
        left = int(stats[i, cv2.CC_STAT_LEFT])
        top = int(stats[i, cv2.CC_STAT_TOP])
        boxes.append(
            (
                left,
                top,
                left + int(stats[i, cv2.CC_STAT_WIDTH]),
                top + int(stats[i, cv2.CC_STAT_HEIGHT]),
            )
        )
    if not boxes:
        return None
    bx0 = min(b[0] for b in boxes)
    by0 = min(b[1] for b in boxes)
    bx1 = max(b[2] for b in boxes)
    by1 = max(b[3] for b in boxes)
    # A real boundary encloses a good chunk of the field; scattered red
    # decorations alone are not trusted (they would under-estimate the base,
    # and "just outside a too-small box" is still inside the real red line).
    if (bx1 - bx0) < 0.40 * w or (by1 - by0) < 0.30 * h:
        return None
    return bx0, by0, bx1, by1


def deploy_point_ok(screen: np.ndarray, x: int, y: int, patch: int = 14) -> bool:
    """True when (x, y) looks like open deployable ground, not base or line.

    CoC villages sit on green grass; buildings are grey/neutral and the red
    boundary is red. A small patch is sampled so a single antialiased pixel
    cannot flip the decision. Unknown themes are handled by the caller's
    fallback, which keeps all candidate points.
    """
    h, w = screen.shape[:2]
    x = int(x)
    y = int(y)
    if x < patch or y < patch or x >= w - patch or y >= h - patch:
        return False
    patch_px = screen[y - patch : y + patch, x - patch : x + patch]
    if patch_px.size == 0:
        return False
    b, g, r = (float(v) for v in patch_px.reshape(-1, 3).mean(axis=0))
    if r > 110 and r - g > 35 and r - b > 55:
        return False  # red line, red roof, lava
    if max(b, g, r) - min(b, g, r) < 22:
        return False  # grey building or UI panel
    if g + 8 >= r and g > b + 25 and g > 55:
        return True  # grass / open ground
    return False


def ocr_text(image: np.ndarray, psm: str = "11", extra: tuple[str, ...] = ()) -> str:
    """Run tesseract on an image, returning '' when it is unavailable."""
    import os
    import subprocess
    import tempfile

    binary = os.environ.get("TESSERACT", "tesseract")
    # Only pass TESSDATA_PREFIX when it actually points at a tessdata dir.
    # The old hard-coded Android path does not exist in a normal Linux proot,
    # and an invalid prefix makes tesseract fail, silently disabling every
    # OCR feature (army-full check, upgrade priority, loot reads).
    env = dict(os.environ)
    candidates = [
        os.environ.get("TESSDATA_PREFIX", ""),
        "/usr/share/tesseract-ocr/5/tessdata",
        "/usr/share/tesseract-ocr/4.00/tessdata",
        "/usr/share/tessdata",
        "/data/user/0/com.oc.ide/files/usr/share/tessdata",
    ]
    tessdata = next((p for p in candidates if p and os.path.isdir(p)), "")
    if tessdata:
        env["TESSDATA_PREFIX"] = tessdata
    else:
        env.pop("TESSDATA_PREFIX", None)
    path = Path(tempfile.mkstemp(suffix=".png")[1])
    try:
        if not imwrite(path, image):
            return ""
        proc = subprocess.run(
            [binary, str(path), "stdout", "--psm", psm, *extra],
            check=False,
            capture_output=True,
            timeout=25,
            env=env,
        )
        return proc.stdout.decode("utf-8", "replace")
    except FileNotFoundError:
        global _ocr_warned
        if not _ocr_warned:
            _ocr_warned = True
            log.warning(
                "tesseract not found: OCR features (army-full check, upgrade "
                "priority) are disabled until it is installed"
            )
        return ""
    except (subprocess.TimeoutExpired, OSError):
        return ""
    finally:
        try:
            path.unlink()
        except OSError:
            pass


def ocr_lines(image: np.ndarray, psm: str = "6") -> list[tuple[str, int]]:
    """OCR text lines with their vertical center, top to bottom."""
    import csv
    import io

    raw = ocr_text(image, psm, ("tsv",))
    lines: dict[str, dict] = {}
    for row in csv.DictReader(io.StringIO(raw), delimiter="\t"):
        if row.get("level") != "5":
            continue
        word = (row.get("text") or "").strip()
        if not word:
            continue
        key = row["block_num"] + ":" + row["par_num"] + ":" + row["line_num"]
        entry = lines.setdefault(key, {"words": [], "top": 1e9, "bottom": 0})
        entry["words"].append(word)
        top = int(row["top"])
        entry["top"] = min(entry["top"], top)
        entry["bottom"] = max(entry["bottom"], top + int(row["height"]))
    out = []
    for entry in lines.values():
        out.append((" ".join(entry["words"]), (entry["top"] + entry["bottom"]) // 2))
    out.sort(key=lambda item: item[1])
    return out



def read_capacity(screen: np.ndarray) -> list[tuple[int, int]]:
    """OCR the army screen and return every `used/max` pair found.

    Returns an empty list when tesseract is unavailable or nothing parses.
    """
    import re

    text = ocr_text(screen)
    pairs = []
    for used, cap in re.findall(r"(\d+)\s*/\s*(\d+)", text):
        pairs.append((int(used), int(cap)))
    return pairs


def army_full(screen: np.ndarray) -> bool | None:
    """True if every OCR'd `used/max` pair is full, None if unreadable."""
    # Ignore tiny counters (gems, levels): only army-scale capacities count.
    pairs = [p for p in read_capacity(screen) if p[1] >= 10]
    if not pairs:
        return None
    return all(used >= cap for used, cap in pairs)




def clamp(value: int, low: int, high: int) -> int:
    return int(max(low, min(int(value), high)))


def distance(a: tuple[int, int], b: tuple[int, int]) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])
