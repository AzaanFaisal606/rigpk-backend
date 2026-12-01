"""
Live availability check (scrapers/live/): per-retailer lookups, response
classification, pacing/cooldown, webx token and id caching, and the
check_parts() contract.

Fixtures are real replies captured 2026-12-01 from this repo's bot UA:
tests/fixtures/json/live/ (Store API ?slug=, Shopify .js, webx GetURLType /
GetProductDetail; the webx token is REDACTED) and tests/fixtures/html/live/
(zah product pages, trimmed by script to canonical + JSON-LD + the product
block + one related card; a Cloudflare 403 block page with the IP redacted).
"Price changed" cases edit a copy of a fixture in the test, never the file.

No network: a fake transport answers every request, and the scrapers
conftest blocks urlopen as a backstop.
"""
import base64
import copy
import json
import threading
import time
import urllib.parse
from pathlib import Path

import pytest

from scrapers.base_scraper import BaseScraper
from scrapers.live import STATUSES, LiveChecker
from scrapers.live.fetch import COOLDOWN_403, DeadlineExceeded, LiveFetcher
from scrapers.live.sources import WebxSession, webx_path

FIX = Path(__file__).resolve().parent.parent / "fixtures"
JSON_DIR = FIX / "json" / "live"
HTML_DIR = FIX / "html" / "live"


def jload(name):
    return json.loads((JSON_DIR / name).read_text(encoding="utf-8"))


def html(name):
    return (HTML_DIR / name).read_text(encoding="utf-8")


def fake_jwt(life=900, iat=1_796_148_274):
    def b64(obj):
        return base64.urlsafe_b64encode(json.dumps(obj).encode()).decode().rstrip("=")
    return f"{b64({'alg': 'HS256'})}.{b64({'WebID': '87161', 'iat': iat, 'exp': iat + life})}.sig"


# ----------------------------------------------------------------------
# fakes
# ----------------------------------------------------------------------

class FakeClock:
    """Monotonic clock + sleep that only advance when told to."""

    def __init__(self):
        self.t = 1000.0
        self.lock = threading.Lock()

    def __call__(self):
        with self.lock:
            return self.t

    def sleep(self, s):
        with self.lock:
            self.t += s


class FakeTransport:
    """
    routes: list of (match, reply). `match` is a substring of the request URL
    or a callable(url) -> bool. `reply` is (status, body[, headers]) or a list
    of those, served in order (the last one repeats).
    """

    def __init__(self, routes):
        self.routes = routes
        self.calls = []        # (url, headers)
        self.served = {}

    def __call__(self, url, headers, timeout, read_deadline):
        self.calls.append((url, headers))
        for i, (match, reply) in enumerate(self.routes):
            if (match(url) if callable(match) else match in url):
                if isinstance(reply, list):
                    n = self.served.get(i, 0)
                    self.served[i] = n + 1
                    reply = reply[min(n, len(reply) - 1)]
                status, body, *hdrs = reply
                if not isinstance(body, (str, bytes)):
                    body = json.dumps(body)
                if isinstance(body, str):
                    body = body.encode("utf-8")
                return status, (hdrs[0] if hdrs else {}), body, url
        raise AssertionError(f"unexpected request: {url}")

    def urls(self, needle=""):
        return [u for u, _ in self.calls if needle in u]


def make_checker(routes, clock=None, wall=None):
    clock = clock or FakeClock()
    transport = FakeTransport(routes)
    fetcher = LiveFetcher(transport=transport, clock=clock, sleep=clock.sleep,
                          jitter=lambda a, b: 1.0)
    session = WebxSession(wall_clock=wall or (lambda: 1_796_148_300.0))
    return LiveChecker(fetcher=fetcher, webx=session), transport, clock


def one(checker, source, url, deadline=10.0):
    [r] = checker.check_parts([{"part_id": 7, "source": source, "url": url}], deadline=deadline)
    assert r["part_id"] == 7
    assert r["status"] in STATUSES
    return r


@pytest.fixture(autouse=True)
def no_real_transport(monkeypatch):
    import scrapers.live.fetch as f

    def _blocked(*a, **k):
        raise RuntimeError("network blocked in tests")
    monkeypatch.setattr(f, "urllib_transport", _blocked)


def cf_403():
    return (403, html("cloudflare_block_403.html"), {"server": "cloudflare"})


