"""Saved builds: server-filled snapshots, ownership, limits, merge on update, "newer of" prices."""
import pytest

GPU1, GPU2, CPU1 = 1, 2, 31  # seeded: gpu ids 1..30 (czone), cpu ids 31..40 (pakbyte)


def _create(client, hdr, name="My build", slots=None):
    slots = slots if slots is not None else {"gpu": {"id": GPU1, "qty": 1}, "cpu": {"id": CPU1, "qty": 1}}
    return client.post("/api/me/builds", json={"name": name, "slots": slots}, headers=hdr)


def _item(build, slot):
    return next(i for i in build["items"] if i["slot"] == slot)


def test_create_fills_snapshot_from_parts(me_client, auth_header):
    r = _create(me_client, auth_header())
    assert r.status_code == 201, r.text
    b = r.json()
    assert b["name"] == "My build"
    gpu = _item(b, "gpu")
    assert gpu["part_id"] == GPU1
    assert gpu["qty"] == 1
    assert gpu["source"] == "czone"
    assert gpu["url"] == "https://czone.com.pk/product/rtx-4060-0"
    assert gpu["name"] == "Asus GeForce RTX 4060 0"
    assert gpu["category"] == "gpu"
    assert gpu["price_at_save"] == 80000
    assert gpu["check"] is None
    assert set(gpu) >= {"slot", "qty", "part_id", "source", "url", "name", "category",
                        "thumbnail_url", "price_at_save", "check", "current"}


def test_create_rejects_client_price(me_client, auth_header):
    r = _create(me_client, auth_header(), slots={"gpu": {"id": GPU1, "qty": 1, "price_at_save": 1}})
    assert r.status_code == 422


def test_create_ignores_nothing_but_id_and_qty(me_client, auth_header):
    r = _create(me_client, auth_header(), slots={"gpu": {"id": GPU1, "qty": 2}})
    assert _item(r.json(), "gpu")["price_at_save"] == 80000
    assert _item(r.json(), "gpu")["qty"] == 2


def test_unknown_part_is_400(me_client, auth_header):
    r = _create(me_client, auth_header(), slots={"gpu": {"id": 999999, "qty": 1}})
    assert r.status_code == 400


@pytest.mark.parametrize("slots", [
    {"gpu": {"id": GPU1, "qty": 0}},
    {"gpu": {"id": GPU1, "qty": 5}},
    {"monitor": {"id": GPU1, "qty": 1}},
    {"gpu": {"id": "1", "qty": 1}},
])
def test_bad_slots_are_rejected(me_client, auth_header, slots):
    assert _create(me_client, auth_header(), slots=slots).status_code == 422


@pytest.mark.parametrize("name", ["", "x" * 81])
def test_bad_name_is_rejected(me_client, auth_header, name):
    assert _create(me_client, auth_header(), name=name).status_code == 422


def test_51st_build_is_409(me_client, auth_header):
    hdr = auth_header()
    for i in range(50):
        assert _create(me_client, hdr, name=f"b{i}", slots={}).status_code == 201
    assert _create(me_client, hdr, name="one too many", slots={}).status_code == 409
    # another user is unaffected
    assert _create(me_client, auth_header("user-b"), slots={}).status_code == 201


def test_list_returns_only_own_builds(me_client, auth_header):
    _create(me_client, auth_header("user-a"), name="mine")
    _create(me_client, auth_header("user-b"), name="theirs")
    r = me_client.get("/api/me/builds", headers=auth_header("user-a"))
    assert r.status_code == 200
    builds = r.json()["builds"]
    assert [b["name"] for b in builds] == ["mine"]
    assert {"id", "name", "created_at", "updated_at", "last_checked_at", "items"} <= set(builds[0])


def test_other_users_build_is_404(me_client, auth_header):
    bid = _create(me_client, auth_header("user-a")).json()["id"]
    other = auth_header("user-b")
    assert me_client.get(f"/api/me/builds/{bid}", headers=other).status_code == 404
    assert me_client.put(f"/api/me/builds/{bid}", json={"name": "x", "slots": {}},
                         headers=other).status_code == 404
    assert me_client.delete(f"/api/me/builds/{bid}", headers=other).status_code == 404
    # still there for its owner
    assert me_client.get(f"/api/me/builds/{bid}", headers=auth_header("user-a")).status_code == 200


def test_delete_build(me_client, auth_header):
    hdr = auth_header()
    bid = _create(me_client, hdr).json()["id"]
    assert me_client.delete(f"/api/me/builds/{bid}", headers=hdr).status_code == 200
    assert me_client.get(f"/api/me/builds/{bid}", headers=hdr).status_code == 404


