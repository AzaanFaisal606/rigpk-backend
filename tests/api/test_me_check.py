"""
POST /api/me/builds/{id}/check: live availability written into the user's build.

check_parts is stubbed (no retailer is ever asked); the clock the limiter,
cooldown and cache read is faked. Covers writeback, the "couldn't check keeps
the last good data" rule, the per-build cooldown, the per-user daily cap, the
cross-user (source, url) cache, ownership and webx ids.
"""
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

import backend.live_check as live_check

GPU1, GPU2, CPU1 = 1, 2, 31  # seeded: gpu ids 1..30 (czone), cpu ids 31..40 (pakbyte)
T0 = datetime(2026, 12, 1, 10, 0, 0, tzinfo=timezone.utc)


class Clock:
    def __init__(self):
        self.now = T0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += timedelta(seconds=seconds)


@pytest.fixture
def clock(monkeypatch):
    c = Clock()
    monkeypatch.setattr(live_check, "_utcnow", c)
    return c


class CheckStub:
    """Records every call; answers each item from `answers[part_id]` (default: ok, in stock)."""

    def __init__(self, clock):
        self.clock = clock
        self.calls = []
        self.answers = {}

    def __call__(self, items, deadline=10.0):
        items = list(items)
        self.calls.append(items)
        out = []
        for it in items:
            a = {"status": "ok", "price_pkr": 99000, "in_stock": True, "detail": ""}
            a.update(self.answers.get(it["part_id"], {}))
            if a["status"] != "ok":
                a["price_pkr"] = a["in_stock"] = None
            out.append({"part_id": it["part_id"], "checked_at": self.clock().isoformat(timespec="seconds"), **a})
        return out


@pytest.fixture
def stub(monkeypatch, clock):
    s = CheckStub(clock)
    monkeypatch.setattr(live_check, "check_parts", s)
    return s


def _create(client, hdr, slots=None, name="b"):
    slots = slots if slots is not None else {"gpu": {"id": GPU1, "qty": 1}, "cpu": {"id": CPU1, "qty": 1}}
    r = client.post("/api/me/builds", json={"name": name, "slots": slots}, headers=hdr)
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _check(client, hdr, bid):
    return client.post(f"/api/me/builds/{bid}/check", headers=hdr)


def _item(build, slot):
    return next(i for i in build["items"] if i["slot"] == slot)


def _counts(path):
    conn = sqlite3.connect(path)
    try:
        return tuple(conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in ("parts", "price_log"))
    finally:
        conn.close()


def _latest_prices(path):
    conn = sqlite3.connect(path)
    try:
        return conn.execute("SELECT id, latest_price, is_active FROM parts ORDER BY id").fetchall()
    finally:
        conn.close()


# ── writeback ───────────────────────────────────────────────────────────────

def test_check_writes_results_into_items(me_client, auth_header, stub, clock, seeded_db):
    hdr = auth_header()
    bid = _create(me_client, hdr)
    stub.answers[CPU1] = {"status": "ok", "in_stock": False, "detail": "out of stock"}
    before = _counts(seeded_db), _latest_prices(seeded_db)

    r = _check(me_client, hdr, bid)
    assert r.status_code == 200, r.text
    assert r.headers["cache-control"] == "private, no-store"
    b = r.json()
    assert b["last_checked_at"].startswith("2026-12-01T10:00:00")
    gpu, cpu = _item(b, "gpu"), _item(b, "cpu")
    assert gpu["check"] == {"status": "ok", "price_pkr": 99000, "in_stock": True,
                            "checked_at": "2026-12-01T10:00:00+00:00", "detail": ""}
    assert cpu["check"]["status"] == "ok" and cpu["check"]["in_stock"] is False
    assert gpu["current"] == {"price_pkr": 99000, "in_stock": True,
                              "as_of": "2026-12-01T10:00:00+00:00", "from": "check"}
    assert cpu["current"]["in_stock"] is False

    [sent] = stub.calls
    assert {(i["part_id"], i["source"]) for i in sent} == {(GPU1, "czone"), (CPU1, "pakbyte")}
    assert all(i["url"].startswith("https://") for i in sent)

    # persisted, and the live result never touches parts / price_log
    again = me_client.get(f"/api/me/builds/{bid}", headers=hdr).json()
    assert _item(again, "gpu")["check"] == gpu["check"]
    assert again["last_checked_at"] == b["last_checked_at"]
    assert (_counts(seeded_db), _latest_prices(seeded_db)) == before