# ----------------------------------------------------------------------
# WooCommerce Store API
# ----------------------------------------------------------------------

AMD_IN = "https://amdhouse.pk/product/zotac-geforce-rtx-4070-12gd6-moon-white-oc-graphics-card-used-in-1-month-warranty/"
AMD_OUT = "https://amdhouse.pk/product/used-amd-xfx-swift-rx-9070-xt-16gb-gddr6-triple-fan-gaming-edition-new-in-1-months-warranty/"


def test_woo_in_stock():
    c, t, _ = make_checker([("amdhouse.pk/wp-json", (200, jload("woo_amd_slug_instock.json")))])
    r = one(c, "amdhouse.pk", AMD_IN)
    assert (r["status"], r["in_stock"], r["price_pkr"]) == ("ok", True, 190000)
    q = urllib.parse.parse_qs(urllib.parse.urlsplit(t.urls()[0]).query)
    assert q == {"slug": ["zotac-geforce-rtx-4070-12gd6-moon-white-oc-graphics-card-used-in-1-month-warranty"]}


def test_woo_out_of_stock_has_no_price():
    c, _, _ = make_checker([("amdhouse.pk/wp-json", (200, jload("woo_amd_slug_outofstock.json")))])
    r = one(c, "amdhouse.pk", AMD_OUT)
    assert (r["status"], r["in_stock"], r["price_pkr"], r["detail"]) == ("ok", False, None, "out of stock")


def test_woo_price_changed_follows_the_live_sale_price():
    item = jload("woo_amd_slug_instock.json")[0]
    item = copy.deepcopy(item)
    item["prices"]["price"] = "182500"
    item["prices"]["sale_price"] = "182500"
    c, _, _ = make_checker([("amdhouse.pk/wp-json", (200, [item]))])
    assert one(c, "amdhouse.pk", AMD_IN)["price_pkr"] == 182500


def test_woo_minor_units():
    items = jload("woo_techmatched_slug_instock.json")
    assert items[0]["prices"]["currency_minor_unit"] == 2
    c, _, _ = make_checker([("techmatched.pk/wp-json", (200, items))])
    r = one(c, "techmatched.pk", items[0]["permalink"])
    assert (r["status"], r["in_stock"], r["price_pkr"]) == ("ok", True, 219999)


def test_woo_call_for_price_is_not_in_stock():
    item = copy.deepcopy(jload("woo_amd_slug_instock.json")[0])
    item["prices"]["price"] = "0"
    c, _, _ = make_checker([("amdhouse.pk/wp-json", (200, [item]))])
    r = one(c, "amdhouse.pk", AMD_IN)
    assert (r["status"], r["in_stock"], r["price_pkr"], r["detail"]) == ("ok", False, None, "call for price")


def test_woo_not_found_is_an_empty_list():
    c, _, _ = make_checker([("amdhouse.pk/wp-json", (200, []))])
    r = one(c, "amdhouse.pk", "https://amdhouse.pk/product/gone-forever/")
    assert (r["status"], r["in_stock"], r["price_pkr"]) == ("not_found", None, None)


def test_woo_parts_at_one_store_are_one_request_and_matched_by_slug():
    a = jload("woo_amd_slug_instock.json")[0]
    b = jload("woo_amd_slug_outofstock.json")[0]
    c, t, _ = make_checker([("amdhouse.pk/wp-json", (200, [b, a]))])   # API order != ours
    res = c.check_parts([
        {"part_id": 1, "source": "amdhouse.pk", "url": AMD_IN},
        {"part_id": 2, "source": "amd", "url": AMD_OUT},
        {"part_id": 3, "source": "amdhouse.pk", "url": "https://amdhouse.pk/product/not-there/"},
    ])
    assert len(t.calls) == 1
    query = urllib.parse.urlsplit(t.calls[0][0]).query
    assert "per_page" not in query and "stock_status" not in query
    assert [(r["part_id"], r["status"], r["price_pkr"]) for r in res] == [
        (1, "ok", 190000), (2, "ok", None), (3, "not_found", None)]


def test_woo_rbt_nested_permalink_uses_last_segment():
    c, t, _ = make_checker([("rbtechngames.com/wp-json", (200, []))])
    one(c, "rbtechngames.com", "https://rbtechngames.com/shop-2/computers/graphics-card/some-card-used/")
    assert "slug=some-card-used" in t.urls()[0]


