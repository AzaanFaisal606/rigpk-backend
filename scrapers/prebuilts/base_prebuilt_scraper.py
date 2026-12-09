"""
Base class for prebuilt PC scrapers.

Output schema per item:
    {
        "name":          str,
        "price_pkr":     int | None,
        "url":           str,
        "source":        str,
        "scraped_at":    str,         # ISO 8601 UTC
        "thumbnail_url": str | None,
        "thumb_sm_url":  str | None,  # ~180px variant for list cards (scrapers/thumbs.py)
        "components":    dict | None, # {"cpu": ..., "gpu": ..., "ram": ..., ...}
    }
"""

from __future__ import annotations

import re
from abc import abstractmethod
from pathlib import Path

from scrapers.base_scraper import BaseScraper, HostBlocked, is_http_404
from scrapers.catalog import shortfall_slack
from scrapers.exceptions import ScrapeIncomplete


_AVAILABILITY_RE = re.compile(r'"availability"\s*:\s*"(?:https?://schema\.org/)?(\w+)"')
_SOLD_OUT = {"OutOfStock", "SoldOut", "Discontinued"}


def is_sold_out(html: str) -> bool:
    """A product page's JSON-LD availability; the Woo stock badge if it has none.
    Related-product cards on the page carry their own `outofstock` classes,
    so class tokens alone can't be trusted."""
    avail = _AVAILABILITY_RE.findall(html)
    if avail:
        return all(a in _SOLD_OUT for a in avail)
    return bool(re.search(r'<p[^>]+class="[^"]*\bstock\b[^"]*\bout-of-stock\b', html))


class BasePrebuiltScraper(BaseScraper):

    SOURCE = ""
    CAT_URLS: list[str] = []
    MAX_PAGES = 50          # no listing is close to this; pure insurance
    REQUEST_DELAY = 1.5     # small WordPress hosts: slower than the API scrapers

    @abstractmethod
    def _parse_product(self, html: str, url: str) -> dict | None:
        """One product page -> a prebuilt dict, or None to skip it (sold out, not a prebuilt)."""
        ...

    def scrape_all(self) -> list[dict]:
        """
        Walk every listing in CAT_URLS, then fetch each product page. A page we
        couldn't read is never taken for an empty one: it makes the whole run
        ScrapeIncomplete, with everything collected on .partial_results.
        """
        errors: list[str] = []
        links: dict[str, None] = {}
        for cat_url in self.CAT_URLS:
            links.update(dict.fromkeys(self._walk_listing(cat_url, errors)))
        print(f"  [{self.SOURCE}] {len(links)} unique product URLs")

        results: list[dict] = []
        for url in links:
            print(f"    -> {url}")
            try:
                item = self._parse_product(self.fetch(url), url)
            except HostBlocked as e:
                errors.append(str(e))
                break
            except Exception as e:
                if not is_http_404(e):          # a 404 is a product taken down
                    print(f"    ERROR: {e}")
                    errors.append(f"{url}: {e}")
                continue
            if item:
                results.append(item)

        if results and not any(r["components"] for r in results):
            errors.append("no parts list read from any product page (redesigned?)")
        if errors:
            more = f" (+{len(errors) - 3} more)" if len(errors) > 3 else ""
            raise ScrapeIncomplete(f"{self.SOURCE}: {'; '.join(errors[:3])}{more}", partial_results=results)
        return results

    def _walk_listing(self, cat_url: str, errors: list[str]) -> list[str]:
        """Product links of one category. A fault is added to `errors`, keeping the pages before it."""
        found: dict[str, None] = {}
        total: int | None = None
        for page in range(1, self.MAX_PAGES + 1):
            url = cat_url if page == 1 else f"{cat_url}page/{page}/"
            print(f"  [{self.SOURCE}] {url}")
            try:
                html = self.fetch(url)
            except Exception as e:
                # Past the last page WooCommerce answers 404. On page 1 that
                # means the category was renamed or removed.
                if page == 1 or not is_http_404(e):
                    print(f"  [{self.SOURCE}] WARNING: {e}")
                    errors.append(f"{url}: {e}")
                break
            if total is None:
                total = self._listing_total(html)
            new = [link for link in self._extract_product_links(html) if link not in found]
            if not new:         # empty, or the last page served again
                break
            found.update(dict.fromkeys(new))
        else:
            # New products forever means the site is broken: trust nothing collected.
            raise ScrapeIncomplete(f"{self.SOURCE}: {cat_url} hit MAX_PAGES={self.MAX_PAGES} without finishing")
        if total is not None and len(found) < total - shortfall_slack(total):
            errors.append(f"{cat_url}: saw {len(found)} of {total} listed products")
        return list(found)

    def _listing_total(self, html: str) -> int | None:
        """How many products the listing says it has, where it says so."""
        return None

    def _extract_product_links(self, html: str) -> list[str]:
        links = re.findall(rf'href="(https://{re.escape(self.SOURCE)}/product/[^"?#]+)"', html)
        return list(dict.fromkeys(links))

    def still_for_sale(self, url: str) -> bool | None:
        """The sweep check's question about one stored product page. None = couldn't tell."""
        try:
            return not is_sold_out(self.fetch(url))
        except Exception as e:
            return False if is_http_404(e) else None

    @staticmethod
    def write_to_db(prebuilts: list[dict], db_path: str | None = None) -> int:
        root = Path(__file__).parent.parent.parent
        path = db_path or str(root / "data" / "ppc.db")
        from db.database import get_db
        # Rows only. run_prebuilts.py owns the schema and has already opened
        # with allow_remote_migrations=True by the time this runs under it.
        with get_db(path, allow_remote_migrations=False) as db:
            n = db.upsert_prebuilts(prebuilts)
            stats = db.prebuilt_stats()
        print(f"DB: {n} prebuilts upserted — total {stats['total']} across {stats['by_source']}")
        return n

    # scrape() is abstract in BaseScraper — prebuilt scrapers don't use it directly.
    # Implement it to satisfy the ABC, delegating to scrape_all().
    def scrape(self, url: str) -> list[dict]:
        return self.scrape_all()
