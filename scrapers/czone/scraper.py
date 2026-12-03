"""
czone.com.pk — webx.pk platform (Nuxt SSR + JSON listing API), same as junaidtech.

czone moved to webx in late Oct 2026. The SSR listing pages still render, but
`?page=N` now shifts the window by one product instead of one page, so the old
HTML pager saw ~1/3 of each category and reported success (the sweep then hid
the rest). The HTML scraper is backed up in backups/czone-scraper-20261109/.

The loop is scrapers/webx.py. No server-side stock filter: keep `instock` and
`onorderonly`, drop `outofstock` (the HTML scraper only dropped "Out Of Stock"
cards, so the catalogue keeps the same meaning).

`productURL` is byte-identical to the old card `href`, so source_ids and price
history carry over.

Usage:
    python -m scrapers.czone.scraper [--all]     # GPU only by default, no DB write
"""

from scrapers.details.parse import webx_raw
from scrapers.listing_scraper import run_listing_cli
from scrapers.webx import WebxScraper

SOURCE = "czone.com.pk"
BASE = "https://www.czone.com.pk"

# Stock states we list. Anything else (outofstock, or a state webx adds later)
# is skipped, never guessed.
KEEP_STOCK = frozenset({"instock", "onorderonly"})

# Category path (also the Nuxt `url-type-<path>` key) → our category key
CATEGORIES: list[tuple[str, str]] = [
    ("/graphic-cards-pakistan-ppt.154.aspx",          "gpu"),
    ("/processors-pakistan-ppt.85.aspx",              "cpu"),
    ("/motherboards-pakistan-ppt.157.aspx",           "motherboard"),
    ("/memory-module-ram-pakistan-ppt.127.aspx",      "ram"),
    ("/solid-state-drives-ssd-pakistan-ppt.263.aspx", "ssd"),
    ("/hard-drives-pakistan-ppt.93.aspx",             "hdd"),
    ("/power-supply-pakistan-ppt.183.aspx",           "psu"),
    ("/casing-pakistan-ppt.168.aspx",                 "case"),
    ("/cooling-solutions-pakistan-ppt.141.aspx",      "cooling"),
    ("/lcd-led-monitors-pakistan-ppt.108.aspx",       "monitor"),
]


class CzoneAllScraper(WebxScraper):

    SOURCE = SOURCE
    BASE = BASE
    CATEGORIES = CATEGORIES

    def parse_item(self, item: dict) -> dict | None:
        stock = (item.get("productStock") or {}).get("stockStatus")
        if stock not in KEEP_STOCK:
            return None
        name = (item.get("productName") or "").strip()
        href = item.get("productURL") or ""
        if not name or not href:
            return None          # a row we cannot identify is skipped, not guessed

        price = item.get("productPrice") or {}
        price_pkr = None
        if str(price.get("isHidePrice", "0")) != "1":
            try:
                price_pkr = int(float(price.get("price") or 0)) or None
            except (TypeError, ValueError):
                price_pkr = None

        return {
            "name": name,
            "price_pkr": price_pkr,
            # Never re-encode: source_id is _slug(url) (CLAUDE.md rules).
            "url": href if href.startswith("http") else f"{BASE}{href if href.startswith('/') else '/' + href}",
            "category": "",   # filled in by caller
            "source": SOURCE,
            "scraped_at": self.now(),
            "thumbnail_url": item.get("thumbnailFile") or item.get("imageFile") or None,
            "details_raw": webx_raw(item, SOURCE),
        }


def main():
    """Standalone smoke test — does NOT write to DB."""
    run_listing_cli(CzoneAllScraper)


if __name__ == "__main__":
    main()