def test_woo_error_object_is_error_not_not_found():
    c, _, _ = make_checker([("amdhouse.pk/wp-json", (200, {"code": "rest_no_route", "message": "No route"}))])
    assert one(c, "amdhouse.pk", AMD_IN)["status"] == "error"


def test_woo_blocked_by_cloudflare_then_cools_down_without_requests():
    c, t, clock = make_checker([("techarc.pk/wp-json", cf_403())])
    url = "https://techarc.pk/some-gpu/"
    r = one(c, "techarc.pk", url)
    assert (r["status"], r["price_pkr"], r["in_stock"]) == ("blocked", None, None)
    assert "Cloudflare" in r["detail"]
    r2 = one(c, "techarc.pk", url)
    assert r2["status"] == "blocked" and "cooling down" in r2["detail"]
    assert len(t.calls) == 1, "a blocked host must not be asked again during its cooldown"
    clock.sleep(COOLDOWN_403 + 1)
    one(c, "techarc.pk", url)
    assert len(t.calls) == 2, "the cooldown must expire (BaseScraper's breaker never does)"


def test_woo_429_is_blocked_and_honours_retry_after():
    c, t, clock = make_checker([("amdhouse.pk/wp-json", (429, "slow down", {"retry-after": "30"}))])
    assert one(c, "amdhouse.pk", AMD_IN)["status"] == "blocked"
    clock.sleep(10)
    assert "cooling down" in one(c, "amdhouse.pk", AMD_IN)["detail"]
    clock.sleep(25)
    one(c, "amdhouse.pk", AMD_IN)
    assert len(t.calls) == 2


def test_challenge_page_with_200_is_blocked():
    page = "<html><head><title>Just a moment...</title></head><body>cf</body></html>"
    c, _, _ = make_checker([("redtech.pk", (200, page))])
    assert one(c, "redtech.pk", "https://redtech.pk/product/x/")["status"] == "blocked"


def test_5xx_is_error():
    c, _, _ = make_checker([("redtech.pk", (502, "bad gateway"))])
    r = one(c, "redtech.pk", "https://redtech.pk/product/x/")
    assert r["status"] == "error" and "502" in r["detail"]


# ----------------------------------------------------------------------
# pakbyte (Shopify .js)
# ----------------------------------------------------------------------

PAK = "https://www.pakbyte.pk/products/"


def test_pakbyte_in_stock():
    d = jload("shopify_pakbyte_js_instock.json")
    c, t, _ = make_checker([(".js", (200, d))])
    r = one(c, "pakbyte.pk", PAK + d["handle"])
    assert (r["status"], r["in_stock"], r["price_pkr"]) == ("ok", True, 117990)
    assert t.urls()[0] == PAK + d["handle"] + ".js"


def test_pakbyte_sold_out():
    d = jload("shopify_pakbyte_js_soldout.json")
    c, _, _ = make_checker([(".js", (200, d))])
    r = one(c, "pakbyte.pk", PAK + d["handle"])
    assert (r["status"], r["in_stock"], r["price_pkr"], r["detail"]) == ("ok", False, None, "sold out")


def test_pakbyte_cheapest_available_variant_like_the_scraper():
    d = copy.deepcopy(jload("shopify_pakbyte_js_multivariant_soldout.json"))
    prices = sorted(v["price"] for v in d["variants"])
    assert len(prices) == 2 and not any(v["available"] for v in d["variants"])
    c, _, _ = make_checker([(".js", (200, d))])
    assert one(c, "pakbyte.pk", PAK + d["handle"])["in_stock"] is False
    # the dearer variant comes back in stock: it is the only buyable one
    for v in d["variants"]:
        v["available"] = v["price"] == prices[1]
    c, _, _ = make_checker([(".js", (200, d))])
    assert one(c, "pakbyte.pk", PAK + d["handle"])["price_pkr"] == prices[1] // 100


def test_pakbyte_price_changed():
    d = copy.deepcopy(jload("shopify_pakbyte_js_instock.json"))
    d["variants"][0]["price"] = 11250050      # paisa: Rs 112,500.50 -> 112500, as int(float()) does
    c, _, _ = make_checker([(".js", (200, d))])
    assert one(c, "pakbyte.pk", PAK + d["handle"])["price_pkr"] == 112500


