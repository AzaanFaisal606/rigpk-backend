"""
Run all PPC scrapers and write results to the database.

Usage:
    python run_all.py                      # run all scrapers
    python run_all.py czone                # run only czone
    python run_all.py zah rbt              # run specific scrapers
    python run_all.py --notify             # desktop notification on finish
    python run_all.py --test               # run DB integrity checks after scraping
    python run_all.py --notify --test      # both
    python run_all.py --weekly             # the Friday cron: opens a new trend date
    python run_all.py zah --accept-drop    # sweep zah without checking what disappeared

Available scrapers: czone, zah, amd, rbt, junaid, tech, pakbyte, redtech, techmatched
"""

import io
import os
import subprocess
import sys
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from functools import partial
from pathlib import Path

from db.database import backup_db, get_db
from scrapers import health
from scrapers.base_scraper import HostBlocked, reset_host_state
from scrapers.exceptions import ScrapeIncomplete
from scrapers.czone.scraper import CzoneAllScraper
from scrapers.junaidtech.scraper import JunaidTechScraper
from scrapers.live import check_parts
from scrapers.pakbyte.scraper import PakByteScraper
from scrapers.woo.stores import AmdHouseScraper, RbtScraper, RedTechScraper, TechArcScraper, TechMatchedScraper
from scrapers.zah.html.details import ZAH_DETAILS_PER_RUN, fetch_zah_details
from scrapers.zah.html.scraper import ZahHtmlScraper
# Unused while zah's Store API 403s us; to switch back, point SCRAPERS["zah"] at partial(run_catalog, ZahScraper, "zah").
from scrapers.zah.scraper import ZahScraper  # noqa: F401

# Absolute, not "data/ppc.db": a cron job or CI runner invoking this from
# another directory would otherwise silently create and populate an empty DB
# next to whatever its cwd happened to be.
DB_PATH = str(Path(__file__).resolve().parent / "data" / "ppc.db")

# Seconds for one source's sweep check. The slowest is 40 webx parts: 2 requests
# each, at most 1.6 s apart (128 s), plus slow replies.
PROBE_DEADLINE = 180.0


def run_catalog(scraper_cls, key: str) -> list[dict]:
    """
    One loop for every source: scraper_cls.CATEGORIES is [(slug, category)],
    and scraper.scrape(slug) returns that category's rows. A category that
    fails, however it fails, keeps its partial rows and lets the others run;
    then the source raises once, naming the failed categories, so none of them
    is swept on a partial view. Several slugs can feed one category: one failed
    slug fails it.
    """
    scraper = scraper_cls()
    results: list[dict] = []
    incomplete: list[str] = []
    failed: set[str] = set()
    raises: type[ScrapeIncomplete] = ScrapeIncomplete
    for slug, category in scraper_cls.CATEGORIES:
        print(f"\n  [{key}/{category.upper()}]")
        try:
            products = scraper.scrape(slug)
        except Exception as e:
            what = str(e) if isinstance(e, ScrapeIncomplete) else f"{type(e).__name__}: {e}"
            print(f"    INCOMPLETE: {what}")
            incomplete.append(f"{category}: {what}")
            failed.add(category)
            if isinstance(e, HostBlocked):
                raises = HostBlocked
            products = getattr(e, "partial_results", None) or []
        for p in products:
            p["category"] = category
        results.extend(products)
    if incomplete:
        raise raises(f"{key}: {'; '.join(incomplete)}", partial_results=results, failed_categories=failed)
    return results


SCRAPERS = {
    "czone":       ("czone.com.pk",       partial(run_catalog, CzoneAllScraper, "czone")),
    "zah":         ("zahcomputers.pk",    partial(run_catalog, ZahHtmlScraper, "zah")),
    "amd":         ("amdhouse.pk",        partial(run_catalog, AmdHouseScraper, "amd")),
    "rbt":         ("rbtechngames.com",   partial(run_catalog, RbtScraper, "rbt")),
    "junaid":      ("junaidtech.pk",      partial(run_catalog, JunaidTechScraper, "junaid")),
    "tech":        ("techarc.pk",         partial(run_catalog, TechArcScraper, "tech")),
    "pakbyte":     ("pakbyte.pk",         partial(run_catalog, PakByteScraper, "pakbyte")),
    "redtech":     ("redtech.pk",         partial(run_catalog, RedTechScraper, "redtech")),
    "techmatched": ("techmatched.pk",     partial(run_catalog, TechMatchedScraper, "techmatched")),
}