def test_put_keeps_unchanged_and_resets_swapped(me_client, auth_header, seeded_db, set_part):
    hdr = auth_header()
    bid = _create(me_client, hdr).json()["id"]

    # Give both items a check, then move the site price so a re-fill would show.
    from db.database import Database

    db = Database(seeded_db)
    b = db.get_saved_build("user-a", bid)
    for it in b["items"]:
        it["check"] = {"status": "ok", "price_pkr": 1, "in_stock": True,
                       "checked_at": "2026-12-01T10:00:00Z"}
    assert db.set_build_checks("user-a", bid, b["items"], "2026-12-01T10:00:00Z")
    db.close()
    set_part(GPU1, latest_price=70000)

    r = me_client.put(f"/api/me/builds/{bid}", json={
        "name": "renamed",
        "slots": {"gpu": {"id": GPU1, "qty": 2}, "cpu": {"id": CPU1 + 1, "qty": 1}},
    }, headers=hdr)
    assert r.status_code == 200, r.text
    b = r.json()
    assert b["name"] == "renamed"
    gpu = _item(b, "gpu")
    assert gpu["qty"] == 2
    assert gpu["price_at_save"] == 80000          # kept, not re-filled
    assert gpu["check"]["price_pkr"] == 1          # kept
    cpu = _item(b, "cpu")
    assert cpu["part_id"] == CPU1 + 1
    assert cpu["price_at_save"] == 60500           # fresh from parts
    assert cpu["check"] is None
    assert b["last_checked_at"] == "2026-12-01T10:00:00Z"


def test_put_can_drop_a_slot(me_client, auth_header):
    hdr = auth_header()
    bid = _create(me_client, hdr).json()["id"]
    r = me_client.put(f"/api/me/builds/{bid}", json={"name": "x", "slots": {"gpu": {"id": GPU1, "qty": 1}}},
                      headers=hdr)
    assert [i["slot"] for i in r.json()["items"]] == ["gpu"]


def _with_check(seeded_db, bid, check):
    from db.database import Database

    db = Database(seeded_db)
    b = db.get_saved_build("user-a", bid)
    for it in b["items"]:
        it["check"] = dict(check)
    db.set_build_checks("user-a", bid, b["items"], check["checked_at"])
    db.close()


def test_current_uses_check_when_newer(me_client, auth_header, seeded_db, set_part):
    hdr = auth_header()
    bid = _create(me_client, hdr, slots={"gpu": {"id": GPU1, "qty": 1}}).json()["id"]
    set_part(GPU1, last_seen_at="2026-11-27T00:00:00Z")
    _with_check(seeded_db, bid, {"status": "ok", "price_pkr": 82000, "in_stock": True,
                                 "checked_at": "2026-12-01T10:00:00Z"})
    cur = _item(me_client.get(f"/api/me/builds/{bid}", headers=hdr).json(), "gpu")["current"]
    assert cur == {"price_pkr": 82000, "in_stock": True, "as_of": "2026-12-01T10:00:00Z", "from": "check"}


def test_current_uses_site_when_newer(me_client, auth_header, seeded_db, set_part):
    hdr = auth_header()
    bid = _create(me_client, hdr, slots={"gpu": {"id": GPU1, "qty": 1}}).json()["id"]
    _with_check(seeded_db, bid, {"status": "ok", "price_pkr": 82000, "in_stock": True,
                                 "checked_at": "2026-12-01T10:00:00Z"})
    set_part(GPU1, last_seen_at="2026-12-04T00:00:00Z", latest_price=79000)
    cur = _item(me_client.get(f"/api/me/builds/{bid}", headers=hdr).json(), "gpu")["current"]
    assert cur == {"price_pkr": 79000, "in_stock": True, "as_of": "2026-12-04T00:00:00Z", "from": "site"}


def test_current_inactive_part_is_out_of_stock(me_client, auth_header, set_part):
    hdr = auth_header()
    bid = _create(me_client, hdr, slots={"gpu": {"id": GPU1, "qty": 1}}).json()["id"]
    set_part(GPU1, is_active=0, delisted_at="2026-12-05T00:00:00Z")
    cur = _item(me_client.get(f"/api/me/builds/{bid}", headers=hdr).json(), "gpu")["current"]
    assert cur["in_stock"] is False
    assert cur["from"] == "site"
    assert cur["as_of"] == "2026-12-05T00:00:00Z"
    assert cur["price_pkr"] == 80000               # last known price still counts


def test_current_without_check_is_site(me_client, auth_header):
    hdr = auth_header()
    bid = _create(me_client, hdr, slots={"gpu": {"id": GPU1, "qty": 1}}).json()["id"]
    cur = _item(me_client.get(f"/api/me/builds/{bid}", headers=hdr).json(), "gpu")["current"]
    assert cur == {"price_pkr": 80000, "in_stock": True, "as_of": "2026-08-14T00:00:00Z", "from": "site"}


def test_every_response_is_private_no_store(me_client, auth_header):
    hdr = auth_header()
    responses = [_create(me_client, hdr)]
    bid = responses[0].json()["id"]
    responses += [
        me_client.get("/api/me/builds", headers=hdr),
        me_client.get(f"/api/me/builds/{bid}", headers=hdr),
        me_client.put(f"/api/me/builds/{bid}", json={"name": "x", "slots": {}}, headers=hdr),
        me_client.get("/api/me/builds/999999", headers=hdr),
        me_client.post("/api/me/builds", json={"bad": 1}, headers=hdr),
        me_client.get("/api/me/builds"),
        me_client.delete(f"/api/me/builds/{bid}", headers=hdr),
        me_client.get("/api/me/bookmarks", headers=hdr),
        me_client.put(f"/api/me/bookmarks/{GPU1}", headers=hdr),
        me_client.delete("/api/me/data", headers=hdr),
    ]
    for r in responses:
        assert r.headers.get("Cache-Control") == "private, no-store", (r.request.method, r.request.url)