def test_pakbyte_non_ascii_handle_keeps_stored_encoding():
    d = jload("shopify_pakbyte_js_nonascii.json")
    stored = PAK + urllib.parse.quote(d["handle"])
    c, t, _ = make_checker([(".js", (200, d))])
    r = one(c, "pakbyte.pk", stored)
    assert (r["status"], r["price_pkr"]) == ("ok", 108000)
    assert t.urls()[0] == stored + ".js"


def test_pakbyte_404_is_not_found():
    c, _, _ = make_checker([(".js", (404, "Not Found"))])
    assert one(c, "pakbyte.pk", PAK + "gone")["status"] == "not_found"


def test_pakbyte_blocked():
    c, _, _ = make_checker([(".js", cf_403())])
    assert one(c, "pakbyte.pk", PAK + "x")["status"] == "blocked"


# ----------------------------------------------------------------------
# zah (product page HTML)
# ----------------------------------------------------------------------

ZAH_IN = "https://zahcomputers.pk/product/zotac-gaming-geforce-rtx-3070-twin-edge-oc-lhr-8gb-gddr6-graphics-card/"
ZAH_OUT = "https://zahcomputers.pk/product/hp-27-inch-display-27f/"
ZAH_CALL = "https://zahcomputers.pk/product/zotac-gaming-geforce-rtx-5090-amp-extreme-infinity-32gb-gddr7-graphics-card/"


def test_zah_in_stock_reads_the_product_block_not_related_cards():
    page = html("zah_product_instock.html")
    assert page.count("Price-module__t6ZpWW__now") > 1      # a related card is in the fixture
    c, t, _ = make_checker([("zahcomputers.pk", (200, page))])
    r = one(c, "zahcomputers.pk", ZAH_IN)
    assert (r["status"], r["in_stock"], r["price_pkr"]) == ("ok", True, 110000)
    assert t.urls() == [ZAH_IN]
    assert "wp-json" not in t.urls()[0]


def test_zah_out_of_stock():
    c, _, _ = make_checker([("zahcomputers.pk", (200, html("zah_product_outofstock.html")))])
    r = one(c, "zahcomputers.pk", ZAH_OUT)
    assert (r["status"], r["in_stock"], r["price_pkr"], r["detail"]) == ("ok", False, None, "Pre-order / Call")


def test_zah_call_for_price_even_though_json_ld_says_in_stock():
    page = html("zah_product_callforprice.html")
    assert "schema.org/InStock" in page
    c, _, _ = make_checker([("zahcomputers.pk", (200, page))])
    r = one(c, "zahcomputers.pk", ZAH_CALL)
    assert (r["status"], r["in_stock"], r["price_pkr"], r["detail"]) == ("ok", False, None, "call for price")


def test_zah_price_changed():
    page = html("zah_product_instock.html").replace(
        'id="pdpPriceDisplay">Rs 110,000<', 'id="pdpPriceDisplay">Rs 104,500<')
    c, _, _ = make_checker([("zahcomputers.pk", (200, page))])
    assert one(c, "zahcomputers.pk", ZAH_IN)["price_pkr"] == 104500


def test_zah_falls_back_to_json_ld_without_the_product_block():
    page = html("zah_product_instock.html").replace('id="pdpPriceDisplay"', 'id="renamed"')
    c, _, _ = make_checker([("zahcomputers.pk", (200, page))])
    r = one(c, "zahcomputers.pk", ZAH_IN)
    assert (r["status"], r["in_stock"], r["price_pkr"]) == ("ok", True, 110000)


def test_zah_not_found():
    c, _, _ = make_checker([("zahcomputers.pk", (404, "<html>404</html>"))])
    assert one(c, "zahcomputers.pk", ZAH_IN)["status"] == "not_found"


def test_zah_redirect_to_a_non_product_page_is_not_found():
    def transport(url, headers, timeout, rd):
        return 200, {}, b'<html><link rel="canonical" href="https://zahcomputers.pk/shop/"></html>', "https://zahcomputers.pk/shop/"
    clock = FakeClock()
    c = LiveChecker(fetcher=LiveFetcher(transport=transport, clock=clock, sleep=clock.sleep))
    assert one(c, "zahcomputers.pk", ZAH_IN)["status"] == "not_found"


