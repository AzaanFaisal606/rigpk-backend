"""A small catalogue that can make all 12 builds, with specs read from the names like a real scrape."""
from agent_builds import checker
from scrapers.spec_extractor import extract_specs

A, B, C, D, E = "amdhouse.pk", "pakbyte.pk", "czone.com.pk", "junaidtech.pk", "techarc.pk"

_ROWS = [
    # id, category, store, price, name
    (1, "gpu", B, 99_000, "MSI GeForce RTX 5050 8GB Ventus 2X Graphics Card"),
    (2, "gpu", B, 125_000, "MSI GeForce RTX 5060 8GB Ventus 2X Graphics Card"),
    (3, "gpu", B, 215_000, "Sapphire Radeon RX 9070 GRE 12GB Graphics Card"),
    (4, "gpu", B, 142_000, "Sapphire Pulse Radeon RX 7700 XT 12GB Graphics Card"),
    (5, "gpu", B, 216_000, "Zotac GeForce RTX 5070 12GB Twin Edge Graphics Card"),
    (6, "gpu", B, 300_000, "Sapphire Pulse Radeon RX 9070 XT 16GB Graphics Card"),
    (7, "gpu", B, 240_000, "Sapphire Pulse Radeon RX 9070 16GB Graphics Card"),
    (8, "gpu", B, 357_000, "MSI GeForce RTX 4080 Super 16GB Ventus 3X Graphics Card"),
    (9, "gpu", B, 1_150_000, "MSI GeForce RTX 5090 32GB Suprim Graphics Card"),
    (10, "gpu", B, 225_000, "Gigabyte GeForce RTX 5060 Ti Eagle 16GB Graphics Card"),
    (11, "gpu", B, 345_000, "PNY GeForce RTX 5070 Ti 16GB Graphics Card"),
    (12, "gpu", C, 95_000, "MSI GeForce RTX 5050 8GB Shadow 2X Graphics Card"),
    (20, "cpu", A, 30_000, "AMD Ryzen 5 5600 Processor Tray"),
    (21, "cpu", A, 29_000, "AMD Ryzen 5 7500F AM5 Processor"),
    (22, "cpu", A, 48_000, "AMD Ryzen 5 9600X AM5 Processor"),
    (23, "cpu", A, 118_000, "AMD Ryzen 7 9800X3D AM5 Processor"),
    (24, "cpu", A, 70_000, "AMD Ryzen 7 9700X AM5 Processor"),
    (25, "cpu", A, 105_000, "AMD Ryzen 9 9900X AM5 Processor"),
    (26, "cpu", A, 37_000, "Intel Core i5-12400F LGA1700 Processor"),
    (30, "motherboard", A, 18_000, "MSI B450M-A Pro Max AM4 DDR4 Motherboard"),
    (31, "motherboard", A, 29_000, "MSI Pro B650M-E AM5 DDR5 Motherboard"),
    (32, "motherboard", A, 27_000, "ASUS Prime B760M-K D4 LGA1700 Motherboard"),
    (33, "motherboard", A, 28_000, "ASUS Prime B760M-A LGA1700 Motherboard"),
    (34, "motherboard", A, 60_000, "MSI B650 Tomahawk WiFi ATX AM5 DDR5 Motherboard"),
    (40, "ram", A, 28_000, "Lexar 16GB (2x8GB) DDR4 3200MHz CL16 Desktop Memory"),
    (41, "ram", A, 52_000, "Lexar 32GB (2x16GB) DDR4 3200MHz CL16 Desktop Memory"),
    (42, "ram", B, 74_000, "TeamGroup Delta 16GB (2x8GB) DDR5 6000MHz CL38 Desktop Memory"),
    (43, "ram", B, 100_000, "TeamGroup Delta 32GB (2x16GB) DDR5 6000MHz CL38 Desktop Memory"),
    (44, "ram", B, 180_000, "TeamGroup Delta 64GB (2x32GB) DDR5 6000MHz CL38 Desktop Memory"),
    (50, "ssd", A, 18_000, "Lexar NM620 512GB M.2 NVMe Gen3 SSD"),
    (51, "ssd", A, 35_000, "Lexar NQ780 1TB M.2 NVMe Gen4 SSD"),
    (52, "ssd", A, 60_000, "Lexar NQ780 2TB M.2 NVMe Gen4 SSD"),
    (60, "psu", B, 13_000, "Gigabyte P650B 650W 80 Plus Bronze Power Supply"),
    (61, "psu", B, 24_000, "Gigabyte UD850GM 850W 80 Plus Gold Power Supply"),
    (62, "psu", B, 40_000, "Thermalright TG-1200 1200W 80 Plus Gold Power Supply"),
    (70, "case", A, 10_000, "Boost Tiger Mid Tower ATX Case with 3 Fans"),
    (71, "case", A, 7_000, "Boost Cub Micro-ATX Mini Tower Case"),
    (80, "cooling", B, 5_000, "ID-Cooling SE-214-XT CPU Air Cooler"),
    (81, "cooling", B, 10_000, "Thermalright Peerless Assassin 120 SE CPU Air Cooler"),
    (82, "cooling", B, 1_500, "Thermalright TL-M12 120mm Case Fan"),
]


