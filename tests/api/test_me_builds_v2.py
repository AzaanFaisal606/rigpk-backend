"""
Saved builds: site prices on every route, rename, the builder's parts, the
"newer of" rule against later scrapes, and writes that race each other.
"""
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

import backend.live_check as live_check
import backend.routers.me as me
from db.database import Database

GPU1, GPU2, CPU1 = 1, 2, 31  # seeded: gpu ids 1..30 (czone), cpu ids 31..40 (pakbyte)
NOW = datetime(2026, 12, 1, 10, 0, 0, tzinfo=timezone.utc)


def _create(client, hdr, slots=None, name="My build"):
    slots = slots if slots is not None else {"gpu": {"id": GPU1, "qty": 1}, "cpu": {"id": CPU1, "qty": 1}}
    r = client.post("/api/me/builds", json={"name": name, "slots": slots}, headers=hdr)
    assert r.status_code == 201, r.text
    return r.json()


def _get(client, hdr, bid):
    return client.get(f"/api/me/builds/{bid}", headers=hdr).json()


def _put(client, hdr, bid, slots, name="My build"):
    r = client.put(f"/api/me/builds/{bid}", json={"name": name, "slots": slots}, headers=hdr)
    assert r.status_code == 200, r.text
    return r.json()


def _check(client, hdr, bid):
    return client.post(f"/api/me/builds/{bid}/check", headers=hdr)


def _item(build, slot):
    return next(i for i in build["items"] if i["slot"] == slot)


@pytest.fixture
def run(seeded_db):
    """run(source, started_at, ok=True, kind="parts"): log a scrape run."""
    def _run(source, started_at, ok=True, kind="parts"):
        db = Database(seeded_db)
        db.record_scrape_run(source, kind=kind, started_at=started_at, finished_at=started_at,
                             products=10, ok=ok)
        db.close()
    return _run


@pytest.fixture
def set_check(seeded_db):
    def _set(bid, check):
        db = Database(seeded_db)
        b = db.get_saved_build("user-a", bid)
        for it in b["items"]:
            it["check"] = dict(check)
        assert db.set_build_checks("user-a", bid, b["items"], check["checked_at"])
        db.close()
    return _set


@pytest.fixture
def core(monkeypatch):
    """Stub retailer core: 99000 and in stock; `core.during` runs mid-check."""
    class Core:
        during = None
        calls = 0

        def __call__(self, items, deadline=10.0):
            self.calls += 1
            if self.during:
                self.during()
            return [{"part_id": i["part_id"], "status": "ok", "price_pkr": 99000, "in_stock": True,
                     "checked_at": "2026-12-01T10:00:00+00:00", "detail": ""} for i in list(items)]

    c = Core()
    monkeypatch.setattr(live_check, "check_parts", c)
    monkeypatch.setattr(live_check, "_utcnow", lambda: NOW)
    return c


# ── shape ───────────────────────────────────────────────────────────────────

def test_every_route_returns_site_current_and_check_count(me_client, auth_header, core):
    hdr = auth_header()
    created = _create(me_client, hdr)
    bid = created["id"]
    builds = [
        created,
        _get(me_client, hdr, bid),
        _put(me_client, hdr, bid, {"gpu": {"id": GPU1, "qty": 1}}),
        me_client.patch(f"/api/me/builds/{bid}", json={"name": "n"}, headers=hdr).json(),
        *me_client.get("/api/me/builds", headers=hdr).json()["builds"],
    ]
    for b in builds:
        assert set(b) == {"id", "name", "items", "created_at", "updated_at",
                          "last_checked_at", "check_count"}
        assert b["check_count"] == 0
        gpu = _item(b, "gpu")
        assert gpu["site"] == {"price_pkr": 80000, "is_active": True, "as_of": "2026-08-14T00:00:00Z", "stale": False}
        assert gpu["current"]["from"] == "site"
    b = _check(me_client, hdr, bid).json()
    assert b["check_count"] == 1
    assert _item(b, "gpu")["site"]["price_pkr"] == 80000       # live result never shows up in site
    assert _item(b, "gpu")["current"]["price_pkr"] == 99000
    [listed] = me_client.get("/api/me/builds", headers=hdr).json()["builds"]
    assert listed == _get(me_client, hdr, bid)