def test_zah_cloudflare_block_is_blocked_not_error():
    c, _, _ = make_checker([("zahcomputers.pk", cf_403())])
    r = one(c, "zahcomputers.pk", ZAH_IN)
    assert r["status"] == "blocked" and "Cloudflare" in r["detail"]


def test_zah_page_without_product_markers_is_error():
    c, _, _ = make_checker([("zahcomputers.pk", (200, "<html><body>maintenance</body></html>"))])
    assert one(c, "zahcomputers.pk", ZAH_IN)["status"] == "error"


# ----------------------------------------------------------------------
# webx: czone + junaid
# ----------------------------------------------------------------------

CZ_IN = ("https://www.czone.com.pk/motherboards-amd-am4-socket-gigabyte-a520m-k-v2-motherboard-amd-a520-"
         "pcie-gen3-x4-m-2-dual-channel-ddr4-gbe-lan-8-channel-hd-audio-hdmi-and-d-sub-am4-pakistan-p.19957.aspx")
CZ_OUT = "https://www.czone.com.pk/asus-prime-a520m-k"
JN_IN = "https://www.junaidtech.pk//product/asus-geforce-gt-730-2gb-graphics-card"
JN_OUT = "https://www.junaidtech.pk//product/galax-rtx-4060-ex-oc-8gb-graphics-card"


def webinfo(token=None):
    d = jload("webx_czone_webinfo.json")
    d["tokens"]["accessToken"] = token or fake_jwt()
    return (200, d)


def urltype_for(product_detail_fixture):
    """A GetURLType reply pointing at the product in a detail fixture."""
    d = jload("webx_czone_urltype_product.json")
    d["data"]["itemID"] = jload(product_detail_fixture)["data"]["productID"]
    return (200, d)


def webx_routes(detail_fixture, detail=None):
    return [
        ("/Web/GetWebInfo", webinfo()),
        ("/Web/GetURLType", urltype_for(detail_fixture)),
        ("/Product/GetProductDetail", detail or (200, jload(detail_fixture))),
    ]


def test_czone_in_stock_via_urltype_then_detail():
    c, t, _ = make_checker(webx_routes("webx_czone_detail_instock.json"))
    r = one(c, "czone.com.pk", CZ_IN)
    assert (r["status"], r["in_stock"], r["price_pkr"], r["detail"]) == ("ok", True, 19990, "")
    assert [u.split("/api/")[1].split("?")[0] for u in t.urls()] == [
        "Web/GetWebInfo", "Web/GetURLType", "Product/GetProductDetail"]
    assert "Domain=www.czone.com.pk" in t.urls()[0]
    assert t.calls[1][1]["Authorization"].startswith("Bearer ")
    assert "ProductID=2509147" in t.urls()[2]


def test_czone_out_of_stock():
    c, _, _ = make_checker(webx_routes("webx_czone_detail_outofstock.json"))
    r = one(c, "czone.com.pk", CZ_OUT)
    assert (r["status"], r["in_stock"], r["price_pkr"], r["detail"]) == ("ok", False, None, "Out of Stock")


def test_czone_on_order_only_is_listed_like_the_scraper():
    d = jload("webx_czone_detail_instock.json")
    d["data"]["productStock"].update(stockStatusID="3", stockStatus="onorderonly", availability="On Order Only")
    c, _, _ = make_checker(webx_routes("webx_czone_detail_instock.json", detail=(200, d)))
    r = one(c, "czone.com.pk", CZ_IN)
    assert (r["status"], r["in_stock"], r["price_pkr"], r["detail"]) == ("ok", True, 19990, "on order only")


def test_czone_hidden_price_is_none_but_in_stock():
    d = jload("webx_czone_detail_instock.json")
    d["data"]["productPrice"]["isHidePrice"] = "1"
    c, _, _ = make_checker(webx_routes("webx_czone_detail_instock.json", detail=(200, d)))
    r = one(c, "czone.com.pk", CZ_IN)
    assert (r["status"], r["in_stock"], r["price_pkr"], r["detail"]) == ("ok", True, None, "price hidden")


def test_czone_price_changed():
    d = jload("webx_czone_detail_instock.json")
    d["data"]["productPrice"]["price"] = "18750.00"
    c, _, _ = make_checker(webx_routes("webx_czone_detail_instock.json", detail=(200, d)))
    assert one(c, "czone.com.pk", CZ_IN)["price_pkr"] == 18750


