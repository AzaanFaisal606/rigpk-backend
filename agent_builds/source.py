"""
Where the data comes from: production, a local SQLite file, or a saved file.
Read-only, by construction: every connection opened here refuses anything but
a SELECT, so no command built on it can write, whatever `.env` points at.

A snapshot is a dict that survives a trip through JSON:
    date      "2026-12-26"
    parts     active, priced parts of the eight build categories
    updated   {source: ISO time of its last good scrape}
    builds    the current builds (db/agent_builds.py), [] on the first run
    state     saved search notes and the GPU models seen last time
"""
from __future__ import annotations

import json
import os
import sqlite3
from datetime import date, datetime, timezone
from pathlib import Path

from agent_builds.tiers import SLOTS
from db.database import Database, _DEFAULT_DB

_PAGE = 1000
STALE_DAYS = 7


class ReadOnlyError(RuntimeError):
    pass


class _SelectOnly:
    """A connection that can only SELECT."""

    def __init__(self, conn):
        self._conn = conn

    def execute(self, sql, params=()):
        if sql.lstrip()[:6].upper() != "SELECT":
            raise ReadOnlyError(f"read-only connection, refused: {sql.strip()[:60]}")
        return self._conn.execute(sql, params)

    def close(self):
        self._conn.close()

    def _refuse(self, *_args, **_kwargs):
        raise ReadOnlyError("read-only connection, refused a write")

    commit = executemany = executescript = cursor = __enter__ = _refuse

    def __exit__(self, *_exc):
        return False


class ReadOnlyDatabase(Database):
    """
    Turso when TURSO_DATABASE_URL is set and no path is given, else a SQLite file
    opened with mode=ro. Never runs the schema or a migration on either.
    """

    def __init__(self, path: str | Path | None = None):
        if path is None and os.getenv("TURSO_DATABASE_URL"):
            super().__init__(allow_remote_migrations=False)
        else:
            path = Path(path or _DEFAULT_DB).resolve()
            self._remote = False
            self._target = str(path)
            self._conn = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)
            self._conn.row_factory = sqlite3.Row
        self._conn = _SelectOnly(self._conn)


def read_parts(db: Database) -> list[dict]:
    """Paged, then checked against a COUNT: Turso answers an oversized read with no rows and no error."""
    marks = ",".join("?" * len(SLOTS))
    where = f"category IN ({marks}) AND is_active = 1 AND latest_price IS NOT NULL"
    out: list[dict] = []
    last = 0
    while True:
        rows = db._conn.execute(
            f"SELECT id, source, name, category, specs, latest_price, last_seen_at, url FROM parts "
            f"WHERE id > ? AND {where} ORDER BY id LIMIT {_PAGE}", (last, *SLOTS)).fetchall()
        if not rows:
            break
        out += [_part(*tuple(r)) for r in rows]
        last = rows[-1][0]
    expected = db._conn.execute(f"SELECT COUNT(*) FROM parts WHERE {where}", SLOTS).fetchone()[0]
    if len(out) != expected or not out:
        raise RuntimeError(f"short read of parts: got {len(out)} of {expected}")
    return out


def _part(id_, source, name, category, specs, price, last_seen_at, url=None) -> dict:
    try:
        parsed = json.loads(specs) if specs else {}
    except ValueError:
        parsed = {}
    return {"id": id_, "source": source, "name": name, "category": category,
            "specs": parsed if isinstance(parsed, dict) else {}, "price": price,
            "last_seen_at": last_seen_at, "url": url}


def take_snapshot(db: Database, day: date) -> dict:
    parts = read_parts(db)
    return {"date": day.isoformat(), "parts": parts, "updated": db.last_ok_runs(sorted({p["source"] for p in parts})),
            "builds": db.list_agent_builds(), "state": db.agent_builds_state()}


def load_file(path: str | Path, day: date) -> dict:
    """A snapshot written by `menu`, or a bare list of [id, source, name, category, specs, price, last_seen_at, held_since, url]."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(data, dict):
        return data
    parts = [_part(*row[:7], url=row[8] if len(row) > 8 else None) for row in data if row[3] in SLOTS and row[5]]
    updated: dict[str, str] = {}
    for p in parts:
        updated[p["source"]] = max(updated.get(p["source"], ""), p["last_seen_at"] or "")
    return {"date": day.isoformat(), "parts": parts, "updated": updated, "builds": [], "state": {}}


def stale_stores(snapshot: dict) -> list[str]:
    """One line per store whose last good scrape is over a week old."""
    out = []
    today = date.fromisoformat(snapshot["date"])
    for source in sorted({p["source"] for p in snapshot["parts"]}):
        at = snapshot["updated"].get(source)
        if not at:
            out.append(f"{source}: no good scrape on record")
        elif (age := (today - datetime.fromisoformat(at.replace("Z", "+00:00")).date()).days) > STALE_DAYS:
            out.append(f"{source}: prices are {age} days old")
    return out


def utc_today() -> date:
    return datetime.now(timezone.utc).date()
