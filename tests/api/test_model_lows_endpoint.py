"""GET /api/trends/lows: the model pages' price line."""
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from backend.routers.trends import reset_lows_cache
from db.database import Database


@pytest.fixture(autouse=True)
def _fresh_cache():
    reset_lows_cache()
    yield
    reset_lows_cache()


def test_shape(client):
    r = client.get("/api/trends/lows?category=gpu")
    assert r.status_code == 200
    assert "max-age=300" in r.headers["cache-control"]
    body = r.json()
    g = next(g for g in body["groups"] if g["model"] == "RTX 4060")
    assert body["dates"] == ["2026-08-14"]
    assert g["points"] == [["2026-08-14", 80000]]
    assert g["last"]["price_pkr"] == 80000 and g["last"]["source"]


def test_other_categories_are_refused(client):
    assert client.get("/api/trends/lows?category=ram").status_code == 400


def test_a_new_scrape_replaces_the_cached_answer(client, seeded_db):
    client.get("/api/trends/lows?category=gpu")
    db = Database(seeded_db, allow_remote_migrations=False)
    try:
        db.upsert_products([
            {"name": "Asus GeForce RTX 4060 0", "price_pkr": 70000, "category": "gpu", "source": "czone",
             "url": "https://czone.com.pk/product/rtx-4060-0", "scraped_at": "2026-08-21T00:00:00Z"},
        ])
    finally:
        db.close()
    g = next(g for g in client.get("/api/trends/lows?category=gpu").json()["groups"] if g["model"] == "RTX 4060")
    assert g["points"][-1] == ["2026-08-21", 70000]


def test_simultaneous_requests_share_one_read(client, monkeypatch):
    reads = []
    real = Database.list_model_lows

    def slow(self, category):
        reads.append(category)
        time.sleep(0.2)
        return real(self, category)

    monkeypatch.setattr(Database, "list_model_lows", slow)
    with ThreadPoolExecutor(6) as pool:
        codes = list(pool.map(lambda _: client.get("/api/trends/lows?category=gpu").status_code, range(6)))
    assert codes == [200] * 6
    assert reads == ["gpu"]
