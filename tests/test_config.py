"""Config merge + validation tests. Run: python3 tests/test_config.py"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from cocbot import config as config_mod


def main() -> int:
    root = Path(tempfile.mkdtemp(prefix="cocbot-cfg-"))
    partial = root / "config.json"
    partial.write_text(json.dumps({"vision": {"threshold": 0.9}}))

    cfg = config_mod.load(partial)
    assert cfg["vision"]["threshold"] == 0.9
    assert cfg["farm"]["deploy_sides"] == config_mod.DEFAULTS["farm"]["deploy_sides"]
    assert cfg["history"]["enabled"] == config_mod.DEFAULTS["history"]["enabled"]
    assert cfg["logs"]["keep_fail"] == 40
    assert cfg["placement"]["target"] == [0.5, 0.62]

    assert config_mod.validate(config_mod.load()) == []

    bad = config_mod.load()
    bad["vision"]["threshold"] = 2.0
    bad["placement"]["target"] = [0.5]
    bad["device"]["backend"] = "nope"
    bad["upgrade"]["priority"] = "army camp"
    problems = config_mod.validate(bad)
    joined = "\n".join(problems)
    assert "vision.threshold" in joined, joined
    assert "placement.target" in joined, joined
    assert "device.backend" in joined, joined
    assert "upgrade.priority" in joined, joined

    print("PASS config")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
