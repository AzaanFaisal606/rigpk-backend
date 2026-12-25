"""Publishing, the midweek check, the live client, and the promise that a dry run can't write."""
import io
import json
import urllib.error
from email.message import Message

import pytest

from agent_builds import __main__ as cli
from agent_builds import checker, live as live_client, publish, source
from db.database import Database
from scripts import heal_report
from tests.agent_builds_data import BLOCKED, SOLD_OUT, fill_db, live, picks

T1, T2 = "2026-12-19T00:00:00.000000Z", "2026-12-26T00:00:00.000000Z"


@pytest.fixture(autouse=True)
def _offline(monkeypatch):
    """No network, no Discord, no CI: a test that needs one of them says so."""
    def refuse(*_a, **_k):
        raise AssertionError("network call")
    monkeypatch.setattr("urllib.request.urlopen", refuse)
    monkeypatch.setattr(live_client.time, "sleep", lambda s: None)
    for name in ("GITHUB_ACTIONS", "GITHUB_OUTPUT", "DISCORD_WEBHOOK_URL", "BUILDS_CHECK_KEY"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def db(tmp_path):
    db = fill_db(tmp_path / "t.db")
    yield db
    db.close()


def _publish(db, p, at, ask=None):
    snap = source.take_snapshot(db, source.date.fromisoformat(at[:10]))
    builds = checker.evaluate(p, snap, ask or live())
    return publish.publish_builds(db, builds, p, snap, at), builds, snap


def _current(db):
    return {b["tier"]: b for b in db.list_agent_builds()}


def _dump(db):
    return [tuple(r) for t in ("agent_builds", "app_meta", "parts", "price_log")
            for r in db._conn.execute(f"SELECT * FROM {t}").fetchall()]


# ── weekly ───────────────────────────────────────────────────────────────────

def test_publish_stores_snapshots_and_keeps_history(db):
    p = picks()
    p["search_notes"] = [{"question": "Q", "answer": "A", "source": "s", "changed": ""}]
    assert _publish(db, p, T1)[0] == 12
    b = _current(db)["1080p-low"]
    gpu = next(it for it in b["items"] if it["slot"] == "gpu")
    assert (gpu["part_id"], gpu["url"], gpu["price_at_save"], gpu["check"]["status"]) == (1, "https://pakbyte.pk/p/1", 99_000, "ok")
    assert b["total_pkr"] == b["alert_total"] == sum(it["price_at_save"] for it in b["items"])
    assert db.agent_builds_state()["notes"] == [{"question": "Q", "answer": "A", "source": "s", "changed": "", "date": "2026-12-19"}]
    assert "RTX 5090" in db.agent_builds_state()["gpu_models"]

    assert _publish(db, picks(), T2)[0] == 12
    assert {b["published_at"] for b in db.list_agent_builds()} == {T2}
    assert db._conn.execute("SELECT COUNT(*) FROM agent_builds").fetchone()[0] == 24
    assert db.agent_builds_state()["notes"][0]["question"] == "Q"       # kept for next week


def test_a_failing_tier_keeps_last_weeks_build(db):
    _publish(db, picks(), T1)
    count, builds, snap = _publish(db, picks(), T2, live(p1=SOLD_OUT))
    assert count == 11
    now = _current(db)
    assert now["1080p-low"]["published_at"] == T1 and now["1080p-medium"]["published_at"] == T2
    embed = publish.weekly_embed(builds, picks(), snap)
    assert "1080p Low: last week's build stays. gpu: id 1 is out of stock" in embed["description"]


def test_first_run_leaves_a_failing_tier_empty(db):
    assert _publish(db, picks(), T1, live(p1=SOLD_OUT))[0] == 11
    assert "1080p-low" not in _current(db)


def test_publishing_twice_with_one_timestamp_adds_nothing(db):
    _publish(db, picks(), T1)
    _publish(db, picks(), T1)
    assert db._conn.execute("SELECT COUNT(*), SUM(is_current) FROM agent_builds").fetchone()[:] == (12, 12)


def test_publish_never_touches_parts_or_prices(db):
    before = db._conn.execute("SELECT * FROM parts").fetchall()
    _publish(db, picks(), T1, live(p1={"price_pkr": 90_000}))
    assert [tuple(r) for r in db._conn.execute("SELECT * FROM parts").fetchall()] == [tuple(r) for r in before]
    assert db._conn.execute("SELECT COUNT(*) FROM price_log").fetchone()[0] == 0


def test_embed_reports_listings_scores_old_prices_and_unchecked_builds(db):
    p = picks()
    p["bad_listings"] = [{"id": 82, "problem": "A case fan @everyone"}, {"id": 12345, "problem": "unknown id"}]
    _, builds, snap = _publish(db, p, T1, lambda ids: {i: {"part_id": i, "checked_at": None, **BLOCKED} for i in ids})
    snap["updated"]["pakbyte.pk"] = "2026-12-01T00:00:00+00:00"
    snap["parts"][0]["specs"]["model"] = "RTX 6070"
    fields = {f["name"]: f["value"] for f in publish.weekly_embed(builds, p, snap)["fields"]}
    assert "pakbyte.pk: prices are 18 days old" in fields["Warnings"]
    assert "never picked: RTX 6070" in fields["Warnings"]
    assert "12 build(s) went live without any store answering" in fields["Warnings"]
    assert "TL-M12" in fields["Listings that look wrong"] and "@everyone" not in fields["Listings that look wrong"]
    assert "unknown id" not in fields["Listings that look wrong"]


# ── midweek ──────────────────────────────────────────────────────────────────

def _midweek(db, ask):
    updates, alerts, changed = publish.check_current(db.list_agent_builds(), ask)
    for u in updates:
        db.store_agent_build_check(**u)
    return alerts, changed


def test_midweek_quiet_when_nothing_moved(db):
    _publish(db, picks(), T1)
    assert _midweek(db, live()) == ([], False)
    assert _current(db)["1080p-low"]["last_checked_at"] > T1


def test_sold_out_is_reported_once_and_cleared_when_back(db):
    _publish(db, picks(), T1)
    alerts, changed = _midweek(db, live(p1=SOLD_OUT))
    assert changed and len(alerts) == 1 and "1080p Low: gpu sold out at pakbyte.pk" in alerts[0]
    assert _current(db)["1080p-low"]["status"] == "sold_out"
    assert _midweek(db, live(p1=SOLD_OUT)) == ([], False)
    assert _midweek(db, live(p1=BLOCKED)) == ([], False)                # no answer: still sold out
    assert _midweek(db, live()) == ([], True)
    assert _current(db)["1080p-low"]["status"] == "ok"


def test_price_alert_moves_its_own_baseline(db):
    _publish(db, picks(), T1)
    total = _current(db)["1080p-low"]["total_pkr"]
    small, big = 99_000 + int(total * 0.03), 99_000 + int(total * 0.06)
    assert _midweek(db, live(p1={"price_pkr": small})) == ([], True)    # shown, not worth a message
    alerts, _ = _midweek(db, live(p1={"price_pkr": big}))               # 3% + 3% adds up
    assert len(alerts) == 1 and "(+6%)" in alerts[0]
    assert _midweek(db, live(p1={"price_pkr": big})) == ([], False)


def test_no_answer_is_not_a_check(db):
    _publish(db, picks(), T1)
    before = _current(db)["1080p-low"]
    assert _midweek(db, lambda ids: live_client._failed(ids, "asleep")) == ([], False)
    after = _current(db)["1080p-low"]
    assert after["last_checked_at"] == before["last_checked_at"]
    assert after["items"][0]["check"]["last_good_at"] == before["items"][0]["check"]["checked_at"]


# ── read-only ────────────────────────────────────────────────────────────────

def test_read_only_database_refuses_every_write(db, tmp_path):
    before = _dump(db)
    ro = source.ReadOnlyDatabase(tmp_path / "t.db")
    for write in (lambda: ro.publish_agent_builds([{"tier": "x"}], T1), lambda: ro.save_agent_builds_state({}),
                  lambda: ro.record_scrape_run("x", started_at=T1, finished_at=T1, products=1, ok=True),
                  lambda: ro._conn.execute("UPDATE parts SET latest_price = 1"),
                  lambda: ro._conn.execute("INSERT INTO app_meta (key, value) VALUES ('a', 'b')")):
        with pytest.raises(source.ReadOnlyError):
            write()
    ro.close()
    assert _dump(db) == before


def test_production_connection_is_wrapped_and_never_migrates(monkeypatch):
    seen = {}

    def fake_init(self, path=None, *, allow_remote_migrations=None):
        seen["migrations"] = allow_remote_migrations
        self._conn, self._target = object(), "libsql://prod"
    monkeypatch.setenv("TURSO_DATABASE_URL", "libsql://prod")
    monkeypatch.setattr(Database, "__init__", fake_init)
    ro = source.ReadOnlyDatabase()
    assert seen == {"migrations": False}
    with pytest.raises(source.ReadOnlyError):
        ro._conn.execute("DELETE FROM parts")


def test_dry_run_from_menu_to_midweek_writes_nothing(db, tmp_path, monkeypatch, capsys):
    _publish(db, picks(), T1)
    before = _dump(db)
    monkeypatch.setattr("scrapers.live.check_parts",
                        lambda items, deadline: list(live(p1=SOLD_OUT)([i["part_id"] for i in items]).values()))
    # With everything a real run would need at hand, it still must not post.
    monkeypatch.setenv("DISCORD_WEBHOOK_URL", "https://discord.example/x")
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setattr(heal_report, "post_discord", lambda embed: pytest.fail("posted to Discord"))
    path, out = str(tmp_path / "t.db"), str(tmp_path / "run")
    assert cli.main(["menu", "--db", path, "--out", out, "--date", "2026-12-26"]) == 0
    (tmp_path / "run/agent/picks.json").write_text(json.dumps(picks()))
    assert cli.main(["check", "--dir", out, "--live", "here"]) == 1
    assert "id 1 is out of stock at pakbyte.pk" in (tmp_path / "run/agent/errors.md").read_text()
    assert cli.main(["midweek", "--dry-run", "--db", path, "--live", "here"]) == 0
    assert "nothing stored, nothing posted" in capsys.readouterr().out
    assert _dump(db) == before


def test_menu_works_before_the_builds_table_exists(db, tmp_path):
    db._conn.execute("DROP TABLE agent_builds")
    db._conn.commit()
    assert cli.main(["menu", "--db", str(tmp_path / "t.db"), "--out", str(tmp_path / "run")]) == 0
    assert cli.main(["midweek", "--dry-run", "--db", str(tmp_path / "t.db")]) == 0


def test_writers_refuse_outside_actions(monkeypatch):
    monkeypatch.setattr(Database, "__init__", lambda *a, **k: pytest.fail("opened the database"))
    assert cli.main(["publish", "--picks", "x.json"]) == 2
    assert cli.main(["midweek"]) == 2


# ── the publish command ──────────────────────────────────────────────────────

@pytest.fixture
def in_actions(db, tmp_path, monkeypatch):
    """`publish` as CI runs it, against the tmp database. Returns what was posted."""
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "out.txt"))
    monkeypatch.setattr("db.database.Database", lambda allow_remote_migrations: Database(tmp_path / "t.db"))
    monkeypatch.setattr(live_client, "ask_render", live)
    posted = []
    monkeypatch.setattr(heal_report, "post_discord", posted.append)
    return posted


