"""
junaidtech.pk scraper — webx.pk platform (the loop is scrapers/webx.py)

Usage:
    python -m scrapers.junaidtech.scraper [--all]     # GPU only by default, no DB write
"""

from scrapers.details.parse import webx_raw
from scrapers.listing_scraper import run_listing_cli
from scrapers.webx import WebxScraper

SOURCE = "junaidtech.pk"
BASE   = "https://www.junaidtech.pk"
FILES  = "https://static.webx.pk/files"

# (url_path, our_category)
CATEGORIES: list[tuple[str, str]] = [
    ("/graphics-cards-gpu",     "gpu"),
    ("/processors-cpu",         "cpu"),
    ("/motherboards",           "motherboard"),
    ("/ram-memory",             "ram"),
    ("/solid-state-drives-ssd", "ssd"),
    ("/hard-drives-hdd",        "hdd"),
    ("/power-supplies-psu",     "psu"),
    ("/pc-casings",             "case"),
    ("/cooling-solutions",      "cooling"),
    ("/monitors-led-tv",        "monitor"),
]


class JunaidTechScraper(WebxScraper):

    SOURCE = SOURCE
    BASE = BASE
    CATEGORIES = CATEGORIES
    STOCK_STATUS = "1"      # the server leaves sold-out rows out of the list and the total

    def parse_item(self, item: dict) -> dict | None:
        name = (item.get("productName") or "").strip()
        href = item.get("productURL") or ""
        if not name or not href:
            return None
        # Defensive: the server already filters on stock.
        if (item.get("productStock") or {}).get("stockStatus") == "outofstock":
            return None

        price = item.get("productPrice")
        if isinstance(price, dict):
            price = price.get("price") or price.get("salePrice") or price.get("regularPrice")
        try:
            price_pkr = int(float(price)) if price else None
        except (TypeError, ValueError):
            price_pkr = None

        thumb = item.get("thumbnailFile") or item.get("imageFile") or ""
        return {
            "name": name,
            "price_pkr": price_pkr,
            # productURL starts with a slash, so stored URLs carry a double one.
            # source_id is _slug(url): keep the bytes.
            "url": href if href.startswith("http") else f"{BASE}/{href}",
            "category": "",         # filled in by the run_all wrapper
            "source": SOURCE,
            "scraped_at": self.now(),
            "thumbnail_url": (thumb if thumb.startswith("http") else f"{FILES}/{thumb}") if thumb else None,
            "details_raw": webx_raw(item, SOURCE),
        }


def main():
    """Standalone smoke test — does NOT write to DB."""
    run_listing_cli(JunaidTechScraper)


if __name__ == "__main__":
    main()
