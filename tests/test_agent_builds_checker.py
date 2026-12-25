"""The build rules: a good set passes whole, and each rule rejects what it is for, with a usable message."""
import json

import pytest

from agent_builds import checker
from agent_builds.checker import BadPicks, evaluate, parse_picks
from tests.agent_builds_data import A, BLOCKED, C, D, E, SOLD_OUT, live, part, picks, row, snapshot


def errors(tier, *, slot=None, id_=None, snap=None, ask=None, **over):
    p = picks()
    if slot:
        p["builds"][tier]["parts"][slot] = id_
    p["builds"][tier].update(over)
    b = evaluate(p, snap or snapshot(), ask)[tier]
    assert bool(b.errors) is not b.published
    return " | ".join(b.errors)


def test_a_good_set_passes_whole():
    builds = evaluate(picks(), snapshot(), live())
    assert [k for k, b in builds.items() if not b.published] == []
    b = builds["1440p-medium"]
    assert b.total == sum(p["price"] for p in b.parts.values())
    assert b.summary == {"gpu": "RTX 5070 12GB", "cpu": "Ryzen 5 7500F", "vram": 12, "gpu_score": 57.6, "cpu_score": 65,
                         "ram_gb": 32, "ssd_gb": 1000}


@pytest.mark.parametrize("tier,slot,id_,message", [
    ("1080p-low", "gpu", 999, "id 999 is not an active, priced part"),
    ("1080p-low", "gpu", 20, "id 20 is a cpu, not a gpu"),
    ("1080p-low", "gpu", "1", "must be one whole number"),
    ("1080p-low", "gpu", [1, 2], "must be one whole number"),           # never two cards
    ("1080p-low", "cooling", None, "Every build needs a cooler"),
    ("1080p-low", "cooling", 82, "doesn't look like a CPU cooler"),
    ("1080p-low", "motherboard", 31, "socket AM5, but Ryzen 5 5600 needs AM4"),
    ("1080p-low", "ram", 42, "DDR5, but the board takes DDR4"),
    ("1440p-medium", "gpu", 4, "1440p score 43.4 is below this build's floor of 50"),
    ("1440p-high", "gpu", 5, "VRAM 12GB is below"),
    ("1440p-high", "cpu", 21, "gaming score 65 is below"),
    ("1440p-medium", "ram", 42, "16GB is below this build's floor of 32GB"),
    ("1440p-medium", "ssd", 50, "512GB is below this build's floor of 1TB"),
    ("4k-high", "psu", 61, "850W is too small, RTX 5090 with Ryzen 7 9800X3D needs at least 1056W"),
    ("ai-low", "gpu", 7, "has no AI speed"),
    ("ai-low", "cpu", 21, "has no multi-core score"),
])
def test_rules_inside_a_build(tier, slot, id_, message):
    assert message in errors(tier, slot=slot, id_=id_)


def _with(*extra):
    snap = snapshot()
    snap["parts"] += extra
    return snap


def test_unscored_used_and_too_many_stores():
    snap = _with(part(90, "gpu", A, 100_000, "MSI RTX 3080 10GB Graphics Card"),
                 part(91, "gpu", A, 60_000, "MSI RTX 5050 8GB Graphics Card - Used"),
                 part(92, "ssd", C, 18_000, "Lexar NM620 512GB M.2 NVMe Gen3 SSD"),
                 part(93, "case", D, 9_000, "Boost Lion Mid Tower ATX Case"),
                 part(94, "cooling", E, 5_000, "ID-Cooling SE-214 CPU Air Cooler"))
    assert "no performance score for RTX 3080" in errors("1080p-low", slot="gpu", id_=90, snap=snap)
    assert "is used" in errors("1080p-low", slot="gpu", id_=91, snap=snap)
    p = picks()
    p["builds"]["1080p-low"]["parts"].update(ssd=92, case=93, cooling=94)
    assert "5 stores" in evaluate(p, snap)["1080p-low"].errors[0]


def test_lga1700_takes_its_ram_type_from_the_board():
    intel = {"parts": {**picks()["builds"]["1080p-low"]["parts"], "cpu": 26, "motherboard": 32}}
    assert errors("1080p-low", **intel) == ""                           # D4 board, DDR4 RAM, 55.6 x 0.87 = 48.4
    intel["parts"]["ram"] = 42
    assert "the board takes DDR4" in errors("1080p-low", **intel)
    intel["parts"]["motherboard"] = 33
    assert "doesn't say DDR4 or DDR5" in errors("1080p-low", **intel)