def test_missing_part_row_has_null_site_and_current(me_client, auth_header, seeded_db):
    hdr = auth_header()
    bid = _create(me_client, hdr, {"gpu": {"id": GPU1, "qty": 1}})["id"]
    conn = sqlite3.connect(seeded_db)
    conn.execute("DELETE FROM parts WHERE id = ?", (GPU1,))
    conn.commit()
    conn.close()
    gpu = _item(_get(me_client, hdr, bid), "gpu")
    assert gpu["site"] is None and gpu["current"] is None
    assert me_client.get(f"/api/me/builds/{bid}/parts", headers=hdr).json()["slots"] == {}


def test_list_reads_parts_once_for_all_builds(me_client, auth_header, monkeypatch):
    hdr = auth_header()
    for i in range(4):
        _create(me_client, hdr, {"gpu": {"id": GPU1 + i, "qty": 1}, "cpu": {"id": CPU1, "qty": 1}})
    calls = []
    real = Database.get_parts_for_items
    monkeypatch.setattr(Database, "get_parts_for_items",
                        lambda self, ids: calls.append(list(ids)) or real(self, ids))
    builds = me_client.get("/api/me/builds", headers=hdr).json()["builds"]
    assert len(calls) == 1
    assert len(builds) == 4 and all(i["current"] for b in builds for i in b["items"])


def test_parts_lookup_takes_more_ids_than_one_statement_allows(seeded_db):
    db = Database(seeded_db)
    assert set(db.get_parts_for_items(list(range(1, 2500)))) == set(range(1, 41))
    db.close()


def test_active_part_without_a_price_is_not_in_stock(me_client, auth_header, set_part):
    hdr = auth_header()
    bid = _create(me_client, hdr, {"gpu": {"id": GPU1, "qty": 1}})["id"]
    set_part(GPU1, latest_price=None)
    gpu = _item(_get(me_client, hdr, bid), "gpu")
    assert gpu["site"]["price_pkr"] is None
    assert gpu["current"]["in_stock"] is False
    assert gpu["current"]["price_pkr"] == 80000      # last known


def test_null_price_at_save_stays_null(me_client, auth_header, set_part):
    hdr = auth_header()
    me_client.get("/api/me/builds", headers=hdr)     # connects now: opening backfills null prices
    set_part(GPU1, latest_price=None)
    b = _create(me_client, hdr, {"gpu": {"id": GPU1, "qty": 1}})
    assert _item(b, "gpu")["price_at_save"] is None
    assert _item(b, "gpu")["current"]["price_pkr"] is None
    set_part(GPU1, latest_price=81000)
    b = _put(me_client, hdr, b["id"], {"gpu": {"id": GPU1, "qty": 2}})
    assert _item(b, "gpu")["price_at_save"] is None
    assert _item(b, "gpu")["current"]["price_pkr"] == 81000


# ── rename ──────────────────────────────────────────────────────────────────

def test_rename_touches_only_the_name(me_client, auth_header, core):
    hdr = auth_header()
    bid = _create(me_client, hdr)["id"]
    before = _check(me_client, hdr, bid).json()
    r = me_client.patch(f"/api/me/builds/{bid}", json={"name": "  Beast  "}, headers=hdr)
    assert r.status_code == 200
    assert r.headers["cache-control"] == "private, no-store"
    assert r.json() == {**before, "name": "Beast"}


@pytest.mark.parametrize("body", [{"name": ""}, {"name": "   "}, {"name": "x" * 81}, {},
                                  {"name": "x", "slots": {}}])
