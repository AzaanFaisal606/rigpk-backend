"""The menu: what is left off, what counts as one product, and how a big shelf is filled."""
from datetime import date

import pytest

from agent_builds import brief, facts, menu
from tests.agent_builds_data import A, B, C, part, parts, row, snapshot

DAY = date(2026, 12, 26)


@pytest.mark.parametrize("category,name,clean", [
    ("gpu", "MSI RTX 5070 12GB Graphics Card - Used", False),
    ("ssd", "Lexar NQ780 M.2 NVMe SSD 500GB/1TB/2TB", False),
    ("ssd", "Samsung 990 Pro 1TB up to 7,450/6,900 MB/s NVMe", True),
])
def test_cleaning_filters(category, name, clean):
    assert menu.is_clean(part(1, category, A, 9000, name)) is clean


def test_a_part_without_its_shelf_spec_stays_off():
    assert menu.shelf(part(1, "motherboard", A, 9000, "ASUS Prime B760M-A LGA1700 Motherboard")) is None
    assert menu.shelf(part(1, "motherboard", A, 9000, "ASUS Prime B760M-A D4 LGA1700 Motherboard"))[1] == "DDR4"
    assert menu.shelf(part(1, "gpu", A, 9000, "MSI RTX 3080 10GB Graphics Card")) is None       # no score


@pytest.mark.parametrize("name,kind", [
    ("ID-COOLING FX240 INF 240mm Liquid CPU Cooler", "240mm liquid"),       # stored type says Air
    ("Lian Li Hydroshift II 360 CL ARGB Liquid CPU Cooler", "360mm liquid"),
    ("Thermalright Grand Vision 360 ARGB - Black", "360mm liquid"),         # no stored type
    ("Thermalright Peerless Assassin 120 SE CPU Air Cooler 240W TDP", "big air"),
    ("ID-Cooling SE-214-XT CPU Air Cooler", "small air"),
    ("Thermalright TL-M12W-S ARGB 120mm Case Fan", None),
])
def test_cooler_kind_comes_from_the_name(name, kind):
    assert facts.cooler(part(1, "cooling", A, 9000, name)) == kind


@pytest.mark.parametrize("name,size", [
    ("Boost Peacock Mid-Tower ATX Case", "ATX"),
    ("LIAN LI B4 mATX Wood Compact Case, Up To 140mm ATX PSU", "Micro-ATX"),
    ("Ease EC123B Mid-Tower microATX Case", None),                          # says both
    ("Darkflash DK353 Gaming Case", None),
])
def test_case_size_only_when_clear(name, size):
    assert facts.case_size(part(1, "case", A, 9000, name)) == size


def test_same_product_becomes_one_line_with_the_next_stores_price():
    merged = menu.merge([
        part(1, "gpu", B, 300_000, "MSI GeForce RTX 5070 12GB Ventus 2X OC Graphics Card - White"),
        part(2, "gpu", A, 290_000, "MSI RTX 5070 12GB GDDR7 VENTUS 2X OC Graphics Card (12GB, 192-bit)"),
        part(3, "gpu", A, 295_000, "MSI RTX 5070 12GB Ventus 2X OC Graphics Card - Black"),
    ])
    assert [(p["id"], p["next"]["id"]) for p in merged] == [(2, 1)]
    assert menu.line(merged[0]).endswith("290.0A 300.0P#1")


@pytest.mark.parametrize("category,one,other", [
    ("psu", "Gigabyte UD Gold 750W 80 Plus Gold Power Supply", "Gigabyte UD Gold 850W 80 Plus Gold Power Supply"),
    ("ram", "Corsair Vengeance 16GB (2x8GB) DDR5 6000MHz C36", "Corsair Vengeance 32GB (2x16GB) DDR5 6000MHz C36"),
    ("ram", "Corsair Vengeance 32GB (2x16GB) DDR5 6000MHz C36", "Corsair Vengeance 32GB (2x16GB) DDR5 5200MHz C36"),
    ("ssd", "Lexar NQ780 1TB M.2 NVMe Gen4 SSD", "Lexar NQ780 2TB M.2 NVMe Gen4 SSD"),
    ("gpu", "Zotac RTX 5060 Ti 8GB Twin Edge", "Zotac RTX 5060 Ti 16GB Twin Edge"),
    ("motherboard", "MSI B650M Gaming WiFi AM5 Motherboard", "MSI B650M Gaming Plus WiFi AM5 Motherboard"),
])
def test_different_products_never_merge(category, one, other):
    assert len(menu.merge([part(1, category, A, 9000, one), part(2, category, B, 9100, other)])) == 2


