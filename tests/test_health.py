"""scrapers/health.py: the sweep gate's decision, and what a run's outcome counts as."""

import pytest

from scrapers import health


def _unseen(category, n, rejected=False, start=0):
    return [{"id": f"{category}{i}", "url": f"https://s.test/{category}/{i}", "category": category,
             "rejected": rejected} for i in range(start, start + n)]


def _probe(answer):
    """Answers every part with `answer` (or answer(part)) and records what it was asked."""
    def probe(parts):
        probe.asked = parts
        return [answer(p) if callable(answer) else answer for p in parts]
    probe.asked = []
    return probe


def test_still_for_sale_holds():
    probe = _probe(True)
    held, warnings = health.sweep_hold("s", {"cpu": 147}, _unseen("cpu", 147), probe)
    assert held == {"cpu": "147 of 147 missing, 10/10 checked still for sale"}
    assert warnings == [] and len(probe.asked) == 10
    assert len({p["id"] for p in probe.asked}) == 10
    assert int(probe.asked[-1]["id"][3:]) > 120, "the sample spans the category"


def test_confirmed_gone_warns():
    held, warnings = health.sweep_hold("s", {"cpu": 59}, _unseen("cpu", 41), _probe(False))
    assert held == {}
    assert warnings == ["s/cpu: 41 of 59 missing, 10/10 checked are gone"]


@pytest.mark.parametrize("for_sale, holds", [(4, False), (5, True)])
def test_half_for_sale_holds(for_sale, holds):
    probe = lambda parts: [i < for_sale for i in range(len(parts))]
    held, _ = health.sweep_hold("s", {"cpu": 40}, _unseen("cpu", 40), probe)
    assert bool(held) is holds


@pytest.mark.parametrize("answered, holds", [(4, True), (5, False)])
def test_fewer_than_half_answered_holds(answered, holds):
    probe = lambda parts: [False if i < answered else None for i in range(len(parts))]
    held, _ = health.sweep_hold("s", {"cpu": 40}, _unseen("cpu", 40), probe)
    assert bool(held) is holds
    if holds:
        assert "only 4/10 checks answered" in held["cpu"]


def test_a_probe_that_raises_holds_and_never_escapes():
    def probe(parts):
        raise RuntimeError("boom")
    held, _ = health.sweep_hold("s", {"cpu": 40}, _unseen("cpu", 40), probe)
    assert "only 0/10 checks answered" in held["cpu"]


@pytest.mark.parametrize("before, gone", [(4, 4), (40, 9), (5000, 1000)])
def test_normal_churn_asks_nobody(before, gone):
    probe = _probe(True)
    assert health.sweep_hold("s", {"cpu": before}, _unseen("cpu", gone), probe) == ({}, [])
    assert probe.asked == []


def test_five_of_five_is_checked():
    assert health.sweep_hold("s", {"cpu": 5}, _unseen("cpu", 5), _probe(True))[0]


def test_our_own_rejections_are_not_missing_parts():
    probe = _probe(True)
    unseen = _unseen("ram", 60, rejected=True) + _unseen("ram", 4, start=60)
    assert health.sweep_hold("s", {"ram": 100}, unseen, probe) == ({}, [])
    assert probe.asked == []


def test_the_sample_is_capped_per_source():
    cats = [f"c{i}" for i in range(10)]
    probe = _probe(False)
    unseen = [p for c in cats for p in _unseen(c, 50)]
    held, warnings = health.sweep_hold("s", {c: 50 for c in cats}, unseen, probe)
    assert held == {} and len(warnings) == 10 and len(probe.asked) == 40


def test_only_the_bad_category_is_held():
    run = {"source": "s", "ok": True, "error": None, "held": set()}
    health.gate_sweep(run, {"cpu": 40, "gpu": 40}, _unseen("cpu", 40) + _unseen("gpu", 40),
                      _probe(lambda p: p["category"] == "gpu"))
    assert run["ok"] is False and run["held"] == {"gpu"}
    assert run["error"].startswith("sweep held: gpu: ") and "cpu" not in run["error"]
    # The confirmed one is swept, so it is still reported.
    assert health.evaluate([run]) == ([f"s: run failed — {run['error']}"], run["confirmed"]) and run["confirmed"]


