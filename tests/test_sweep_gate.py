"""
The whole gate through the real entry points, replaying the shapes that
wrongly emptied the site (and the ones that only look like it), with a fake
answer from the retailer.
"""
import sys

import pytest

import run_all
from db.database import get_db
from scrapers.base_scraper import HostBlocked
from scrapers.prebuilts import run_prebuilts

SOURCE = "czone.com.pk"


def _row(cat, i, name=None, url=None):
    return {
        "name": name or f"Part {cat} {i}", "price_pkr": 50_000,
        "url": url or f"https://{SOURCE}/p/{cat}-{i}", "category": cat,
        "source": SOURCE, "scraped_at": "2026-11-20T00:00:00+00:00", "thumbnail_url": None,
    }


def _rows(**counts):
    return [_row(c, i) for c, n in counts.items() for i in range(n)]


@pytest.fixture
def site(tmp_path, monkeypatch):
    """seed(rows), then run(fn_or_rows, live=status) -> exit code; .asked = parts probed."""
    path = str(tmp_path / "ppc.db")

    class Site:
        asked: list = []

        def seed(self, rows):
            with get_db(path) as db:
                db.upsert_products(rows)

        def run(self, scrape, live="fail", *flags):
            def check_parts(items, deadline):
                assert live != "fail", "nothing should have been asked"
                self.asked = list(items)
                answer = live if callable(live) else lambda _it: live
                return [dict(zip(("status", "in_stock", "price_pkr"), answer(it))) for it in items]

            fn = scrape if callable(scrape) else lambda: scrape
            monkeypatch.setattr(run_all, "check_parts", check_parts)
            monkeypatch.setattr(run_all, "SCRAPERS", {"czone": (SOURCE, fn)})
            monkeypatch.setattr(sys, "argv", ["run_all.py", "czone", "--strict", *flags])
            try:
                run_all.main()
            except SystemExit as e:
                return e.code
            return 0

        def active(self, cat):
            with get_db(path) as db:
                return db.counts_by_source_category().get((SOURCE, cat), 0)

        def last_run(self):
            with get_db(path) as db:
                return dict(db._conn.execute("SELECT * FROM scrape_runs ORDER BY id DESC LIMIT 1").fetchone())

    monkeypatch.setattr(run_all, "DB_PATH", path)
    monkeypatch.setattr(run_all, "backup_db", lambda *_a, **_k: None)
    return Site()


FOR_SALE = ("ok", True, 50_000)
GONE = ("not_found", None, None)
BLOCKED = ("blocked", None, None)


def test_emptied_categories_are_held_and_prices_still_saved(site, capsys):
    """techmatched 11-27: five renamed slugs, 384 of 583 parts swept."""
    site.seed(_rows(motherboard=147, ram=31, gpu=52))
    scraped = [{**r, "price_pkr": 60_000} for r in _rows(gpu=50)]
    assert site.run(scraped, FOR_SALE) == 1

    assert site.active("motherboard") == 147 and site.active("ram") == 31
    assert site.active("gpu") == 50, "the healthy category sweeps as usual"
    run = site.last_run()
    assert (run["ok"], run["swept"]) == (0, 2)
    assert run["error"] == ("sweep held: motherboard: 147 of 147 missing, 10/10 checked still for sale; "
                            "ram: 31 of 31 missing, 10/10 checked still for sale")
    out = capsys.readouterr().out
    assert "ANOMALIES DETECTED (1)" in out and f"  ✗ {SOURCE}: run failed — sweep held" in out
    with get_db(run_all.DB_PATH) as db:
        assert db._conn.execute("SELECT DISTINCT latest_price FROM parts WHERE category='gpu' AND is_active = 1").fetchone()[0] == 60_000


def test_sixty_percent_truncation_is_held(site):
    """czone 10-30: an HTML pager that saw a third of each category."""
    site.seed(_rows(motherboard=43, cpu=40))
    assert site.run(_rows(motherboard=14, cpu=16), FOR_SALE) == 1
    assert site.active("motherboard") == 43 and len(site.asked) == 20


@pytest.mark.parametrize("live", [GONE, ("ok", False, None), ("ok", True, None)])
def test_a_drop_the_retailer_confirms_sweeps_and_warns(site, live, capsys):
    """Sold out, or every URL renamed: the old pages are gone."""
    site.seed(_rows(psu=59, gpu=20))
    renamed = [_row("psu", i, url=f"https://{SOURCE}/new/psu-{i}") for i in range(41)]
    assert site.run(_rows(psu=18, gpu=20) + [{**r, "name": r["name"] + " v2"} for r in renamed], live) == 0
    assert site.active("psu") == 18 + 41
    assert site.last_run()["swept"] == 41
    assert f"! {SOURCE}/psu: 41 of 59 missing, 10/10 checked are gone" in capsys.readouterr().out


