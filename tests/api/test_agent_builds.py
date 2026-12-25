"""GET /api/agent-builds and the private POST /api/internal/live-check."""
import sqlite3

import pytest
from fastapi.testclient import TestClient

import backend.live_check as live_check
from agent_builds import checker, publish, source
from backend.deps import ThreadSafeDatabase, get_database
from db.database import Database
from tests.agent_builds_data import BLOCKED, SOLD_OUT, fill_db, live, parts, picks

URL = "/api/internal/live-check"
KEY = {"X-Builds-Key": "s3cret"}


@pytest.fixture
def builds_client(tmp_path):
    import backend.main as main

    fill_db(tmp_path / "t.db").close()
    db = ThreadSafeDatabase(tmp_path / "t.db")
    main.app.dependency_overrides[get_database] = lambda: db
    try:
        with TestClient(main.app) as c:
            yield c
    finally:
        main.app.dependency_overrides.pop(get_database, None)
        db.close()


@pytest.fixture
def stores(monkeypatch):
    """The live core, recorded: [(items, deadline), ...]."""
    calls = []

    def check_parts(items, deadline):
        calls.append((items, deadline))
        return list(live(p1=SOLD_OUT, p2=BLOCKED)([i["part_id"] for i in items]).values())
    monkeypatch.setattr(live_check, "check_parts", check_parts)
    return calls


# ── the private endpoint ─────────────────────────────────────────────────────

def test_off_without_a_configured_key(builds_client, stores, monkeypatch):
    for value in (None, "", "  "):
        monkeypatch.delenv("BUILDS_CHECK_KEY", raising=False)
        if value is not None:
            monkeypatch.setenv("BUILDS_CHECK_KEY", value)
        for headers in ({}, {"X-Builds-Key": ""}, KEY):
            assert builds_client.post(URL, json={"part_ids": [1]}, headers=headers).status_code == 404
    assert stores == []


def test_needs_the_right_key_before_anything_is_parsed(builds_client, stores, monkeypatch):
    monkeypatch.setenv("BUILDS_CHECK_KEY", "s3cret")
    for headers in ({}, {"X-Builds-Key": "nope"}, {"X-Builds-Key": "s3cre"}, {"Authorization": "s3cret"}):
        assert builds_client.post(URL, content=b"not json", headers=headers).status_code == 401
    assert stores == []
    assert URL not in builds_client.get("/openapi.json").text


def test_looks_the_url_up_itself(builds_client, stores, monkeypatch):
    monkeypatch.setenv("BUILDS_CHECK_KEY", "s3cret")
    r = builds_client.post(URL, json={"part_ids": [3, 1, 2, 3], "deadline": 30}, headers=KEY)
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    assert [(x["part_id"], x["status"], x["in_stock"]) for x in r.json()["results"]] == [
        (3, "ok", True), (1, "ok", False), (2, "blocked", None)]
    items, deadline = stores[0]
    assert deadline == 30 and items[0] == {"part_id": 3, "source": "pakbyte.pk", "url": "https://pakbyte.pk/p/3"}
    builds_client.post(URL, json={"part_ids": [1, 2, 3]}, headers=KEY)
    assert [i["part_id"] for i in stores[1][0]] == [2]                  # the rest came from the shared cache


@pytest.mark.parametrize("body,status", [
    ({"part_ids": []}, 422), ({"part_ids": list(range(1, 12))}, 422), ({"part_ids": ["1"]}, 422), ({}, 422),
    ({"part_ids": [1], "deadline": 600}, 422), ({"part_ids": [1], "url": "https://x.example"}, 422),
    ({"part_ids": [12345]}, 400),
])
def test_bounded_input(builds_client, stores, monkeypatch, body, status):
    monkeypatch.setenv("BUILDS_CHECK_KEY", "s3cret")
    assert builds_client.post(URL, json=body, headers=KEY).status_code == status
    assert stores == []


# ── the feed ─────────────────────────────────────────────────────────────────

def _publish(tmp_path):
    db = Database(tmp_path / "t.db")
    snap = source.take_snapshot(db, source.utc_today())
    publish.publish_builds(db, checker.evaluate(picks(), snap, live()), picks(), snap, publish.now_iso())
    db.close()


def _sql(tmp_path, statement):
    conn = sqlite3.connect(tmp_path / "t.db")
    conn.execute(statement)
    conn.commit()
    conn.close()


def test_feed_is_empty_before_the_first_publish(builds_client, tmp_path):
    r = builds_client.get("/api/agent-builds")
    assert r.json() == {"builds": []} and r.headers["cache-control"] == "public, max-age=900"
    # The API never runs DDL, so it can be deployed before the table exists.
    _sql(tmp_path, "DROP TABLE agent_builds")
    assert builds_client.get("/api/agent-builds").json() == {"builds": []}


def test_feed_has_parts_with_current_prices(builds_client, tmp_path):
    _publish(tmp_path)
    builds = builds_client.get("/api/agent-builds").json()["builds"]
    assert [b["tier"] for b in builds] == list(picks()["builds"])
    b = builds[0]
    assert (b["title"], b["status"], b["total_pkr"]) == ("1080p Low", "ok", b["total_at_publish"])
    gpu = next(i for i in b["items"] if i["slot"] == "gpu")
    assert gpu["current"]["price_pkr"] == gpu["site"]["price_pkr"] == 99_000 and gpu["url"] and gpu["check"]["status"] == "ok"


def test_feed_follows_the_newer_of_check_and_site(builds_client, tmp_path):
    _publish(tmp_path)
    _sql(tmp_path, "UPDATE parts SET is_active = 0, delisted_at = '2099-01-01T00:00:00Z' WHERE id = 1")
    b = builds_client.get("/api/agent-builds").json()["builds"][0]
    assert (b["status"], b["sold_out"]) == ("sold_out", ["gpu"])


def test_feed_uses_index_lookups_only(tmp_path):
    db = fill_db(tmp_path / "t.db")
    seen = []
    db._conn.set_trace_callback(seen.append)
    db.list_agent_builds()
    db.get_parts_for_items([p["id"] for p in parts()])
    db._conn.set_trace_callback(None)
    plans = [r["detail"] for sql in seen if sql.startswith("SELECT")
             for r in db._conn.execute(f"EXPLAIN QUERY PLAN {sql}").fetchall()]
    db.close()
    assert plans and all("idx_agent_builds_current" in p or "PRIMARY KEY" in p for p in plans), plans