def test_a_partly_failed_run_is_checked_where_it_did_read():
    run = {"source": "s", "ok": False, "error": "ScrapeIncomplete: ssd: boom", "held": {"ssd", "hdd"}}
    probe = _probe(True)
    health.gate_sweep(run, {"ssd": 40, "hdd": 40, "gpu": 40},
                      _unseen("ssd", 40) + _unseen("hdd", 40) + _unseen("gpu", 40), probe)
    assert {p["category"] for p in probe.asked} == {"gpu"}
    assert run["held"] == {"ssd", "hdd", "gpu"}
    assert run["error"].startswith("ScrapeIncomplete: ssd: boom; sweep held: gpu: 40 of 40 missing")


def test_a_wholly_failed_run_asks_nobody():
    probe = _probe(True)
    run = {"source": "s", "ok": False, "error": "returned 0 products", "held": None}
    health.gate_sweep(run, {"gpu": 40}, _unseen("gpu", 40), probe)
    assert run["held"] is None and run["error"] == "returned 0 products" and probe.asked == []


def test_a_held_ssd_also_holds_the_hdds_filed_under_it():
    run = {"source": "s", "ok": True, "error": None, "held": set()}
    health.gate_sweep(run, {"ssd": 40}, _unseen("ssd", 40), _probe(True))
    assert run["held"] == {"ssd", "hdd"}


# ---- verdict ----------------------------------------------------------------

def _run(ok=True, error=None, **kw):
    return {"source": "s", "ok": ok, "error": error, **kw}


def test_a_failed_run_fails_and_a_confirmed_drop_warns():
    assert health.evaluate([_run()]) == ([], [])
    assert health.evaluate([_run(confirmed=["w"])]) == ([], ["w"])
    assert health.evaluate([_run(False, "429")]) == (["s: run failed — 429"], [])


def test_a_new_block_fails_and_a_repeated_one_warns():
    new = _run(False, "blocked: 403", blocked=True, known_block=None)
    again = _run(False, "blocked: 403", blocked=True, known_block="2026-11-30")
    assert health.evaluate([new])[0] == ["s: run failed — blocked: 403"]
    assert health.evaluate([again]) == ([], ["s: blocked again, rows kept from 2026-11-30"])
    assert health.evaluate([{**again, "sweep_held": True}])[0], "a held sweep is red, blocked or not"


@pytest.mark.parametrize("run", [{}, {"ok": False, "error": "blocked: x", "known_block": ""}])
def test_an_expired_hold_warns_and_is_never_red(run):
    failures, warnings = health.evaluate([_run(**run, expired=3)])
    assert failures == [] and warnings[-1] == "s: hold expired, 3 parts delisted"


def test_report_exports_warnings_only_inside_actions(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
    health.report(["s: run failed — x"], ["w1"])
    out = capsys.readouterr().out
    assert "ANOMALIES DETECTED (1)" in out and "  ✗ s: run failed — x" in out and "WARNINGS (1)" in out

    f = tmp_path / "out"
    monkeypatch.setenv("GITHUB_OUTPUT", str(f))
    health.report([], ["w1", "w2"])
    assert f.read_text() == "warnings<<__RIGPK_WARNINGS__\nw1\nw2\n__RIGPK_WARNINGS__\n"


# ---- attempt ----------------------------------------------------------------

def test_attempt_flags_a_block_and_keeps_partials():
    from scrapers.base_scraper import HostBlocked

    def fn():
        raise HostBlocked("s is blocked", partial_results=[{"name": "p"}])

    r = health.attempt("s", fn)
    assert r["ok"] is False and r["blocked"] is True and r["products"] == 1
    assert r["error"] == "blocked: HostBlocked: s is blocked"
    assert r["held"] is None, "a block that names no category holds everything"


@pytest.mark.parametrize("results, failed, held", [
    ([{"name": "p"}], {"cpu"}, {"cpu"}),
    ([{"name": "p"}], {"ssd"}, {"ssd", "hdd"}),
    ([{"name": "p"}], None, None),
    ([], {"cpu"}, None),                    # nothing came back: every category is in doubt
])
def test_attempt_names_what_is_held(results, failed, held):
    from scrapers.exceptions import ScrapeIncomplete

    def fn():
        raise ScrapeIncomplete("x", partial_results=results, failed_categories=failed)
    assert health.attempt("s", fn)["held"] == held
    assert health.attempt("s", lambda: [{"name": "p"}])["held"] == set()


def test_attempt_reports_an_empty_run():
    r = health.attempt("s", lambda: [])
    assert (r["ok"], r["error"], r["blocked"]) == (False, "returned 0 products", False)
