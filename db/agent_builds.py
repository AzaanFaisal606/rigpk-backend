"""
Agent builds: 12 curated PC builds, one current row per tier plus history.

Mixed into `db.database.Database` like db/accounts.py, so it uses that class's
`self._conn` and runs unchanged on sqlite3 and libSQL.

Every weekly publish adds one row per build that passed and moves `is_current`
to it. A tier that failed keeps its old row current, so the site always shows
the newest build that passed. `items` has the shape of a saved build's items
(db/accounts.py), so both go through the same "newer of check and site" rule.

Live results are stored here only, never in `parts` or `price_log`.

Row reads: list_agent_builds reads the current rows (<= 12) through a partial
index. The parts behind them are read by primary key (<= 96).
"""
from __future__ import annotations

import json
from typing import Any

_COLS = ("id, tier, published_at, description, items, swaps, summary, total_pkr, checked_total, "
         "alert_total, status, last_checked_at")
_JSON_COLS = ("items", "swaps", "summary")
_STATE_KEY = "agent_builds_state"


def _row(r) -> dict:
    d = dict(r)
    for col in _JSON_COLS:
        d[col] = json.loads(d[col])
    return d


class AgentBuildsMixin:
    _conn: Any  # provided by Database
    _transact: Any
    _get_meta: Any
    _set_meta: Any

    def list_agent_builds(self) -> list[dict]:
        """The current build of each tier that has one. [] before the first publish ever."""
        try:
            rows = self._conn.execute(
                f"SELECT {_COLS} FROM agent_builds WHERE is_current = 1").fetchall()
        except Exception as e:              # sqlite3 and libSQL raise different types
            if "no such table" not in str(e).lower():
                raise
            return []                       # the first publish creates it; readers never run DDL
        return [_row(r) for r in rows]

    def publish_agent_builds(self, builds: list[dict], published_at: str) -> None:
        """
        Make each build the current one of its tier. All or nothing, and safe to
        redo: the (tier, published_at) key stops a replay from adding a second row.
        """
        def work() -> None:
            for b in builds:
                self._conn.execute(
                    "UPDATE agent_builds SET is_current = 0 WHERE tier = ? AND is_current = 1 AND published_at <> ?",
                    (b["tier"], published_at))
                self._conn.execute(
                    "INSERT INTO agent_builds (tier, is_current, published_at, description, items, swaps, summary, "
                    "total_pkr, checked_total, alert_total, status, last_checked_at) "
                    "VALUES (?, 1, ?, ?, ?, ?, ?, ?, ?, ?, 'ok', ?) ON CONFLICT(tier, published_at) DO NOTHING",
                    (b["tier"], published_at, b["description"], json.dumps(b["items"]), json.dumps(b["swaps"]),
                     json.dumps(b["summary"]), b["total_pkr"], b["total_pkr"], b["total_pkr"],
                     b["last_checked_at"]))
        self._transact(work)

    def store_agent_build_check(self, build_id: int, *, items: list[dict], status: str, checked_total: int,
                                alert_total: int, last_checked_at: str | None) -> None:
        """Midweek check: results go back into the build's own row."""
        def work() -> None:
            self._conn.execute(
                "UPDATE agent_builds SET items = ?, status = ?, checked_total = ?, alert_total = ?, "
                "last_checked_at = ? WHERE id = ?",
                (json.dumps(items), status, checked_total, alert_total, last_checked_at, build_id))
        self._transact(work)

    def agent_builds_state(self) -> dict:
        """What next week's run needs to know: {"notes": [...], "gpu_models": [...]}. One row of app_meta."""
        try:
            state = json.loads(self._get_meta(_STATE_KEY) or "{}")
        except ValueError:
            state = {}
        return state if isinstance(state, dict) else {}

    def save_agent_builds_state(self, state: dict) -> None:
        self._set_meta(_STATE_KEY, json.dumps(state))
