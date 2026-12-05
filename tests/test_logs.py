"""Log-retention test: failure screenshots are capped, bot.log rotates.

Run: python3 tests/test_logs.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from cocbot import config as config_mod  # noqa: E402


def main() -> int:
    root = Path(tempfile.mkdtemp(prefix="cocbot-logs-"))
    fail = root / "fail"
    fail.mkdir()
    for i in range(10):
        shot = fail / f"unknown_{i}.png"
        shot.write_bytes(b"x")
        os.utime(shot, (1000 + i, 1000 + i))  # oldest first
    (fail / "notes.txt").write_text("keep me")  # non-image is ignored

    cfg = {"logs": {"keep_fail": 3, "max_log_mb": 0.001}}
    removed = config_mod.prune_fail_screenshots(cfg, log_dir=root)
    assert removed == 7, f"expected 7 removed, got {removed}"
    left = sorted(p.name for p in fail.glob("*.png"))
    assert left == ["unknown_7.png", "unknown_8.png", "unknown_9.png"], left
    assert (fail / "notes.txt").is_file(), "non-image should survive"

    log = root / "bot.log"
    log.write_text("x" * 2000)
    assert config_mod.rotate_log(cfg, log_dir=root) is True, "log should rotate"
    assert (root / "bot.log.1").is_file(), "backup missing"
    assert not log.exists(), "rotated log should be gone"

    # Small log is left alone.
    log.write_text("short")
    assert config_mod.rotate_log(cfg, log_dir=root) is False

    print("PASS log retention")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
