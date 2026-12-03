"""Calibration UI endpoint test (no browser needed)."""
from __future__ import annotations

import json
import sys
import tempfile
import threading
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from cocbot.calibrate import Calibrator, make_handler  # noqa: E402
from cocbot.vision import TemplateSet  # noqa: E402


def post(base: str, path: str, payload: dict) -> dict:
    req = urllib.request.Request(
        base + path,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=10) as res:
        return json.loads(res.read().decode())


def main() -> int:
    temp = Path(tempfile.mkdtemp(prefix="cocbot-cal-"))
    screen = np.zeros((1280, 720, 3), np.uint8)
    screen[100:220, 300:560] = (40, 200, 90)
    screen[200:260, 120:200] = (220, 90, 40)

    templates = TemplateSet(temp / "templates")
    calibrator = Calibrator(screen, templates)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(calibrator))
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"

    try:
        with urllib.request.urlopen(base + "/", timeout=10) as res:
            page = res.read().decode()
        assert "cocbot calibrate" in page and "api/save" in page

        with urllib.request.urlopen(base + "/screen.png", timeout=10) as res:
            png = res.read()
        assert png.startswith(b"\x89PNG"), "screen is not a PNG"

        listing = json.loads(
            urllib.request.urlopen(base + "/api/list", timeout=10).read().decode()
        )
        assert "attack_button" in listing["required"]
        assert listing["templates"] == []

        out = post(base, "/api/save", {"name": "attack_button", "x": 300, "y": 100, "w": 260, "h": 120})
        assert out["ok"], out
        assert (temp / "templates" / "attack_button.png").is_file()
        index = json.loads((temp / "templates" / "index.json").read_text())
        assert index["ref_width"] == 720
        assert index["templates"]["attack_button"]["box"] == [300, 100, 260, 120]

        listing = json.loads(
            urllib.request.urlopen(base + "/api/list", timeout=10).read().decode()
        )
        assert listing["templates"] == ["attack_button"]

        out = post(base, "/api/delete", {"name": "attack_button"})
        assert out["ok"]
        assert not (temp / "templates" / "attack_button.png").exists()
    finally:
        httpd.shutdown()
        httpd.server_close()

    print("PASS calibration endpoints")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
