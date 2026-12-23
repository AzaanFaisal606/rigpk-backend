"""
The model pages' price line: the real lowest price per scrape date, for any
model with even one listing, still answering after the last one is delisted.
"""
import pytest

from db.database import Database

D1, D2, D3, D4 = "2026-08-01", "2026-08-08", "2026-08-15", "2026-09-20"


def _p(i, price, day, name="RTX 5070 Card", source="czone"):
    return {
        "name": f"{name} {i}", "price_pkr": price, "category": "gpu", "source": source,
        "url": f"https://example.com/p/gpu-{i}", "scraped_at": f"{day}T00:00:00Z",
    }


@pytest.fixture
def db(tmp_path):
    d = Database(tmp_path / "t.db")
    yield d
    d.close()


def _group(db, model="RTX 5070", vram=None):
    groups = [g for g in db.list_model_lows("gpu")["groups"] if g["model"] == model]
    if vram:
        groups = [g for g in groups if g["vram"] == vram]
    return groups[0] if groups else None


def _delist(db, *ids):
    marks = ",".join("?" for _ in ids)
    db._conn.execute(
        f"UPDATE parts SET is_active = 0 WHERE url IN ({marks})",
        [f"https://example.com/p/gpu-{i}" for i in ids],
    )
    db._conn.commit()


def test_takes_the_cheapest_listing_of_each_date(db):
    db.upsert_products([_p(1, 200000, D1), _p(2, 180000, D1)])
    db.upsert_products([_p(1, 170000, D2), _p(2, 180000, D2)])
    g = _group(db)
    assert g["points"] == [[D1, 180000], [D2, 170000]]
    assert g["last"]["date"] == D2 and g["last"]["price_pkr"] == 170000


def test_counts_used_listings_and_needs_only_one(db):
    db.upsert_products([_p(1, 90000, D1, name="RTX 5070 Used")])
    assert _group(db)["points"] == [[D1, 90000]]


def test_a_delisted_model_ends_where_it_was_last_seen(db):
    db.upsert_products([_p(1, 200000, D1), _p(9, 60000, D1, name="RTX 4060 Card")])
    db.upsert_products([_p(9, 60000, D2, name="RTX 4060 Card")])
    _delist(db, 1)
    out = db.list_model_lows("gpu")
    assert out["dates"] == [D1, D2]
    g = _group(db)
    assert g["points"] == [[D1, 200000]]
    assert g["last"]["date"] == D1 and g["last"]["source"] == "czone"


def test_a_store_missing_one_scrape_does_not_spike_the_line(db):
    db.upsert_products([_p(1, 100000, D1), _p(2, 150000, D1)])
    db.upsert_products([_p(2, 150000, D2)])               # listing 1's store was blocked
    db.upsert_products([_p(1, 100000, D3), _p(2, 150000, D3)])
    assert _group(db)["points"] == [[D1, 100000], [D2, 100000], [D3, 100000]]


def test_a_held_listing_still_counts_on_the_latest_date(db):
    """Active but not re-checked: the page shows its price, so the line must too."""
    db.upsert_products([_p(1, 100000, D1), _p(2, 150000, D1)])
    db.upsert_products([_p(2, 150000, D2)])
    assert _group(db)["points"][-1] == [D2, 100000]


def test_a_long_absence_is_a_gap(db):
    db.upsert_products([_p(1, 100000, D1), _p(9, 60000, D1, name="RTX 4060 Card")])
    db.upsert_products([_p(9, 60000, D2, name="RTX 4060 Card")])
    db.upsert_products([_p(9, 60000, D3, name="RTX 4060 Card")])
    db.upsert_products([_p(1, 110000, D4), _p(9, 60000, D4, name="RTX 4060 Card")])
    assert _group(db)["points"] == [[D1, 100000], [D4, 110000]]


def test_one_missed_scrape_is_carried_however_far_apart_they_ran(db):
    db.upsert_products([_p(1, 100000, D1), _p(2, 150000, D1)])
    db.upsert_products([_p(2, 150000, D3)])
    db.upsert_products([_p(1, 100000, D4), _p(2, 150000, D4)])
    assert _group(db)["points"] == [[D1, 100000], [D3, 100000], [D4, 100000]]


def test_records_outlive_the_window(db, monkeypatch):
    monkeypatch.setattr(Database, "_LOWS_MAX_DATES", 2)
    for price, day in ((50000, D1), (90000, D2), (80000, D3)):
        db.upsert_products([_p(1, price, day)])
    g = _group(db)
    assert g["points"] == [[D2, 90000], [D3, 80000]]
    assert g["first"] == g["low"] == [D1, 50000]
    assert g["high"] == [D2, 90000]


def test_a_short_read_raises(db, monkeypatch):
    db.upsert_products([_p(1, 100000, D1)])
    real = db._conn

    class Short:
        def __getattr__(self, k):
            return getattr(real, k)

        def execute(self, sql, *a):
            if "group_concat" in sql:
                return real.execute("SELECT part_id, '' AS log FROM price_log WHERE 0")
            return real.execute(sql, *a)

    monkeypatch.setattr(db, "_conn", Short())
    with pytest.raises(RuntimeError):
        db.list_model_lows("gpu")