def test_check_does_not_bump_updated_at(me_client, auth_header, stub, clock):
    hdr = auth_header()
    bid = _create(me_client, hdr)
    updated = me_client.get(f"/api/me/builds/{bid}", headers=hdr).json()["updated_at"]
    assert _check(me_client, hdr, bid).json()["updated_at"] == updated


# ── couldn't check: keep the last good data ─────────────────────────────────

@pytest.mark.parametrize("status", ["blocked", "error", "unsupported"])
def test_failed_check_keeps_previous_good_price(me_client, auth_header, stub, clock, status):
    hdr = auth_header()
    bid = _create(me_client, hdr, slots={"gpu": {"id": GPU1, "qty": 1}})
    stub.answers[GPU1] = {"price_pkr": 91000}
    _check(me_client, hdr, bid)

    clock.advance(600)
    stub.answers[GPU1] = {"status": status, "detail": "HTTP 403 cloudflare"}
    b = _check(me_client, hdr, bid).json()
    chk = _item(b, "gpu")["check"]
    assert chk == {"status": status, "price_pkr": 91000, "in_stock": True,
                   "checked_at": "2026-12-01T10:10:00+00:00", "detail": "HTTP 403 cloudflare",
                   "last_good_at": "2026-12-01T10:00:00+00:00"}
    # the shown price is still the last good check, dated when it was good
    assert _item(b, "gpu")["current"] == {"price_pkr": 91000, "in_stock": True,
                                          "as_of": "2026-12-01T10:00:00+00:00", "from": "check"}

    # a second failure carries the same good data forward
    clock.advance(600)
    stub.answers[GPU1] = {"status": "error", "detail": "deadline"}
    chk2 = _item(_check(me_client, hdr, bid).json(), "gpu")["check"]
    assert (chk2["price_pkr"], chk2["in_stock"], chk2["last_good_at"], chk2["detail"]) == (
        91000, True, "2026-12-01T10:00:00+00:00", "deadline")

    # and the next good answer replaces it whole
    clock.advance(600)
    stub.answers[GPU1] = {"status": "ok", "price_pkr": 90000}
    chk3 = _item(_check(me_client, hdr, bid).json(), "gpu")["check"]
    assert chk3 == {"status": "ok", "price_pkr": 90000, "in_stock": True,
                    "checked_at": "2026-12-01T10:30:00+00:00", "detail": ""}


def test_failed_first_check_has_no_good_data(me_client, auth_header, stub, clock):
    hdr = auth_header()
    bid = _create(me_client, hdr, slots={"gpu": {"id": GPU1, "qty": 1}})
    stub.answers[GPU1] = {"status": "blocked", "detail": "cooling down"}
    item = _item(_check(me_client, hdr, bid).json(), "gpu")
    assert item["check"] == {"status": "blocked", "price_pkr": None, "in_stock": None,
                             "checked_at": "2026-12-01T10:00:00+00:00", "detail": "cooling down",
                             "last_good_at": None}
    assert item["current"]["from"] == "site"
    assert item["current"]["price_pkr"] == 80000


def test_not_found_counts_as_a_result_and_is_kept_through_a_failure(me_client, auth_header, stub, clock):
    hdr = auth_header()
    bid = _create(me_client, hdr, slots={"gpu": {"id": GPU1, "qty": 1}})
    stub.answers[GPU1] = {"status": "not_found", "detail": "404"}
    item = _item(_check(me_client, hdr, bid).json(), "gpu")
    assert item["check"]["status"] == "not_found"
    assert item["current"]["in_stock"] is False
    assert item["current"]["price_pkr"] == 80000       # last known price still counts

    clock.advance(600)
    stub.answers[GPU1] = {"status": "error", "detail": "timeout"}
    item = _item(_check(me_client, hdr, bid).json(), "gpu")
    assert item["check"]["last_good_at"] == "2026-12-01T10:00:00+00:00"
    assert item["current"]["in_stock"] is False
    assert item["current"]["from"] == "check"


def test_site_newer_than_last_good_check_wins(me_client, auth_header, stub, clock, set_part):
    hdr = auth_header()
    bid = _create(me_client, hdr, slots={"gpu": {"id": GPU1, "qty": 1}})
    _check(me_client, hdr, bid)
    set_part(GPU1, last_seen_at="2026-12-04T00:00:00Z", latest_price=77000)
    clock.advance(4 * 86400)
    stub.answers[GPU1] = {"status": "blocked"}
    cur = _item(_check(me_client, hdr, bid).json(), "gpu")["current"]
    assert cur == {"price_pkr": 77000, "in_stock": True, "as_of": "2026-12-04T00:00:00Z", "from": "site"}


# ── limits ──────────────────────────────────────────────────────────────────