def test_publish_falls_back_to_the_first_attempt(in_actions, db, tmp_path):
    (tmp_path / "first.json").write_text(json.dumps(picks()))
    (tmp_path / "second.json").write_text("not json")
    assert cli.main(["publish", "--picks", str(tmp_path / "second.json"), str(tmp_path / "first.json")]) == 0
    assert (tmp_path / "out.txt").read_text() == "published=12\n"
    assert len(_current(db)) == 12 and "12 of 12" in in_actions[0]["title"]


def test_publish_without_picks_changes_nothing_and_says_so(in_actions, db, tmp_path):
    before = _dump(db)
    assert cli.main(["publish", "--picks", str(tmp_path / "none.json")]) == 1
    assert "No usable picks" in in_actions[0]["description"]
    assert _dump(db) == before


# ── asking Render ────────────────────────────────────────────────────────────

class _Resp(io.BytesIO):
    status = 200


def _server(monkeypatch, *answers):
    """urlopen that plays `answers` in order; an exception is raised, a dict is JSON."""
    calls = []
    queue = list(answers)

    def urlopen(req, timeout):
        calls.append(req if isinstance(req, str) else req.full_url)
        a = queue.pop(0)
        if isinstance(a, Exception):
            raise a
        return _Resp(json.dumps(a).encode())
    monkeypatch.setattr("urllib.request.urlopen", urlopen)
    monkeypatch.setenv("BUILDS_CHECK_KEY", "k")
    return calls


def _ok(i):
    return {"part_id": i, "status": "ok", "in_stock": True, "price_pkr": 5, "checked_at": "t", "detail": ""}


def test_render_is_woken_through_resets_and_asked_once_per_part(monkeypatch):
    calls = _server(monkeypatch, ConnectionResetError("reset"), TimeoutError(), {}, ConnectionResetError("reset"),
                    {"results": [_ok(1), _ok(2)]}, {"results": [_ok(3)]})
    ask = live_client.ask_render()
    assert ask([1, 2])[2]["status"] == "ok"
    assert set(ask([1, 3])) == {1, 3}                                   # 1 is remembered
    assert [c.rsplit("/", 1)[-1] for c in calls] == ["openapi.json"] * 3 + ["live-check"] * 3


def test_render_that_never_answers_means_couldnt_check(monkeypatch):
    _server(monkeypatch, *[ConnectionResetError("reset")] * 6)
    assert live_client.ask_render()([1])[1]["status"] == "error"
    wrong_key = urllib.error.HTTPError("u", 401, "no", Message(), None)
    calls = _server(monkeypatch, {}, wrong_key)
    assert live_client.ask_render()([1])[1]["detail"] == "the API answered HTTP 401"
    assert len(calls) == 2                                              # not worth repeating
