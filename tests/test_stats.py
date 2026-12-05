"""Stats command test. Run: python3 tests/test_stats.py"""
from __future__ import annotations

import io
import json
import pathlib
import sys
import tempfile
from argparse import Namespace
from contextlib import redirect_stdout
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from cocbot import cli
from cocbot import config as config_mod


def main() -> int:
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="cocbot-stats-"))
    (tmp / "stats.json").write_text(
        json.dumps({"attacks": 7, "sessions": 1, "attacks_per_hour": 4.5})
    )

    with mock.patch.object(config_mod, "LOG_DIR", tmp):
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cli.cmd_stats(Namespace(json=True))
        assert rc == 0
        data = json.loads(buf.getvalue())
        assert data["attacks"] == 7

        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cli.cmd_stats(Namespace(json=False))
        assert rc == 0
        assert "attacks" in buf.getvalue() and "7" in buf.getvalue()

    with mock.patch.object(config_mod, "LOG_DIR", tmp / "empty"), redirect_stdout(io.StringIO()):
        assert cli.cmd_stats(Namespace(json=True)) == 1

    print("PASS stats")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
