"""
The menu: one shared shortlist for all 12 builds, small enough to read whole.

clean -> put each part on a shelf -> merge the same product -> fill the shelves
-> render. Price is the only thing that decides what a big shelf keeps; store
and brand play no part. Everything here is deterministic for a given date.
"""
from __future__ import annotations

import random
import re
from collections import defaultdict
from datetime import date

from agent_builds import facts
from agent_builds.tiers import SLOTS

GROUP_SHARES = (0.4, 0.3, 0.2, 0.1)     # of a shelf's spots, cheapest price quarter first
WILDCARDS = 0.1

# Spots per shelf. Shelves with fewer parts go on whole.
SPOTS = {"gpu": 10, "cpu": 2, "motherboard": 11, "ram": 18, "ssd": 13, "psu": 13, "cooling": 38, "case": 42}
TITLES = {"gpu": "GPU", "cpu": "CPU", "motherboard": "MOTHERBOARD", "ram": "RAM", "ssd": "SSD", "psu": "PSU",
          "cooling": "COOLER", "case": "CASE"}

# Slower and dearer by more than this is dropped; near ties stay
CLEARLY = 1.05

_SEVERAL_SIZES = re.compile(r"\d+ ?[gt]b ?/ ?\d+ ?[gt]b", re.I)
_OLD_CHIPSETS = ("A320", "B350", "X370")        # Ryzen 5000 support depends on the BIOS


# ── clean ────────────────────────────────────────────────────────────────────

def is_clean(part: dict) -> bool:
    """New, and one product per listing: "500GB/1TB/2TB" has a price for only one of them."""
    if part["specs"].get("condition"):
        return False
    return not (part["category"] in ("ssd", "ram") and _SEVERAL_SIZES.search(part["name"]))


# ── shelves ──────────────────────────────────────────────────────────────────
# A shelf is a tuple; its first item sorts it, its text is the heading. None =
# a spec the shelf is built on is missing, so the part stays off the menu.

def _step_down(watts: int) -> int:
    return max((w for w in (450, 550, 650, 750, 850, 1000, 1200) if w <= watts), default=0)


def shelf(part: dict) -> tuple | None:
    cat = part["category"]
    if cat == "gpu":
        g = facts.gpu(part)
        return (g["model"], f"{g['vram']}GB") if g else None
    if cat == "cpu":
        c = facts.cpu(part)
        return (c["socket"], c["model"]) if c else None
    if cat == "motherboard":
        socket, chipset, ddr = part["specs"].get("socket"), part["specs"].get("chipset"), facts.board_ddr(part)
        if socket not in facts.SOCKET_DDR or not chipset or chipset in _OLD_CHIPSETS or not ddr:
            return None
        return (socket, ddr, chipset, "wifi" if facts.has_wifi(part) else "no wifi")
    if cat == "ram":
        r = facts.ram(part)
        if not r or not 16 <= r[1] <= 96:
            return None
        return (r[0], r[1], f"{r[2]} sticks" if (r[2] or 1) > 1 else "1 stick or unclear")
    if cat == "ssd":
        s = facts.ssd(part)
        if not s or s[1] is None or s[0] not in (500, 1000, 2000, 4000):
            return None
        return (s[0], s[1] if s[1] != "NVMe" else "NVMe, speed not stated")
    if cat == "psu":
        p = facts.psu(part)
        if not p or p[1] == "White" or not 450 <= p[0] <= 1300:
            return None
        return (_step_down(p[0]), p[1])
    if cat == "cooling":
        kind = facts.cooler(part)
        return (kind,) if kind in ("small air", "big air", "240mm liquid", "360mm liquid") else None
    if cat == "case":
        size = facts.case_size(part)
        if not size:
            return None
        return ("full size" if size == "ATX" else "small", "fans included" if facts.case_has_fans(part) else
                "fans not mentioned")
    return None


# ── merge ────────────────────────────────────────────────────────────────────