def test_czone_unknown_url_is_not_found():
    c, t, _ = make_checker([("/Web/GetWebInfo", webinfo()),
                            ("/Web/GetURLType", (200, jload("webx_urltype_missing.json")))])
    r = one(c, "czone.com.pk", "https://www.czone.com.pk/rigpk-not-a-product-xyz")
    assert r["status"] == "not_found"
    assert not t.urls("GetProductDetail")


def test_czone_url_that_became_a_category_is_not_found():
    c, _, _ = make_checker([("/Web/GetWebInfo", webinfo()),
                            ("/Web/GetURLType", (200, jload("webx_czone_urltype_category.json")))])
    r = one(c, "czone.com.pk", CZ_IN)
    assert r["status"] == "not_found" and "category" in r["detail"]


def test_czone_detail_null_is_not_found():
    c, _, _ = make_checker(webx_routes("webx_czone_detail_instock.json",
                                       detail=(200, jload("webx_detail_missing.json"))))
    assert one(c, "czone.com.pk", CZ_IN)["status"] == "not_found"


def test_webx_token_and_id_are_reused_across_checks():
    c, t, _ = make_checker(webx_routes("webx_czone_detail_instock.json"))
    one(c, "czone.com.pk", CZ_IN)
    one(c, "czone.com.pk", CZ_IN)
    assert len(t.urls("GetWebInfo")) == 1
    assert len(t.urls("GetURLType")) == 1
    assert len(t.urls("GetProductDetail")) == 2


def test_webx_token_refreshed_after_it_expires():
    now = [1_796_148_300.0]
    c, t, _ = make_checker(webx_routes("webx_czone_detail_instock.json"), wall=lambda: now[0])
    one(c, "czone.com.pk", CZ_IN)
    now[0] += 900 - 30            # inside the 60 s slack before expiry
    one(c, "czone.com.pk", CZ_IN)
    assert len(t.urls("GetWebInfo")) == 2


def test_webx_401_gets_a_new_token_and_retries_once():
    routes = webx_routes("webx_czone_detail_instock.json",
                         detail=[(401, ""), (200, jload("webx_czone_detail_instock.json"))])
    c, t, _ = make_checker(routes)
    r = one(c, "czone.com.pk", CZ_IN)
    assert (r["status"], r["price_pkr"]) == ("ok", 19990)
    assert len(t.urls("GetWebInfo")) == 2


def test_webx_api_blocked():
    c, _, _ = make_checker([("/Web/GetWebInfo", cf_403())])
    assert one(c, "czone.com.pk", CZ_IN)["status"] == "blocked"


def test_webx_tokens_are_per_store():
    routes = webx_routes("webx_junaid_detail_instock.json")
    c, t, _ = make_checker(routes)
    one(c, "czone.com.pk", CZ_IN)
    one(c, "junaidtech.pk", JN_IN)
    domains = [urllib.parse.parse_qs(urllib.parse.urlsplit(u).query)["Domain"][0] for u in t.urls("GetWebInfo")]
    assert domains == ["www.czone.com.pk", "www.junaidtech.pk"]


def test_junaid_in_stock_double_slash_url():
    c, t, _ = make_checker(webx_routes("webx_junaid_detail_instock.json"))
    r = one(c, "junaidtech.pk", JN_IN)
    assert (r["status"], r["in_stock"], r["price_pkr"]) == ("ok", True, 14999)
    sent = urllib.parse.parse_qs(urllib.parse.urlsplit(t.urls("GetURLType")[0]).query)["URL"][0]
    assert sent == "/product/asus-geforce-gt-730-2gb-graphics-card"
    assert t.calls[1][1]["Referer"] == "https://www.junaidtech.pk/"


def test_junaid_out_of_stock():
    c, _, _ = make_checker(webx_routes("webx_junaid_detail_outofstock.json"))
    r = one(c, "junaidtech.pk", JN_OUT)
    assert (r["status"], r["in_stock"], r["price_pkr"]) == ("ok", False, None)


def test_junaid_on_order_only_is_not_listed_like_the_scraper():
    """The junaid scrape asks the API for stockStatus "1" (in stock) only."""
    d = jload("webx_junaid_detail_instock.json")
    d["data"]["productStock"].update(stockStatus="onorderonly", availability="On Order Only")
    c, _, _ = make_checker(webx_routes("webx_junaid_detail_instock.json", detail=(200, d)))
    r = one(c, "junaidtech.pk", JN_IN)
    assert (r["in_stock"], r["price_pkr"], r["detail"]) == (False, None, "On Order Only")