def test_rename_validation(me_client, auth_header, body):
    hdr = auth_header()
    bid = _create(me_client, hdr)["id"]
    assert me_client.patch(f"/api/me/builds/{bid}", json=body, headers=hdr).status_code == 422
    assert _get(me_client, hdr, bid)["name"] == "My build"


def test_rename_and_parts_are_owner_only(me_client, auth_header):
    bid = _create(me_client, auth_header("user-a"))["id"]
    other = auth_header("user-b")
    assert me_client.patch(f"/api/me/builds/{bid}", json={"name": "x"}, headers=other).status_code == 404
    assert me_client.get(f"/api/me/builds/{bid}/parts", headers=other).status_code == 404
    assert me_client.patch(f"/api/me/builds/{bid}", json={"name": "x"}).status_code == 401
    assert me_client.get(f"/api/me/builds/{bid}/parts").status_code == 401
    assert _get(me_client, auth_header("user-a"), bid)["name"] == "My build"


# ── the builder's parts ─────────────────────────────────────────────────────

def test_builder_parts(me_client, auth_header, set_part, core):
    hdr = auth_header()
    bid = _create(me_client, hdr, {"gpu": {"id": GPU1, "qty": 2}, "cpu": {"id": CPU1, "qty": 1}})["id"]
    _check(me_client, hdr, bid)                                # must not leak into the builder
    set_part(GPU1, specs='{"model": "RTX 4060", "condition": "Used"}')
    set_part(CPU1, is_active=0, delisted_at="2026-11-01T00:00:00Z", specs=None)
    r = me_client.get(f"/api/me/builds/{bid}/parts", headers=hdr)
    assert r.status_code == 200
    assert r.headers["cache-control"] == "private, no-store"
    d = r.json()
    assert (d["id"], d["name"], set(d["slots"])) == (bid, "My build", {"gpu", "cpu"})
    assert d["slots"]["gpu"] == {"qty": 2, "part": {
        "id": GPU1, "source": "czone", "name": "Asus GeForce RTX 4060 0", "category": "gpu",
        "url": "https://czone.com.pk/product/rtx-4060-0", "thumbnail_url": None, "thumb_sm_url": None,
        "price_pkr": 80000,
        "specs": {"model": "RTX 4060", "condition": "Used"}, "condition": "Used", "is_active": True, "stale": False}}
    cpu = d["slots"]["cpu"]["part"]
    assert (cpu["is_active"], cpu["price_pkr"], cpu["specs"], cpu["condition"]) == (False, 60000, None, None)


@pytest.mark.parametrize("raw", ["not json", "[1]", "{}"])
def test_builder_parts_survive_odd_specs(me_client, auth_header, set_part, raw):
    hdr = auth_header()
    bid = _create(me_client, hdr, {"gpu": {"id": GPU1, "qty": 1}})["id"]
    set_part(GPU1, specs=raw)
    part = me_client.get(f"/api/me/builds/{bid}/parts", headers=hdr).json()["slots"]["gpu"]["part"]
    assert part["specs"] == ({} if raw == "{}" else None)


# ── "newer of" against later scrapes ────────────────────────────────────────

CHECK = {"status": "ok", "price_pkr": 82000, "in_stock": True, "checked_at": "2026-12-06T10:00:00Z"}


@pytest.fixture
def delisted(me_client, auth_header, set_part, set_check):
    """A gpu delisted on the 5th, live-checked in stock on the 6th. Returns current()."""
    hdr = auth_header()
    bid = _create(me_client, hdr, {"gpu": {"id": GPU1, "qty": 1}})["id"]
    set_part(GPU1, is_active=0, delisted_at="2026-12-05T00:00:00Z")
    set_check(bid, CHECK)

    def current():
        me._reset_run_cache()
        return _item(_get(me_client, hdr, bid), "gpu")
    return current


