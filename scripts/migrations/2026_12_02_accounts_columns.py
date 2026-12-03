"""
Accounts tables plus the columns added after they shipped:
"user"."statusLine", "user"."avatar" and saved_builds.check_count.

Creates any accounts table or index that is missing (the statements come from
db/schema.sql), then adds the missing columns. Idempotent, and a dry run unless
--apply is given. Touches no other table, reads no rows, and uses no PRAGMA
(columns are read from sqlite_master).

Against a local file the columns are already there by the time this looks:
opening a local Database() runs the same migration.

Usage:
    python -m scripts.migrations.2026_12_02_accounts_columns [--apply] [--yes-production]
"""
import re
import sys
from pathlib import Path

from db.accounts import ACCOUNT_TABLES, add_missing_account_columns, missing_account_columns
from db.database import _split_sql_statements, get_db
from scripts.migrations._guard import resolve_target

_SCHEMA = Path(__file__).resolve().parent.parent.parent / "db" / "schema.sql"
_TARGET_RE = re.compile(r'^CREATE (?:TABLE IF NOT EXISTS|INDEX IF NOT EXISTS \S+\s+ON)\s+"?(\w+)"?', re.I)


def accounts_statements() -> list[str]:
    out = []
    for stmt in _split_sql_statements(_SCHEMA.read_text(encoding="utf-8")):
        m = _TARGET_RE.match(stmt)
        if m and m.group(1) in ACCOUNT_TABLES:
            out.append(stmt)
    return out


def pending(conn) -> tuple[list[str], list[tuple[str, str, str]]]:
    """(missing tables, missing columns of tables that exist)."""
    have = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()}
    return [t for t in ACCOUNT_TABLES if t not in have], missing_account_columns(conn)


def apply(conn) -> None:
    for stmt in accounts_statements():
        conn.execute(stmt)
    add_missing_account_columns(conn)
    conn.commit()


def main() -> int:
    resolve_target()  # refuses production Turso unless --yes-production
    do_apply = "--apply" in sys.argv[1:]
    # False: on a remote target run only the statements below, not the whole
    # schema + migration pass.
    db = get_db(allow_remote_migrations=False)
    try:
        print(f"target: {db._target}   mode: {'APPLY' if do_apply else 'DRY RUN'}")
        tables, cols = pending(db._conn)
        print("missing tables: ", ", ".join(tables) or "none")
        print("missing columns:", ", ".join(f"{t}.{c}" for t, c, _ in cols) or "none")
        if not do_apply:
            return 0
        apply(db._conn)
        if pending(db._conn) != ([], []):
            print("FAILED: still pending after commit", file=sys.stderr)
            return 1
        print("ok")
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