def test_second_check_within_cooldown_is_429(me_client, auth_header, stub, clock):
    hdr = auth_header()
    bid = _create(me_client, hdr)
    assert _check(me_client, hdr, bid).status_code == 200
    clock.advance(30)
    r = _check(me_client, hdr, bid)
    assert r.status_code == 429
    assert r.headers["retry-after"] == "90"
    assert r.headers["cache-control"] == "private, no-store"
    assert len(stub.calls) == 1

    clock.advance(90)
    assert _check(me_client, hdr, bid).status_code == 200


def test_cooldown_is_per_build(me_client, auth_header, stub, clock):
    hdr = auth_header()
    a, b = _create(me_client, hdr), _create(me_client, hdr)
    assert _check(me_client, hdr, a).status_code == 200
    stub.answers.clear()
    live_check._reset_cache()
    assert _check(me_client, hdr, b).status_code == 200


def test_cooldown_survives_a_restart(me_client, auth_header, stub, clock):
    """Read from last_checked_at in the row, not from process memory."""
    hdr = auth_header()
    bid = _create(me_client, hdr)
    _check(me_client, hdr, bid)
    live_check._reset_state()
    clock.advance(10)
    assert _check(me_client, hdr, bid).status_code == 429


def test_31st_check_in_a_day_is_429(me_client, auth_header, stub, clock):
    hdr = auth_header()
    bid = _create(me_client, hdr, slots={"gpu": {"id": GPU1, "qty": 1}})
    for _ in range(live_check.DAILY_LIMIT):
        r = _check(me_client, hdr, bid)
        assert r.status_code == 200, r.text
        clock.advance(live_check.COOLDOWN_S)
    calls = len(stub.calls)
    r = _check(me_client, hdr, bid)
    assert r.status_code == 429
    assert int(r.headers["retry-after"]) > 0
    assert len(stub.calls) == calls

    # another user is unaffected
    other = auth_header("user-b")
    assert _check(me_client, other, _create(me_client, other)).status_code == 200

    # a day after the first check, there is room again
    clock.now = T0 + timedelta(days=1, seconds=1)
    assert _check(me_client, hdr, bid).status_code == 200


def test_rejected_checks_do_not_count_toward_the_daily_cap(me_client, auth_header, stub, clock):
    hdr = auth_header()
    bid = _create(me_client, hdr, slots={"gpu": {"id": GPU1, "qty": 1}})
    _check(me_client, hdr, bid)
    for _ in range(50):
        assert _check(me_client, hdr, bid).status_code == 429   # cooldown
    clock.advance(live_check.COOLDOWN_S)
    assert _check(me_client, hdr, bid).status_code == 200


# ── cross-user cache ────────────────────────────────────────────────────────

def test_fresh_result_is_reused_across_users(me_client, auth_header, stub, clock):
    a, b = auth_header("user-a"), auth_header("user-b")
    bid_a = _create(me_client, a, slots={"gpu": {"id": GPU1, "qty": 1}})
    bid_b = _create(me_client, b, slots={"gpu": {"id": GPU1, "qty": 2}, "cpu": {"id": CPU1, "qty": 1}})
    _check(me_client, a, bid_a)

    clock.advance(299)
    r = _check(me_client, b, bid_b).json()
    gpu = _item(r, "gpu")
    assert gpu["check"]["checked_at"] == "2026-12-01T10:00:00+00:00"   # original time kept
    assert gpu["check"]["price_pkr"] == 99000
    assert [[i["part_id"] for i in call] for call in stub.calls] == [[GPU1], [CPU1]]
    assert r["last_checked_at"].startswith("2026-12-01T10:04:59")


def test_build_fully_served_from_cache_makes_no_call(me_client, auth_header, stub, clock):
    a, b = auth_header("user-a"), auth_header("user-b")
    bid_a = _create(me_client, a, slots={"gpu": {"id": GPU1, "qty": 1}})
    bid_b = _create(me_client, b, slots={"gpu": {"id": GPU1, "qty": 1}})
    _check(me_client, a, bid_a)
    clock.advance(60)
    assert _check(me_client, b, bid_b).status_code == 200
    assert len(stub.calls) == 1


def test_cache_expires_after_300s(me_client, auth_header, stub, clock):
    a, b = auth_header("user-a"), auth_header("user-b")
    bid_a = _create(me_client, a, slots={"gpu": {"id": GPU1, "qty": 1}})
    bid_b = _create(me_client, b, slots={"gpu": {"id": GPU1, "qty": 1}})
    _check(me_client, a, bid_a)
    clock.advance(300)
    chk = _item(_check(me_client, b, bid_b).json(), "gpu")["check"]
    assert len(stub.calls) == 2
    assert chk["checked_at"] == "2026-12-01T10:05:00+00:00"


