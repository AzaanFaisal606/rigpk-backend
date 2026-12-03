"""`stale` (parts.held_since / prebuilts.held_since) in every public read."""
import sqlite3

W1 = "2026-12-04T05:49:00+00:00"


def test_the_api_says_stale(client, seeded_db):
    conn = sqlite3.connect(seeded_db)
    pid, cat = conn.execute("SELECT id, category FROM parts WHERE is_active = 1 LIMIT 1").fetchone()
    conn.execute("UPDATE parts SET held_since = ? WHERE id = ?", (W1, pid))
    conn.execute("INSERT INTO prebuilts (source_id, source, name, url, price_pkr, scraped_at, held_since) "
                 "VALUES ('pc', 'zestro', 'PC', 'https://z/pc', 1, ?, ?)", (W1, W1))
    conn.commit()
    conn.close()
    items = client.get(f"/api/parts?category={cat}").json()["items"]
    assert [p["stale"] for p in items if p["id"] == pid] == [True]
    assert client.get(f"/api/parts/{pid}").json()["stale"] is True
    assert client.get(f"/api/parts/{pid}/details").json()["stale"] is True
    (pc,) = client.get("/api/prebuilts").json()["items"]
    assert pc["stale"] is True and client.get(f"/api/prebuilts/{pc['id']}").json()["stale"] is True