def run_source(key: str, **_kwargs) -> dict:
    """
    Run one source end to end and report the outcome. No DB access here: every
    worker only fetches and parses, main() does all DB work on the main thread.
    """
    label, fn = SCRAPERS[key]
    print(f"\n{'='*60}")
    print(f"Running: {label}")
    print("="*60)
    return health.attempt(label, fn)


class _PerSourceStdout:
    """
    Routes print() output from N concurrently-running sources into separate
    buffers, keyed by which source is currently running on the calling
    thread. Nine threads writing straight to stdout would interleave lines
    from different retailers mid-scrape and the log would stop reading like
    a coherent run; run_sources() flushes each source's buffer whole, in
    deterministic source order, once every worker has finished.
    """

    def __init__(self, real_stdout):
        self._real = real_stdout
        self._local = threading.local()
        self._buffers: dict[str, io.StringIO] = {}
        self._lock = threading.Lock()

    def start(self, source: str) -> None:
        self._local.source = source
        with self._lock:
            self._buffers[source] = io.StringIO()

    def write(self, s: str) -> None:
        source = getattr(self._local, "source", None)
        if source is None:
            # Nothing running on this thread claimed a source (e.g. the
            # main thread printing while the pool is up) — pass straight
            # through rather than dropping it.
            self._real.write(s)
            return
        with self._lock:
            self._buffers[source].write(s)

    def flush(self) -> None:
        pass  # buffered per-source; nothing to flush until pop()

    def pop(self, source: str) -> str:
        with self._lock:
            buf = self._buffers.pop(source, None)
        return buf.getvalue() if buf else ""


def run_sources(sources: list[str], **kwargs) -> list[dict]:
    """
    Scrape sources concurrently — one worker per host, never two per host.

    Every key in SCRAPERS maps to exactly one host, so one thread per
    requested source IS one thread per host: parallelism can never land two
    concurrent requests on the same retailer. Per-host pacing and the
    circuit breaker live inside BaseScraper.fetch()/_state() and are
    untouched — no retailer sees a request rate any different from a
    sequential run. The work is ~95% sleeping on network I/O, so threads are
    the right tool and the GIL is irrelevant.

    Results come back sorted into `sources` order regardless of completion
    order, so the Discord report and scrape_runs ordering do not depend on
    which host was slowest.
    """
    real_stdout = sys.stdout
    router = _PerSourceStdout(real_stdout)

    def _worker(source: str) -> dict:
        router.start(source)
        return run_source(source, **kwargs)

    results: dict[str, dict] = {}
    sys.stdout = router
    try:
        with ThreadPoolExecutor(max_workers=min(len(sources), 9)) as pool:
            futures = {pool.submit(_worker, s): s for s in sources}
            for fut, source in futures.items():
                try:
                    results[source] = fut.result()
                except Exception as exc:
                    results[source] = {
                        "source": source, "started": datetime.now(timezone.utc).isoformat(),
                        "products": 0, "ok": False, "error": str(exc), "held": None, "results": [],
                    }
    finally:
        sys.stdout = real_stdout

    for s in sources:
        text = router.pop(s)
        if text:
            real_stdout.write(text)

    return [results[s] for s in sources]


def parse_sources(requested: list[str], registry: dict | None = None, accept_drop: bool = False) -> list[str]:
    """
    Resolve CLI/workflow source arguments against the registry.

    Empty input means "every source". An unrecognised name exits non-zero
    rather than silently scraping nothing — a run that scrapes nothing and
    exits 0 is indistinguishable from a successful run, and that result feeds
    the freshness sweep.
    """
    known = list(SCRAPERS if registry is None else registry)
    if not requested:
        if accept_drop:
            raise SystemExit("--accept-drop skips the sweep check: name the sources it applies to.")
        return known
    unknown = [s for s in requested if s not in known]
    if unknown:
        raise SystemExit(
            f"Unknown source(s): {', '.join(unknown)}. Known: {', '.join(known)}"
        )
    return requested