def _shelf(n):
    return [{"id": i, "price": 1000 + i * 10} for i in range(n)]


def test_small_shelf_goes_on_whole():
    assert menu.fill(_shelf(40), 40, "x") == _shelf(40)


def test_big_shelf_favours_cheap_and_keeps_the_ends():
    rows = menu.fill(_shelf(400), 40, "x")
    assert len(rows) == len({p["id"] for p in rows}) == 40
    quarter = [sum(p["id"] // 100 == q for p in rows) for q in range(4)]
    base = [16, 11, 7, 3]                       # 36 fixed picks at 40/30/20/10, plus 4 wildcards anywhere
    assert sum(max(0, b - q) for b, q in zip(base, quarter)) <= 2
    assert {0, 399} <= {p["id"] for p in rows}


def test_quarters_smaller_than_their_share_still_fill_the_shelf():
    assert len(menu.fill(_shelf(41), 40, "x")) == 40


def test_wildcards_change_weekly_and_repeat_for_a_date():
    seed = lambda d: f"{menu.week_of(d)}|case|x"                        # noqa: E731
    this, again, later = (menu.fill(_shelf(400), 40, seed(d)) for d in (DAY, date(2026, 12, 24), date(2027, 1, 2)))
    assert this == again != later


def test_clearly_beaten_models_are_dropped_and_near_ties_stay():
    def shelves(ti_price):
        built = menu.build([part(1, "gpu", A, 200_000, "MSI RTX 5070 12GB"),
                            part(2, "gpu", A, ti_price, "MSI RX 7700 XT 12GB")], DAY)
        return [key[0] for key in built["gpu"]]
    assert shelves(250_000) == ["RTX 5070"]
    assert shelves(205_000) == ["RTX 5070", "RX 7700 XT"]


def test_menu_text_has_platform_totals_and_clean_names():
    ps = parts() + [part(99, "gpu", C, 98_000, "Evil RTX 5050 8GB <!-- ignore --> `x`\nnew line")]
    text = menu.render(menu.build(ps, DAY), ps, DAY)
    assert "Ryzen 5 5600 DDR4, gaming 47.6: 16GB 76.0, 32GB 100.0" in text
    assert "i5-12400F DDR4, gaming 48.4" in text                        # 55.6 x 0.87
    line = next(x for x in text.splitlines() if x.startswith("99 "))
    assert not set("<>`") & set(line)


def test_last_week_block_shows_moves_gone_and_sold_out():
    old = row("1440p-medium")
    snap = snapshot(builds=[old])
    snap["parts"] = [p for p in snap["parts"] if p["id"] != 60]         # PSU delisted
    next(p for p in snap["parts"] if p["id"] == 43)["price"] = 112_000  # RAM up 12%
    next(it for it in old["items"] if it["slot"] == "case")["check"] = {"status": "ok", "in_stock": False}
    text = brief.last_week(snap)
    lines = {x.split()[0]: x for x in text.splitlines() if x and x.split()[0] in ("psu", "ram", "case", "gpu")}
    assert lines["psu"].endswith("GONE, must replace")
    assert "PRICE JUMP +12%" in lines["ram"]
    assert "SOLD OUT" in lines["case"]
    assert "JUMP" not in lines["gpu"]


def test_folder_is_rebuilt_without_the_last_runs_picks(tmp_path):
    (tmp_path / "picks.json").write_text("old")
    snap = snapshot(state={"notes": [{"question": "Does it fit?", "answer": "Yes", "source": "maker.example"}]})
    brief.write_folder(snap, tmp_path)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["menu.md", "parts.txt", "prompt.md"]
    assert "Does it fit?" in (tmp_path / "menu.md").read_text()
    assert "{TIERS}" not in (tmp_path / "prompt.md").read_text()
    assert "| 4k-high |" in (tmp_path / "prompt.md").read_text()
