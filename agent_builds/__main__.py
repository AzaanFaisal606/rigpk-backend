"""
Agent builds, step by step. Everything but `publish` and `midweek` is read-only
by construction (agent_builds/source.py), and those two refuse to write outside
GitHub Actions.

    python -m agent_builds menu                      # snapshot + the agent's folder, from production (SELECT only)
    python -m agent_builds menu --db copy.db         # ... from a local SQLite file
    python -m agent_builds menu --parts parts.json   # ... from a saved file
    python -m agent_builds check                     # judge picks.json, rules only
    python -m agent_builds check --live here         # ... plus live stock and price, asked from this machine
    python -m agent_builds midweek --dry-run --live here
    python -m agent_builds publish --picks picks.json [first_try.json]

The agent reads and writes builds_run/agent/ and nothing else.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import date
from pathlib import Path

from agent_builds import brief, checker, facts, live, source
from agent_builds.checker import Build
from agent_builds.tiers import SLOTS, TIERS

RUN_DIR = Path("builds_run")


def _output(**values) -> None:
    """Step outputs for the workflow."""
    if path := os.getenv("GITHUB_OUTPUT"):
        with open(path, "a", encoding="utf-8") as f:
            f.writelines(f"{key}={value}\n" for key, value in values.items())


def _in_actions() -> bool:
    return os.getenv("GITHUB_ACTIONS") == "true"


# ── menu ─────────────────────────────────────────────────────────────────────

def cmd_menu(args) -> int:
    day = args.date or source.utc_today()
    if args.parts:
        snapshot = source.load_file(args.parts, day)
    else:
        db = source.ReadOnlyDatabase(args.db)
        try:
            print(f"reading {db._target} (SELECT only)")
            snapshot = source.take_snapshot(db, day)
        finally:
            db.close()
    folder = Path(args.out)
    built, text = brief.write_folder(snapshot, folder / "agent")
    (folder / "snapshot.json").write_text(json.dumps(snapshot), encoding="utf-8")
    for cat, shelves in built.items():
        rows = [p for shelf in shelves.values() for p in shelf]
        print(f"{cat:12} {len(rows):4} parts on {len(shelves):2} shelves, "
              f"{len({p['source'] for p in rows})} stores, {len({p['specs'].get('brand') for p in rows})} brands")
    count = sum(len(shelf) for shelves in built.values() for shelf in shelves.values())
    print(f"menu: {count} parts, {len(text):,} characters -> {folder / 'agent' / 'menu.md'}")
    for line in source.stale_stores(snapshot):
        print(f"{'::warning::' if _in_actions() else 'WARNING: '}{line}")
    if missing := facts.unscored_models(snapshot["parts"]):
        print(f"no score, so not on the menu: {', '.join(missing)}")
    return 0


# ── check ────────────────────────────────────────────────────────────────────

def load_picks(paths: list[str]) -> dict:
    """The first usable file: a second attempt that broke picks.json must not lose the first one's good builds."""
    why = "no picks file"
    for path in paths:
        try:
            return checker.parse_picks(Path(path).read_text(encoding="utf-8", errors="replace"))
        except OSError:
            why = f"{path} is missing"
        except checker.BadPicks as e:
            why = str(e)
        print(f"unusable picks: {why}")
    raise checker.BadPicks(why)


def _asker(how: str, parts: list[dict]) -> live.Ask:
    return live.ask_here(parts) if how == "here" else live.ask_render()


def print_builds(builds: dict[str, Build]) -> None:
    below: Build | None = None
    for b in builds.values():
        state = "PASS" if b.published else "KEEP" if b.state == "skipped" else "FAIL"
        print(f"\n[{state}] {b.tier.name}  ({b.tier.target})")
        if b.description:
            print(f"  {b.description}")
        for slot in SLOTS:
            if part := b.parts.get(slot):
                was = f" (listed {part['listed_price']:,})" if "listed_price" in part else ""
                result = b.checks.get(slot)
                stock = "" if result is None else {"ok": "  in stock"}.get(result["status"], f"  {result['status']}")
                if result and checker.sold_out(result):
                    stock = "  SOLD OUT"
                print(f"  {slot:12} {part['price']:>9,}  {part['source']:18} {part['id']:>7}  "
                      f"{facts.ascii_name(part['name'])[:72]}{was}{stock}")
        if b.summary:
            s = b.summary
            unit = "AI speed" if b.tier.is_ai else "GPU score"
            print(f"  {'total':12} {b.total:>9,}  {len({p['source'] for p in b.parts.values()})} stores | "
                  f"{s['gpu']} {unit} {s['gpu_score']}, CPU score {s['cpu_score']}, "
                  f"RAM {s['ram_gb']}GB, SSD {s['ssd_gb']}GB")
            if below and below.tier.group == b.tier.group and below.summary and s["gpu_score"] and below.summary["gpu_score"]:
                print(f"  {'step':12} GPU {(s['gpu_score'] / below.summary['gpu_score'] - 1) * 100:+.0f}%, "
                      f"price {(b.total / below.total - 1) * 100:+.0f}% over {below.tier.level}")
            below = b
        for w in b.swaps:
            print(f"  swap {w['slot']}: {w['reason']}: {w['text']}")
        for note in b.notes:
            print(f"  note: {note}")
        for err in b.errors:
            print(f"  ERROR {err}")
    passed = sum(b.published for b in builds.values())
    print(f"\n{passed} of {len(TIERS)} builds pass")


