"""
parts.thumb_sm_url and prebuilts.thumb_sm_url: a ~180px image for list views
and cards, next to the full-size thumbnail_url (NULL = use thumbnail_url).

Idempotent, and a dry run unless --apply is given. Adds the two columns, touches
no rows and uses no PRAGMA (columns are read from sqlite_master). Run it on
production BEFORE deploying the backend that reads the column: without it,
/api/parts and /api/prebuilts return 500.

Against a local file the columns are already there by the time this looks:
opening a local Database() runs the same migration.

Usage:
    python -m scripts.migrations.2026_12_09_thumb_sm_url [--apply] [--yes-production]
"""
import re
import sys

from db.database import get_db
from scripts.migrations._guard import resolve_target

TABLES = ("parts", "prebuilts")


def pending(conn) -> list[str]:
    """The tables that lack the column."""
    sql = dict(
        (r[0], r[1] or "") for r in
        conn.execute("SELECT name, sql FROM sqlite_master WHERE type = 'table'").fetchall()
    )
    return [t for t in TABLES if t in sql and not re.search(r"\bthumb_sm_url\b", sql[t])]


def apply(conn) -> None:
    for table in pending(conn):
        try:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN thumb_sm_url TEXT DEFAULT NULL")
        except Exception as e:                  # sqlite3 and libSQL raise different types
            if "duplicate column" not in str(e).lower():
                raise                           # duplicate: a scrape just added it
    conn.commit()


def main() -> int:
    resolve_target()  # refuses production Turso unless --yes-production
    do_apply = "--apply" in sys.argv[1:]
    # False: on a remote target run only the statements below, not the whole
    # schema + migration pass.
    db = get_db(allow_remote_migrations=False)
    try:
        print(f"target: {db._target}   mode: {'APPLY' if do_apply else 'DRY RUN'}")
        print("missing thumb_sm_url on:", ", ".join(pending(db._conn)) or "none")
        if not do_apply:
            return 0
        apply(db._conn)
        if pending(db._conn):
            print("FAILED: still pending after commit", file=sys.stderr)
            return 1
        print("ok")
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
