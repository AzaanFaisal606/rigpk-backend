"""
Held parts: kept up and marked STALE when their category could not be read or
the sweep check held it, delisted when still unseen HOLD_DAYS later.
"""
import importlib.util
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from functools import partial
from pathlib import Path

import pytest

import run_all
from db.database import Database, get_db
from scrapers import health
from scrapers.base_scraper import HostBlocked
from scrapers.exceptions import ScrapeIncomplete

SOURCE = "czone.com.pk"

# Real cron starts: one late Friday, then an early one, 6 days 20 h later.
W1 = "2026-12-04T05:49:00+00:00"
MIDWEEK = "2026-12-08T12:00:00+00:00"
W2 = "2026-12-11T02:06:00+00:00"


def _row(cat, i, name=None, price=50_000):
    return {"name": name or f"Part {cat} {i}", "price_pkr": price, "url": f"https://{SOURCE}/p/{cat}-{i}",
            "category": cat, "source": SOURCE, "scraped_at": "2026-12-04T00:00:00+00:00", "thumbnail_url": None}


def _rows(**counts):
    return [_row(c, i) for c, n in counts.items() for i in range(n)]


@pytest.fixture
def db(tmp_path):
    d = Database(tmp_path / "t.db")
    yield d
    d.close()


def _state(db, table="parts"):
    """{source_id tail: 'up' | 'stale' | 'gone'}"""
    return {r["url"].rsplit("/", 1)[1]: "gone" if not r["is_active"] else "stale" if r["held_since"] else "up"
            for r in db._conn.execute(f"SELECT url, is_active, held_since FROM {table}").fetchall()}


def _scrape(db, rows, started, *held):
    """One run. No `held` = a clean one."""
    db.upsert_products(rows)
    return db.sweep_parts(SOURCE, started, held[0] if held else set(), 6)


# ---- the sweep -----------------------------------------------------------------

def test_a_held_category_keeps_its_parts_while_a_healthy_one_sweeps(db):
    _scrape(db, _rows(cpu=2, gpu=2), W1)
    assert _scrape(db, _rows(cpu=1, gpu=1), W1, {"cpu"}) == (1, 0, 1)
    assert _state(db) == {"cpu-0": "up", "cpu-1": "stale", "gpu-0": "up", "gpu-1": "gone"}


def test_held_on_one_friday_delisted_on_the_next_and_not_before(db):
    _scrape(db, _rows(cpu=2), W1)
    assert _scrape(db, _rows(cpu=1), W1, {"cpu"}) == (0, 0, 1)
    assert _scrape(db, _rows(cpu=1), MIDWEEK, {"cpu"}) == (0, 0, 0)      # doesn't restart the clock
    assert _state(db)["cpu-1"] == "stale"
    assert _scrape(db, _rows(cpu=1), W2, {"cpu"}) == (0, 1, 0)
    row = db._conn.execute("SELECT * FROM parts WHERE url LIKE '%cpu-1'").fetchone()
    assert (row["is_active"], row["held_since"]) == (0, None) and row["delisted_at"]


def test_seen_again_clears_the_mark_and_restarts_the_clock(db):
    _scrape(db, _rows(cpu=2), W1)
    _scrape(db, _rows(cpu=1), W1, {"cpu"})
    _scrape(db, _rows(cpu=2), MIDWEEK)
    assert _state(db)["cpu-1"] == "up"
    assert _scrape(db, _rows(cpu=1), W2, {"cpu"}) == (0, 0, 1)
    # Delisted by the limit, then back.
    late = "2026-12-18T02:06:00+00:00"
    assert _scrape(db, _rows(cpu=1), late, {"cpu"}).expired == 1
    _scrape(db, _rows(cpu=2), late)
    assert _state(db)["cpu-1"] == "up"


def test_a_healthy_category_sweeps_a_part_held_before(db):
    _scrape(db, _rows(cpu=2), W1)
    _scrape(db, _rows(cpu=1), W1, {"cpu"})
    assert _scrape(db, _rows(cpu=1), MIDWEEK) == (1, 0, 0)
    assert db._conn.execute("SELECT COUNT(*) FROM parts WHERE held_since IS NOT NULL").fetchone()[0] == 0


def test_a_run_that_saw_nothing_marks_then_expires_and_never_sweeps(db):
    _scrape(db, _rows(cpu=2, gpu=1), W1)
    _scrape(db, [], W1, set())
    _scrape(db, [], W1, {"cpu"})
    assert set(_state(db).values()) == {"up"}, "nothing seen and not everything held: do nothing"
    assert _scrape(db, [], W1, None) == (0, 0, 3)
    assert _scrape(db, [], W2, None) == (0, 3, 0)


