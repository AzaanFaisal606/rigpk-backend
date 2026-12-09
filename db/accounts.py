"""
Account data for FastAPI's /api/me routes: saved builds and bookmarks.

Mixed into `db.database.Database`, so it uses that class's `self._conn` and
runs unchanged on sqlite3 and libSQL. Every method that touches a user's rows
takes `user_id` (Better Auth's text user id, from the JWT `sub`) first and
filters on it, so another user's build id simply isn't found.

Row reads (Turso bills them): a build costs its own row plus its parts by
primary key (<= 8 each, <= 400 for a full list); bookmarks read <= 200 rows of
`bookmarks` plus the joined parts. Nothing here scales with anonymous traffic.

Writes to a build's `items` are compare-and-swap (`expected` = the raw text
read by read_build_for_swap), because a live check holds a build for up to
~10 s and a save can land meanwhile. The caller re-reads and retries on None.
"""
from __future__ import annotations

import json
import re
from typing import Any
from datetime import datetime, timezone


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


ACCOUNT_TABLES = ("user", "session", "account", "verification", "jwks", "saved_builds", "bookmarks")

# (table, column, declaration) added after those tables first shipped.
# schema.sql has them for fresh databases; existing ones get them from here.
ACCOUNT_COLUMNS = (
    ("user", "statusLine", "text"),
    ("user", "avatar", "text"),
    ("saved_builds", "check_count", "INTEGER NOT NULL DEFAULT 0"),
)


def missing_account_columns(conn) -> list[tuple[str, str, str]]:
    """ACCOUNT_COLUMNS the DB lacks. Skips tables that don't exist; no PRAGMA, so it runs on libSQL."""
    sql = {
        r[0]: r[1] or ""
        for r in conn.execute("SELECT name, sql FROM sqlite_master WHERE type = 'table'").fetchall()
    }
    return [
        (t, c, d) for t, c, d in ACCOUNT_COLUMNS
        if t in sql and not re.search(rf"\b{c}\b", sql[t], re.I)
    ]


def add_missing_account_columns(conn) -> None:
    for table, col, decl in missing_account_columns(conn):
        try:
            conn.execute(f'ALTER TABLE "{table}" ADD COLUMN "{col}" {decl}')
        except Exception as e:                  # sqlite3 and libSQL raise different types
            if "duplicate column" not in str(e).lower():
                raise                           # duplicate: another process just added it


def _build_row(r) -> dict:
    d = dict(r)
    d["items"] = json.loads(d["items"]) if d.get("items") else []
    return d


_BUILD_COLS = "id, name, items, created_at, updated_at, last_checked_at, check_count"

# Ids per IN (...): well under SQLite's 999 variables.
_IDS_CHUNK = 200