def test_check_after_delisting_wins_until_a_later_scrape(delisted, run):
    run("czone", "2026-12-04T23:00:00+00:00")                  # the run that delisted it
    assert delisted()["current"]["from"] == "check"
    run("czone", "2026-12-11T00:00:00+00:00")                  # still not listed
    item = delisted()
    assert item["current"] == {"price_pkr": 80000, "in_stock": False,
                               "as_of": "2026-12-11T00:00:00+00:00", "from": "site"}
    assert item["site"] == {"price_pkr": 80000, "is_active": False, "as_of": "2026-12-11T00:00:00+00:00",
                            "stale": False}


@pytest.mark.parametrize("source, kw", [
    ("czone", {"ok": False}),            # failed or partial: never sweeps
    ("czone", {"kind": "prebuilt"}),
    ("pakbyte", {}),
])
def test_other_runs_do_not_confirm_a_delisting(delisted, run, source, kw):
    run(source, "2026-12-11T00:00:00+00:00", **kw)
    assert delisted()["current"]["from"] == "check"


def test_failed_run_after_a_good_one_does_not_hide_it(delisted, run):
    run("czone", "2026-12-11T00:00:00+00:00")
    run("czone", "2026-12-18T00:00:00+00:00", ok=False)
    assert delisted()["current"]["as_of"] == "2026-12-11T00:00:00+00:00"


def test_midweek_rescrape_counts_though_last_seen_is_pinned(me_client, auth_header, set_part, set_check, run):
    """Non-weekly rows carry the weekly date in last_seen_at; the run log has the real time."""
    hdr = auth_header()
    bid = _create(me_client, hdr, {"gpu": {"id": GPU1, "qty": 1}})["id"]
    set_part(GPU1, last_seen_at="2026-12-04T12:00:00+00:00", latest_price=79000)
    set_check(bid, CHECK)
    run("czone", "2026-12-08T12:00:00+00:00")
    me._reset_run_cache()
    cur = _item(_get(me_client, hdr, bid), "gpu")["current"]
    assert cur == {"price_pkr": 79000, "in_stock": True, "as_of": "2026-12-08T12:00:00+00:00", "from": "site"}


def test_scrape_times_are_cached(me_client, auth_header, monkeypatch):
    hdr = auth_header()
    calls = []
    real = Database.last_ok_runs
    monkeypatch.setattr(Database, "last_ok_runs",
                        lambda self, sources: calls.append(sorted(sources)) or real(self, sources))
    t = [1000.0]
    monkeypatch.setattr(me, "_monotonic", lambda: t[0])
    bid = _create(me_client, hdr)["id"]
    _get(me_client, hdr, bid)
    assert calls == [["czone", "pakbyte"]]                     # no runs is cached too
    t[0] += me.RUN_CACHE_S
    _get(me_client, hdr, bid)
    assert len(calls) == 2


def test_last_ok_runs_query_uses_the_index(seeded_db):
    db = Database(seeded_db)
    db.record_scrape_run("czone", started_at="2026-12-01T00:00:00Z", ok=True)
    assert db.last_ok_runs(["czone", "nope"]) == {"czone": "2026-12-01T00:00:00Z"}
    assert db.last_ok_runs([]) == {}
    sql = []
    db._conn.set_trace_callback(sql.append)
    db.last_ok_runs(["czone"])
    db._conn.set_trace_callback(None)
    plan = " ".join(r[3] for r in db._conn.execute("EXPLAIN QUERY PLAN " + sql[-1]))
    assert "idx_scrape_runs_source" in plan and "SCAN scrape_runs" not in plan
    assert "TEMP B-TREE" not in plan
    db.close()


# ── races ───────────────────────────────────────────────────────────────────

