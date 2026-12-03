"""
Account columns added after the accounts tables shipped: fresh DBs get them
from schema.sql, existing local files on open, production from
scripts/migrations/2026_12_02_accounts_columns.py. Local SQLite only.
"""
import importlib.util
import sqlite3
import sys
from pathlib import Path

import pytest

from db.accounts import ACCOUNT_COLUMNS, missing_account_columns
from db.database import Database

_PATH = Path(__file__).resolve().parent.parent / "scripts" / "migrations" / "2026_12_02_accounts_columns.py"
_spec = importlib.util.spec_from_file_location("accounts_columns", _PATH)
migration = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(migration)


def _old(conn):
    """The accounts tables as first shipped, one row each."""
    conn.execute('CREATE TABLE "user" ("id" text not null primary key, "name" text not null, '
                 '"email" text not null unique, "emailVerified" integer not null, "image" text, '
                 '"createdAt" date not null, "updatedAt" date not null, "displayName" text)')
    conn.execute("CREATE TABLE saved_builds (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT NOT NULL, "
                 "name TEXT NOT NULL, items TEXT NOT NULL DEFAULT '[]', created_at TEXT NOT NULL, "
                 "updated_at TEXT NOT NULL, last_checked_at TEXT DEFAULT NULL)")
    conn.execute("INSERT INTO \"user\" VALUES ('u', 'n', 'e', 1, NULL, 'd', 'd', NULL)")
    conn.execute("INSERT INTO saved_builds (user_id, name, created_at, updated_at) VALUES ('u','b','t','t')")
    conn.commit()


def _cols(conn, table):
    return {r[1] for r in conn.execute(f'PRAGMA table_info("{table}")')}


def _complete(conn):
    return {"statusLine", "avatar"} <= _cols(conn, "user") and "check_count" in _cols(conn, "saved_builds")


def test_fresh_db_has_the_columns(tmp_path):
    db = Database(tmp_path / "t.db")
    assert _complete(db._conn)
    assert missing_account_columns(db._conn) == []
    db.close()


def test_existing_db_gains_the_columns_and_keeps_its_rows(tmp_path):
    conn = sqlite3.connect(tmp_path / "t.db")
    _old(conn)
    conn.close()
    for _ in range(2):
        db = Database(tmp_path / "t.db")
        assert _complete(db._conn)
        assert tuple(db._conn.execute('SELECT "id", "statusLine", "avatar" FROM "user"').fetchone()) == ("u", None, None)
        assert db.get_saved_build("u", 1)["check_count"] == 0
        db.close()


class _NoPragma:
    """Hosted libSQL rejects PRAGMA; the migration must not need it."""

    def __init__(self, conn):
        self._c = conn

    def execute(self, sql, params=()):
        assert not sql.lstrip().upper().startswith("PRAGMA")
        return self._c.execute(sql, params)

    def commit(self):
        self._c.commit()


@pytest.mark.parametrize("have_tables", [True, False])
def test_migration_script_is_idempotent(have_tables):
    raw = sqlite3.connect(":memory:")
    if have_tables:
        _old(raw)
    conn = _NoPragma(raw)
    tables, cols = migration.pending(conn)
    assert ("saved_builds" in tables) is not have_tables
    assert len(cols) == (len(ACCOUNT_COLUMNS) if have_tables else 0)

    migration.apply(conn)
    assert _complete(raw)
    names = {r[0] for r in raw.execute("SELECT name FROM sqlite_master")}
    assert {"user", "session", "account", "verification", "jwks", "saved_builds", "bookmarks",
            "idx_saved_builds_user", "session_userId_idx"} <= names
    assert "parts" not in names                     # only the accounts half of schema.sql
    assert migration.pending(conn) == ([], [])
    migration.apply(conn)
    assert migration.pending(conn) == ([], [])


def test_script_refuses_production_without_the_flag(monkeypatch):
    monkeypatch.setenv("TURSO_DATABASE_URL", "libsql://ppc-backup-azaanfaisal.aws-us-west-2.turso.io")
    monkeypatch.setattr(sys, "argv", ["x", "--apply"])
    with pytest.raises(SystemExit):
        migration.main()


def test_script_main_on_a_local_file(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("DB_PATH", str(tmp_path / "t.db"))
    monkeypatch.setattr(migration, "get_db", lambda **kw: Database(tmp_path / "t.db", **kw))
    monkeypatch.setenv("ALLOW_REMOTE_MIGRATIONS", "")  # restored after resolve_target's setdefault
    monkeypatch.setattr(sys, "argv", ["x"])
    assert migration.main() == 0
    assert "DRY RUN" in capsys.readouterr().out
    monkeypatch.setattr(sys, "argv", ["x", "--apply"])
    assert migration.main() == 0