class AccountsMixin:
    _conn: Any  # provided by Database

    # ── saved builds ────────────────────────────────────────────────────────

    def list_saved_builds(self, user_id: str) -> list[dict]:
        rows = self._conn.execute(
            f"SELECT {_BUILD_COLS} FROM saved_builds WHERE user_id = ? "
            "ORDER BY updated_at DESC, id DESC",
            (user_id,),
        ).fetchall()
        return [_build_row(r) for r in rows]

    def get_saved_build(self, user_id: str, build_id: int) -> dict | None:
        r = self._conn.execute(
            f"SELECT {_BUILD_COLS} FROM saved_builds WHERE id = ? AND user_id = ?",
            (build_id, user_id),
        ).fetchone()
        return _build_row(r) if r is not None else None

    def read_build_for_swap(self, user_id: str, build_id: int) -> tuple[dict, str] | None:
        """The build plus its raw `items` text, to pass back as `expected`."""
        r = self._conn.execute(
            f"SELECT {_BUILD_COLS} FROM saved_builds WHERE id = ? AND user_id = ?",
            (build_id, user_id),
        ).fetchone()
        return (_build_row(r), r["items"]) if r is not None else None

    def _update_build(self, user_id: str, build_id: int, sets: str, params: tuple,
                      expected: str | None = None) -> dict | None:
        """One UPDATE; the row as it ends up, or None (gone, or `expected` no longer matches)."""
        guard, extra = (" AND items = ?", (expected,)) if expected is not None else ("", ())
        with self._conn:
            rows = self._conn.execute(
                f"UPDATE saved_builds SET {sets} WHERE id = ? AND user_id = ?{guard} "
                f"RETURNING {_BUILD_COLS}",
                (*params, build_id, user_id, *extra),
            ).fetchall()
        return _build_row(rows[0]) if rows else None

    def create_saved_build(self, user_id: str, name: str, items: list[dict]) -> int:
        now = _now()
        with self._conn:
            cur = self._conn.execute(
                "INSERT INTO saved_builds (user_id, name, items, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?) RETURNING id",
                (user_id, name, json.dumps(items), now, now),
            )
            # fetchall: libSQL refuses to commit over an unfinished RETURNING cursor.
            return int(cur.fetchall()[0][0])

    def update_saved_build(self, user_id: str, build_id: int, name: str, items: list[dict],
                           *, expected: str | None = None) -> dict | None:
        return self._update_build(user_id, build_id, "name = ?, items = ?, updated_at = ?",
                                  (name, json.dumps(items), _now()), expected)

    def rename_saved_build(self, user_id: str, build_id: int, name: str) -> dict | None:
        """Name only: items, updated_at and last_checked_at stay as they are."""
        return self._update_build(user_id, build_id, "name = ?", (name,))

    def delete_saved_build(self, user_id: str, build_id: int) -> bool:
        with self._conn:
            cur = self._conn.execute(
                "DELETE FROM saved_builds WHERE id = ? AND user_id = ?",
                (build_id, user_id),
            )
            return cur.rowcount > 0

    def count_users(self) -> int:
        """Accounts that exist now: deleting an account removes its row. Reads every
        `user` row, so it's for the weekly report, never a public route."""
        return self._conn.execute('SELECT COUNT(*) FROM "user"').fetchone()[0]

    def count_saved_builds(self, user_id: str) -> int:
        return self._conn.execute(
            "SELECT COUNT(*) FROM saved_builds WHERE user_id = ?", (user_id,)
        ).fetchone()[0]

    def set_build_checks(self, user_id: str, build_id: int, items: list[dict], checked_at: str,
                         *, expected: str | None = None) -> dict | None:
        """Write live-check results back into one build and count the check. Leaves name and updated_at alone."""
        return self._update_build(
            user_id, build_id, "items = ?, last_checked_at = ?, check_count = check_count + 1",
            (json.dumps(items), checked_at), expected)

    def set_build_items_if_unchanged(self, user_id: str, build_id: int,
                                     expected_items: list[dict], items: list[dict]) -> bool:
        """
        Replace a build's items only if they still equal `expected_items` (as
        read earlier). Leaves updated_at and last_checked_at alone. For
        background jobs (webx id resolution) that must not overwrite a save
        or check that landed in between. False if the row changed or is gone.
        """
        with self._conn:
            cur = self._conn.execute(
                "UPDATE saved_builds SET items = ? WHERE id = ? AND user_id = ? AND items = ?",
                (json.dumps(items), build_id, user_id, json.dumps(expected_items)),
            )
            return cur.rowcount > 0

    # ── bookmarks ───────────────────────────────────────────────────────────

    def list_bookmark_ids(self, user_id: str) -> list[int]:
        rows = self._conn.execute(
            "SELECT part_id FROM bookmarks WHERE user_id = ? ORDER BY created_at DESC, part_id DESC",
            (user_id,),
        ).fetchall()
        return [r[0] for r in rows]

    def list_bookmarks(self, user_id: str) -> list[dict]:
        """
        Bookmarked parts in the `Part` shape /api/parts returns, plus
        is_active, stale and bookmarked_at, newest bookmark first. Deliberately NOT
        filtered on is_active or price: a delisted part comes back flagged.
        """
        rows = self._conn.execute(
            """
            SELECT p.id, p.source, p.name, p.category, p.url, p.thumbnail_url, p.thumb_sm_url,
                   p.last_seen_at, p.latest_price AS price_pkr,
                   json_extract(p.specs, '$.condition') AS condition,
                   p.is_active, p.held_since IS NOT NULL AS stale,
                   b.created_at AS bookmarked_at
            FROM bookmarks b
            JOIN parts p ON p.id = b.part_id
            WHERE b.user_id = ?
            ORDER BY b.created_at DESC, b.part_id DESC
            """,
            (user_id,),
        ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["is_active"] = bool(d["is_active"])
            d["stale"] = bool(d["stale"])
            out.append(d)
        return out

    def add_bookmark(self, user_id: str, part_id: int) -> bool:
        """True if newly added, False if it was already bookmarked."""
        with self._conn:
            cur = self._conn.execute(
                "INSERT OR IGNORE INTO bookmarks (user_id, part_id, created_at) VALUES (?, ?, ?)",
                (user_id, part_id, _now()),
            )
            return cur.rowcount > 0

    def remove_bookmark(self, user_id: str, part_id: int) -> bool:
        with self._conn:
            cur = self._conn.execute(
                "DELETE FROM bookmarks WHERE user_id = ? AND part_id = ?",
                (user_id, part_id),
            )
            return cur.rowcount > 0

    def count_bookmarks(self, user_id: str) -> int:
        return self._conn.execute(
            "SELECT COUNT(*) FROM bookmarks WHERE user_id = ?", (user_id,)
        ).fetchone()[0]

    # ── account ─────────────────────────────────────────────────────────────

    def delete_user_data(self, user_id: str) -> None:
        """Remove the user's saved builds and bookmarks (Better Auth deletes its own rows)."""
        with self._conn:
            self._conn.execute("DELETE FROM saved_builds WHERE user_id = ?", (user_id,))
            self._conn.execute("DELETE FROM bookmarks WHERE user_id = ?", (user_id,))

    # ── shared reads ────────────────────────────────────────────────────────

    def _parts_by_id(self, cols: str, part_ids: list[int]) -> dict[int, dict]:
        ids = list(dict.fromkeys(part_ids))
        out = {}
        for i in range(0, len(ids), _IDS_CHUNK):
            chunk = ids[i:i + _IDS_CHUNK]
            placeholders = ",".join("?" * len(chunk))
            for r in self._conn.execute(
                f"SELECT {cols}, held_since IS NOT NULL AS stale FROM parts WHERE id IN ({placeholders})", chunk
            ).fetchall():
                d = dict(r)
                d["is_active"] = bool(d["is_active"])
                d["stale"] = bool(d["stale"])
                out[d["id"]] = d
        return out

    def get_parts_for_items(self, part_ids: list[int]) -> dict[int, dict]:
        """Parts by primary key for build items. Unknown ids are absent."""
        return self._parts_by_id(
            "id, source, url, name, category, thumbnail_url, thumb_sm_url, latest_price, "
            "is_active, last_seen_at, delisted_at", part_ids)

    def get_builder_parts(self, part_ids: list[int]) -> dict[int, dict]:
        """
        Full `Part` rows (specs parsed, condition) plus is_active, website data
        only. Deliberately not filtered on is_active or price.
        """
        out = self._parts_by_id(
            "id, source, name, category, url, thumbnail_url, thumb_sm_url, latest_price AS price_pkr, "
            "specs, is_active", part_ids)
        for d in out.values():
            try:
                specs = json.loads(d["specs"]) if d["specs"] else None
            except ValueError:
                specs = None
            d["specs"] = specs if isinstance(specs, dict) else None
            d["condition"] = (d["specs"] or {}).get("condition")
        return out

    def get_jwks_public_keys(self) -> list[dict]:
        """
        Better Auth's jwt-plugin keys as {kid, public_jwk (dict), alg, expires_at}.
        Never reads privateKey. Rows with an unparseable publicKey are skipped.
        """
        rows = self._conn.execute(
            'SELECT "id", "publicKey", "alg", "expiresAt" FROM "jwks"'
        ).fetchall()
        out = []
        for r in rows:
            try:
                jwk = json.loads(r[1])
            except (TypeError, ValueError):
                continue
            if not isinstance(jwk, dict):
                continue
            out.append({"kid": r[0], "public_jwk": jwk, "alg": r[2], "expires_at": r[3]})
        return out