def test_save_during_a_check_is_kept(me_client, auth_header, core):
    """Swap the cpu, change the gpu qty and the name while the retailers are being asked."""
    hdr = auth_header()
    bid = _create(me_client, hdr)["id"]
    saved = {}

    def save():
        saved.update(_put(me_client, hdr, bid, {"gpu": {"id": GPU1, "qty": 3},
                                                "cpu": {"id": CPU1 + 1, "qty": 1}}, name="New name"))
    core.during = save
    r = _check(me_client, hdr, bid)
    assert r.status_code == 200, r.text
    b = r.json()
    assert b == _get(me_client, hdr, bid)                      # what is returned is what is stored
    assert (b["name"], b["updated_at"]) == ("New name", saved["updated_at"])
    gpu, cpu = _item(b, "gpu"), _item(b, "cpu")
    assert (gpu["qty"], gpu["check"]["price_pkr"]) == (3, 99000)
    assert (cpu["part_id"], cpu["price_at_save"], cpu["check"]) == (CPU1 + 1, 60500, None)
    assert b["check_count"] == 1


def test_rename_during_a_check_is_kept(me_client, auth_header, core):
    hdr = auth_header()
    bid = _create(me_client, hdr)["id"]
    core.during = lambda: me_client.patch(f"/api/me/builds/{bid}", json={"name": "Renamed"}, headers=hdr)
    b = _check(me_client, hdr, bid).json()
    assert b["name"] == "Renamed"
    assert _item(b, "gpu")["check"]["price_pkr"] == 99000
    assert _get(me_client, hdr, bid) == b


def test_build_deleted_during_a_check_is_404(me_client, auth_header, core):
    hdr = auth_header()
    bid = _create(me_client, hdr)["id"]
    core.during = lambda: me_client.delete(f"/api/me/builds/{bid}", headers=hdr)
    assert _check(me_client, hdr, bid).status_code == 404
    assert me_client.get("/api/me/builds", headers=hdr).json()["builds"] == []


def test_save_between_the_merge_read_and_write_is_kept(me_client, auth_header, core, monkeypatch):
    hdr = auth_header()
    bid = _create(me_client, hdr)["id"]
    real, done = live_check.merge_check, []

    def racing(prev, result):
        if not done:
            done.append(1)
            _put(me_client, hdr, bid, {"gpu": {"id": GPU1, "qty": 4}})
        return real(prev, result)

    monkeypatch.setattr(live_check, "merge_check", racing)
    b = _check(me_client, hdr, bid).json()
    assert [(i["slot"], i["qty"]) for i in b["items"]] == [("gpu", 4)]
    assert b["items"][0]["check"]["price_pkr"] == 99000
    assert b["check_count"] == 1


def test_check_that_keeps_losing_the_race_is_503(me_client, auth_header, core, monkeypatch):
    hdr = auth_header()
    bid = _create(me_client, hdr)["id"]
    real, n = live_check.merge_check, [0]

    def racing(prev, result):
        n[0] += 1
        _put(me_client, hdr, bid, {"gpu": {"id": GPU1, "qty": 1 + n[0] % 4}})
        return real(prev, result)

    monkeypatch.setattr(live_check, "merge_check", racing)
    assert _check(me_client, hdr, bid).status_code == 503
    b = _get(me_client, hdr, bid)
    assert (b["check_count"], b["last_checked_at"]) == (0, None)


def test_write_that_landed_unacknowledged_counts_once(seeded_db):
    """The connection layer may replay a write whose reply was lost."""
    db = Database(seeded_db)
    bid = db.create_saved_build("user-a", "b", [{"slot": "gpu", "source": "czone", "url": "u", "check": None}])
    real = db.set_build_checks

    def lossy(*a, **kw):
        assert real(*a, **kw)
        return real(*a, **kw)                                  # replay: compare-and-swap misses

    db.set_build_checks = lossy
    found = {("czone.com.pk", "u"): {"status": "ok", "price_pkr": 5, "in_stock": True, "checked_at": "t"}}
    b = live_check._store_results(db, "user-a", bid, found, "2026-12-01T10:00:00.000000Z")
    assert b["check_count"] == 1
    assert b["items"][0]["check"]["price_pkr"] == 5
    db.close()