_COLOURS = r"black|white|silver|grey|gray|pink|snow|blue|red|purple|matte|edition"
_FILLER = (r"graphics?|cards?|motherboards?|power supply|power|supply|psu|unit|desktop|memory|ram|dram|kit|gaming pc|"
           r"processors?|cpu|tray|box|computer|casing|chassis|cooler|cooling|liquid|air|aio|all in one|internal|ssd|"
           r"solid state drive|solid state|drive|modular|fully|full|semi|non|certified|80 ?plus|80|plus certified|"
           r"geforce|radeon|nvidia|amd|intel|for|with|and|the|new|series|supports?|gddr\d x?|gddr\dx?|mid tower|"
           r"tower|pc|case|cases|m 2|2280|nvme|pcie|udimm|u dimm|dimm|mm|matx|micro atx|atx|m atx|e atx|eatx")
_DROP = re.compile(rf"\b(?:{_COLOURS}|{_FILLER})\b")
_HEAD = re.compile(r" \| |, | - | \(")


def product_key(part: dict) -> tuple:
    """
    Two listings with the same key are the same product. Built from the shelf,
    the exact size or wattage, the maker and every word of the product's own name
    (the first phrase of the listing) minus colours and filler. A wording the
    lists below miss leaves two lines for one product, which costs only space.
    """
    name = facts.ascii_name(part["name"]).lower()
    head = name
    for piece in _HEAD.split(name):
        if len(re.findall(r"[a-z0-9]+", piece)) >= 3:
            head = piece
            break
    words = re.sub(r"(\d) (gb|tb|w|mhz|mt)\b", r"\1\2", re.sub(r"[^a-z0-9+.]+", " ", head))
    words = _DROP.sub(" ", words).replace("+", " plus ").split()
    return (part["category"], shelf(part), _exact(part, name), part["specs"].get("brand"), frozenset(words))


def _exact(part: dict, name: str) -> tuple | None:
    """What must match wherever the name says it, not only in the first phrase."""
    cat = part["category"]
    if cat == "ram":
        speed = facts.ram_speed(part)
        latency = re.search(r"\bcl? ?(\d\d)\b", name)
        return (facts.ram(part), speed, latency and latency.group(1))
    if cat == "psu":
        return facts.psu(part)
    if cat == "case":
        return ("without fan" in name,)
    return None


def merge(parts: list[dict]) -> list[dict]:
    """One line per product: its cheapest listing, plus `next`, the cheapest at another store."""
    groups = defaultdict(list)
    for p in parts:
        groups[product_key(p)].append(p)
    out = []
    for same in groups.values():
        same.sort(key=lambda p: (p["price"], p["id"]))
        other = next((p for p in same if p["source"] != same[0]["source"]), None)
        out.append({**same[0], "next": other})
    return out


# ── fill ─────────────────────────────────────────────────────────────────────

def _evenly(rows: list, n: int) -> list:
    """n rows spread from the first to the last."""
    if n >= len(rows):
        return list(rows)
    if n <= 1:
        return rows[:n]
    return [rows[int(i * (len(rows) - 1) / (n - 1) + 0.5)] for i in range(n)]


