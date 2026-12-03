"""
The listing walk and product loop all three prebuilt scrapers share
(BasePrebuiltScraper): every way it must stop, and what makes it incomplete.
"""
import urllib.error

import pytest

from scrapers.exceptions import ScrapeIncomplete
from scrapers.prebuilts.redtech.scraper import RedTechScraper
from scrapers.prebuilts.techmatched.scraper import TechMatchedScraper


def _links_page(*slugs: str, next_page: bool = True) -> str:
    anchors = "".join(
        f'<a href="https://redtech.pk/product/{s}/">{s}</a>' for s in slugs
    )
    nav = '<a class="next page-numbers" href="...">Next</a>' if next_page else ""
    return f"<html>{anchors}{nav}</html>"


def _product_html(name: str, price: int, cpu: str = "Ryzen 5 5600") -> str:
    """Minimal product-detail page _parse_product can actually parse."""
    return f'''<html>
<h1 class="product_title">{name}</h1>
<script type="application/ld+json">{{"price": "{price}"}}</script>
<table><tr><td>CPU</td><td>{cpu}</td></tr></table>
</html>'''


def test_404_on_page_ends_pagination_keeps_earlier_products():
    """
    A 404 on the page after the last one is redtech's normal end-of-pagination
    signal, not a failure — the products already collected from earlier pages
    must still come back, not be discarded.
    """
    s = RedTechScraper()

    listing_page1 = _links_page("rig-1", "rig-2")

    def _fake_fetch(url):
        if "/product/" in url:
            slug = url.rstrip("/").rsplit("/", 1)[-1]
            return _product_html(f"RedTech {slug} Gaming PC", 150000)
        if url.rstrip("/").endswith("page/2"):
            http_err = urllib.error.HTTPError(url=url, code=404, msg="Not Found", hdrs=None, fp=None)
            raise RuntimeError(f"Failed to fetch {url}: HTTP 404") from http_err
        return listing_page1

    s.fetch = _fake_fetch
    results = s.scrape_all()

    assert {r["name"] for r in results} == {
        "RedTech rig-1 Gaming PC", "RedTech rig-2 Gaming PC",
    }
    assert len(results) == 2


def test_a_failed_listing_page_is_incomplete_and_keeps_the_earlier_products():
    """A page we couldn't read is not the end of the listing."""
    s = RedTechScraper()

    def _fake_fetch(url):
        if "/product/" in url:
            return _product_html("RedTech rig-1 Gaming PC", 99000)
        if "page/2" in url:
            raise OSError("connection reset")
        return _links_page("rig-1")

    s.fetch = _fake_fetch
    with pytest.raises(ScrapeIncomplete, match="page/2/: connection reset") as exc:
        s.scrape_all()
    assert [r["name"] for r in exc.value.partial_results] == ["RedTech rig-1 Gaming PC"]


def _404(url):
    raise RuntimeError(f"Failed to fetch {url}: HTTP 404") from urllib.error.HTTPError(url, 404, "nf", None, None)


def test_a_product_page_404_is_gone_and_any_other_failure_is_incomplete():
    s = RedTechScraper()

    def _fake_fetch(url):
        if "/product/gone" in url:
            _404(url)
        if "/product/flaky" in url:
            raise RuntimeError("HTTP 502")
        if "/product/" in url:
            return _product_html("RedTech Rig", 99000)
        return _links_page("gone", "rig", "flaky")

    s.fetch = _fake_fetch
    with pytest.raises(ScrapeIncomplete) as exc:
        s.scrape_all()
    assert "flaky" in str(exc.value) and "gone" not in str(exc.value)
    assert len(exc.value.partial_results) == 1


def test_techmatched_page_1_404_is_incomplete_and_an_empty_category_is_not():
    s = TechMatchedScraper()

    def listing(renamed):
        def _fake_fetch(url):
            if "/product/" in url:
                return _product_html("TM Build", 99000).replace("<td>CPU</td><td>Ryzen 5 5600</td>",
                                                                "<td>CPU -> Ryzen 5 5600</td>")
            if renamed and "ai-builds" in url:
                _404(url)
            if url.endswith("gaming-pc-prices-in-pakistan/"):
                return '<a href="https://techmatched.pk/product/gv-1/">x</a>'
            if "page/2" in url:
                _404(url)
            return "<p>No products were found</p>"
        return _fake_fetch

    s.fetch = listing(renamed=False)
    assert len(s.scrape_all()) == 1
    s.fetch = listing(renamed=True)
    with pytest.raises(ScrapeIncomplete, match="product-category/ai-builds/") as exc:
        s.scrape_all()
    assert len(exc.value.partial_results) == 1


