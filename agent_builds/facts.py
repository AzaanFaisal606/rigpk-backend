"""
What a listing's name and stored specs say about a part, in the form the menu
and the checker both need. None always means "the listing doesn't say".

A part is a plain dict: id, source, name, category, specs (dict), price, url.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

SCORES = json.loads((Path(__file__).parent / "scores.json").read_text(encoding="utf-8"))
LGA1700_DDR4 = SCORES["lga1700_ddr4_gaming"]

_GPUS = {(g["model"], g["vram"]): g for g in SCORES["gpu"]}
_CPUS = {m: {**c, "model": m} for c in SCORES["cpu"] for m in c["models"]}
_VRAMS: dict[str, list[int]] = {}
for _model, _vram in _GPUS:
    _VRAMS.setdefault(_model, []).append(_vram)

# DDR generation by socket; None where boards come in both
SOCKET_DDR = {"AM4": "DDR4", "AM5": "DDR5", "LGA1851": "DDR5", "LGA1700": None}

STORES = {
    "pakbyte.pk": "P", "techmatched.pk": "M", "junaidtech.pk": "J", "redtech.pk": "R", "techarc.pk": "T",
    "zahcomputers.pk": "Z", "rbtechngames.com": "B", "czone.com.pk": "C", "amdhouse.pk": "A",
}


def ascii_name(name: str) -> str:
    """Name in plain ASCII on one line: the retailer's text goes into a prompt."""
    name = name.translate({0x2013: "-", 0x2014: "-", 0x00d7: "x", 0x2033: '"', 0x201d: '"', 0x2019: "'"})
    name = re.sub(r"[^\x20-\x7e]+", " ", name)
    return re.sub(r"\s+", " ", re.sub(r"[<>`|]", " ", name)).strip()


def _low(part: dict) -> str:
    return ascii_name(part["name"]).lower()


def _num(value) -> int | None:
    m = re.match(r"\d+", str(value or ""))
    return int(m.group()) if m else None


# ── gpu and cpu ──────────────────────────────────────────────────────────────

def gpu(part: dict) -> dict | None:
    """The score row, or None when this card has no score."""
    model = part["specs"].get("model")
    vram = _num(part["specs"].get("vram"))
    if vram is None and len(_VRAMS.get(model, ())) == 1:
        vram = _VRAMS[model][0]         # made in one size only, so the name needn't say
    return _GPUS.get((model, vram))


def cpu(part: dict) -> dict | None:
    return _CPUS.get(part["specs"].get("model"))


def cpu_gaming(row: dict, ddr: str | None) -> float:
    """Scores are measured on DDR5; LGA1700 loses 13% on DDR4."""
    slow = row["socket"] == "LGA1700" and ddr == "DDR4"
    return round(row["gaming"] * (LGA1700_DDR4 if slow else 1), 1)


def unscored_models(parts: list[dict]) -> list[str]:
    """In-stock GPU and CPU models nobody has scored, minus the ones known to have none."""
    out = set()
    for p in parts:
        model = p["specs"].get("model")
        if not model or p["specs"].get("condition"):
            continue
        if p["category"] == "gpu" and model not in _VRAMS and not model.startswith(tuple(SCORES["gpu_left_out"])):
            out.add(model)
        if (p["category"] == "cpu" and model not in _CPUS and model not in SCORES["cpu_left_out"]
                and p["specs"].get("socket") in SOCKET_DDR):
            out.add(model)
    return sorted(out)


# ── the rest ─────────────────────────────────────────────────────────────────

def board_ddr(part: dict) -> str | None:
    socket = part["specs"].get("socket")
    if socket in SOCKET_DDR and SOCKET_DDR[socket]:
        return SOCKET_DDR[socket]
    if part["specs"].get("ddr_type") in ("DDR4", "DDR5"):
        return part["specs"]["ddr_type"]
    found = set(re.findall(r"\bd(?:dr ?)?([45])\b", _low(part)))
    return f"DDR{found.pop()}" if len(found) == 1 else None


def board_size(part: dict) -> str | None:
    """ATX, Micro-ATX or Mini-ITX, from the board's own name."""
    size = part["specs"].get("form_factor")
    return "ATX" if size == "E-ATX" else size


def has_wifi(part: dict) -> bool:
    return bool(re.search(r"wi-?fi|\bax\b", _low(part)))