def test_rows_our_own_guards_drop_sweep_even_when_held(db):
    _scrape(db, _rows(cpu=3), W1)
    rejected = _row("cpu", 2, price=100)                                 # under the price floor
    assert _scrape(db, _rows(cpu=1) + [rejected], W1, {"cpu"}) == (1, 0, 1)
    assert _state(db) == {"cpu-0": "up", "cpu-1": "stale", "cpu-2": "gone"}


def test_only_a_rejected_row_seen_is_not_a_reason_to_sweep(db):
    _scrape(db, _rows(cpu=2), W1)
    assert _scrape(db, [_row("cpu", 1, price=100)], W1, None) == (0, 0, 2)


def test_thousands_of_parts(db):
    _scrape(db, _rows(cpu=2000), W1)
    assert _scrape(db, _rows(cpu=1), W1, {"cpu"}) == (0, 0, 1999)
    assert _scrape(db, _rows(cpu=1), W2, {"cpu"}) == (0, 1999, 0)


def test_prebuilts_hold_as_one_category(db):
    def pc(i):
        return {"name": f"PC {i}", "price_pkr": 1, "url": f"https://{SOURCE}/p/pc-{i}", "source": SOURCE,
                "scraped_at": W1, "thumbnail_url": None, "components": None}

    def scrape(n, started, held):
        db._last_seen_prebuilt_ids = {}
        db.upsert_prebuilts([pc(i) for i in range(n)])
        return db.sweep_prebuilts(SOURCE, started, held, 6)

    scrape(3, W1, set())
    assert scrape(2, W1, {"prebuilt"}) == (0, 0, 1)
    assert scrape(0, MIDWEEK, None) == (0, 0, 2)                        # the blocked run marks the rest
    assert db.list_prebuilts()[0][0]["stale"] == 1
    assert scrape(2, MIDWEEK, {"prebuilt"}) == (0, 0, 0)
    assert _state(db, "prebuilts") == {"pc-0": "up", "pc-1": "up", "pc-2": "stale"}
    assert scrape(2, W2, {"prebuilt"}) == (0, 1, 0)
    assert scrape(1, W2, set()) == (1, 0, 0)


# ---- which categories failed ------------------------------------------------------

def _scraper(outcomes):
    class Fake:
        CATEGORIES = list(outcomes)

        def scrape(self, slug):
            out = outcomes[(slug, dict(self.CATEGORIES)[slug])]
            if isinstance(out, Exception):
                raise out
            return [_row("?", f"{slug}{i}") for i in range(out)]
    return partial(run_all.run_catalog, Fake, "fake")


def test_the_failed_categories_are_named():
    with pytest.raises(ScrapeIncomplete) as e:
        _scraper({("a", "cpu"): 2, ("b", "gpu"): ValueError("x"), ("c", "ram"): 1})()
    assert e.value.failed_categories == {"gpu"}


def test_one_failed_slug_fails_the_category_it_shares():
    run = health.attempt(SOURCE, _scraper({("a", "cpu"): 2, ("b", "cpu"): ValueError("x"), ("c", "ssd"): 1}))
    assert run["held"] == {"cpu"} and run["products"] == 3


def test_blocked_halfway_holds_only_what_was_not_reached():
    blocked = HostBlocked("cut off")
    run = health.attempt(SOURCE, _scraper({("a", "cpu"): 2, ("b", "gpu"): blocked, ("c", "ssd"): blocked}))
    assert run["blocked"] and run["held"] == {"gpu", "ssd", "hdd"}


def test_blocked_from_the_start_holds_everything():
    run = health.attempt(SOURCE, _scraper({("a", "cpu"): HostBlocked("cut off")}))
    assert run["blocked"] and run["held"] is None


# ---- a whole run ---------------------------------------------------------------------

@pytest.fixture
def run(tmp_path, monkeypatch):
    """run(fn, *flags) -> exit code, with the retailer answering `run.live` to every check."""
    path = str(tmp_path / "ppc.db")
    monkeypatch.setattr(run_all, "DB_PATH", path)
    monkeypatch.setattr(run_all, "backup_db", lambda *_a, **_k: None)
    monkeypatch.setattr(run_all, "check_parts", lambda items, deadline: [
        dict(zip(("status", "in_stock", "price_pkr"), go.live)) for _ in items])

    def go(fn, *flags):
        monkeypatch.setattr(run_all, "SCRAPERS", {"czone": (SOURCE, fn)})
        monkeypatch.setattr(sys, "argv", ["run_all.py", "czone", "--strict", *flags])
        try:
            run_all.main()
        except SystemExit as e:
            return e.code
        return 0

    go.live, go.path = ("ok", True, 50_000), path
    return go


