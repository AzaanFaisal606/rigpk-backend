"""
Run verdicts, shared by run_all.py (parts) and run_prebuilts.py.

    attempt()     run one source, describe what happened
    gate_sweep()  before the sweep: is what this run didn't see really gone?
    evaluate()    (failures, warnings) for the whole run
    report()      print both, export the warnings

A category that failed to scrape is never swept, so the dangerous case is one
that looks fine but saw too little (a renamed slug, a short listing). Judging it
by size alone can't work: real sell-outs, URL renames and wrong sweeps overlap.
So a category that lost a lot is checked against the retailer itself. Replaying
the live answers: wrong sweeps 49 of 50 parts still for sale, normal ones 3 of 56.

A category that failed, or that the retailer still sells, is held: the parts it
missed stay up, marked STALE, until a run sees them or SCRAPE_HOLD_DAYS pass
(db.sweep_parts). The source's other categories sweep as usual.

Two severities, because a red run starts a paid self-heal session:
    failure  a source run failed, or its sweep was held.
    warning  a big drop the retailer confirmed; a source that is blocked again
             and kept its rows; held parts delisted because their hold ran out.

Tunable by env:
    SCRAPE_GONE_MIN     parts a category must lose before it is checked (5)
    SCRAPE_GONE_SHARE   share of its active parts it must lose, too (0.25)
    SCRAPE_HOLD_SHARE   share of the answers "still for sale" that holds a category (0.50)
    SCRAPE_HOLD_DAYS    days a held part stays up unseen (6, not 7: two Friday crons
                        can be under 7 days apart)
    SCRAPE_PROBE_CAT    parts checked per category, at most (10)
    SCRAPE_PROBE_SOURCE parts checked per source, at most (40)
"""

import os
from datetime import datetime, timezone
from typing import Callable

from db.database import routed_categories
from scrapers.base_scraper import HostBlocked, host_blocked

GONE_MIN = int(os.getenv("SCRAPE_GONE_MIN", "5"))
GONE_SHARE = float(os.getenv("SCRAPE_GONE_SHARE", "0.25"))
HOLD_SHARE = float(os.getenv("SCRAPE_HOLD_SHARE", "0.50"))
HOLD_DAYS = float(os.getenv("SCRAPE_HOLD_DAYS", "6"))
PROBE_CAT = int(os.getenv("SCRAPE_PROBE_CAT", "10"))
PROBE_SOURCE = int(os.getenv("SCRAPE_PROBE_SOURCE", "40"))

# Probe: parts -> per part True (still for sale), False (gone or sold out),
# None (couldn't tell), in order.
Probe = Callable[[list[dict]], list]


def attempt(source: str, fn: Callable[[], list[dict]]) -> dict:
    """
    Run one source's scrape and describe the outcome. No DB access here: parts
    sources run in worker threads, and sqlite3 connections can't be shared
    across threads.

    `held` is the categories whose unseen parts the sweep must keep: none after
    a clean run, the failed ones after a partial one, None (all of them) when
    nothing came back or the failure names no category.
    """
    started = datetime.now(timezone.utc).isoformat()
    results: list[dict] = []
    error: str | None = None
    blocked = False
    held: set[str] | None = set()
    try:
        results = fn()
        print(f"\n  => {len(results)} products from {source}")
    except Exception as e:
        # A ScrapeIncomplete carries what it saw: fresh prices are worth keeping.
        results = getattr(e, "partial_results", None) or []
        error = f"{type(e).__name__}: {e}"
        blocked = isinstance(e, HostBlocked)
        held = getattr(e, "failed_categories", None)
        print(f"  INCOMPLETE: {error} — keeping {len(results)} product(s) collected before the fault")

    # This source's own host, not a diff of every blocked host: sources run in
    # parallel, and another one tripping in the same window isn't our block.
    if blocked or host_blocked(source) or host_blocked(f"www.{source}"):
        blocked = True
        if error is None:           # blocked, and no category says where
            held = None
        error = f"blocked: {error or 'host blocked mid-run'}"
        print(f"  BLOCKED: {source} stopped responding")
    if not results and error is None:
        error = "returned 0 products"
        print(f"  WARNING: 0 products from {source} — scraper may have failed silently")

    # On a host that cut us off, "delisted" and "never reached" look the same.
    held = routed_categories(held) if results and held is not None else None
    if error:
        what = "everything" if held is None else ", ".join(sorted(held))
        print(f"  SKIP sweep for {source} ({what}) — keeping existing rows (marked stale)")
    return {"source": source, "started": started, "products": len(results), "ok": error is None,
            "error": error, "blocked": blocked, "held": held, "results": results}


