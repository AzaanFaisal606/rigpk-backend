"""
Account data for FastAPI's /api/me routes: saved builds and bookmarks.

Mixed into `db.database.Database`, so it uses that class's `self._conn` and
runs unchanged on sqlite3 and libSQL. Every method that touches a user's rows
takes `user_id` (Better Auth's text user id, from the JWT `sub`) first and
filters on it, so another user's build id simply isn't found.

Row reads (Turso bills them): listing builds reads only `saved_builds`;
opening one adds its parts by primary key (<= 8); bookmarks read <= 200 rows
of `bookmarks` plus the joined parts. Nothing here scales with anonymous
traffic.
"""
from __future__ import annotations

import json
from typing import Any
from datetime import datetime, timezone


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _build_row(r) -> dict:
    d = dict(r)
    d["items"] = json.loads(d["items"]) if d.get("items") else []
    return d


_BUILD_COLS = "id, name, items, created_at, updated_at, last_checked_at"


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

    def create_saved_build(self, user_id: str, name: str, items: list[dict]) -> int:
        now = _now()
        with self._conn:
            cur = self._conn.execute(
                "INSERT INTO saved_builds (user_id, name, items, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?) RETURNING id",
                (user_id, name, json.dumps(items), now, now),
            )
            return int(cur.fetchone()[0])

    def update_saved_build(self, user_id: str, build_id: int, name: str, items: list[dict]) -> bool:
        with self._conn:
            cur = self._conn.execute(
                "UPDATE saved_builds SET name = ?, items = ?, updated_at = ? "
                "WHERE id = ? AND user_id = ?",
                (name, json.dumps(items), _now(), build_id, user_id),
            )
            return cur.rowcount > 0

    def delete_saved_build(self, user_id: str, build_id: int) -> bool:
        with self._conn:
            cur = self._conn.execute(
                "DELETE FROM saved_builds WHERE id = ? AND user_id = ?",
                (build_id, user_id),
            )
            return cur.rowcount > 0

    def count_saved_builds(self, user_id: str) -> int:
        return self._conn.execute(
            "SELECT COUNT(*) FROM saved_builds WHERE user_id = ?", (user_id,)
        ).fetchone()[0]

    def set_build_checks(self, user_id: str, build_id: int, items: list[dict], checked_at: str) -> bool:
        """Write live-check results back into one build. Leaves updated_at alone."""
        with self._conn:
            cur = self._conn.execute(
                "UPDATE saved_builds SET items = ?, last_checked_at = ? "
                "WHERE id = ? AND user_id = ?",
                (json.dumps(items), checked_at, build_id, user_id),
            )
            return cur.rowcount > 0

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
        is_active and bookmarked_at, newest bookmark first. Deliberately NOT
        filtered on is_active or price: a delisted part comes back flagged.
        """
        rows = self._conn.execute(
            """
            SELECT p.id, p.source, p.name, p.category, p.url, p.thumbnail_url,
                   p.last_seen_at, p.latest_price AS price_pkr,
                   json_extract(p.specs, '$.condition') AS condition,
                   p.is_active, b.created_at AS bookmarked_at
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

    def get_parts_for_items(self, part_ids: list[int]) -> dict[int, dict]:
        """Parts by primary key for build items. Unknown ids are absent."""
        ids = list(dict.fromkeys(part_ids))
        if not ids:
            return {}
        placeholders = ",".join("?" * len(ids))
        rows = self._conn.execute(
            f"""
            SELECT id, source, url, name, category, thumbnail_url, latest_price,
                   is_active, last_seen_at, delisted_at
            FROM parts WHERE id IN ({placeholders})
            """,
            ids,
        ).fetchall()
        out = {}
        for r in rows:
            d = dict(r)
            d["is_active"] = bool(d["is_active"])
            out[d["id"]] = d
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
