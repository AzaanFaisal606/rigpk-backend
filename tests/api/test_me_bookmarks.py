"""Bookmarks: idempotent toggle, limit, inactive parts still listed, delete-my-data."""
GPU1, GPU2 = 1, 2


def test_add_is_idempotent(me_client, auth_header):
    hdr = auth_header()
    assert me_client.put(f"/api/me/bookmarks/{GPU1}", headers=hdr).status_code == 200
    assert me_client.put(f"/api/me/bookmarks/{GPU1}", headers=hdr).status_code == 200
    assert me_client.get("/api/me/bookmarks/ids", headers=hdr).json() == {"ids": [GPU1]}


def test_unknown_part_is_404(me_client, auth_header):
    assert me_client.put("/api/me/bookmarks/999999", headers=auth_header()).status_code == 404


def test_out_of_stock_part_is_410(me_client, auth_header, set_part):
    hdr = auth_header()
    # Opens the database first: opening backfills a missing latest_price.
    me_client.get("/api/me/bookmarks/ids", headers=hdr)
    set_part(GPU1, is_active=0)
    set_part(GPU2, latest_price=None)
    for pid in (GPU1, GPU2):
        assert me_client.put(f"/api/me/bookmarks/{pid}", headers=hdr).status_code == 410
    assert me_client.get("/api/me/bookmarks/ids", headers=hdr).json() == {"ids": []}


def test_existing_bookmark_survives_selling_out(me_client, auth_header, set_part):
    hdr = auth_header()
    me_client.put(f"/api/me/bookmarks/{GPU1}", headers=hdr)
    set_part(GPU1, is_active=0)
    assert me_client.put(f"/api/me/bookmarks/{GPU1}", headers=hdr).status_code == 200
    assert me_client.get("/api/me/bookmarks/ids", headers=hdr).json() == {"ids": [GPU1]}
    # Removed, it can't be saved again.
    assert me_client.delete(f"/api/me/bookmarks/{GPU1}", headers=hdr).status_code == 200
    assert me_client.put(f"/api/me/bookmarks/{GPU1}", headers=hdr).status_code == 410


def test_201st_bookmark_is_409(me_client, auth_header, seeded_db):
    import sqlite3

    conn = sqlite3.connect(seeded_db)
    conn.executemany(
        "INSERT INTO bookmarks (user_id, part_id, created_at) VALUES ('user-a', ?, '2026-12-01T00:00:00Z')",
        [(10000 + i,) for i in range(199)],
    )
    conn.commit()
    conn.close()
    hdr = auth_header()
    assert me_client.put(f"/api/me/bookmarks/{GPU1}", headers=hdr).status_code == 200   # 200th
    assert me_client.put(f"/api/me/bookmarks/{GPU1}", headers=hdr).status_code == 200   # re-add at cap
    assert me_client.put(f"/api/me/bookmarks/{GPU2}", headers=hdr).status_code == 409   # 201st


def test_list_includes_inactive_parts(me_client, auth_header, set_part):
    hdr = auth_header()
    me_client.put(f"/api/me/bookmarks/{GPU1}", headers=hdr)
    me_client.put(f"/api/me/bookmarks/{GPU2}", headers=hdr)
    set_part(GPU2, is_active=0, delisted_at="2026-12-05T00:00:00Z", latest_price=None)
    r = me_client.get("/api/me/bookmarks", headers=hdr)
    assert r.status_code == 200
    parts = {p["id"]: p for p in r.json()["parts"]}
    assert set(parts) == {GPU1, GPU2}
    assert parts[GPU1]["is_active"] is True
    assert parts[GPU2]["is_active"] is False
    assert parts[GPU2]["price_pkr"] is None
    p = parts[GPU1]
    assert {"id", "source", "name", "category", "url", "thumbnail_url", "last_seen_at",
            "price_pkr", "condition", "is_active", "bookmarked_at"} <= set(p)
    assert p["price_pkr"] == 80000


def test_bookmarks_are_per_user(me_client, auth_header):
    me_client.put(f"/api/me/bookmarks/{GPU1}", headers=auth_header("user-a"))
    assert me_client.get("/api/me/bookmarks/ids", headers=auth_header("user-b")).json() == {"ids": []}
    assert me_client.get("/api/me/bookmarks", headers=auth_header("user-b")).json() == {"parts": []}


def test_remove(me_client, auth_header):
    hdr = auth_header()
    me_client.put(f"/api/me/bookmarks/{GPU1}", headers=hdr)
    assert me_client.delete(f"/api/me/bookmarks/{GPU1}", headers=hdr).status_code == 200
    assert me_client.get("/api/me/bookmarks/ids", headers=hdr).json() == {"ids": []}
    # removing again is a no-op, not an error
    assert me_client.delete(f"/api/me/bookmarks/{GPU1}", headers=hdr).status_code == 200


def test_delete_my_data(me_client, auth_header):
    a, b = auth_header("user-a"), auth_header("user-b")
    for hdr in (a, b):
        me_client.put(f"/api/me/bookmarks/{GPU1}", headers=hdr)
        me_client.post("/api/me/builds", json={"name": "x", "slots": {"gpu": {"id": GPU1, "qty": 1}}},
                       headers=hdr)
    assert me_client.delete("/api/me/data", headers=a).status_code == 200
    assert me_client.get("/api/me/bookmarks/ids", headers=a).json() == {"ids": []}
    assert me_client.get("/api/me/builds", headers=a).json() == {"builds": []}
    # other users untouched
    assert me_client.get("/api/me/bookmarks/ids", headers=b).json() == {"ids": [GPU1]}
    assert len(me_client.get("/api/me/builds", headers=b).json()["builds"]) == 1


def test_delete_my_data_requires_auth(me_client):
    assert me_client.delete("/api/me/data").status_code == 401
