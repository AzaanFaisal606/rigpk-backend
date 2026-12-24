"""
webx.pk storefronts (junaidtech, czone): JSON API only.

Everything comes from the API host. The store's own pages carry the same token
and category id, but www.junaidtech.pk has 403'd GitHub's runners since
2026-12-04, while the API answers them.

Per category:
  - GET GetWebInfo for a short-lived anonymous Bearer token, scoped to the store.
  - GET GetURLType for the category's internal id. It must be a real category:
    the listing answers an unknown id with an empty success, and id "0" with
    the whole store. An unknown path has every field null.
  - POST GetProductListingV2 with startRow paging. `totalRecords` counts every
    row for the stock filter sent, so anything short of it is incomplete.
"""

import json
import urllib.parse
from typing import Optional

from scrapers.catalog import CatalogScraper
from scrapers.exceptions import ScrapeIncomplete

API_ROOT = "https://frontapi.mywebx.pk/api"
API = f"{API_ROOT}/ProductListing/GetProductListingV2"


class WebxScraper(CatalogScraper):
    BASE = ""
    STOCK_STATUS = ""       # server-side filter: "1" = in stock only, "" = every row
    MAX_PAGES = 50          # the biggest category is a few hundred rows; pure insurance

    _token: Optional[str] = None
    _category_id = ""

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
        d = self._call(API, data=body)
        return d["data"].get("results") or [], int(d["data"]["totalRecords"])

    def _call(self, url: str, data: Optional[bytes] = None) -> dict:
        headers = {"Accept": "application/json", "Referer": f"{self.BASE}/"}
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        if data is not None:
            headers["Content-Type"] = "application/json"
        d = json.loads(self.fetch(url, headers=headers, data=data))
        if d.get("status") not in (None, "success"):
            raise ValueError(f"API status {d.get('status')!r}: {d.get('message')!r}")
        return d

    def _open(self, path: str) -> None:
        """A fresh token (they live 15 minutes) and the category's id."""
        self._token = None
        domain = urllib.parse.urlsplit(self.BASE).netloc
        info = self._call(f"{API_ROOT}/Web/GetWebInfo?"
                          + urllib.parse.urlencode({"Domain": domain, "WebThemeID": "0"}))
        self._token = (info.get("tokens") or {}).get("accessToken")
        if not self._token:
            raise ScrapeIncomplete(f"{self.SOURCE}: no token in GetWebInfo for {domain}")
        page = self._call(f"{API_ROOT}/Web/GetURLType?"
                          + urllib.parse.urlencode({"URL": path})).get("data") or {}
        self._category_id = str(page.get("itemID") or "")
        if (page.get("pageType") != "category" or str(page.get("isActive")) == "0"
                or not self._category_id.isdigit() or not self._category_id.strip("0")):
            raise ScrapeIncomplete(
                f"{self.SOURCE}: no category id for {path} (type {page.get('pageType')!r}, "
                f"redirect {page.get('redirectURL')!r}): renamed or removed?")

    def is_last(self, items: list, rows: int, total: Optional[int]) -> bool:
        return not items or rows >= total

    def is_short(self, rows: int, total: int) -> bool:
        return rows < total

    def confirm_empty(self, path: str) -> None:
        pass        # _open() already resolved the path to a real category
