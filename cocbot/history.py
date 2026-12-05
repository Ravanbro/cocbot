"""SQLite session history: attacks, loot, walls and resource readings.

Mirrors the reference bot's telemetry: every farming session is one row, and
attacks / wall upgrades / resource observations are child rows. Uses only the
standard library so it works in the phone's proot without extra packages.
"""
from __future__ import annotations

import sqlite3
import time
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT NOT NULL,
    ended_at TEXT,
    runtime_seconds INTEGER NOT NULL DEFAULT 0,
    attacks INTEGER NOT NULL DEFAULT 0,
    skipped INTEGER NOT NULL DEFAULT 0,
    loot_gold INTEGER NOT NULL DEFAULT 0,
    loot_elixir INTEGER NOT NULL DEFAULT 0,
    loot_dark INTEGER NOT NULL DEFAULT 0,
    walls INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'running'
);
CREATE TABLE IF NOT EXISTS attacks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    ordinal INTEGER NOT NULL,
    at TEXT NOT NULL,
    gold INTEGER,
    elixir INTEGER,
    dark INTEGER,
    damage INTEGER,
    stars INTEGER,
    skipped INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS walls (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    at TEXT NOT NULL,
    resource TEXT,
    cost INTEGER
);
CREATE TABLE IF NOT EXISTS resources (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    at TEXT NOT NULL,
    village TEXT NOT NULL,
    resource TEXT NOT NULL,
    amount INTEGER NOT NULL,
    capacity INTEGER
);
CREATE INDEX IF NOT EXISTS attacks_session ON attacks(session_id);
CREATE INDEX IF NOT EXISTS walls_session ON walls(session_id);
CREATE INDEX IF NOT EXISTS resources_session ON resources(session_id);
"""


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def _int(value) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


class History:
    """Thin, dependency-free wrapper around a local SQLite file."""

    def __init__(self, path: str | Path | None = None, enabled: bool = True):
        self.enabled = bool(enabled) and bool(path)
        self.path = Path(path) if path else None
        self.conn: sqlite3.Connection | None = None
        if self.enabled and self.path is not None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.conn = sqlite3.connect(str(self.path))
            self.conn.row_factory = sqlite3.Row
            self.conn.execute("PRAGMA foreign_keys = ON")
            self.conn.executescript(SCHEMA)
            self.conn.commit()

    # -- lifecycle -------------------------------------------------------
    def close(self) -> None:
        if self.conn is not None:
            self.conn.commit()
            self.conn.close()
            self.conn = None

    def __enter__(self) -> "History":
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    def start_session(self) -> int | None:
        if self.conn is None:
            return None
        cur = self.conn.execute(
            "INSERT INTO sessions(started_at) VALUES (?)", (_now(),)
        )
        self.conn.commit()
        return int(cur.lastrowid)

    def finish_session(self, session_id: int | None, status: str = "done") -> None:
        if self.conn is None or session_id is None:
            return
        row = self.conn.execute(
            "SELECT started_at FROM sessions WHERE id = ?", (session_id,)
        ).fetchone()
        if row is None:
            return
        started = row["started_at"]
        try:
            elapsed = int(
                time.mktime(time.strptime(_now(), "%Y-%m-%dT%H:%M:%S"))
                - time.mktime(time.strptime(started, "%Y-%m-%dT%H:%M:%S"))
            )
        except (ValueError, OverflowError):
            elapsed = 0
        self.conn.execute(
            """UPDATE sessions SET ended_at = ?, runtime_seconds = ?, status = ?,
               attacks = (SELECT COUNT(*) FROM attacks WHERE session_id = ? AND skipped = 0),
               skipped = (SELECT COUNT(*) FROM attacks WHERE session_id = ? AND skipped = 1),
               loot_gold = COALESCE((SELECT SUM(gold) FROM attacks WHERE session_id = ? AND skipped = 0), 0),
               loot_elixir = COALESCE((SELECT SUM(elixir) FROM attacks WHERE session_id = ? AND skipped = 0), 0),
               loot_dark = COALESCE((SELECT SUM(dark) FROM attacks WHERE session_id = ? AND skipped = 0), 0),
               walls = (SELECT COUNT(*) FROM walls WHERE session_id = ?)
               WHERE id = ?""",
            (
                _now(), max(0, elapsed), status,
                session_id, session_id,
                session_id, session_id, session_id,
                session_id, session_id,
            ),
        )
        self.conn.commit()

    # -- rows ------------------------------------------------------------
    def record_attack(
        self,
        session_id: int | None,
        ordinal: int,
        loot: dict | None = None,
        damage: int | None = None,
        stars: int | None = None,
        skipped: bool = False,
    ) -> None:
        if self.conn is None or session_id is None:
            return
        loot = loot or {}
        self.conn.execute(
            """INSERT INTO attacks(session_id, ordinal, at, gold, elixir, dark,
               damage, stars, skipped) VALUES (?,?,?,?,?,?,?,?,?)""",
            (
                session_id, int(ordinal), _now(),
                _int(loot.get("gold")), _int(loot.get("elixir")),
                _int(loot.get("dark")), _int(damage), _int(stars),
                1 if skipped else 0,
            ),
        )
        self.conn.commit()

    def record_wall(
        self, session_id: int | None, resource: str | None, cost: int | None
    ) -> None:
        if self.conn is None or session_id is None:
            return
        self.conn.execute(
            "INSERT INTO walls(session_id, at, resource, cost) VALUES (?,?,?,?)",
            (session_id, _now(), resource, _int(cost)),
        )
        self.conn.commit()

    def record_resource(
        self,
        session_id: int | None,
        village: str,
        resource: str,
        amount: int,
        capacity: int | None = None,
    ) -> None:
        if self.conn is None or session_id is None or amount is None:
            return
        self.conn.execute(
            """INSERT INTO resources(session_id, at, village, resource, amount,
               capacity) VALUES (?,?,?,?,?,?)""",
            (session_id, _now(), village, resource, int(amount), _int(capacity)),
        )
        self.conn.commit()

    # -- queries ---------------------------------------------------------
    def sessions(self, limit: int = 20) -> list[dict]:
        if self.conn is None:
            return []
        rows = self.conn.execute(
            "SELECT * FROM sessions ORDER BY id DESC LIMIT ?", (int(limit),)
        ).fetchall()
        return [dict(row) for row in rows]

    def session_detail(self, session_id: int) -> dict:
        if self.conn is None:
            return {}
        out: dict = {"session": None, "attacks": [], "walls": [], "resources": []}
        row = self.conn.execute(
            "SELECT * FROM sessions WHERE id = ?", (int(session_id),)
        ).fetchone()
        if row is None:
            return out
        out["session"] = dict(row)
        for key, table in (
            ("attacks", "attacks"),
            ("walls", "walls"),
            ("resources", "resources"),
        ):
            cur = self.conn.execute(
                f"SELECT * FROM {table} WHERE session_id = ? ORDER BY id",
                (int(session_id),),
            )
            out[key] = [dict(r) for r in cur.fetchall()]
        return out
