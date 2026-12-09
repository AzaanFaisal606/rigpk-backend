"""
thumb_sm_url: the ~180px list image next to the full-size thumbnail_url.

Pins the srcset picker, the Shopify width URL, what each scraper stores, and
the upsert rule (a scrape with no small image never blanks a stored one).
"""
import json
from pathlib import Path

import pytest

from db.database import Database
from scrapers.pakbyte.scraper import PakByteScraper
from scrapers.prebuilts.redtech.scraper import RedTechScraper
from scrapers.thumbs import pick_srcset, shopify_width, small_from_html
from scrapers.woo.stores import AmdHouseScraper, TechMatchedScraper

FIXTURES = Path(__file__).parent / "fixtures"


def _json(name):
    return json.loads((FIXTURES / "json" / name).read_text())


def test_pick_srcset_takes_the_narrowest_candidate_at_least_180w():
    srcset = "a.webp 1000w, a-300x300.webp 300w, a-150x150.webp 150w, a-247x247.webp 247w, junk, b 2x"
    assert pick_srcset(srcset) == "a-247x247.webp"
    assert pick_srcset("a-150x150.webp 150w, a-100x100.webp 100w") is None
    assert pick_srcset(None) is None


def test_shopify_width_keeps_the_version_param_and_replaces_any_width():
    base = "https://www.pakbyte.pk/cdn/shop/files/x.webp?v=1789368923"
    assert shopify_width(base) == base + "&width=180"
    assert shopify_width(base + "&width=580") == base + "&width=180"
    assert shopify_width("https://www.pakbyte.pk/cdn/shop/files/x.webp") == (
        "https://www.pakbyte.pk/cdn/shop/files/x.webp?width=180")
    assert shopify_width(None) is None


def test_woo_stores_the_300w_size_and_drops_one_equal_to_the_thumbnail():
    # techmatched stores the full `src`; its srcset has a 300w size.
    row = TechMatchedScraper().parse_item(_json("woo_techmatched_products.json")[0])
    assert row is not None
    assert row["thumb_sm_url"].endswith("_converted-300x300.webp")
    assert row["thumbnail_url"].endswith("_converted.webp")          # unchanged
    # amdhouse already stores the 247w crop, the smallest >= 180w: nothing smaller.
    row = AmdHouseScraper().parse_item(_json("woo_amd_products.json")[0])
    assert row is not None
    assert row["thumbnail_url"].endswith("-247x247.webp") and row["thumb_sm_url"] is None
    # A stored 247x247 crop of a non-square image: its srcset's smallest >= 180w
    # (320x400) is bigger than what's stored, so nothing is stored.
    item = _json("woo_amd_products.json")[0]
    img = {**item["images"][0], "thumbnail": "https://x/a-247x247.webp",
           "srcset": "https://x/a.webp 800w, https://x/a-320x400.webp 320w, https://x/a-120x150.webp 120w"}
    row = AmdHouseScraper().parse_item({**item, "images": [img]})
    assert row is not None and row["thumb_sm_url"] is None
    # Even a narrower portrait size (220x300) isn't lighter than a 247 crop.
    img = {**img, "srcset": "https://x/a.webp 800w, https://x/a-220x300.webp 220w"}
    row = AmdHouseScraper().parse_item({**item, "images": [img]})
    assert row is not None and row["thumb_sm_url"] is None


def test_pakbyte_small_image_is_the_stored_thumbnail_at_width_180():
    item = next(p for p in _json("shopify_pakbyte_products.json")["products"]
                if p["variants"] and any(v.get("available") for v in p["variants"]) and p["images"])
    row = PakByteScraper().parse_item(item)
    assert row is not None
    assert row["thumb_sm_url"] == row["thumbnail_url"] + "&width=180"


def test_prebuilt_small_image_comes_from_the_gallery_srcset():
    html = (FIXTURES / "html" / "redtech_prebuilt_instock.html").read_text()
    item = RedTechScraper()._parse_product(
        html, "https://redtech.pk/product/prime-1-5-core-i5-14400f-nvidia-rtx-5060-8gb/")
    assert item is not None
    assert item["thumb_sm_url"] == (
        "https://redtech.pk/wp-content/uploads/2025/09/Thunder-Black-Fox-Red-Tech-Gaming-Store-Gaming-PC11-300x300.png")
    # zestro: the gallery <img> shows a sized copy of og:image, srcset on another path.
    page = ('<img src="https://z.com/up/a-1024x1024.jpg" srcset="https://z.com/webp/a-1024x1024.jpg.webp 1024w, '
            'https://z.com/webp/a-300x300.jpg.webp 300w">')
    assert small_from_html(page, "https://z.com/up/a.jpg") == "https://z.com/webp/a-300x300.jpg.webp"
    assert small_from_html('<img src="https://z.com/up/b.jpg" srcset="x 300w">', "https://z.com/up/a.jpg") is None


@pytest.fixture
def db(tmp_path):
    d = Database(tmp_path / "t.db")
    yield d
    d.close()


def test_upsert_keeps_a_stored_small_image_when_a_scrape_has_none(db):
    part = {"name": "Card", "price_pkr": 100000, "url": "https://example.com/p/card", "category": "gpu",
            "source": "czone", "scraped_at": "2026-12-01T00:00:00Z", "thumbnail_url": "big.webp",
            "thumb_sm_url": "small.webp"}
    db.upsert_products([part])
    db.upsert_products([{**part, "thumb_sm_url": None}])
    assert db._conn.execute("SELECT thumb_sm_url FROM parts").fetchone()[0] == "small.webp"
    db.upsert_products([{**part, "thumb_sm_url": "newer.webp"}])
    items, _ = db.list_parts(category="gpu")
    assert (items[0]["thumbnail_url"], items[0]["thumb_sm_url"]) == ("big.webp", "newer.webp")

    pb = {"name": "PC", "price_pkr": 1, "url": "https://example.com/p/pc", "source": "redtech.pk",
          "scraped_at": "2026-12-01T00:00:00Z", "thumbnail_url": "big.png", "thumb_sm_url": "small.png",
          "components": None}
    db.upsert_prebuilts([pb])
    db.upsert_prebuilts([{**pb, "thumb_sm_url": None}])
    rows, _ = db.list_prebuilts()
    assert rows[0]["thumb_sm_url"] == "small.png"