def probe_parts(parts: list[dict], source: str) -> list[bool | None]:
    """health.Probe for parts: the live check, which asks each part's retailer directly."""
    out = []
    for r in check_parts([{"part_id": p["id"], "source": source, "url": p["url"]} for p in parts],
                         deadline=PROBE_DEADLINE):
        if r["status"] == "ok":
            out.append(bool(r["in_stock"] and r["price_pkr"] is not None))
        else:
            out.append(False if r["status"] == "not_found" else None)
    return out


def pin_trend_bucket(db, weekly: bool) -> str | None:
    """
    Pin a non-weekly run's rows to the current trend date.

    A trend point is the UTC date of scraped_at, so a midweek run (manual
    dispatch, heal rerun, local zah refresh) would otherwise open a stray date
    that the next weekly rebuild turns into its own point. Pinned, its rows
    join the current weekly point, and the run's trend rebuild moves that point.
    They are also stamped after the bucket's newest row (SCRAPE_AS_OF_AFTER),
    so the fresher price wins the bucket even when the Friday cron ran later in
    the day than this run. Only --weekly opens a new date. An explicit
    SCRAPE_AS_OF_DATE wins; an empty DB pins nothing. Returns the date in
    effect, or None.
    """
    if weekly or os.getenv("SCRAPE_AS_OF_DATE"):
        return os.getenv("SCRAPE_AS_OF_DATE") or None
    stamp = db.latest_scrape_stamp()
    if not stamp:
        return None
    os.environ["SCRAPE_AS_OF_DATE"] = stamp[:10]
    os.environ["SCRAPE_AS_OF_AFTER"] = stamp
    return stamp[:10]