def test_junaid_price_changed():
    d = jload("webx_junaid_detail_instock.json")
    d["data"]["productPrice"]["price"] = "13999.00"
    c, _, _ = make_checker(webx_routes("webx_junaid_detail_instock.json", detail=(200, d)))
    assert one(c, "junaidtech.pk", JN_IN)["price_pkr"] == 13999


@pytest.mark.parametrize("url,path", [
    ("https://www.junaidtech.pk//product/x-y", "/product/x-y"),
    ("https://www.junaidtech.pk/product/x-y", "/product/x-y"),
    ("http://www.czone.com.pk/a-ryzen™-5000-p.1.aspx", "/a-ryzen™-5000-p.1.aspx"),
    ("https://www.czone.com.pk/a-ryzen%E2%84%A2-5000-p.1.aspx", "/a-ryzen™-5000-p.1.aspx"),
])
def test_webx_path(url, path):
    assert webx_path(url) == path


# ----------------------------------------------------------------------
# check_parts contract
# ----------------------------------------------------------------------

def test_result_shape_and_input_order():
    c, _, _ = make_checker([("amdhouse.pk/wp-json", (200, jload("woo_amd_slug_instock.json")))])
    res = c.check_parts([
        {"part_id": "b", "source": "newegg.com", "url": "https://newegg.com/x"},
        {"part_id": "a", "source": "amdhouse.pk", "url": AMD_IN},
        {"part_id": "c", "source": "czone.com.pk", "url": ""},
    ])
    assert [r["part_id"] for r in res] == ["b", "a", "c"]
    assert [r["status"] for r in res] == ["unsupported", "ok", "error"]
    for r in res:
        assert set(r) == {"part_id", "status", "price_pkr", "in_stock", "checked_at", "detail"}
        assert r["checked_at"].endswith("+00:00")
    assert res[0]["price_pkr"] is None and res[0]["in_stock"] is None


def test_same_url_twice_is_asked_once():
    d = jload("shopify_pakbyte_js_instock.json")
    c, t, _ = make_checker([(".js", (200, d))])
    res = c.check_parts([{"part_id": i, "source": "pakbyte.pk", "url": PAK + d["handle"]} for i in (1, 2)])
    assert len(t.calls) == 1
    assert [r["price_pkr"] for r in res] == [117990, 117990]


def test_same_host_requests_are_paced():
    clock = FakeClock()
    d = jload("shopify_pakbyte_js_instock.json")
    c, t, clock = make_checker([(".js", (200, d))], clock=clock)
    c.check_parts([{"part_id": i, "source": "pakbyte.pk", "url": f"{PAK}h{i}"} for i in range(3)])
    # jitter pinned to 1.0: 3 requests to one host = 2 gaps of REQUEST_DELAY
    assert clock() - 1000.0 == pytest.approx(2 * BaseScraper.REQUEST_DELAY)


def test_bot_user_agent_never_a_browser():
    c, t, _ = make_checker([("amdhouse.pk/wp-json", (200, []))])
    one(c, "amdhouse.pk", AMD_IN)
    ua = t.calls[0][1]["User-Agent"]
    assert ua == BaseScraper.USER_AGENT
    assert "Mozilla" not in ua and "Python-urllib" not in ua


def test_deadline_returns_error_instead_of_stalling():
    def slow(url, headers, timeout, rd):
        time.sleep(1.5)
        return 200, {}, b"[]", url
    c = LiveChecker(fetcher=LiveFetcher(transport=slow, request_delay=0))
    start = time.monotonic()
    [r] = c.check_parts([{"part_id": 1, "source": "amdhouse.pk", "url": AMD_IN}], deadline=0.8)
    assert time.monotonic() - start < 1.45
    assert r["status"] == "error" and "deadline" in r["detail"]


def test_pacing_that_would_pass_the_deadline_is_refused():
    clock = FakeClock()
    f = LiveFetcher(transport=FakeTransport([("x.pk", (200, "ok"))]), clock=clock, sleep=clock.sleep,
                    jitter=lambda a, b: 1.0, request_delay=5.0)
    f.get("https://x.pk/a", deadline=clock() + 10)
    with pytest.raises(DeadlineExceeded):
        f.get("https://x.pk/b", deadline=clock() + 3)