def ram(part: dict) -> tuple[str, int, int | None] | None:
    """(DDR generation, total GB, sticks or None when unclear)."""
    n = _low(part)
    ddr = part["specs"].get("ddr_type")
    if ddr not in ("DDR4", "DDR5") or "motherboard" in n:
        return None
    kit = re.search(r"\b(\d) ?x ?(\d+) ?gb?\b", n) or re.search(r"\b(\d+) ?gb ?x ?(\d)\b", n)
    if kit:
        a, b = int(kit.group(1)), int(kit.group(2))
        return ddr, a * b, min(a, b)
    gb = _num(part["specs"].get("capacity"))
    return (ddr, gb, 1 if re.search(r"\bsingle\b", n) else None) if gb else None


def ram_speed(part: dict) -> int | None:
    """MT/s. Some names give it bare: "DDR5 6000 CL30"."""
    stored = _num(part["specs"].get("speed"))
    m = re.search(r"\bddr[45][ -](\d{4})\b", _low(part))
    return stored or (int(m.group(1)) if m else None)


def ssd(part: dict) -> tuple[int, str | None] | None:
    """(GB, speed class). 500 and 512GB drives are one size, and so are 1000 and 1024."""
    n = _low(part)
    cap = str(part["specs"].get("capacity") or "")
    gb = (_num(cap) or 0) * (1000 if cap.endswith("TB") else 1)
    if not gb and (m := re.search(r"\b(1024|2048|4096) ?gb\b", n)):
        gb = int(m.group(1)) // 1024 * 1000
    if not gb:
        return None
    gb = 500 if gb == 512 else gb
    interface = part["specs"].get("interface") or ""
    if "SATA" in interface or re.search(r"\bsata\b", n):
        return gb, "SATA"
    if m := re.search(r"(?:gen ?|pcie ?)([345])(?:\.0)?\b|\b([345])\.0\b|\bgen ?([345])x4", n):
        return gb, f"Gen{next(g for g in m.groups() if g)}"
    return gb, "NVMe" if interface == "NVMe" else None


_RATINGS = ("Titanium", "Diamond", "Platinum", "Gold", "Silver", "Bronze")


def psu(part: dict) -> tuple[int, str] | None:
    """(watts, rating), or None when either is missing: an unrated PSU can't be picked."""
    watts = _num(part["specs"].get("wattage"))
    stored = str(part["specs"].get("rating") or "")
    rating = stored.split()[-1] if stored else next(
        (r for r in _RATINGS if re.search(rf"\b{r}\b", part["name"], re.I)), None)
    return (watts, rating) if watts and rating else None


_LIQUID = re.compile(r"\bliquid\b|\baio\b|all[ -]in[ -]one|\bwater ?cool")
_RADIATOR = re.compile(r"(?<!\d)(240|280|360|420)(?!\d)(?! ?(?:w|watts?|deg\w*|rpm)\b)")
_BIG_AIR = re.compile(r"dual[ -]?tower|twin[ -]?tower|peerless|phantom spirit|frost commander|dark rock pro|"
                      r"nh-?d1[25]|ak620|a620|a720|se-?207|rt[67]20|assassin (?:iv|4)")


def cooler(part: dict) -> str | None:
    """
    'small air', 'big air', '240mm liquid' ... or None when it isn't clearly a CPU
    cooler. The stored type calls some liquid coolers Air, so the name decides:
    nothing but a radiator is 240mm or longer.
    """
    n = _low(part)
    kind = part["specs"].get("type")
    if kind == "Fan/Accessory":
        return None
    size = _RADIATOR.search(n)
    if _LIQUID.search(n) or (size and not re.search(r"\bair\b", n)):
        return f"{size.group(1)}mm liquid" if size else "liquid"
    if kind != "Air" and not _BIG_AIR.search(n):
        return None
    return "big air" if _BIG_AIR.search(n) else "small air"


def case_size(part: dict) -> str | None:
    """
    The biggest board the case clearly takes. Names often list every size they
    fit, or say only "Mid Tower", so anything short of clear is None.
    """
    n = re.sub(r"\batx[ -]*(?:psu|power)", " ", _low(part))       # "fits an ATX PSU" says nothing about boards
    micro = re.search(r"\bm-?atx\b|micro[ -]?atx", n)
    rest = re.sub(r"\bm-?atx\b|micro[ -]?atx", " ", n)
    if re.search(r"\be?-?atx\b", rest):
        return "ATX"
    if re.search(r"(?:mid|full|super)[ -]*tower", n):
        return None if micro else "ATX"
    if micro or re.search(r"mini[ -]*tower", n):
        return "Micro-ATX"
    return "Mini-ITX" if re.search(r"\bitx\b", n) else None


def case_has_fans(part: dict) -> bool:
    n = _low(part)
    return bool(re.search(r"\bfans?\b", n)) and not re.search(r"without fans?|no fans?|fans? not", n)
