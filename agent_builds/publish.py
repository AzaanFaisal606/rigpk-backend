"""
The two writers: the weekly publish and the midweek check. Both store results
in the builds' own rows only, never in `parts` or `price_log`.

Midweek, a price alert is measured from `alert_total`: the total when the build
was published, moved to the new total each time an alert goes out. So one jump
is reported once, and a slow drift is still reported when it adds up to 5%. A
sold-out part is reported when it becomes sold out, not again while it stays so.
"""
from __future__ import annotations

from datetime import datetime, timezone

from agent_builds import facts
from agent_builds.checker import Build, gpu_models, sold_out
from agent_builds.live import GOOD, Ask
from agent_builds.source import stale_stores
from agent_builds.tiers import BY_KEY, SLOTS, TIERS
from backend.live_check import merge_check
from db.database import Database

ALERT_MOVE = 0.05
MAX_SAVED_NOTES = 40

GREEN, ORANGE, RED = 0x2ECC71, 0xE67E22, 0xE74C3C


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


# ── weekly ───────────────────────────────────────────────────────────────────

def _items(b: Build, rows: dict[int, dict]) -> list[dict]:
    """Same shape as a saved build's items. The stored name and URL come from `parts`, not the picks."""
    out = []
    for slot in SLOTS:
        row, check = rows[b.ids[slot]], b.checks.get(slot)
        out.append({
            "slot": slot, "qty": 1, "part_id": row["id"], "source": row["source"], "url": row["url"],
            "name": row["name"], "category": row["category"], "thumbnail_url": row["thumbnail_url"],
            "price_at_save": b.parts[slot]["price"], "check": merge_check(None, check) if check else None})
    return out


def publish_builds(db: Database, builds: dict[str, Build], picks: dict, snapshot: dict, at: str) -> int:
    """Store the builds that passed and what next week needs. Tiers that failed keep their row. Returns how many."""
    new = [b for b in builds.values() if b.published]
    rows = db.get_parts_for_items([i for b in new for i in b.ids.values()])
    if new:
        db.publish_agent_builds([{
            "tier": b.tier.key, "description": b.description, "items": _items(b, rows), "swaps": b.swaps,
            "summary": b.summary, "total_pkr": b.total,
            "last_checked_at": at if any(c["status"] in GOOD for c in b.checks.values()) else None,
        } for b in new], at)
    asked = [{**n, "date": at[:10]} for n in picks["search_notes"]]
    known = {n["question"].lower() for n in asked}
    kept = [n for n in snapshot["state"].get("notes") or [] if n["question"].lower() not in known]
    db.save_agent_builds_state({"notes": (kept + asked)[-MAX_SAVED_NOTES:], "gpu_models": gpu_models(snapshot["parts"])})
    return len(new)


def warnings(snapshot: dict) -> list[str]:
    out = [f"{line}. Builds may use old prices" for line in stale_stores(snapshot)]
    if missing := facts.unscored_models(snapshot["parts"]):
        out.append(f"In stock but without a score, so never picked: {', '.join(missing)}")
    return out


def bad_listing_lines(picks: dict, snapshot: dict) -> list[str]:
    parts = {p["id"]: p for p in snapshot["parts"]}
    return [f"#{b['id']} {parts[b['id']]['source']} {facts.ascii_name(parts[b['id']]['name'])[:80]}: {b['problem']}"
            for b in picks["bad_listings"] if b["id"] in parts]


def _embed(title: str, lines: list[str], color: int, fields: dict[str, list[str]] | None = None) -> dict:
    from scripts.heal_report import clean

    def fit(rows: list[str], limit: int) -> str:
        text = ""
        for n, row in enumerate(rows):
            row = clean(row, 400).replace("\n", " ") + "\n"
            if len(text) + len(row) > limit - 20:
                return text + f"and {len(rows) - n} more"
            text += row
        return text.rstrip()

    return {"title": title, "description": fit(lines, 3500), "color": color, "timestamp": now_iso(),
            "fields": [{"name": name, "value": fit(rows, 800), "inline": False}
                       for name, rows in (fields or {}).items() if rows],
            "footer": {"text": "RigPK price bot"}}


