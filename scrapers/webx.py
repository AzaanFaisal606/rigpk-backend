"""
webx.pk storefronts (junaidtech, czone): Nuxt SSR page + JSON listing API.

Per category:
  - GET the SSR category page once: __NUXT_DATA__ carries a short-lived
    anonymous Bearer token and the category's internal id (`item_id` under the
    `url-type-<path>` key). The id must come from there: the API answers an
    unknown id with an empty success, and id "0" with the whole store. An
    unknown path 404s, or has item_id "0".
  - POST GetProductListingV2 with startRow paging. `totalRecords` counts every
    row for the stock filter sent, so anything short of it is incomplete.
"""

import json
import re
from typing import Optional

from scrapers.catalog import CatalogScraper
from scrapers.exceptions import ScrapeIncomplete

API = "https://frontapi.mywebx.pk/api/ProductListing/GetProductListingV2"


def nuxt_data(html: str) -> list:
    """The decoded __NUXT_DATA__ payload array, empty if absent or malformed."""
    tag = re.search(r'<script[^>]+id="__NUXT_DATA__"[^>]*>(.*?)</script>', html, re.DOTALL)
    try:
        return json.loads(tag.group(1)) if tag else []
    except ValueError:
        return []


class WebxScraper(CatalogScraper):
    BASE = ""
    STOCK_STATUS = ""       # server-side filter: "1" = in stock only, "" = every row
    MAX_PAGES = 50          # the biggest category is a few hundred rows; pure insurance

    def fetch_page(self, path: str, page: int, rows: int) -> tuple[list, Optional[int]]:
        if page == 1:
            self._open(path)
        body = json.dumps({
            "keyword": "", "categoryID": self._category_id, "collectionID": "0",
            "brands": "", "variants": "", "searchFields": "", "priceRange": "",
            # Rows received, not page * PER_PAGE: a server-side cap must not skip rows.
            "sortBy": "2", "startRow": str(rows + 1), "results": str(self.PER_PAGE),
            "stockStatus": self.STOCK_STATUS,
        }).encode()
        d = json.loads(self.fetch(API, headers={
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Referer": f"{self.BASE}/",
            "Authorization": f"Bearer {self._token}",
        }, data=body))
        if d.get("status") not in (None, "success"):
            raise ValueError(f"API status {d.get('status')!r}: {d.get('message')!r}")
        return d["data"].get("results") or [], int(d["data"]["totalRecords"])

    def _open(self, path: str) -> None:
        url = f"{self.BASE}{path}"
        html = self.fetch(url)
        self._token = self.extract_token(html)
        self._category_id = self.extract_category_id(html, path)
        if not self._token or not self._category_id:
            raise ScrapeIncomplete(f"{self.SOURCE}: no {'category id' if self._token else 'token'} "
                                   f"in __NUXT_DATA__ of {url}")

    def is_last(self, items: list, rows: int, total: Optional[int]) -> bool:
        return not items or rows >= total

    def is_short(self, rows: int, total: int) -> bool:
        return rows < total

    def confirm_empty(self, path: str) -> None:
        pass        # _open() already resolved the path to a real category

    @staticmethod
    def extract_token(html: str) -> Optional[str]:
        # arr[4] -> tokens -> accessToken, all references by index
        arr = nuxt_data(html)
        try:
            return arr[arr[arr[4]["tokens"]]["accessToken"]]
        except (IndexError, KeyError, TypeError):
            return None

    @staticmethod
    def extract_category_id(html: str, path: str) -> Optional[str]:
        arr = nuxt_data(html)
        try:
            state = next(x for x in arr[:8] if isinstance(x, dict) and f"url-type-{path}" in x)
            ref = arr[state[f"url-type-{path}"]]["item_id"]
            val = str(arr[ref] if isinstance(ref, int) else ref)
            return val if val.isdigit() and val.strip("0") else None
        except (StopIteration, KeyError, IndexError, TypeError):
            return None
