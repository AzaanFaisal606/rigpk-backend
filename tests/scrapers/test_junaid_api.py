"""
JunaidTech's product list comes from the webx JSON API (scrapers/webx.py). It
carries ~1,841 active products, so a short read must raise, never return.
"""
import copy
import json
import urllib.parse

import pytest

from scrapers.exceptions import ScrapeIncomplete
from scrapers.junaidtech.scraper import BASE, JunaidTechScraper
from scrapers.webx import API

PATH = "/graphics-cards-gpu"


INFO = {"status": "success", "tokens": {"accessToken": "tok"}}


def _page(**kw):
    """GetURLType's reply for a live category."""
    return {"status": "success", "data": {"pageType": "category", "itemID": "3403011",
                                          "isActive": "1", "redirectURL": "", **kw}}


def _scraper(pages, info=INFO, page=None):
    """pages: the listing bodies in order (dict | Exception); the last one repeats."""
    s, calls, urls = JunaidTechScraper(), [], []

    def fetch(url, headers=None, data=None, **_k):
        urls.append(url)
        if "/Web/GetWebInfo?" in url:
            assert "Authorization" not in headers, "a token is scoped to one store and expires"
            return json.dumps(info)
        assert headers["Authorization"] == "Bearer tok"
        if "/Web/GetURLType?" in url:
            return json.dumps(page or _page())
        assert url == API
        calls.append(json.loads(data))
        body = pages[min(len(calls), len(pages)) - 1]
        if isinstance(body, Exception):
            raise body
        return json.dumps(body)

    s.fetch, s.calls, s.urls = fetch, calls, urls
    return s


def _body(items, total):
    return {"status": "success", "data": {"totalRecords": total, "results": items}}


@pytest.fixture
def items(load_details_fixture):
    base = load_details_fixture("junaid_gpu.json")

    def _make(start, n):
        return [{**copy.deepcopy(base), "productURL": f"/product/p{i}"} for i in range(start, start + n)]
    return _make


def test_pages_by_rows_received_with_the_resolved_category_id(items):
    s = _scraper([_body(items(0, 100), 130), _body(items(100, 30), 130)])
    rows = s.scrape(PATH)
    assert len(rows) == 130
    assert rows[0]["url"] == f"{BASE}//product/p0", "stored junaid URLs carry the double slash"
    assert [c["startRow"] for c in s.calls] == ["1", "101"]
    assert {c["categoryID"] for c in s.calls} == {"3403011"} and s.calls[0]["stockStatus"] == "1"


def test_a_failed_later_page_is_incomplete_with_partials(items):
    """This used to stop and return the rows so far as the whole category."""
    s = _scraper([_body(items(0, 100), 130), RuntimeError("HTTP 500")])
    with pytest.raises(ScrapeIncomplete) as exc:
        s.scrape(PATH)
    assert len(exc.value.partial_results) == 100


def test_a_truncated_listing_is_incomplete(items):
    s = _scraper([_body(items(0, 100), 130), _body([], 130)])
    with pytest.raises(ScrapeIncomplete, match="100 of 130"):
        s.scrape(PATH)


def test_never_touches_the_storefront(items):
    """www.junaidtech.pk 403s GitHub's runners; the API host doesn't."""
    s = _scraper([_body(items(0, 5), 5)])
    s.scrape(PATH)
    assert {urllib.parse.urlsplit(u).netloc for u in s.urls} == {"frontapi.mywebx.pk"}
    assert "Domain=www.junaidtech.pk" in s.urls[0] and "URL=%2Fgraphics-cards-gpu" in s.urls[1]


@pytest.mark.parametrize("kw, names", [
    ({"page": _page(itemID="0")}, "category id"),       # id 0 lists the whole store
    ({"page": _page(pageType=None, itemID=None, isActive=None)}, "category id"),    # unknown path
    ({"page": _page(pageType="product")}, "category id"),
    ({"page": _page(isActive="0")}, "category id"),
    ({"info": {"status": "success", "tokens": None}}, "token"),
    ({"info": {"status": "error", "message": "nope"}}, "nope"),
])
def test_no_category_or_token_never_reaches_the_listing(kw, names):
    s = _scraper([_body([], 0)], **kw)
    with pytest.raises(ScrapeIncomplete, match=names):
        s.scrape(PATH)
    assert s.calls == []


def test_a_reply_without_a_total_is_not_an_empty_category():
    with pytest.raises(ScrapeIncomplete):
        _scraper([{"products": [], "total": 0}]).scrape(PATH)


def test_an_empty_category_is_fine():
    assert _scraper([_body([], 0)]).scrape(PATH) == []


def test_rows_carry_details_raw(load_details_fixture):
    item = load_details_fixture("junaid_gpu.json")
    row = JunaidTechScraper().parse_item(item)
    assert row["details_raw"]["kind"] == "webx"
    assert row["details_raw"]["desc"] == item["productDesc"]
    assert row["details_raw"]["highlights"] == item["productHighlights"]
