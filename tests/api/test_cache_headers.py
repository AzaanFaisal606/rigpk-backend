"""
The catalogue changes once a week. Serving it with no cache headers means every
visitor re-fetches everything, and Cloudflare (which fronts Render) cannot help.
"""
import pytest


@pytest.mark.parametrize("path,expected_max_age", [
    ("/api/parts?category=gpu&limit=5", 900),
    ("/api/parts/filters?category=gpu", 3600),
    ("/api/trends/groups?category=gpu", 3600),
    ("/api/prebuilts", 900),
    ("/api/stats", 300),
])
def test_read_endpoints_are_cacheable(client, path, expected_max_age):
    r = client.get(path)
    cc = r.headers.get("Cache-Control", "")
    assert f"max-age={expected_max_age}" in cc, f"{path} -> {cc!r}"


def test_search_index_keeps_its_own_header(client):
    cc = client.get("/api/search-index?category=gpu").headers["Cache-Control"]
    assert cc == "public, max-age=3600, stale-while-revalidate=3600"


@pytest.mark.parametrize("path", ["/api/parts/1", "/api/parts/1/details"])
def test_stock_is_never_served_stale(client, path):
    assert client.get(path).headers["Cache-Control"] == "public, max-age=300"


def test_writes_are_never_cached(client):
    ids = [i["id"] for i in client.get("/api/parts?category=gpu&limit=1").json()["items"]]
    r = client.post("/api/builds/share", json={"gpu": ids[0]})
    assert "no-store" in r.headers["Cache-Control"]


def test_shared_build_lookup_is_private_no_store(client):
    ids = [i["id"] for i in client.get("/api/parts?category=gpu&limit=1").json()["items"]]
    share = client.post("/api/builds/share", json={"gpu": ids[0]})
    code = share.json()["code"]

    r = client.get(f"/api/builds/share/{code}")
    assert r.status_code == 200
    body = r.json()
    assert body["gpu"]["id"] == ids[0]

    cc = r.headers["Cache-Control"]
    assert "private" in cc
    assert "no-store" in cc