def test_a_crashing_lookup_is_an_error_result_not_an_exception():
    c, _, _ = make_checker([])

    class Boom:
        def run(self, items, ctx, emit):
            raise KeyError("parser exploded")
    c.lookups["pakbyte.pk"] = Boom()
    r = one(c, "pakbyte.pk", PAK + "x")
    assert r["status"] == "error" and "parser exploded" in r["detail"]


def test_different_retailers_are_asked_in_parallel():
    def slow(url, headers, timeout, rd):
        time.sleep(0.4)
        return 200, {}, b"[]", url
    c = LiveChecker(fetcher=LiveFetcher(transport=slow))
    start = time.monotonic()
    res = c.check_parts([{"part_id": i, "source": s, "url": f"https://{s}/product/x/"}
                         for i, s in enumerate(["amdhouse.pk", "redtech.pk", "techarc.pk"])])
    assert time.monotonic() - start < 0.9
    assert [r["status"] for r in res] == ["not_found"] * 3


# ----------------------------------------------------------------------
# webx ids stored on a saved build (backend resolves them after a save)
# ----------------------------------------------------------------------

def test_item_webx_id_skips_geturltype():
    c, t, _ = make_checker(webx_routes("webx_czone_detail_instock.json"))
    [r] = c.check_parts([{"part_id": 7, "source": "czone.com.pk", "url": CZ_IN, "webx_id": 2509147}])
    assert (r["status"], r["in_stock"], r["price_pkr"]) == ("ok", True, 19990)
    assert not t.urls("GetURLType")
    assert "ProductID=2509147" in t.urls("GetProductDetail")[0]


def test_item_webx_id_as_string_also_works():
    c, t, _ = make_checker(webx_routes("webx_junaid_detail_instock.json"))
    pid = jload("webx_junaid_detail_instock.json")["data"]["productID"]
    [r] = c.check_parts([{"part_id": 7, "source": "junaid", "url": JN_IN, "webx_id": str(pid)}])
    assert (r["status"], r["price_pkr"]) == ("ok", 14999)
    assert not t.urls("GetURLType")


@pytest.mark.parametrize("bad", [None, "", 0, "abc", -5, True])
def test_unusable_item_webx_id_falls_back_to_geturltype(bad):
    c, t, _ = make_checker(webx_routes("webx_czone_detail_instock.json"))
    [r] = c.check_parts([{"part_id": 7, "source": "czone.com.pk", "url": CZ_IN, "webx_id": bad}])
    assert r["status"] == "ok"
    assert len(t.urls("GetURLType")) == 1


def test_item_webx_id_ignored_for_non_webx_sources():
    c, t, _ = make_checker([("/products/", (200, jload("shopify_pakbyte_js_instock.json")))])
    [r] = c.check_parts([{"part_id": 7, "source": "pakbyte.pk", "url": PAK + "x", "webx_id": 99}])
    assert r["status"] in STATUSES


def test_resolve_webx_id_returns_the_product_id():
    c, t, _ = make_checker(webx_routes("webx_czone_detail_instock.json"))
    assert c.resolve_webx_id("czone.com.pk", CZ_IN) == 2509147
    assert [u.split("/api/")[1].split("?")[0] for u in t.urls()] == ["Web/GetWebInfo", "Web/GetURLType"]
    # cached: a check right after needs no GetURLType
    one(c, "czone", CZ_IN)
    assert len(t.urls("GetURLType")) == 1


def test_resolve_webx_id_none_when_unknown_blocked_or_not_webx():
    c, _, _ = make_checker([("/Web/GetWebInfo", webinfo()),
                            ("/Web/GetURLType", (200, jload("webx_urltype_missing.json")))])
    assert c.resolve_webx_id("czone.com.pk", "https://www.czone.com.pk/rigpk-not-a-product-xyz") is None
    c, _, _ = make_checker([("/Web/GetWebInfo", cf_403())])
    assert c.resolve_webx_id("junaidtech.pk", JN_IN) is None
    c, t, _ = make_checker([])
    assert c.resolve_webx_id("pakbyte.pk", PAK + "x") is None
    assert c.resolve_webx_id("czone.com.pk", "not a url") is None
    assert not t.calls