def sweep_hold(source: str, before: dict[str, int], unseen: list[dict],
               probe: Probe) -> tuple[dict[str, str], list[str]]:
    """
    ({category to hold: why}, warnings for confirmed drops).

    `before` is active parts per category before the run, `unseen` what the
    sweep would delist (db.unseen_parts). No suspect category, no network.
    """
    gone: dict[str, list[dict]] = {}
    for p in unseen:
        if not p["rejected"]:
            gone.setdefault(p["category"], []).append(p)
    suspects = {c: ps for c, ps in sorted(gone.items())
                if len(ps) >= GONE_MIN and len(ps) >= GONE_SHARE * before.get(c, 0)}
    if not suspects:
        return {}, []

    per_cat = max(1, min(PROBE_CAT, PROBE_SOURCE // len(suspects)))
    samples = {}
    for cat, ps in suspects.items():
        n = min(per_cat, len(ps))
        samples[cat] = [ps[i * len(ps) // n] for i in range(n)]      # spread evenly
    flat = [p for ps in samples.values() for p in ps]
    try:
        answer = {p["id"]: a for p, a in zip(flat, probe(flat))}
    except Exception as e:
        print(f"  sweep check for {source} failed: {type(e).__name__}: {e}")
        answer = {}

    held: dict[str, str] = {}
    confirmed: list[str] = []
    for cat, ps in suspects.items():
        got = [a for p in samples[cat] if (a := answer.get(p["id"])) is not None]
        lost = f"{len(ps)} of {before.get(cat, len(ps))} missing"
        if len(got) * 2 < len(samples[cat]):
            held[cat] = f"{lost}, only {len(got)}/{len(samples[cat])} checks answered"
        elif sum(got) >= HOLD_SHARE * len(got):
            held[cat] = f"{lost}, {sum(got)}/{len(got)} checked still for sale"
        else:
            confirmed.append(f"{source}/{cat}: {lost}, {len(got) - sum(got)}/{len(got)} checked are gone")
    return held, confirmed


def gate_sweep(run: dict, before: dict[str, int], unseen: list[dict], probe: Probe) -> None:
    """
    Check the categories this run did read, and hold the ones sweep_hold() names.
    A category that failed to scrape is held already: nothing to ask about it.
    """
    if run["held"] is None:
        return
    unseen = [p for p in unseen if p["category"] not in run["held"]]
    held, run["confirmed"] = sweep_hold(run["source"], before, unseen, probe)
    if held:
        why = "sweep held: " + "; ".join(f"{cat}: {w}" for cat, w in held.items())
        run["ok"], run["sweep_held"] = False, True
        run["held"] = routed_categories(run["held"] | set(held))
        run["error"] = f"{run['error']}; {why}" if run["error"] else why
        print(f"DB: {run['source']} — {why}")


def evaluate(runs: list[dict]) -> tuple[list[str], list[str]]:
    """(failures, warnings). Only failures turn --strict red."""
    failures, warnings = [], []
    for r in runs:
        # known_block (db.known_block): None unless it was blocked lately, too.
        kept = r.get("known_block")
        if not r["ok"] and (kept is None or r.get("sweep_held")):
            failures.append(f"{r['source']}: run failed — {r['error'] or 'unknown error'}")
        elif not r["ok"]:
            warnings.append(f"{r['source']}: blocked again, rows kept from {kept or 'an unknown date'}")
        warnings += r.get("confirmed", [])
        # A warning: code can't fix a block, and red starts a paid heal session.
        if r.get("expired"):
            warnings.append(f"{r['source']}: hold expired, {r['expired']} parts delisted")
    return failures, warnings


def report(failures: list[str], warnings: list[str]) -> None:
    """Self-heal parses the ANOMALIES block: every failing exit must print it."""
    if failures:
        print(f"\n{'='*60}")
        print(f"ANOMALIES DETECTED ({len(failures)}) — scrape needs a look:")
        print("="*60)
        for a in failures:
            print(f"  ✗ {a}")
    else:
        print("\nHealth check: no anomalies.")
    if not warnings:
        return
    print(f"\nWARNINGS ({len(warnings)}) — worth a look, not a failure:")
    for w in warnings:
        print(f"  ! {w}")
    # For the notify job (scrape.yml: steps.scrape.outputs.warnings). A no-op
    # outside Actions.
    if out := os.getenv("GITHUB_OUTPUT"):
        with open(out, "a") as f:
            f.write("warnings<<__RIGPK_WARNINGS__\n" + "\n".join(warnings) + "\n__RIGPK_WARNINGS__\n")
