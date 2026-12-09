"""
WooCommerce Store API scraper, shared by the six WooCommerce retailers.

How it works:
  - GET {BASE}/wp-json/wc/store/v1/products?category=<slug>&per_page=100&page=N
    Public, no auth, same bot UA as everything else. `category` takes the
    product_cat slug and includes child categories. An unknown slug returns
    `[]` with a 200, not a 404, so an empty category is looked up in
    /products/categories before it is believed (CatalogScraper).
  - Paginate until a page returns fewer than PER_PAGE items, then check the
    rows against X-WP-Total.
  - Stock and price come from JSON fields, not theme markup: skip
    `is_in_stock: false` and price <= 0 ("call for price").
  - Never send `stock_status=`: zah's robots.txt disallows it. Stock is
    filtered here, client-side, on every site.

A subclass sets SOURCE, BASE and CATEGORIES, and overrides clean_name() when
the API name carries text the shop page hides. See docs/api.md.
"""

import html as _html
import urllib.parse
from typing import Optional

from scrapers.catalog import CatalogScraper
from scrapers.details.parse import woo_raw
from scrapers.thumbs import small_variant


class WooStoreScraper(CatalogScraper):
    BASE = ""
    # Which images[0] URL to store. "thumbnail" is the shop-card crop; a site
    # whose listing showed the full-size image uses "src" so stored URLs
    # don't churn.
    THUMB_KEY = "thumbnail"

    def api_url(self, slug: str, page: int) -> str:
        query = urllib.parse.urlencode({"category": slug, "per_page": self.PER_PAGE, "page": page})
        return f"{self.BASE}/wp-json/wc/store/v1/products?{query}"

    def clean_name(self, name: str) -> str:
        return name.strip()

    def parse_item(self, item: dict) -> Optional[dict]:
        """One Store API product -> a product dict, or None to skip it."""
        if not item.get("is_in_stock"):
            return None
        prices = item.get("prices") or {}
        try:
            price = int(prices["price"]) // 10 ** int(prices.get("currency_minor_unit") or 0)
        except (KeyError, TypeError, ValueError):
            return None
        if price <= 0:
            return None             # "call for price"
        url = item.get("permalink") or ""
        name = self.clean_name(_html.unescape(item.get("name") or ""))
        if not url or not name:
            return None
        images = item.get("images") or []
        thumbnail = images[0].get(self.THUMB_KEY) if images else None
        # ~180w size for list views; None when it's no smaller than the thumbnail.
        thumb_sm = small_variant(images[0].get("srcset"), thumbnail) if thumbnail else None
        return {
            "name": name,
            "price_pkr": price,
            "url": url,
            "category": "",         # filled in by the run_all wrapper
            "source": self.SOURCE,
            "scraped_at": self.now(),
            "thumbnail_url": thumbnail or None,
            "thumb_sm_url": thumb_sm,
            "details_raw": woo_raw(item, self.SOURCE),
        }

    def fetch_page(self, slug: str, page: int, rows: int) -> tuple[list, Optional[int]]:
        items = self.load_list(self.api_url(slug, page))
        # Every product in the category, sold out included. Header lookup is
        # case-insensitive, which matters: stores differ.
        total = (self.last_headers or {}).get("X-WP-Total")
        return items, int(total) if total else None

    def list_categories(self, page: int) -> list[tuple[str, object]]:
        # per_page must not come first: rbt's and redtech's robots.txt
        # disallow `?per_page=`.
        return [(c["slug"], c.get("count")) for c in self.load_list(
            f"{self.BASE}/wp-json/wc/store/v1/products/categories"
            f"?hide_empty=false&per_page={self.CATEGORIES_PER_PAGE}&page={page}")]
