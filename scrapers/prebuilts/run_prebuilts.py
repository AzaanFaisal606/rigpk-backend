"""
Run all prebuilt scrapers and write results to DB.

Usage:
    python -m scrapers.prebuilts.run_prebuilts            # all sources
    python -m scrapers.prebuilts.run_prebuilts zestro     # single source
    python -m scrapers.prebuilts.run_prebuilts redtech techmatched
    python -m scrapers.prebuilts.run_prebuilts zestro --accept-drop   # sweep without the check
"""

import sys
import os

ROOT = os.path.normpath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, ROOT)

from run_all import parse_sources
from scrapers import health
from scrapers.base_scraper import reset_host_state
from scrapers.prebuilts.zestro.scraper import ZestroScraper, SOURCE as ZESTRO_SOURCE
from scrapers.prebuilts.redtech.scraper import RedTechScraper, SOURCE as REDTECH_SOURCE
from scrapers.prebuilts.techmatched.scraper import TechMatchedScraper, SOURCE as TM_SOURCE
from db.database import backup_db, get_db

SCRAPERS = {
    "zestro":      (ZESTRO_SOURCE,  ZestroScraper),
    "redtech":     (REDTECH_SOURCE, RedTechScraper),
    "techmatched": (TM_SOURCE,      TechMatchedScraper),
}


def main():
    argv = sys.argv[1:]
    do_strict = "--strict" in argv   # CI: exit non-zero on any anomaly → self-heal
    accept_drop = "--accept-drop" in argv
    targets = parse_sources([a.lower() for a in argv if a not in ("--strict", "--accept-drop")],
                            SCRAPERS, accept_drop)

    db_path = os.path.join(ROOT, "data", "ppc.db")
    total_written = 0
    runs: list[dict] = []

    backup = backup_db(db_path)
    if backup:
        print(f"DB: backup written to {backup}")

    reset_host_state()

    for name in targets:
        source, cls = SCRAPERS[name]
        print(f"\n=== {name.upper()} ===")
        scraper = cls()
        r = health.attempt(source, scraper.scrape_all)
        results = r.pop("results")
        runs.append(r)

        with get_db(db_path, allow_remote_migrations=True) as db:
            # Active count for this source before/after — the scrape report's
            # before → after columns. before captured pre-upsert.
            before_n = db.prebuilt_stats()["by_source"].get(source, 0)
            if results:
                n = db.upsert_prebuilts(results)
                total_written += n
                print(f"  => {n} rows written to DB")
            if not accept_drop:
                health.gate_sweep(r, {"prebuilt": before_n}, db.unseen_prebuilts(source),
                                  lambda parts: [scraper.still_for_sale(p["url"]) for p in parts])
            if r["blocked"]:
                r["known_block"] = db.known_block(source, "prebuilt")
            swept, r["expired"], held = db.sweep_prebuilts(source, r["started"], r["held"], health.HOLD_DAYS)
            if swept:
                print(f"  => {source}: {swept} prebuilts marked inactive")
            if r["expired"]:
                print(f"  => {source}: {r['expired']} held prebuilts marked inactive (hold expired)")
            if held:
                print(f"  => {source}: {held} unseen prebuilts newly held (STALE)")
            after_n = db.prebuilt_stats()["by_source"].get(source, 0)
            db.record_scrape_run(
                source, kind="prebuilt", started_at=r["started"],
                products=r["products"], ok=r["ok"], swept=swept + r["expired"],
                before_active=before_n, after_active=after_n, error=r["error"],
            )

    with get_db(db_path, allow_remote_migrations=True) as db:
        stats = db.prebuilt_stats()

    total_scraped = sum(r["products"] for r in runs)
    print(f"\n=== DONE ===")
    print(f"Total scraped:  {total_scraped}")
    print(f"DB rows written: {total_written}")
    print(f"DB prebuilt total: {stats['total']}")
    for source, count in stats["by_source"].items():
        print(f"  {source:30s} {count}")

    failures, warnings = health.evaluate(runs)
    health.report(failures, warnings)
    if failures and (do_strict or not total_scraped):
        print(f"\nexiting non-zero on {len(failures)} anomaly(ies).")
        sys.exit(1)


if __name__ == "__main__":
    main()