def main():
    args = sys.argv[1:]
    do_notify = "--notify" in args
    do_test   = "--test"   in args
    do_strict = "--strict" in args   # CI: exit non-zero on any anomaly → self-heal
    weekly    = "--weekly" in args   # the Friday cron: opens a new trend date
    accept_drop = "--accept-drop" in args   # release a held sweep, for the named sources
    args = [a for a in args if a not in ("--notify", "--test", "--strict", "--weekly", "--accept-drop")]

    sources = parse_sources(args, accept_drop=accept_drop)
    to_run = {k: v for k, v in SCRAPERS.items() if k in sources}

    # Before any scraper thread starts: scraped_at_now() reads the env per row.
    with get_db(DB_PATH, allow_remote_migrations=True) as db:
        as_of = pin_trend_bucket(db, weekly)
    if as_of:
        print(f"Trend date: rows stamped {as_of}")

    all_results: list[dict] = []
    # One entry per source attempted, recorded to scrape_runs afterwards. `ok`
    # decides whether the retailer shows a STALE ribbon on the landing page,
    # `held` which of its categories the freshness sweep leaves alone.
    runs: list[dict] = []
    t0 = time.time()
    reset_host_state()

    # One worker thread per requested source (== one per host, see
    # run_sources' docstring). All DB access stays below, on this thread,
    # once every worker has returned — run_source() never touches the DB.
    for r in run_sources(list(to_run.keys())):
        runs.append({k: v for k, v in r.items() if k != "results"})
        all_results.extend(r["results"])

    print(f"\n{'='*60}")
    print(f"Total scraped: {len(all_results)} products in {time.time()-t0:.0f}s")
    counts = Counter(f"{p['source']} / {p['category']}" for p in all_results)
    for k, n in sorted(counts.items()):
        print(f"  {k:40s} {n}")

    backup = backup_db(DB_PATH)
    if backup:
        print(f"\nDB: backup written to {backup}")

    with get_db(DB_PATH, allow_remote_migrations=True) as db:
        # Active counts before this run mutates anything — the "before" side of the
        # report and the sweep gate. Captured pre-upsert so the sweep can't skew them.
        before_active = db.stats()["by_source"]
        before_cat = db.counts_by_source_category()

        inserted = db.upsert_products(all_results)

        # Per-retailer freshness sweep: parts not seen in this run go inactive
        # (hidden from the site) but keep their rows and price history. It goes
        # category by category: one that failed to scrape, or that gate_sweep()
        # found still for sale at the retailer, is held — its unseen parts stay
        # up, marked STALE, for at most SCRAPE_HOLD_DAYS. Any hold fails the run.
        deactivated = 0
        swept_by_source: dict[str, int] = {}
        for r in runs:
            src = r["source"]
            if not accept_drop:
                health.gate_sweep(r, {c: n for (s, c), n in before_cat.items() if s == src},
                                  db.unseen_parts(src), partial(probe_parts, source=src))
            if r.get("blocked"):
                r["known_block"] = db.known_block(src)
            swept, r["expired"], held = db.sweep_parts(src, r["started"], r["held"], health.HOLD_DAYS)
            swept_by_source[src] = swept + r["expired"]
            deactivated += swept_by_source[src]
            if swept:
                print(f"DB: {src} — {swept} parts marked inactive (not seen this run)")
            if r["expired"]:
                print(f"DB: {src} — {r['expired']} held parts marked inactive (hold expired)")
            if held:
                print(f"DB: {src} — {held} unseen parts newly held (STALE)")

        # zah's listing carries no descriptions: fetch a capped batch of product
        # pages for parts that still have no details. Never affects the run's outcome.
        if any(r["source"] == "zahcomputers.pk" and r["ok"] for r in runs):
            try:
                print(f"DB: zah details {fetch_zah_details(db, ZAH_DETAILS_PER_RUN)}")
            except Exception as e:
                print(f"WARNING: zah details pass failed: {type(e).__name__}: {e}")
            db._conn.commit()

        # "After" side, once upsert + all sweeps have landed.
        after_active = db.stats()["by_source"]

        for r in runs:
            src = r["source"]
            db.record_scrape_run(
                src, kind="parts", started_at=r["started"],
                products=r["products"], ok=r["ok"], swept=swept_by_source[src],
                before_active=before_active.get(src, 0),
                after_active=after_active.get(src, 0),
                error=r["error"],
            )

        stale = [r["source"] for r in runs if not r["ok"]]
        if stale:
            print(f"DB: marked stale — {', '.join(stale)}")

        # A trend date opens once a week (--weekly). Any run that wrote prices
        # rebuilds, so a pinned run (local zah refresh, heal rerun) moves this
        # week's point now instead of at next Friday's rebuild.
        trend_rows = db.rebuild_price_trends() if inserted else None
        # The only moment price_log actually changes size. /api/stats reads
        # this stored number instead of counting the table on every request.
        db.refresh_price_log_count()
        s = db.stats()
        print(f"\nDB: {inserted} new price rows written to {DB_PATH}")
        print(f"DB: {deactivated} parts marked inactive this run")
        if trend_rows is None:
            print("DB: price trends not rebuilt (no new prices)")
        else:
            print(f"DB: {trend_rows} price-trend rows computed")
        print(f"DB: {s['total_parts']} total parts, {s['total_price_rows']} total price rows")
        print(f"\nBy category:")
        for cat, n in sorted(s["by_category"].items()):
            print(f"  {cat:15s} {n}")
        print(f"\nBy source:")
        for src, n in sorted(s["by_source"].items()):
            print(f"  {src:30s} {n}")

    failures, warnings = health.evaluate(runs)
    health.report(failures, warnings)

    # Optional: DB integrity checks
    tests_ok = None
    if do_test:
        print(f"\n{'='*60}")
        print("Running DB integrity checks...")
        print("="*60)
        from tests.test_db_integrity import run as run_integrity
        tests_ok = run_integrity()

    # Optional: desktop notification
    if do_notify:
        scrapers_run = len(to_run)
        products_count = len(all_results)
        if tests_ok is None:
            db_status = ""
        elif tests_ok:
            db_status = " | [PASS] DB checks"
        else:
            db_status = " | [FAIL] DB checks — see terminal"
        body = f"{scrapers_run} scrapers | {products_count:,} products | {time.time()-t0:.0f}s{db_status}"
        subprocess.run(
            ["notify-send", "-a", "PPC Scraper", "PPC Scrape Complete", body],
            check=False,
        )

    # --strict (CI): any anomaly fails the job so the self-heal workflow fires.
    # Fresh data was still written above — this only flips the exit code. A run
    # that scraped nothing at all fails without it, too.
    if failures and (do_strict or not all_results):
        print(f"\nexiting non-zero on {len(failures)} anomaly(ies).")
        sys.exit(1)


if __name__ == "__main__":
    main()