def test_board_has_to_fit_only_when_both_sizes_are_clear():
    p = picks()["builds"]["1440p-medium"]["parts"]
    assert "takes boards up to Micro-ATX" in errors("1440p-medium", parts={**p, "motherboard": 34, "case": 71})
    assert errors("1440p-medium", parts={**p, "case": 71}) == ""        # B650M in a Micro-ATX case
    vague = _with(part(95, "case", A, 9_000, "Darkflash DK353 Gaming Case"))
    assert "case" not in errors("1440p-medium", parts={**p, "motherboard": 34, "case": 95}, snap=vague)


@pytest.mark.parametrize("text,message", [
    ("", "missing"), (None, "missing"), ("x" * 161, "the limit is 160"), ("See https://x.example", "link"),
    ("Cheapest at czone.com today", "link"), ("A <b>great</b> build", "plain text"), ("Two\nlines", "one line"),
    ("Runs at 85 FPS", "fps"), ("Great for Rs 200,000", "price"),
])
def test_published_text_is_plain(text, message):
    assert message in errors("1080p-low", description=text)


# ── steps between tiers ──────────────────────────────────────────────────────

def test_a_step_that_is_too_small_names_both_sides():
    # Medium gets the same RX 9070 XT as High
    p = picks()
    p["builds"]["1440p-medium"]["parts"].update(gpu=6)
    b = evaluate(p, snapshot())
    text = " ".join(b["1440p-high"].errors + b["1440p-medium"].errors)
    assert "at least 20% faster than 1440p" in text and "69.7" in text
    assert b["1440p-low"].published


def test_price_step_and_never_worse():
    snap = snapshot()
    next(x for x in snap["parts"] if x["id"] == 6)["price"] = 220_000
    assert "at least 15% more than 1440p Medium" in errors("1440p-high", snap=snap)
    p = picks()
    p["builds"]["1440p-medium"]["parts"]["ssd"] = 52
    b = evaluate(p, snapshot())
    assert "SSD size is lower than in 1440p Medium" in " ".join(b["1440p-high"].errors + b["1440p-medium"].errors)


def test_ai_step_is_vram_or_half_again_the_speed():
    snap = _with(part(96, "gpu", "pakbyte.pk", 420_000, "Leadtek GeForce RTX 5080 16GB Graphics Card"))
    p = picks()
    p["builds"]["ai-low"]["parts"].update(gpu=11, psu=61)               # 896, and Medium's 5080 is 960
    p["builds"]["ai-medium"]["parts"].update(gpu=96)
    b = evaluate(p, snap)
    assert "more VRAM than AI Low or at least 50% more AI speed" in " ".join(b["ai-medium"].errors + b["ai-low"].errors)
    assert b["ai-high"].published


def test_a_failed_tier_does_not_take_its_neighbours_down():
    p = picks()
    p["builds"]["1440p-medium"]["parts"]["ram"] = 40                    # wrong RAM
    b = evaluate(p, snapshot())
    assert [b[k].published for k in ("1440p-low", "1440p-medium", "1440p-high")] == [True, False, True]


def test_new_builds_must_step_up_from_a_kept_neighbour():
    kept = row("1440p-medium")
    next(it for it in kept["items"] if it["slot"] == "gpu")["part_id"] = 6      # an RX 9070 XT, like High
    p = picks()
    p["builds"]["1440p-medium"]["parts"]["ram"] = 40
    snap = snapshot(builds=[kept])
    b = evaluate(p, snap)
    assert b["1440p-medium"].kept is kept
    assert b["1440p-low"].published and not b["1440p-high"].published
    assert "step Medium to High: GPU must be at least 20% faster" in b["1440p-high"].errors[0]


# ── last week ────────────────────────────────────────────────────────────────

def _swapped(n, reason="cheaper", text="Same speed for less."):
    """1080p Low with n parts changed from last week's."""
    old = row("1080p-low", published_at="2026-12-19T00:00:00.000Z")
    names = {"gpu": 101, "cpu": 102, "ssd": 103}
    for slot, pid in list(names.items())[:n]:
        next(it for it in old["items"] if it["slot"] == slot)["part_id"] = pid
    olds = [part(101, "gpu", "pakbyte.pk", 105_000, "Palit RTX 5050 8GB"), part(102, "cpu", A, 32_000, "AMD Ryzen 5 5600"),
            part(103, "ssd", A, 19_000, "Lexar NM610 512GB NVMe Gen3 SSD")]
    snap = _with(*olds)
    snap["builds"] = [old]
    return snap, [{"slot": s, "reason": reason, "text": text} for s in list(names)[:n]]


