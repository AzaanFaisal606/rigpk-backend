"""
pakbyte.pk scraper — Shopify products.json

How it works:
  - GET /collections/<slug>/products.json?limit=250&page=N, until a page
    returns fewer than 250 products.
  - In stock = any variant `available`. Price = the cheapest available
    variant (the listing showed the cheapest variant too).
  - An unknown collection handle is an empty 200, so an empty one is looked up
    in /collections.json.
  - URL is /products/<handle>, as the listing linked it.
  - Thumbnail is images[0].src, moved from cdn.shopify.com to the store's own
    /cdn/shop/ path, which is what the listing served (same file).
  - robots.txt disallows /collections/*sort_by*. Never add sort_by.

Usage:
    python -m scrapers.pakbyte.scraper          # GPU only (smoke test, no DB write)
    python -m scrapers.pakbyte.scraper --all    # all categories
"""

import re
import urllib.parse
from typing import Optional

from scrapers.catalog import CatalogScraper
from scrapers.details.parse import shopify_raw
from scrapers.listing_scraper import run_listing_cli
from scrapers.thumbs import shopify_width

SOURCE = "pakbyte.pk"
BASE = "https://www.pakbyte.pk"

# (collection handle, our_category_key)
CATEGORIES: list[tuple[str, str]] = [
    ("processors",     "cpu"),
    ("graphic-cards",  "gpu"),
    ("motherboards",   "motherboard"),
    ("memory-sticks",  "ram"),
    ("internal-ssd",   "ssd"),
    ("internal-hdd",   "hdd"),
    ("power-supplies", "psu"),
    ("casings",        "case"),
    ("cpu-coolers",    "cooling"),
    ("monitors",       "monitor"),
]

# https://cdn.shopify.com/s/files/1/0589/8049/9523/files/x.jpg?v=1
#   -> https://www.pakbyte.pk/cdn/shop/files/x.jpg?v=1
_SHOPIFY_CDN_RE = re.compile(r'^https?://cdn\.shopify\.com/s/files/(?:\d+/)+')


class PakByteScraper(CatalogScraper):

    SOURCE = SOURCE
    CATEGORIES = CATEGORIES
    PER_PAGE = CATEGORIES_PER_PAGE = 250

    def api_url(self, slug: str, page: int) -> str:
        query = urllib.parse.urlencode({"limit": self.PER_PAGE, "page": page})
        return f"{BASE}/collections/{slug}/products.json?{query}"

    def parse_item(self, item: dict) -> Optional[dict]:
        """One products.json product -> a product dict, or None to skip it."""
        available = [v for v in item.get("variants") or [] if v.get("available")]
        if not available:
            return None
        try:
            price = int(min(float(v["price"]) for v in available))
        except (KeyError, TypeError, ValueError):
            return None
        if price <= 0:
            return None
        handle = item.get("handle") or ""
        name = (item.get("title") or "").strip()
        if not handle or not name:
            return None
        images = item.get("images") or []
        src = images[0].get("src") if images else None
        thumb = _SHOPIFY_CDN_RE.sub(f"{BASE}/cdn/shop/", src) if src else None
        return {
            "name": name,
            "price_pkr": price,
            # Percent-encoded like the storefront's own hrefs: handles can be
            # non-ASCII ("intel®-core™-…"), and the raw form would give
            # _slug() a different source_id and orphan the price history.
            "url": f"{BASE}/products/{urllib.parse.quote(handle)}",
            "category": "",         # filled in by the run_all wrapper
            "source": SOURCE,
            "scraped_at": self.now(),
            "thumbnail_url": thumb,
            # The CDN resizes on `width`: ~10 KB instead of ~40-120 KB.
            "thumb_sm_url": shopify_width(thumb),
            "details_raw": shopify_raw(item, SOURCE),
        }

    def fetch_page(self, slug: str, page: int, rows: int) -> tuple[list, Optional[int]]:
        return self.load_list(self.api_url(slug, page), "products"), None   # no total

    def list_categories(self, page: int) -> list[tuple[str, object]]:
        return [(c["handle"], c.get("products_count")) for c in self.load_list(
            f"{BASE}/collections.json?limit={self.CATEGORIES_PER_PAGE}&page={page}", "collections")]


def main():
    """Standalone smoke test — does NOT write to DB."""
    run_listing_cli(PakByteScraper)


if __name__ == "__main__":
    main()