def fill(rows: list[dict], spots: int, seed: str) -> list[dict]:
    """A small shelf whole; a big one by price quarter, more from the cheaper ones, plus wildcards."""
    rows = sorted(rows, key=lambda p: (p["price"], p["id"]))
    if len(rows) <= spots:
        return rows
    wild = round(spots * WILDCARDS)
    keep = spots - wild
    n = len(rows)
    quarters = [rows[i * n // 4:(i + 1) * n // 4] for i in range(4)]
    want = [min(int(keep * share), len(q)) for share, q in zip(GROUP_SHARES, quarters)]
    while sum(want) < keep:             # rounding, or a quarter smaller than its share
        i = next(i for i in range(4) if want[i] < len(quarters[i]))
        want[i] += 1
    picked = [p for q, k in zip(quarters, want) for p in _evenly(q, k)]
    chosen = {p["id"] for p in picked}
    rest = [p for p in rows if p["id"] not in chosen]
    picked += random.Random(seed).sample(rest, min(wild, len(rest)))
    return sorted(picked, key=lambda p: (p["price"], p["id"]))


def _score(part: dict) -> dict:
    """The score row of a GPU or CPU that is on a shelf, so it has one."""
    row = facts.gpu(part) if part["category"] == "gpu" else facts.cpu(part)
    assert row is not None
    return row


def week_of(day: date) -> str:
    year, week, _ = day.isocalendar()
    return f"{year}-W{week:02d}"


def _drop_beaten(cat: str, shelves: dict) -> dict:
    """Without the models another one clearly beats on both speed and price."""
    def numbers(key):
        row = _score(shelves[key][0])
        price = min(p["price"] for p in shelves[key])
        if cat == "gpu":
            return price, (row["score_1080"], row["score_1440"], row["score_4k"]), (row["vram"], row["ai_speed"] or 0)
        return price, (row["gaming"], row["multi"] or 0), ()

    stats = {key: numbers(key) for key in shelves}

    def beaten(key):
        price, speed, limits = stats[key]
        return any(
            price > p2 * CLEARLY and all(b > a * CLEARLY for a, b in zip(speed, s2))
            and all(b >= a for a, b in zip(limits, l2))
            for other, (p2, s2, l2) in stats.items()
            # A CPU's price means little across sockets: the board and RAM decide.
            if other != key and (cat == "gpu" or other[0] == key[0]))
    return {key: rows for key, rows in shelves.items() if not beaten(key)}


def build(parts: list[dict], day: date) -> dict[str, dict[tuple, list[dict]]]:
    """{category: {shelf: [merged parts]}}"""
    out = {}
    for cat in SLOTS:
        shelves = defaultdict(list)
        for p in merge([p for p in parts if p["category"] == cat and is_clean(p) and shelf(p)]):
            shelves[shelf(p)].append(p)
        if cat in ("gpu", "cpu"):
            shelves = _drop_beaten(cat, shelves)
        out[cat] = {key: fill(rows, SPOTS[cat], f"{week_of(day)}|{cat}|{key}")
                    for key, rows in sorted(shelves.items(), key=lambda kv: _shelf_order(cat, *kv))}
    return out


def _shelf_order(cat: str, key: tuple, rows: list[dict]) -> tuple:
    if cat == "gpu":
        return (-_score(rows[0])["score_1440"], key[1])
    if cat == "cpu":
        return (key[0], -_score(rows[0])["gaming"])
    return key


# ── render ───────────────────────────────────────────────────────────────────

_SHORTEN = re.compile(
    r"\b(?:graphics? card|motherboard|air|power supply(?: unit)?|psu|desktop|memory|gaming|cpu|liquid|cooler|mid[- ]?tower|"
    r"(?:pc |computer )?(?:case|casing|chassis)|80 ?plus|80\+|geforce|radeon|nvidia|amd|intel|processor|solid state drive|"
    r"internal|ssd|fully|full|modular|ram|udimm|u-dimm|m\.2|2280|nvme|certified|atx|gddr\dx?|core|edition|"
    r"ddr[45]|desktop|computer|lga ?\d{4}|am[45]|bronze|gold|platinum|titanium|silver(?= certified)|"
    r"with|for|and|support|pcie|tempered glass|argb|rgb|black|white)\b", re.I)


def short_name(part: dict) -> str:
    name = facts.ascii_name(part["name"])
    pieces = [x for x in re.split(r" \| |, | - |; ", name) if x.strip()]
    head = pieces[0]
    if len(head.split()) < 3 and len(pieces) > 1:
        head += " " + pieces[1]
    head = re.sub(r"\(\s*\)|\[\s*\]", "", _SHORTEN.sub("", head))
    head = re.sub(r"\s+([,)])", r"\1", re.sub(r"\s+", " ", head)).strip(" -,/&+")
    if part["category"] == "ram" and not re.search(r"\d{4}", head) and facts.ram_speed(part):
        head = f"{head[:36]} {facts.ram_speed(part)}MHz"
    return (head or name)[:46].strip()


def k(price: int) -> str:
    return f"{price / 1000:.1f}"


def line(part: dict) -> str:
    out = f"{part['id']} {short_name(part)} {k(part['price'])}{facts.STORES.get(part['source'], '?')}"
    if other := part.get("next"):
        out += f" {k(other['price'])}{facts.STORES.get(other['source'], '?')}#{other['id']}"
    return out


def _heading(cat: str, key: tuple, rows: list[dict]) -> str:
    if cat == "gpu":
        g = _score(rows[0])
        ai = f" | AI speed {g['ai_speed']}" if g["ai_speed"] else ""
        psu = f", min PSU {g['min_psu']}W" if g["min_psu"] else ""
        return (f"{' '.join(key)} | 1080p {g['score_1080']:g}, 1440p {g['score_1440']:g}, 4K {g['score_4k']:g}{ai}"
                f" | {g['watts']}W{psu}")
    if cat == "cpu":
        c = _score(rows[0])
        slow = f" ({facts.cpu_gaming(c, 'DDR4'):g} on DDR4)" if c["socket"] == "LGA1700" else ""
        return (f"{' '.join(key)} | gaming {c['gaming']:g}{slow}, multi-core {c['multi'] or 'unknown'}"
                f" | {c['watts']}W")
    if cat == "ram":
        return f"{key[0]} {key[1]}GB {key[2]}"
    if cat == "ssd":
        return f"{'512GB' if key[0] == 500 else f'{key[0] // 1000}TB'} {key[1]}"
    if cat == "psu":
        return f"{key[0]}W {key[1]}"
    return " ".join(map(str, key))


def platform_sheet(menu: dict, parts: list[dict]) -> str:
    """Cheapest CPU + board + RAM for every CPU on the menu: the CPU price alone misleads."""
    usable = [p for p in parts if is_clean(p) and shelf(p)]
    boards: dict[tuple, int] = {}
    sticks: dict[tuple, int] = {}
    for p in usable:
        price: int = p["price"]
        if p["category"] == "motherboard":
            key = (p["specs"]["socket"], facts.board_ddr(p))
            boards[key] = min(price, boards.get(key, price))
        elif p["category"] == "ram" and (ram := facts.ram(p)):
            key = ram[:2]
            sticks[key] = min(price, sticks.get(key, price))
    out = []
    for (socket, model), rows in menu["cpu"].items():
        for ddr in ("DDR4", "DDR5"):
            board = boards.get((socket, ddr))
            if board is None:
                continue
            totals = [f"{gb}GB {k(rows[0]['price'] + board + sticks[ddr, gb])}"
                      for gb in (16, 32, 64) if (ddr, gb) in sticks]
            c = _score(rows[0])
            out.append(f"{model} {ddr}, gaming {facts.cpu_gaming(c, ddr):g}: " + ", ".join(totals))
    return "\n".join(out)


def render(menu: dict, parts: list[dict], day: date, before: str = "") -> str:
    legend = ", ".join(f"{letter} {store}" for store, letter in facts.STORES.items())
    out = [f"# MENU {day.isoformat()}",
           "Line: id, name, price in thousands of rupees + store letter, then the next store's price and its id.",
           f"Stores: {legend}", ""]
    if before:
        out += [before, ""]
    out += ["# PLATFORM SHEET", "Cheapest CPU + board + RAM in thousands, by RAM size.",
            platform_sheet(menu, parts), ""]
    for cat, shelves in menu.items():
        out.append(f"# {TITLES[cat]}")
        for key, rows in shelves.items():
            out.append(f"## {_heading(cat, key, rows)}")
            out += [line(p) for p in rows]
        out.append("")
    return "\n".join(out)


def full_list(parts: list[dict]) -> str:
    """Every clean part, unmerged, one greppable line each. Unscored GPUs and CPUs can't be picked: left out."""
    out = ["id | category | shelf | price | store | name"]
    for p in sorted(parts, key=lambda p: (SLOTS.index(p["category"]), p["price"], p["id"])):
        key = shelf(p)
        if not is_clean(p) or (p["category"] in ("gpu", "cpu") and key is None):
            continue
        out.append(f"{p['id']} | {p['category']} | {' '.join(map(str, key)) if key else 'specs unclear'} | "
                   f"{p['price']} | {p['source']} | {facts.ascii_name(p['name'])[:160]}")
    return "\n".join(out) + "\n"