@pytest.mark.parametrize("status", ["blocked", "error", "unsupported"])
def test_failed_results_are_not_cached(me_client, auth_header, stub, clock, status):
    a, b = auth_header("user-a"), auth_header("user-b")
    bid_a = _create(me_client, a, slots={"gpu": {"id": GPU1, "qty": 1}})
    bid_b = _create(me_client, b, slots={"gpu": {"id": GPU1, "qty": 1}})
    stub.answers[GPU1] = {"status": status}
    _check(me_client, a, bid_a)
    clock.advance(10)
    _check(me_client, b, bid_b)
    assert len(stub.calls) == 2


# ── ownership, auth ─────────────────────────────────────────────────────────

def test_other_users_build_is_404(me_client, auth_header, stub, clock):
    bid = _create(me_client, auth_header("user-a"))
    r = _check(me_client, auth_header("user-b"), bid)
    assert r.status_code == 404
    assert not stub.calls
    assert _check(me_client, auth_header("user-a"), 999999).status_code == 404


def test_check_needs_a_token(me_client, auth_header, stub, clock):
    bid = _create(me_client, auth_header())
    assert me_client.post(f"/api/me/builds/{bid}/check").status_code == 401
    assert not stub.calls


# ── webx ids ────────────────────────────────────────────────────────────────

def test_save_resolves_webx_ids_in_the_background(me_client, auth_header, stub, clock, monkeypatch):
    asked = []

    def resolve(source, url, deadline=10.0):
        asked.append((source, url))
        return 2509147

    monkeypatch.setattr(live_check, "resolve_webx_id", resolve)
    hdr = auth_header()
    bid = _create(me_client, hdr)             # gpu at czone, cpu at pakbyte
    b = me_client.get(f"/api/me/builds/{bid}", headers=hdr).json()
    assert _item(b, "gpu")["webx_id"] == 2509147
    assert "webx_id" not in _item(b, "cpu")
    assert asked == [("czone", "https://czone.com.pk/product/rtx-4060-0")]

    # the check hands it to the core
    _check(me_client, hdr, bid)
    sent = {i["part_id"]: i for i in stub.calls[0]}
    assert sent[GPU1]["webx_id"] == 2509147
    assert "webx_id" not in sent[CPU1]

    # unchanged slot keeps it with no new lookup; a swapped part gets resolved again
    asked.clear()
    r = me_client.put(f"/api/me/builds/{bid}", headers=hdr, json={
        "name": "b", "slots": {"gpu": {"id": GPU1, "qty": 2}, "cpu": {"id": CPU1, "qty": 1}}})
    assert _item(r.json(), "gpu")["webx_id"] == 2509147
    assert asked == []
    me_client.put(f"/api/me/builds/{bid}", headers=hdr, json={
        "name": "b", "slots": {"gpu": {"id": GPU2, "qty": 1}}})
    assert asked == [("czone", "https://czone.com.pk/product/rtx-4060-1")]


def test_unresolved_webx_id_leaves_item_alone(me_client, auth_header):
    hdr = auth_header()
    bid = _create(me_client, hdr)                       # conftest stub resolves nothing
    b = me_client.get(f"/api/me/builds/{bid}", headers=hdr).json()
    assert "webx_id" not in _item(b, "gpu")


def test_webx_job_does_not_overwrite_a_build_changed_meanwhile(me_client, auth_header, seeded_db, monkeypatch):
    """The job writes only if the items are still what it read (compare-and-swap)."""
    from db.database import Database

    hdr = auth_header()
    bid = _create(me_client, hdr)
    db = Database(seeded_db)
    try:
        def resolve(source, url, deadline=10.0):
            # the user saves again while the lookup is in flight
            b = db.get_saved_build("user-a", bid)
            b["items"][0]["qty"] = 3
            db.update_saved_build("user-a", bid, b["name"], b["items"])
            return 42

        monkeypatch.setattr(live_check, "resolve_webx_id", resolve)
        live_check.resolve_build_webx_ids(db, "user-a", bid)
        items = db.get_saved_build("user-a", bid)["items"]
        assert all("webx_id" not in it for it in items)
        assert items[0]["qty"] == 3
    finally:
        db.close()


def test_webx_job_survives_a_deleted_build(seeded_db):
    from db.database import Database

    db = Database(seeded_db)
    try:
        live_check.resolve_build_webx_ids(db, "user-a", 12345)   # no error
    finally:
        db.close()