def weekly_embed(builds: dict[str, Build], picks: dict, snapshot: dict, problem: str = "") -> dict:
    lines = [f"**{problem}** Nothing was changed."] if problem else []
    unchecked = 0
    for b in builds.values():
        if b.published:
            swapped = f", swapped {', '.join(w['slot'] for w in b.swaps)}" if b.swaps else ""
            lines.append(f"✅ {b.tier.name}: {b.summary['gpu']}, {b.summary['cpu']}, Rs {b.total:,}{swapped}")
            unchecked += not any(c["status"] in GOOD for c in b.checks.values())
        else:
            left = "last week's build stays" if b.kept else "no build yet"
            why = "; ".join(b.errors[:2]) or "; ".join(b.notes[:1])
            lines.append(f"{'⏸️' if b.state == 'skipped' else '❌'} {b.tier.name}: {left}. {why}")
    n = sum(b.published for b in builds.values())
    warn = warnings(snapshot)
    if unchecked:
        warn.insert(0, f"{unchecked} build(s) went live without any store answering the live check")
    return _embed(f"RigPK builds: {n} of {len(TIERS)} published", lines,
                  RED if problem or not n else GREEN if n == len(TIERS) and not warn else ORANGE,
                  {"Warnings": [f"⚠️ {w}" for w in warn], "Listings that look wrong": bad_listing_lines(picks, snapshot)})


# ── midweek ──────────────────────────────────────────────────────────────────

def check_current(rows: list[dict], ask: Ask) -> tuple[list[dict], list[str], bool]:
    """
    ([what to store, per build], alert lines, did anything the site shows change).
    Only a store's answer counts: "couldn't check" keeps the last good result.
    """
    updates, alerts, changed = [], [], False
    for row in sorted(rows, key=lambda r: list(BY_KEY).index(r["tier"]) if r["tier"] in BY_KEY else 99):
        results = ask([it["part_id"] for it in row["items"]])
        items = [{**it, "check": merge_check(it.get("check"), results[it["part_id"]])} for it in row["items"]]
        gone = [it for it in items if sold_out(it["check"])]
        newly = [it for it, before in zip(items, row["items"]) if sold_out(it["check"]) and not sold_out(before.get("check"))]
        total = sum(it["check"]["price_pkr"] or it["price_at_save"] for it in items)
        name = BY_KEY[row["tier"]].name if row["tier"] in BY_KEY else row["tier"]
        for it in newly:
            alerts.append(f"🛑 {name}: {it['slot']} sold out at {it['source']}, {facts.ascii_name(it['name'])[:80]}")
        move = total / row["alert_total"] - 1
        moved = abs(move) >= ALERT_MOVE
        if moved:
            alerts.append(f"{'📈' if move > 0 else '📉'} {name}: Rs {row['alert_total']:,} to Rs {total:,} ({move * 100:+.0f}%)")
        answered = any(r["status"] in GOOD for r in results.values())
        status = "sold_out" if gone else "ok"
        changed |= status != row["status"] or total != row["checked_total"] or bool(newly) or any(
            sold_out(before.get("check")) != sold_out(it["check"]) for it, before in zip(items, row["items"]))
        updates.append({"build_id": row["id"], "items": items, "status": status, "checked_total": total,
                        "alert_total": total if moved else row["alert_total"],
                        "last_checked_at": now_iso() if answered else row["last_checked_at"]})
        print(f"{name}: Rs {total:,}, {status}"
              + "".join(f", {it['slot']} couldn't be checked" for it in items if it["check"]["status"] not in GOOD))
    return updates, alerts, changed


def midweek_embed(alerts: list[str]) -> dict:
    return _embed("RigPK builds: midweek check", alerts, ORANGE)