def cmd_check(args) -> int:
    folder = Path(args.dir)
    snapshot = source.load_file(folder / "snapshot.json", source.utc_today())
    picks_paths = args.picks or [str(folder / "agent" / "picks.json")]
    errors_file = folder / "agent" / "errors.md"
    try:
        picks = load_picks(picks_paths)
    except checker.BadPicks as e:
        errors_file.write_text(f"# picks.json can't be used\n\n{e}\n", encoding="utf-8")
        _output(retry="true")
        return 1
    builds = checker.evaluate(picks, snapshot, _asker(args.live, snapshot["parts"]) if args.live else None)
    print_builds(builds)
    for b in picks["bad_listings"]:
        print(f"reported listing {b['id']}: {b['problem']}")
    for n in picks["search_notes"]:
        print(f"searched: {n['question']} -> {n['answer']} ({n['source']})")
    failed = any(b.state == "failed" for b in builds.values())
    if failed:
        errors_file.write_text(brief.errors_text(builds), encoding="utf-8")
        print(f"errors for the second attempt -> {errors_file}")
    else:
        errors_file.unlink(missing_ok=True)
    _output(retry=str(failed).lower())
    return 1 if failed else 0


# ── the two writers ──────────────────────────────────────────────────────────

def cmd_publish(args) -> int:
    if not _in_actions():
        print("publish runs only in GitHub Actions. Use `check` to see what would go live.")
        return 2
    from agent_builds import publish
    from db.database import Database
    from scripts.heal_report import post_discord

    snapshot = {"date": source.utc_today().isoformat(), "parts": [], "updated": {}, "builds": [], "state": {}}
    picks: dict = {"builds": {}, "search_notes": [], "bad_listings": []}
    builds: dict[str, Build] = {}
    try:
        # True: the first run ever creates the table.
        db = Database(allow_remote_migrations=True)
        try:
            snapshot = source.take_snapshot(db, source.utc_today())
            picks = load_picks(args.picks)
            builds = checker.evaluate(picks, snapshot, live.ask_render())
            print_builds(builds)
            count = publish.publish_builds(db, builds, picks, snapshot, publish.now_iso())
        finally:
            db.close()
    except (Exception, SystemExit) as e:
        problem = f"No usable picks: {e}" if isinstance(e, checker.BadPicks) else f"The run failed: {type(e).__name__}"
        post_discord(publish.weekly_embed({}, picks, snapshot, problem))
        if isinstance(e, checker.BadPicks):
            print(problem)
            return 1
        raise
    _output(published=count)
    post_discord(publish.weekly_embed(builds, picks, snapshot))
    return 0


def cmd_midweek(args) -> int:
    write = not args.dry_run
    if write and not _in_actions():
        print("midweek writes only in GitHub Actions. Add --dry-run to look.")
        return 2
    from agent_builds import publish
    from db.database import Database

    db = Database(allow_remote_migrations=False) if write else source.ReadOnlyDatabase(args.db)
    try:
        rows = db.list_agent_builds()
        if not rows:
            print("no builds published yet, nothing to check")
            _output(changed="false")
            return 0
        rows_by_id = db.get_parts_for_items([it["part_id"] for b in rows for it in b["items"]])
        updates, alerts, changed = publish.check_current(rows, _asker(args.live, list(rows_by_id.values())))
        print("\n".join(alerts) or "nothing to report")
        if not write:
            print("dry run: nothing stored, nothing posted")
            return 0
        for u in updates:
            db.store_agent_build_check(**u)
    finally:
        db.close()
    _output(changed=str(changed).lower())
    if alerts:
        from scripts.heal_report import post_discord
        post_discord(publish.midweek_embed(alerts))
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m agent_builds", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    m = sub.add_parser("menu")
    where = m.add_mutually_exclusive_group()
    where.add_argument("--db", help="local SQLite file, opened read-only (default: TURSO_DATABASE_URL, else data/ppc.db)")
    where.add_argument("--parts", help="JSON file: a snapshot.json or a list of part rows")
    m.add_argument("--out", default=str(RUN_DIR))
    m.add_argument("--date", type=date.fromisoformat, help="decides the weekly wildcards (default: today, UTC)")
    c = sub.add_parser("check")
    c.add_argument("--dir", default=str(RUN_DIR), help="folder written by `menu`")
    c.add_argument("--picks", nargs="+", help="picks files, first usable one wins (default: <dir>/agent/picks.json)")
    c.add_argument("--live", choices=("here", "render"))
    p = sub.add_parser("publish")
    p.add_argument("--picks", nargs="+", required=True)
    w = sub.add_parser("midweek")
    w.add_argument("--dry-run", action="store_true")
    w.add_argument("--db", help="with --dry-run: a local SQLite file")
    w.add_argument("--live", choices=("here", "render"), default="render")
    args = ap.parse_args(argv)
    return {"menu": cmd_menu, "check": cmd_check, "publish": cmd_publish, "midweek": cmd_midweek}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