def test_two_optional_swaps_pass_and_three_fail():
    snap, swaps = _swapped(2)
    assert errors("1080p-low", snap=snap, swaps=swaps) == ""
    snap, swaps = _swapped(3)
    assert "3 optional swaps" in errors("1080p-low", snap=snap, swaps=swaps)


def test_forced_swaps_and_rethink_weeks_have_no_limit():
    snap, swaps = _swapped(3)
    snap["parts"] = [p for p in snap["parts"] if p["id"] != 103]        # one is delisted
    assert errors("1080p-low", snap=snap, swaps=swaps) == ""
    snap, swaps = _swapped(3)
    snap["builds"][0]["published_at"] = "2026-11-28T00:00:00.000Z"
    assert checker.rethink_reason(snap) == "first run of the month"
    assert errors("1080p-low", snap=snap, swaps=swaps) == ""
    snap, swaps = _swapped(3)
    snap["state"] = {"gpu_models": ["RTX 5050"]}
    assert checker.rethink_reason(snap).startswith("new GPU in stock")


def test_a_swap_needs_a_reason_and_plain_text():
    snap, _ = _swapped(1)
    assert "gpu changed from last week but has no entry" in errors("1080p-low", snap=snap)
    assert "needs a reason out of" in errors("1080p-low", snap=snap, swaps=[{"slot": "gpu", "reason": "vibes", "text": "x"}])
    assert "link" in errors("1080p-low", snap=snap, swaps=[{"slot": "gpu", "reason": "gone", "text": "see www.x.example"}])


def test_keep_leaves_last_weeks_build_and_is_not_a_failure():
    p = picks()
    p["builds"]["4k-medium"] = {"keep": "No real step this week."}
    b = evaluate(p, snapshot(builds=[row("4k-medium")]))
    assert b["4k-medium"].state == "skipped" and not b["4k-medium"].errors
    assert b["4k-low"].published and b["4k-high"].published


# ── live ─────────────────────────────────────────────────────────────────────

def test_sold_out_and_gone_fail_but_no_answer_does_not():
    assert "out of stock at pakbyte.pk" in errors("1080p-low", ask=live(p1=SOLD_OUT))
    gone = {"status": "not_found", "in_stock": None, "price_pkr": None}
    assert "gone from pakbyte.pk" in errors("1080p-low", ask=live(p1=gone))
    b = evaluate(picks(), snapshot(), live(p1=BLOCKED))["1080p-low"]
    assert b.published and b.notes == ["gpu: couldn't check at pakbyte.pk"]


def test_live_prices_decide_the_totals():
    b = evaluate(picks(), snapshot(), live(p5={"price_pkr": 226_000}, p6={"price_pkr": 230_000}))
    assert b["1440p-medium"].parts["gpu"]["price"] == 226_000
    assert b["1440p-medium"].total == evaluate(picks(), snapshot())["1440p-medium"].total + 10_000
    assert "at least 15% more" in " ".join(b["1440p-high"].errors + b["1440p-medium"].errors)
    hidden = evaluate(picks(), snapshot(), live(p1={"price_pkr": None}))["1080p-low"]
    assert hidden.published and hidden.parts["gpu"]["price"] == 99_000


# ── the file ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("raw", ["", "[]", "{}", '{"builds": []}', '{"builds": {"8k-low": {}}}', "[" * 100_000,
                                 '{"builds": {}, "x": "' + "y" * 200_000 + '"}'])
def test_unusable_files_are_refused(raw):
    with pytest.raises(BadPicks):
        parse_picks(raw)


def test_junk_inside_the_file_is_an_error_or_dropped_never_a_crash():
    p = picks()
    p["builds"].update({"1080p-low": None, "1080p-medium": {"parts": 5, "swaps": 7}, "1080p-high": {"parts": {"rgb": 1}}})
    p["search_notes"] = ["x", {"question": "Q <b>", "answer": "A" * 900, "source": 3}, {"question": ""}]
    p["bad_listings"] = [{"id": True, "problem": "x"}, {"id": 1, "problem": "Wrong\nprice"}]
    parsed = parse_picks(json.dumps(p))
    assert [n["question"] for n in parsed["search_notes"]] == ["Q b"] and len(parsed["search_notes"][0]["answer"]) == 300
    assert parsed["bad_listings"] == [{"id": 1, "problem": "Wrong price"}]
    b = evaluate(parsed, snapshot())
    assert all(b[k].errors for k in ("1080p-low", "1080p-medium", "1080p-high"))
    assert b["4k-high"].published
