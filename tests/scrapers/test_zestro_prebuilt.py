"""zestro's December 2026 theme, and the listing rules every prebuilt scraper shares."""
import urllib.error

import pytest

from db.database import get_db
from scrapers.exceptions import ScrapeIncomplete
from scrapers.prebuilts.zestro.scraper import ZestroScraper

GAMING, AI = ZestroScraper.CAT_URLS


def card(slug):
    return (f'<article class="zs-deal"><a class="zs-deal-shot" href="https://zestrogaming.com/product/{slug}/"></a>'
            f'<h2 class="zs-deal-name">\n<a href="https://zestrogaming.com/product/{slug}/">{slug}</a></h2></article>')


def listing(*slugs, total=None):
    return (f'<div class="zs-deals-grid" data-zsh-total="{len(slugs) if total is None else total}">'
            + "".join(map(card, slugs))
            + '<p>or the <a href="https://zestrogaming.com/product/ps5-price-in-pakistan/">PS5</a></p>')


def part(label, name):
    return (f'<div class="zp-card"><dt>{label}</dt><dd> <button class="zp-card-name"><b>{name}</b></button>'
            '<span>Quick look</span></dd></div>')


PRODUCT = (
    '<h1 class="zp-title product_title">Gorr 1.1 &#8211; Ryzen 5 3600</h1>'
    '<script>{"price":"157080.00","availability":"http://schema.org/InStock"}</script>'
    '<section id="specs"><dl class="zp-cards">'
    + part("Processor (CPU)", "AMD Ryzen 5 3600") + part("Graphics (GPU)", "ZOTAC GTX 1660 Super &amp; box")
    + part("Memory (RAM)", "16GB DDR4") + part("Power Supply (PSU)", "600W") + part("CPU Cooler", "TCC-117")
    + '</dl></section><dl class="zp-qv-specs"><div><dt>Motherboard</dt><dd><b>not a part card</b></dd></div></dl>'
)


def scrape(monkeypatch, pages):
    def fetch(self, url, **_):
        body = pages.get(url)
        if body is None:
            raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
        return body
    monkeypatch.setattr(ZestroScraper, "fetch", fetch)
    return ZestroScraper().scrape_all()


def product_url(slug):
    return f"https://zestrogaming.com/product/{slug}/"


def test_grid_products_only_with_their_parts(monkeypatch):
    rows = scrape(monkeypatch, {
        GAMING: listing("gorr-1-1"), AI: listing("ai-1-0"),
        product_url("gorr-1-1"): PRODUCT, product_url("ai-1-0"): PRODUCT,
    })
    assert [r["url"] for r in rows] == [product_url("gorr-1-1"), product_url("ai-1-0")]
    assert rows[0]["price_pkr"] == 157080
    assert rows[0]["components"] == {
        "cpu": "AMD Ryzen 5 3600", "gpu": "ZOTAC GTX 1660 Super & box", "ram": "16GB DDR4",
        "psu": "600W", "cpu_cooler": "TCC-117",
    }


@pytest.mark.parametrize("pages,why", [
    # A grid the site says holds more than the page showed.
    ({GAMING: listing("gorr-1-1", total=64), AI: listing("ai-1-0")}, "saw 1 of 64 listed products"),
    # Renamed category.
    ({GAMING: listing("gorr-1-1")}, "/ai/"),
])
def test_a_short_or_missing_listing_is_incomplete(monkeypatch, pages, why):
    with pytest.raises(ScrapeIncomplete, match=why) as e:
        scrape(monkeypatch, {**pages, product_url("gorr-1-1"): PRODUCT, product_url("ai-1-0"): PRODUCT})
    assert len(e.value.partial_results) >= 1


def test_a_redesign_that_hides_every_parts_list_is_incomplete(monkeypatch):
    bare = PRODUCT.replace('id="specs"', 'id="parts"')
    with pytest.raises(ScrapeIncomplete, match="no parts list"):
        scrape(monkeypatch, {GAMING: listing("gorr-1-1"), AI: listing(),
                             product_url("gorr-1-1"): bare})


def test_unread_parts_never_blank_the_stored_ones(tmp_path):
    row = {"name": "Gorr", "price_pkr": 1000, "url": product_url("gorr-1-1"), "source": "zestrogaming.com",
           "scraped_at": "2026-12-01T00:00:00+00:00", "thumbnail_url": None, "components": {"cpu": "5600"}}
    with get_db(str(tmp_path / "x.db")) as db:
        db.upsert_prebuilts([row])
        db.upsert_prebuilts([{**row, "price_pkr": 900, "components": {}}])
        got = db._conn.execute("SELECT price_pkr, components FROM prebuilts").fetchone()
    assert (got["price_pkr"], got["components"]) == (900, '{"cpu": "5600"}')