def _age(path, days):
    """Move every hold back in time."""
    at = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    with get_db(path) as db:
        db._conn.execute("UPDATE parts SET held_since = ? WHERE held_since IS NOT NULL", (at,))
        db._conn.commit()


def _active(path):
    with get_db(path) as db:
        return {c: n for (_s, c), n in db.counts_by_source_category().items()}


def _last_run(path):
    with get_db(path) as db:
        return dict(db._conn.execute("SELECT * FROM scrape_runs ORDER BY id DESC LIMIT 1").fetchone())


def test_a_failed_a_held_and_a_healthy_category_in_one_run(run):
    assert run(lambda: _rows(cpu=20, gpu=20, ram=20)) == 0

    def partly():
        raise ScrapeIncomplete("czone: cpu: boom", partial_results=_rows(cpu=1, ram=19),
                               failed_categories={"cpu"})
    assert run(partly) == 1
    assert _active(run.path) == {"cpu": 20, "gpu": 20, "ram": 19}
    last = _last_run(run.path)
    assert (last["ok"], last["swept"], last["after_active"]) == (0, 1, 59)
    assert last["error"].startswith("ScrapeIncomplete: czone: cpu: boom; sweep held: gpu: 20 of 20 missing")


def test_accept_drop_releases_the_check_but_not_a_failed_category(run):
    run(lambda: _rows(cpu=20, gpu=20))

    def partly():
        raise ScrapeIncomplete("x", partial_results=_rows(gpu=1), failed_categories={"cpu"})
    assert run(partly, "--accept-drop") == 1
    assert _active(run.path) == {"cpu": 20, "gpu": 1}


def test_a_blocked_source_is_marked_then_expires_as_a_warning(run, capsys):
    def blocked():
        raise HostBlocked("cut off")
    run(lambda: _rows(cpu=20))
    assert run(blocked) == 1                                            # new block: red
    _age(run.path, 5.9)
    assert run(blocked) == 0 and _active(run.path) == {"cpu": 20}       # known block: a warning
    _age(run.path, 6.1)
    assert run(blocked) == 0 and _active(run.path) == {}
    assert _last_run(run.path)["swept"] == 20
    assert f"! {SOURCE}: hold expired, 20 parts delisted" in capsys.readouterr().out
    assert run(lambda: _rows(cpu=20)) == 0 and _active(run.path) == {"cpu": 20}


def test_a_run_that_crashes_before_the_sweep_marks_nothing(run, monkeypatch):
    run(lambda: _rows(cpu=2))

    def crash(self, products):
        raise RuntimeError("database gone")
    with monkeypatch.context() as m:
        m.setattr(Database, "upsert_products", crash)
        with pytest.raises(RuntimeError):
            run(lambda: _rows(cpu=1))
    with get_db(run.path) as db:
        assert set(_state(db).values()) == {"up"}


# ---- reads -----------------------------------------------------------------------------

def test_every_read_says_stale(db):
    _scrape(db, _rows(cpu=2), W1)
    _scrape(db, _rows(cpu=1), W1, {"cpu"})
    up, stale = (r["id"] for r in db._conn.execute("SELECT id FROM parts ORDER BY url").fetchall())

    assert {p["id"]: p["stale"] for p in db.list_parts(category="cpu")[0]} == {up: 0, stale: 1}
    assert [db.get_part_page(i)["stale"] for i in (up, stale)] == [False, True]
    for read in (db.get_parts_for_items, db.get_builder_parts):
        assert {i: p["stale"] for i, p in read([up, stale]).items()} == {up: False, stale: True}
    db.add_bookmark("u", stale)
    assert [p["stale"] for p in db.list_bookmarks("u")] == [True]
    code = db.create_shared_build({"cpu": {"id": stale, "qty": 1}})
    assert db.resolve_shared_build(code)["cpu"]["stale"] is True


# ---- migration ---------------------------------------------------------------------------

def test_existing_databases_gain_the_column(tmp_path, monkeypatch, capsys):
    path = tmp_path / "t.db"
    db = Database(path)
    for t in ("parts", "prebuilts"):
        db._conn.execute(f"ALTER TABLE {t} DROP COLUMN held_since")
    db.close()

    script = Path(__file__).resolve().parent.parent / "scripts" / "migrations" / "2026_12_03_held_since.py"
    spec = importlib.util.spec_from_file_location("held_since", script)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    conn = sqlite3.connect(path)
    assert migration.pending(conn) == ["parts", "prebuilts"]
    for _ in range(2):
        migration.apply(conn)
        assert migration.pending(conn) == []
    for t in ("parts", "prebuilts"):
        conn.execute(f"ALTER TABLE {t} DROP COLUMN held_since")
    conn.close()

    db = Database(path)                                                  # opening a local file does the same
    assert migration.pending(db._conn) == []
    db.close()