def part(id_, category, source, price, name, **extra):
    return {"id": id_, "source": source, "name": name, "category": category, "specs": extract_specs(name, category),
            "price": price, "last_seen_at": "2026-12-25T00:00:00+00:00", "url": f"https://{source}/p/{id_}", **extra}


def parts():
    return [part(*row) for row in _ROWS]


def snapshot(**over):
    return {"date": "2026-12-26", "parts": parts(), "builds": [], "state": {},
            "updated": {s: "2026-12-25T00:00:00+00:00" for s in (A, B, C, D, E)}, **over}


def _pick(cpu, gpu, board, ram, ssd, psu, cooler):
    return {"parts": {"cpu": cpu, "gpu": gpu, "motherboard": board, "ram": ram, "ssd": ssd, "psu": psu, "case": 70,
                      "cooling": cooler},
            "description": "A balanced build for its target.", "swaps": []}


def picks():
    return {"builds": {
        "1080p-low": _pick(20, 1, 30, 40, 50, 60, 80), "1080p-medium": _pick(20, 2, 30, 41, 51, 60, 80),
        "1080p-high": _pick(22, 3, 31, 43, 51, 60, 80),
        "1440p-low": _pick(20, 4, 30, 40, 50, 60, 80), "1440p-medium": _pick(21, 5, 31, 43, 51, 60, 80),
        "1440p-high": _pick(22, 6, 31, 43, 51, 60, 81),
        "4k-low": _pick(21, 7, 31, 42, 50, 60, 80), "4k-medium": _pick(22, 8, 31, 43, 51, 61, 81),
        "4k-high": _pick(23, 9, 31, 43, 52, 62, 81),
        "ai-low": _pick(22, 10, 31, 43, 51, 60, 80), "ai-medium": _pick(24, 11, 31, 44, 52, 61, 81),
        "ai-high": _pick(25, 9, 31, 44, 52, 62, 81),
    }, "search_notes": [], "bad_listings": []}


def row(tier, **over):
    """A stored build as list_agent_builds returns it, made from picks()."""
    b = checker.evaluate(picks(), snapshot())[tier]
    items = [{"slot": s, "qty": 1, "part_id": p["id"], "source": p["source"], "url": p["url"], "name": p["name"],
              "category": p["category"], "thumbnail_url": None, "price_at_save": p["price"], "check": None}
             for s, p in b.parts.items()]
    return {"id": 1, "tier": tier, "published_at": "2026-12-19T00:00:00.000Z", "description": b.description,
            "items": items, "swaps": [], "summary": b.summary, "total_pkr": b.total, "checked_total": b.total,
            "alert_total": b.total, "status": "ok", "last_checked_at": None, **over}


def live(**by_id):
    """An `ask` that answers from {"p12": {...}}; every other part is in stock at an unchanged price."""
    prices = {p["id"]: p["price"] for p in parts()}

    def ask(ids):
        return {i: {"part_id": i, "status": "ok", "in_stock": True, "price_pkr": prices[i], "detail": "",
                    "checked_at": "2026-12-26T00:00:00+00:00", **by_id.get(f"p{i}", {})} for i in ids}
    return ask


SOLD_OUT = {"in_stock": False, "price_pkr": None, "detail": "out of stock"}
BLOCKED = {"status": "blocked", "in_stock": None, "price_pkr": None, "detail": "HTTP 403"}


def fill_db(path):
    """A Database holding parts() under the same ids."""
    import json

    from db.database import Database

    db = Database(path)
    with db._conn:
        for p in parts():
            db._conn.execute(
                "INSERT INTO parts (id, source, source_id, name, category, url, specs, latest_price, last_seen_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (p["id"], p["source"], f"p{p['id']}", p["name"], p["category"], p["url"], json.dumps(p["specs"]),
                 p["price"], p["last_seen_at"]))
    return db
