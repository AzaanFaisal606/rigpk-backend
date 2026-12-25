"""
The build rules. Plain maths on the picks and the parts we track: no network,
no database. The picks are untrusted, so everything about them is re-derived
here: names, prices, scores and totals never come from the picks file.

evaluate() judges all 12 tiers in this order:

1. Each build on its own: parts exist, fit together, clear the floors.
2. Live stock and price, for the builds that got that far (`ask`, optional).
3. The steps between neighbouring tiers of a group.

When a tier fails, last week's build stays on the site beside this week's
others, so the steps are checked on what will really be shown. For each group
we publish the largest set of new builds in which every new build steps up
properly from whatever ends up next to it, new or kept. Ties go to the set with
the lower tiers. Two kept builds are not compared with each other: their prices
drifted by themselves and refusing them would only leave a gap.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from itertools import combinations
from typing import Callable

from agent_builds import facts
from agent_builds.menu import is_clean
from agent_builds.tiers import (BY_KEY, GPU_SCORE, GROUPS, MAX_OPTIONAL_SWAPS, MAX_STORES, MIN_AI_STEP, MIN_GPU_STEP,
                                MIN_PRICE_STEP, SLOTS, TIERS, Tier, in_group, ssd_label)

REASONS = ("gone", "cheaper", "better", "price_jump", "rule_broken", "rethink")
OPTIONAL_REASONS = ("cheaper", "better", "price_jump")

DESCRIPTION_MAX = 160
SWAP_TEXT_MAX = 140
REASON_MAX = 300
NOTE_MAX = 300
MAX_NOTES = 10              # per run, like the search limit
MAX_BAD_LISTINGS = 20
MAX_PICKS_BYTES = 200_000

COULD_NOT_CHECK = ("blocked", "error", "unsupported")


class BadPicks(ValueError):
    """The picks file as a whole is unusable."""


@dataclass
class Build:
    tier: Tier
    state: str = "failed"                   # new | skipped | failed
    ids: dict[str, int] = field(default_factory=dict)
    parts: dict[str, dict] = field(default_factory=dict)        # slot -> part, price live when known
    checks: dict[str, dict] = field(default_factory=dict)       # slot -> live result
    description: str = ""
    swaps: list[dict] = field(default_factory=list)
    summary: dict = field(default_factory=dict)
    total: int = 0
    errors: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)              # worth a human's look, not a failure
    kept: dict | None = None                # last week's row, when that stays on the site
    published: bool = False                 # goes live as a new build


# ── text that gets published ─────────────────────────────────────────────────

_LINK = re.compile(r"https?:|www\.|\b[a-z0-9-]+\.(?:com|pk|net|org|io|co|gg|me|shop|store)\b", re.I)


def text_error(value, what: str, limit: int, *, links_ok: bool = False) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return f"{what} is missing"
    if len(value) > limit:
        return f"{what} is {len(value)} characters, the limit is {limit}"
    if not value.isprintable():
        return f"{what} must be one line of plain text"
    if re.search(r"[<>`]|\]\(|\*\*", value):
        return f"{what} must be plain text, no HTML or markdown"
    if not links_ok and _LINK.search(value):
        return f"{what} must not contain a link or a site name"
    return None


def _description_error(value) -> str | None:
    if err := text_error(value, "description", DESCRIPTION_MAX):
        return err
    # The site makes no fps promise without benchmarks, and prices move under a fixed text.
    if re.search(r"\bfps\b|frames per second", value, re.I):
        return "description must not mention fps"
    if re.search(r"\b(?:rs\.?|pkr|rupees)\b", value, re.I):
        return "description must not mention a price"
    return None


# ── reading the picks ────────────────────────────────────────────────────────

def parse_picks(raw: str) -> dict:
    """{"builds": {...}, "search_notes": [...], "bad_listings": [...]} or BadPicks."""
    if len(raw) > MAX_PICKS_BYTES:
        raise BadPicks("picks.json is too large")
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError) as e:
        raise BadPicks(f"picks.json is not valid JSON: {e}") from None
    if not isinstance(data, dict) or not isinstance(data.get("builds"), dict):
        raise BadPicks('picks.json must be an object with a "builds" object')
    unknown = sorted(str(key)[:40] for key in data["builds"] if key not in BY_KEY)
    if unknown:
        raise BadPicks(f"unknown build key(s): {', '.join(unknown)}. Use: {', '.join(BY_KEY)}")
    return {"builds": data["builds"], "search_notes": _notes(data.get("search_notes")),
            "bad_listings": _bad_listings(data.get("bad_listings"))}


def _notes(raw) -> list[dict]:
    """Unusable ones are dropped, not errors: a note never decides a build."""
    out = []
    for n in raw if isinstance(raw, list) else []:
        if not isinstance(n, dict):
            continue
        note = {key: " ".join(facts.ascii_name(str(n.get(key) or "")).split())[:NOTE_MAX]
                for key in ("question", "answer", "source", "changed")}
        if note["question"] and note["answer"]:
            out.append(note)
    return out[:MAX_NOTES]


def _bad_listings(raw) -> list[dict]:
    out = []
    for b in raw if isinstance(raw, list) else []:
        if isinstance(b, dict) and type(b.get("id")) is int and b.get("problem"):
            out.append({"id": b["id"], "problem": facts.ascii_name(str(b["problem"]))[:NOTE_MAX]})
    return out[:MAX_BAD_LISTINGS]


# ── one build ────────────────────────────────────────────────────────────────

def _find_parts(ids, parts: dict[int, dict], errors: list[str]) -> dict[str, dict]:
    """The picked parts, or as many as could be found, with an error for each problem."""
    if not isinstance(ids, dict):
        errors.append(f'"parts" must be an object with one id for each of: {", ".join(SLOTS)}')
        return {}
    for slot in ids:
        if slot not in SLOTS:
            errors.append(f"unknown slot {str(slot)[:40]!r}. Slots: {', '.join(SLOTS)}")
    found = {}
    for slot in SLOTS:
        pid = ids.get(slot)
        if pid is None:
            errors.append(f"{slot}: no part picked" + (
                ". Every build needs a cooler: listings don't say reliably whether a CPU comes with one"
                if slot == "cooling" else ""))
        elif type(pid) is not int:
            errors.append(f"{slot}: the id must be one whole number")
        elif pid not in parts:
            errors.append(f"{slot}: id {pid} is not an active, priced part. Take an id from the menu or the full list")
        elif parts[pid]["category"] != slot:
            errors.append(f"{slot}: id {pid} is a {parts[pid]['category']}, not a {slot}")
        elif not is_clean(parts[pid]):
            errors.append(f"{slot}: id {pid} is used, or one listing for several sizes. Pick a new, single product")
        else:
            found[slot] = parts[pid]
    return found


def summarize(tier: Tier, p: dict[str, dict]) -> dict | None:
    """What the tiers are compared on. None if a spec behind it is missing."""
    gpu, cpu = facts.gpu(p["gpu"]), facts.cpu(p["cpu"])
    ram, ssd = facts.ram(p["ram"]), facts.ssd(p["ssd"])
    if not (gpu and cpu and ram and ssd):
        return None
    return {"gpu": f"{gpu['model']} {gpu['vram']}GB", "cpu": cpu["model"], "vram": gpu["vram"],
            "gpu_score": gpu[GPU_SCORE[tier.group]],
            "cpu_score": cpu["multi"] if tier.is_ai else facts.cpu_gaming(cpu, facts.board_ddr(p["motherboard"])),
            "ram_gb": ram[1], "ssd_gb": ssd[0]}


def psu_needed(gpu: dict, cpu: dict) -> int:
    """Watts: the card maker's minimum, or everything at full load plus 30%, whichever is more."""
    return max(gpu["min_psu"] or 0, -(-(gpu["watts"] + cpu["watts"] + 75) * 13 // 10))


def _fit_errors(p: dict[str, dict]) -> list[str]:
    """Do the parts work together? Only for parts that were found; unreadable specs are errors too."""
    errors = []
    gpu = facts.gpu(p["gpu"]) if "gpu" in p else None
    cpu = facts.cpu(p["cpu"]) if "cpu" in p else None
    if "gpu" in p and not gpu:
        errors.append(f"gpu: no performance score for {p['gpu']['specs'].get('model') or 'this card'}. "
                      "Pick a card from the menu")
    if "cpu" in p and not cpu:
        errors.append(f"cpu: no performance score for {p['cpu']['specs'].get('model') or 'this CPU'}. "
                      "Pick a CPU from the menu")
    if "motherboard" in p:
        board = p["motherboard"]
        socket, ddr = board["specs"].get("socket"), facts.board_ddr(board)
        if not socket:
            errors.append("motherboard: the listing doesn't show its socket. Pick a board from the menu")
        elif cpu and socket != cpu["socket"]:
            errors.append(f"motherboard: socket {socket}, but {cpu['model']} needs {cpu['socket']}")
        if not ddr:
            errors.append("motherboard: the listing doesn't say DDR4 or DDR5. Pick a board from the menu")
        elif "ram" in p and (ram := facts.ram(p["ram"])) and ram[0] != ddr:
            errors.append(f"ram: {ram[0]}, but the board takes {ddr}")
        if "case" in p:
            order = ("Mini-ITX", "Micro-ATX", "ATX")
            size, room = facts.board_size(board), facts.case_size(p["case"])
            if size in order and room and order.index(size) > order.index(room):
                errors.append(f"case: takes boards up to {room}, but the board is {size}")
    if "ram" in p and not facts.ram(p["ram"]):
        errors.append("ram: the listing doesn't show its DDR type and size")
    if "ssd" in p and not facts.ssd(p["ssd"]):
        errors.append("ssd: the listing doesn't show its size")
    if "cooling" in p and not facts.cooler(p["cooling"]):
        errors.append("cooling: this doesn't look like a CPU cooler (a fan or accessory?)")
    if "psu" in p:
        psu = facts.psu(p["psu"])
        if not psu:
            errors.append("psu: the listing doesn't show both its wattage and an efficiency rating")
        elif gpu and cpu and psu[0] < (need := psu_needed(gpu, cpu)):
            errors.append(f"psu: {psu[0]}W is too small, {gpu['model']} with {cpu['model']} needs at least {need}W")
    return errors


def _floor_errors(tier: Tier, s: dict) -> list[str]:
    errors = []

    def floor(slot, what, have, need, unit=""):
        if have is None:
            errors.append(f"{slot}: {s[slot]} has no {what}, so it can't go in this build")
        elif have < need:
            errors.append(f"{slot}: {what} {have:g}{unit} is below this build's floor of {need:g}{unit}")

    floor("gpu", "AI speed" if tier.is_ai else f"{tier.group} score", s["gpu_score"], tier.gpu)
    floor("gpu", "VRAM", s["vram"], tier.vram, "GB")
    floor("cpu", "multi-core score" if tier.is_ai else "gaming score", s["cpu_score"], tier.cpu)
    if s["ram_gb"] < tier.ram:
        errors.append(f"ram: {s['ram_gb']}GB is below this build's floor of {tier.ram}GB")
    if s["ssd_gb"] < tier.ssd:
        errors.append(f"ssd: {ssd_label(s['ssd_gb'])} is below this build's floor of {ssd_label(tier.ssd)}")
    return errors


def own_errors(tier: Tier, ids, parts: dict[int, dict]) -> tuple[dict[str, dict], dict | None, list[str]]:
    """(parts by slot, summary, errors) for one build judged on its own, without live data."""
    errors: list[str] = []
    found = _find_parts(ids, parts, errors)
    errors += _fit_errors(found)
    stores = {p["source"] for p in found.values()}
    if len(stores) > MAX_STORES:
        errors.append(f"parts come from {len(stores)} stores ({', '.join(sorted(stores))}), the limit is {MAX_STORES}")
    summary = summarize(tier, found) if len(found) == len(SLOTS) else None
    if summary:
        errors += _floor_errors(tier, summary)
    return found, summary, errors


# ── swaps against last week's build ──────────────────────────────────────────

def rethink_reason(snapshot: dict) -> str:
    """Why every build may be redone from scratch this week, or ''."""
    if not snapshot["builds"]:
        return ""
    if not any(b["published_at"][:7] == snapshot["date"][:7] for b in snapshot["builds"]):
        return "first run of the month"
    seen = snapshot["state"].get("gpu_models")
    if isinstance(seen, list) and (new := sorted(set(gpu_models(snapshot["parts"])) - set(seen))):
        return f"new GPU in stock: {', '.join(new)}"
    return ""


def gpu_models(parts: list[dict]) -> list[str]:
    return sorted({row["model"] for p in parts if p["category"] == "gpu" and is_clean(p) and (row := facts.gpu(p))})


def sold_out(check: dict | None) -> bool:
    """A live result that says the part can't be bought. "Couldn't check" says nothing."""
    return bool(check) and (check.get("status") == "not_found" or check.get("in_stock") is False)


def broken_rules(snapshot: dict) -> dict[str, list[str]]:
    """{tier: which rules last week's build no longer passes}, parts that are gone aside."""
    parts = {p["id"]: p for p in snapshot["parts"]}
    out: dict[str, list[str]] = {}
    old = {b["tier"]: b for b in snapshot["builds"] if b["tier"] in BY_KEY}
    for key, b in old.items():
        ids = {it["slot"]: it["part_id"] for it in b["items"]}
        if all(i in parts for i in ids.values()) and (errors := own_errors(BY_KEY[key], ids, parts)[2]):
            out[key] = errors
    for group in GROUPS:
        tiers = [t for t in in_group(group) if t.key in old]
        for low, high in zip(tiers, tiers[1:]):
            for err in step_errors(low, _kept_side(old[low.key], parts), high, _kept_side(old[high.key], parts)):
                out.setdefault(high.key, []).append(err)
                out.setdefault(low.key, []).append(err)
    return out


def _check_swaps(b: Build, listed, old: dict | None, parts: dict[int, dict], free: bool) -> None:
    """
    Every changed part needs a reason, and at most two changes may be optional.
    `free` lifts the limit: a rethink week, or an old build that broke a rule.
    """
    if old is None:
        return                              # nothing to swap from, whatever the picks say
    before = {it["slot"]: it for it in old["items"]}
    changed = [s for s in SLOTS if s in before and s in b.ids and before[s]["part_id"] != b.ids[s]]
    given = {w["slot"]: w for w in (listed if isinstance(listed, list) else [])
             if isinstance(w, dict) and w.get("slot") in SLOTS}
    optional = []
    for slot in changed:
        swap = given.get(slot)
        if swap is None:
            b.errors.append(f"swaps: the {slot} changed from last week but has no entry with a reason")
            continue
        reason = swap.get("reason")
        if reason not in REASONS:
            b.errors.append(f"swaps: {slot} needs a reason out of: {', '.join(REASONS)}")
        if err := text_error(swap.get("text"), f"swaps: {slot} text", SWAP_TEXT_MAX):
            b.errors.append(err)
        gone = before[slot]["part_id"] not in parts or sold_out(before[slot].get("check"))
        if not gone and reason == "gone":
            # It can be true: the live check may have found it sold out in this very run.
            b.notes.append(f"{slot} swapped as gone, but the old part is still listed")
        elif not gone:
            optional.append(slot)
        b.swaps.append({"slot": slot, "reason": reason, "text": swap.get("text"), "from": before[slot]["name"]})
    if len(optional) > MAX_OPTIONAL_SWAPS and not free:
        b.errors.append(f"swaps: {len(optional)} optional swaps ({', '.join(optional)}), "
                        f"the limit is {MAX_OPTIONAL_SWAPS} a week. Keep last week's part in the others")


# ── steps between tiers ──────────────────────────────────────────────────────

def step_errors(low: Tier, a: dict, high: Tier, b: dict) -> list[str]:
    """a and b are {"summary", "total"} of two neighbouring tiers of one group."""
    x, y = a["summary"], b["summary"]
    out = []
    if low.is_ai:
        if y["vram"] < x["vram"]:
            out.append(f"GPU has less VRAM ({y['vram']}GB) than {low.name} ({x['vram']}GB)")
        elif y["vram"] == x["vram"] and y["gpu_score"] < x["gpu_score"] * MIN_AI_STEP:
            out.append(f"GPU needs more VRAM than {low.name} or at least 50% more AI speed: "
                       f"{y['gpu']} {y['gpu_score']:g} against {x['gpu']} {x['gpu_score']:g}")
    elif y["gpu_score"] < x["gpu_score"] * MIN_GPU_STEP:
        out.append(f"GPU must be at least 20% faster than {low.name}: {y['gpu']} scores {y['gpu_score']:g}, "
                   f"{x['gpu']} {x['gpu_score']:g}, a step of {(y['gpu_score'] / x['gpu_score'] - 1) * 100:.0f}%")
    if b["total"] < a["total"] * MIN_PRICE_STEP:
        out.append(f"total must be at least 15% more than {low.name}: {b['total']:,} against {a['total']:,}, "
                   f"a step of {(b['total'] / a['total'] - 1) * 100:.0f}%")
    for key, what in (("cpu_score", "CPU score"), ("ram_gb", "RAM"), ("ssd_gb", "SSD size")):
        if y[key] < x[key]:
            out.append(f"{what} is lower than in {low.name} ({y[key]:g} against {x[key]:g})")
    return [f"step {low.level} to {high.level}: {e}" for e in out]


def _kept_side(row: dict, parts: dict[int, dict]) -> dict:
    """Last week's build as it stands now: today's prices and scores where its parts are still listed."""
    total = sum(parts[it["part_id"]]["price"] if it["part_id"] in parts else _last_price(it) for it in row["items"])
    summary = None
    if all(it["part_id"] in parts for it in row["items"]):
        summary = summarize(BY_KEY[row["tier"]], {it["slot"]: parts[it["part_id"]] for it in row["items"]})
    # The stored one covers a delisted part, and a model since taken out of scores.json.
    return {"summary": summary if summary and None not in summary.values() else row["summary"], "total": total}


def _last_price(item: dict) -> int:
    return (item.get("check") or {}).get("price_pkr") or item["price_at_save"]


def _ladder_errors(tiers: list[Tier], fresh: dict, kept: dict, chosen: set[str]) -> dict[str, list[str]]:
    """Step errors in the group as it would be shown, by the new build(s) they involve."""
    shown = [(t, fresh[t.key] if t.key in chosen else kept.get(t.key)) for t in tiers]
    shown = [(t, side) for t, side in shown if side]
    out: dict[str, list[str]] = {}
    for (low, a), (high, b) in zip(shown, shown[1:]):
        for key in {low.key, high.key} & chosen:
            if errors := step_errors(low, a, high, b):
                out.setdefault(key, []).extend(errors)
    return out


def _choose(tiers: list[Tier], fresh: dict, kept: dict) -> set[str]:
    """The largest set of new builds that steps properly; see the module docstring."""
    keys = [t.key for t in tiers if t.key in fresh]
    for size in range(len(keys), 0, -1):
        for chosen in combinations(keys, size):     # in tier order, so lower tiers win a tie
            if not _ladder_errors(tiers, fresh, kept, set(chosen)):
                return set(chosen)
    return set()


# ── all of it ────────────────────────────────────────────────────────────────

Ask = Callable[[list[int]], dict[int, dict]]


def _go_live(b: Build, ask: Ask) -> None:
    """Live stock and price. A store that didn't answer is not a failure: the stored price stands."""
    results = ask(list(b.ids.values()))
    for slot, part in b.parts.items():
        res = results.get(part["id"]) or {"status": "error", "detail": "no answer"}
        b.checks[slot] = res
        if sold_out(res):
            b.errors.append(f"{slot}: id {part['id']} is {'gone from' if res['status'] == 'not_found' else 'out of stock at'}"
                            f" {part['source']} right now. Pick another")
        elif res["status"] in COULD_NOT_CHECK:
            b.notes.append(f"{slot}: couldn't check at {part['source']}")
        elif res.get("price_pkr") and res["price_pkr"] != part["price"]:
            b.parts[slot] = {**part, "price": res["price_pkr"], "listed_price": part["price"]}


def evaluate(picks: dict, snapshot: dict, ask: Ask | None = None) -> dict[str, Build]:
    """{tier key: Build} for all 12 tiers. `ask` takes part ids and returns live results by id."""
    parts = {p["id"]: p for p in snapshot["parts"]}
    old = {row["tier"]: row for row in snapshot["builds"]}
    broken = broken_rules(snapshot)
    rethink = bool(rethink_reason(snapshot))
    out: dict[str, Build] = {}
    for tier in TIERS:
        b = out[tier.key] = Build(tier, kept=old.get(tier.key))
        pick = picks["builds"].get(tier.key)
        if not isinstance(pick, dict):
            b.errors.append("no build given")
            continue
        if "keep" in pick:
            b.state = "skipped"
            reason = pick["keep"]
            b.notes.append(facts.ascii_name(reason)[:REASON_MAX] if isinstance(reason, str) and reason else "no reason given")
            continue
        b.parts, summary, b.errors = own_errors(tier, pick.get("parts"), parts)
        b.ids = {slot: p["id"] for slot, p in b.parts.items()}
        b.summary = summary or {}
        if err := _description_error(pick.get("description")):
            b.errors.append(err)
        else:
            b.description = pick["description"].strip()
        _check_swaps(b, pick.get("swaps"), b.kept, parts, free=rethink or tier.key in broken)
        if not b.errors and ask:
            _go_live(b, ask)
        b.total = sum(p["price"] for p in b.parts.values())
        if not b.errors:
            b.state = "new"

    for group in GROUPS:
        tiers = in_group(group)
        fresh = {t.key: {"summary": out[t.key].summary, "total": out[t.key].total}
                 for t in tiers if out[t.key].state == "new"}
        kept = {t.key: _kept_side(old[t.key], parts) for t in tiers if t.key in old}
        chosen = _choose(tiers, fresh, kept)
        for key in fresh:
            if key in chosen:
                out[key].published, out[key].kept = True, None
            else:
                out[key].state = "failed"
                out[key].errors += _ladder_errors(tiers, fresh, kept, chosen | {key}).get(key, [])
    return out
