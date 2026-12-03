"""
The paging loop shared by every JSON catalogue: the WooCommerce stores, pakbyte
(Shopify) and the two webx stores (junaid, czone).

A subclass sets SOURCE and CATEGORIES and implements:
    fetch_page(slug, page, rows) -> (raw items, the store's own total or None)
    parse_item(item)             -> product dict, or None to skip
    list_categories(page)        -> [(slug, product count)], for the stores
                                    that answer an unknown slug with an empty 200
"""

import json
from typing import Optional

from scrapers.base_scraper import BaseScraper
from scrapers.exceptions import ScrapeIncomplete


def shortfall_slack(total: int) -> int:
    """Rows a listing may fall short of its own total: products move while we page."""
    return max(2, total // 50)


class CatalogScraper(BaseScraper):
    SOURCE = ""
    # (the store's category key, our category). Several keys may map to one category.
    CATEGORIES: list[tuple[str, str]] = []

    PER_PAGE = 100
    CATEGORIES_PER_PAGE = 100
    MAX_PAGES = 200

    _known: Optional[dict] = None       # the store's category list, fetched on first need
    _known_printed = False

    def fetch_page(self, slug: str, page: int, rows: int) -> tuple[list, Optional[int]]:
        raise NotImplementedError

    def parse_item(self, item: dict) -> Optional[dict]:
        raise NotImplementedError

    def list_categories(self, page: int) -> list[tuple[str, object]]:
        raise NotImplementedError

    def is_last(self, items: list, rows: int, total: Optional[int]) -> bool:
        return len(items) < self.PER_PAGE

    def is_short(self, rows: int, total: int) -> bool:
        return rows < total - shortfall_slack(total)

    def load_list(self, url: str, key: Optional[str] = None) -> list:
        """A JSON list, top-level or under `key`. Anything else (an error object,
        a challenge page that happens to parse) raises: not an empty page."""
        # lstrip: techarc.pk prefixes replies with a UTF-8 BOM, which json.loads rejects.
        data = json.loads(self.fetch(url).lstrip("\ufeff"))
        items = data[key] if key else data
        if not isinstance(items, list):
            raise ValueError(f"expected a JSON list, got {type(items).__name__}")
        return items

    def scrape(self, slug: str) -> list[dict]:
        """
        Every in-stock product in one category. Never returns a truncated
        harvest as complete: a failed page, an unparseable item, or fewer rows
        than the store's own total raises ScrapeIncomplete carrying what was
        collected on .partial_results. HostBlocked, itself a ScrapeIncomplete,
        propagates with the same attribute. An empty category is fine once the
        store confirms the slug exists.
        """
        products: list[dict] = []
        seen: set[str] = set()
        rows = 0
        for page in range(1, self.MAX_PAGES + 1):
            try:
                items, total = self.fetch_page(slug, page, rows)
                rows += len(items)
                for item in items:
                    row = self.parse_item(item)
                    if row is not None and row["url"] not in seen:
                        seen.add(row["url"])
                        products.append(row)
            except ScrapeIncomplete as exc:
                exc.partial_results = products
                raise
            except Exception as exc:
                raise ScrapeIncomplete(
                    f"{self.SOURCE}: {slug} page {page} failed: {type(exc).__name__}: {exc}",
                    partial_results=products) from exc
            if self.is_last(items, rows, total):
                break
        else:
            # No partial results: a store serving full pages forever is
            # broken, so trust nothing collected.
            raise ScrapeIncomplete(f"{self.SOURCE}: {slug} hit MAX_PAGES={self.MAX_PAGES} without finishing")

        if total is not None and self.is_short(rows, total):
            raise ScrapeIncomplete(f"{self.SOURCE}: saw {rows} of {total} listing rows for {slug}",
                                   partial_results=products)
        if not rows:
            self.confirm_empty(slug)
        return products

    def confirm_empty(self, slug: str) -> None:
        """A renamed or removed slug answers like a sold-out category. Ask the store which it is."""
        if self._known is None:
            known: dict = {}
            try:
                for page in range(1, self.MAX_PAGES + 1):
                    batch = self.list_categories(page)
                    known.update(batch)
                    if len(batch) < self.CATEGORIES_PER_PAGE:
                        break
            except ScrapeIncomplete:
                raise
            except Exception as exc:
                raise ScrapeIncomplete(f"{self.SOURCE}: {slug} is empty and the category list "
                                       f"failed: {type(exc).__name__}: {exc}") from exc
            self._known = known
        if slug in self._known:
            return
        if not self._known_printed:
            # Once per run, so the right slug can be read from the log alone.
            self._known_printed = True
            print(f"    {self.SOURCE} has these categories:")
            for name, count in sorted(self._known.items()):
                print(f"      {name} ({count})")
        raise ScrapeIncomplete(f"{self.SOURCE}: unknown category slug '{slug}' (renamed or removed)")
