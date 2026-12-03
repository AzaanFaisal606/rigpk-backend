"""GET /api/prebuilts/{id}: a delisted prebuilt still resolves, flagged."""
import sqlite3

import pytest


@pytest.fixture
def prebuilt_id(seeded_db):
    conn = sqlite3.connect(seeded_db)
    cur = conn.execute(
        "INSERT INTO prebuilts (source_id, source, name, url, price_pkr, scraped_at) "
        "VALUES ('pc-1', 'zestro', 'Gaming PC', 'https://zestrogaming.com/pc', 250000, '2026-08-14T00:00:00Z')")
    conn.commit()
    conn.close()
    return cur.lastrowid


def test_active(client, prebuilt_id):
    body = client.get(f"/api/prebuilts/{prebuilt_id}").json()
    assert (body["is_active"], body["price_pkr"]) == (True, 250000)
    (item,) = client.get("/api/prebuilts").json()["items"]
    assert "is_active" not in item


def test_delisted(client, seeded_db, prebuilt_id):
    conn = sqlite3.connect(seeded_db)
    conn.execute("UPDATE prebuilts SET is_active = 0 WHERE id = ?", (prebuilt_id,))
    conn.commit()
    conn.close()
    r = client.get(f"/api/prebuilts/{prebuilt_id}")
    assert r.status_code == 200
    assert r.json()["is_active"] is False
    assert client.get("/api/prebuilts").json()["items"] == []


def test_unknown_is_404(client):
    assert client.get("/api/prebuilts/999999").status_code == 404