def test_our_own_blocklist_sweeps_without_asking(site):
    """2026-09-23: a new blocklist rule took czone/hdd 39 -> 20."""
    site.seed(_rows(hdd=39))
    scraped = _rows(hdd=20) + [_row("hdd", i, name=f"Portable SSD {i} External") for i in range(20, 39)]
    assert site.run(scraped) == 0
    assert site.active("hdd") == 20


def test_a_blocked_probe_holds(site):
    site.seed(_rows(cpu=40))
    assert site.run(_rows(cpu=10), BLOCKED) == 1
    assert site.active("cpu") == 40
    assert "only 0/10 checks answered" in site.last_run()["error"]


def test_small_normal_churn_asks_nobody(site):
    site.seed(_rows(cpu=100, gpu=4))
    assert site.run(_rows(cpu=80)) == 0
    assert site.active("cpu") == 80 and site.active("gpu") == 0


def test_accept_drop_sweeps_without_asking(site):
    site.seed(_rows(cpu=40, gpu=10))
    assert site.run(_rows(gpu=10), FOR_SALE) == 1
    assert site.run(_rows(gpu=10), "fail", "--accept-drop") == 0
    assert site.active("cpu") == 0


def test_a_held_sweep_fails_twice_in_a_row(site):
    site.seed(_rows(cpu=40, gpu=10))
    assert [site.run(_rows(gpu=10), FOR_SALE) for _ in range(2)] == [1, 1]


# ---- red means something ------------------------------------------------------

def _blocked():
    raise HostBlocked(f"{SOURCE} returned 403 on 3 consecutive fetches")


def test_a_new_block_fails_and_a_repeat_warns(site, capsys):
    site.seed(_rows(cpu=40))
    assert site.run(_rows(cpu=40)) == 0
    assert site.run(_blocked) == 1
    assert site.last_run()["error"].startswith("blocked: HostBlocked: ")
    assert "ANOMALIES DETECTED (1)" in capsys.readouterr().out, "also when nothing at all was scraped"
    assert site.run(_rows(cpu=40)) == 0            # a local refresh in between changes nothing
    assert site.run(_blocked) == 0
    today = site.last_run()["finished_at"][:10]
    assert f"! {SOURCE}: blocked again, rows kept from {today}" in capsys.readouterr().out
    assert site.active("cpu") == 40


def test_an_old_block_is_new_again(site):
    with get_db(run_all.DB_PATH) as db:
        for kind, when in (("parts", "2020-01-01T00:00:00+00:00"), ("prebuilt", None)):
            db.record_scrape_run(SOURCE, kind=kind, started_at="t", finished_at=when, error="blocked: x")
        assert db.known_block(SOURCE) is None
        assert db.known_block(SOURCE, "prebuilt") == ""


def test_nothing_scraped_fails_without_strict_too(site, monkeypatch):
    monkeypatch.setattr(run_all, "SCRAPERS", {"czone": (SOURCE, lambda: [])})
    monkeypatch.setattr(sys, "argv", ["run_all.py", "czone"])
    with pytest.raises(SystemExit) as exc:
        run_all.main()
    assert exc.value.code == 1 and site.last_run()["error"] == "returned 0 products"


# ---- prebuilts ------------------------------------------------------------------

def _pc(i):
    return {"name": f"PC {i}", "price_pkr": 200_000, "url": f"https://redtech.pk/product/pc-{i}",
            "source": "redtech.pk", "scraped_at": "2026-11-20T00:00:00Z", "thumbnail_url": None, "components": None}


@pytest.mark.parametrize("live, flags, code, active", [
    (True, [], 1, 20), (None, [], 1, 20), (False, [], 0, 3), (True, ["--accept-drop"], 0, 3),
])
def test_prebuilts_have_the_same_gate(tmp_path, monkeypatch, capsys, live, flags, code, active):
    (tmp_path / "data").mkdir()
    path = str(tmp_path / "data" / "ppc.db")
    with get_db(path) as db:
        db.upsert_prebuilts([_pc(i) for i in range(20)])

    class Fake:
        def scrape_all(self):
            return [_pc(i) for i in range(3)]

        def still_for_sale(self, url):
            return live

    out_file = tmp_path / "out"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out_file))
    monkeypatch.setattr(run_prebuilts, "SCRAPERS", {"redtech": ("redtech.pk", Fake)})
    monkeypatch.setattr(run_prebuilts, "ROOT", str(tmp_path))
    monkeypatch.setattr(run_prebuilts, "backup_db", lambda *_a, **_k: None)
    monkeypatch.setattr(sys, "argv", ["run_prebuilts", "redtech", "--strict", *flags])
    try:
        run_prebuilts.main()
        got = 0
    except SystemExit as e:
        got = e.code
    with get_db(path) as db:
        assert db.prebuilt_stats()["by_source"]["redtech.pk"] == active
    assert got == code
    assert ("ANOMALIES DETECTED (1)" in capsys.readouterr().out) is bool(code)
    if live is False:
        assert "redtech.pk/prebuilt: 17 of 20 missing, 10/10 checked are gone" in out_file.read_text()