def test_still_for_sale():
    s = RedTechScraper()
    s.fetch = lambda url: '{"availability":"https://schema.org/InStock"}'
    assert s.still_for_sale("u") is True
    s.fetch = lambda url: '{"availability":"https://schema.org/OutOfStock"}'
    assert s.still_for_sale("u") is False
    s.fetch = _404
    assert s.still_for_sale("u") is False

    def down(url):
        raise RuntimeError("HTTP 403")
    s.fetch = down
    assert s.still_for_sale("u") is None


def test_zero_products_page_stops_cleanly():
    """A page with no product links ends the run without raising."""
    s = RedTechScraper()

    calls = {"n": 0}

    def _fake_fetch(_url):
        calls["n"] += 1
        return "<html>no products here</html>"

    s.fetch = _fake_fetch
    results = s.scrape_all()
    assert results == []
    assert calls["n"] == 1


def test_identical_page_every_page_stops_without_raising():
    """
    A site that keeps serving the same already-seen products (but still
    advertises a next page) must stop once nothing new appears, not loop
    until MAX_PAGES.
    """
    s = RedTechScraper()
    s.MAX_PAGES = 50

    same_page = _links_page("rig-1", "rig-2")
    calls = {"listing": 0, "product": 0}

    def _fake_fetch(url):
        if "/product/" in url:
            calls["product"] += 1
        else:
            calls["listing"] += 1
        return same_page   # product-detail fetches get listing markup too — no <h1>, so _parse_product drops them

    s.fetch = _fake_fetch
    results = s.scrape_all()
    assert results == []
    assert calls["listing"] == 2   # page 1 collects rig-1/rig-2, page 2 finds nothing new — stops
    assert calls["product"] == 2   # the 2 collected links still get their (failed) detail fetch


def test_identical_new_content_every_page_hits_the_page_cap():
    """
    If the site serves a *different* product on every page/offset (so `new`
    never comes back empty), the loop must still stop at MAX_PAGES rather
    than spin forever.
    """
    s = RedTechScraper()
    s.MAX_PAGES = 3

    calls = {"n": 0}

    def _fake_fetch(_url):
        calls["n"] += 1
        return _links_page(f"rig-{calls['n']}")

    s.fetch = _fake_fetch
    with pytest.raises(ScrapeIncomplete) as exc:
        s.scrape_all()
    assert "MAX_PAGES" in str(exc.value)
    assert calls["n"] == 3


# No prebuilt scraper used to look at stock: 7 of 21 active redtech prebuilts
# were sold out on the site. The saved pages are one of each, both carrying
# related-product cards with their own `outofstock` classes.

def test_sold_out_prebuilt_is_skipped(load_fixture):
    html = load_fixture("redtech_prebuilt_soldout.html")
    url = "https://redtech.pk/product/boost-3-0-core-i7-14700k-rtx-5070-12gb/"
    assert RedTechScraper()._parse_product(html, url) is None


def test_in_stock_prebuilt_is_kept(load_fixture):
    html = load_fixture("redtech_prebuilt_instock.html")
    url = "https://redtech.pk/product/prime-1-5-core-i5-14400f-nvidia-rtx-5060-8gb/"
    item = RedTechScraper()._parse_product(html, url)
    assert item is not None and item["price_pkr"]


def test_stock_check_reads_json_ld_not_class_tokens():
    from scrapers.prebuilts.base_prebuilt_scraper import is_sold_out

    related = '<li class="product outofstock">other</li>'
    assert not is_sold_out(related + '{"availability":"https://schema.org/InStock"}')
    assert is_sold_out(related + '{"availability":"http://schema.org/OutOfStock"}')
    assert not is_sold_out(related)
    assert is_sold_out('<p class="stock out-of-stock">Out of stock</p>')