def test_check_landing_during_an_update_is_kept(me_client, auth_header, seeded_db, monkeypatch):
    hdr = auth_header()
    bid = _create(me_client, hdr)["id"]
    real, done = me._merge_items, []

    def racing(old_items, slots, parts):
        if not done:
            done.append(1)
            db = Database(seeded_db)
            b = db.get_saved_build("user-a", bid)
            for it in b["items"]:
                it["check"], it["webx_id"] = dict(CHECK), 77
            assert db.set_build_checks("user-a", bid, b["items"], CHECK["checked_at"])
            db.close()
        return real(old_items, slots, parts)

    monkeypatch.setattr(me, "_merge_items", racing)
    b = _put(me_client, hdr, bid, {"gpu": {"id": GPU1, "qty": 2}, "cpu": {"id": CPU1 + 1, "qty": 1}})
    gpu, cpu = _item(b, "gpu"), _item(b, "cpu")
    assert (gpu["qty"], gpu["webx_id"], gpu["check"]["price_pkr"]) == (2, 77, 82000)
    assert (cpu["check"], "webx_id" in cpu) == (None, False)
    assert (b["check_count"], b["last_checked_at"]) == (1, CHECK["checked_at"])


def test_build_deleted_during_an_update_is_404(me_client, auth_header, monkeypatch):
    hdr = auth_header()
    bid = _create(me_client, hdr)["id"]
    real = me._merge_items

    def racing(*a):
        me_client.delete(f"/api/me/builds/{bid}", headers=hdr)
        return real(*a)

    monkeypatch.setattr(me, "_merge_items", racing)
    r = me_client.put(f"/api/me/builds/{bid}", json={"name": "x", "slots": {}}, headers=hdr)
    assert r.status_code == 404


def test_failed_check_never_changes_prices_but_counts(me_client, auth_header, monkeypatch):
    hdr = auth_header()
    bid = _create(me_client, hdr)["id"]
    before = _get(me_client, hdr, bid)
    monkeypatch.setattr(live_check, "check_parts", lambda items, deadline=10.0: [
        {"part_id": i["part_id"], "status": "error", "price_pkr": None, "in_stock": None,
         "checked_at": "2026-12-01T10:00:00+00:00", "detail": "deadline"} for i in items])
    b = _check(me_client, hdr, bid).json()
    assert [i["current"] for i in b["items"]] == [i["current"] for i in before["items"]]
    assert [i["price_at_save"] for i in b["items"]] == [i["price_at_save"] for i in before["items"]]
    assert b["check_count"] == 1


def test_rejected_check_does_not_count(me_client, auth_header, core, monkeypatch):
    hdr = auth_header()
    bid = _create(me_client, hdr)["id"]
    _check(me_client, hdr, bid)
    monkeypatch.setattr(live_check, "_utcnow", lambda: NOW + timedelta(seconds=5))
    assert _check(me_client, hdr, bid).status_code == 429
    assert _get(me_client, hdr, bid)["check_count"] == 1


# ── CORS ────────────────────────────────────────────────────────────────────

ORIGIN = "http://localhost:3000"


def test_cors_allows_patch_with_a_bearer_token(me_client):
    r = me_client.options("/api/me/builds/1", headers={
        "Origin": ORIGIN, "Access-Control-Request-Method": "PATCH",
        "Access-Control-Request-Headers": "authorization,content-type"})
    assert r.status_code == 200
    assert "PATCH" in r.headers["access-control-allow-methods"]
    assert "authorization" in r.headers["access-control-allow-headers"].lower()


def test_browser_can_read_retry_after(me_client, auth_header, core):
    hdr = {**auth_header(), "Origin": ORIGIN}
    bid = _create(me_client, hdr)["id"]
    _check(me_client, hdr, bid)
    r = _check(me_client, hdr, bid)
    assert r.status_code == 429 and r.headers["retry-after"]
    assert "retry-after" in r.headers["access-control-expose-headers"].lower()
