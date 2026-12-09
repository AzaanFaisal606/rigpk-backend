"""
zestrogaming.com prebuilt scraper — WooCommerce, custom theme since Dec 2026

Category page:  /product-category/<category>/   every product on one page; page/2/ is a 404
Product pages:  /product/<slug>/

Only the product grid's own cards count: the page's articles link to other
products too (a PS5 was once listed as a PC). Parts come from the "What's
inside" cards on the product page.
"""

import html as html_module
import re

from scrapers.prebuilts.base_prebuilt_scraper import BasePrebuiltScraper, is_sold_out
from scrapers.thumbs import small_from_html

SOURCE = "zestrogaming.com"
BASE   = "https://zestrogaming.com"

# Parts-card label (lowercased) -> our component key.
_LABEL_MAP = {
    "cpu":            "cpu",
    "processor":      "cpu",
    "gpu":            "gpu",
    "graphics card":  "gpu",
    "graphic card":   "gpu",
    "graphics":       "gpu",
    "ram":            "ram",
    "memory":         "ram",
    "storage":        "storage",
    "ssd":            "storage",
    "hdd":            "storage",
    "hard drive":     "storage",
    "motherboard":    "motherboard",
    "mobo":           "motherboard",
    "psu":            "psu",
    "power supply":   "psu",
    "case":           "case",
    "casing":         "case",
    "cabinet":        "case",
    "cpu cooler":     "cpu_cooler",
    "cooler":         "cpu_cooler",
    "cooling":        "cpu_cooler",
    "case fans":      "case_fans",
    "fans":           "case_fans",
    "os":             "os",
    "operating system": "os",
}

_PLACEHOLDER = "woocommerce-placeholder"


class ZestroScraper(BasePrebuiltScraper):

    SOURCE = SOURCE
    CAT_URLS = [
        BASE + "/product-category/gaming-pc-price-in-pakistan/",
        BASE + "/product-category/ai/",
    ]

    def _extract_product_links(self, html: str) -> list[str]:
        return list(dict.fromkeys(re.findall(
            r'class="zs-deal-name">\s*<a href="(https://zestrogaming\.com/product/[^"?#]+)"', html)))

    def _listing_total(self, html: str) -> int | None:
        m = re.search(r'data-zsh-total="(\d+)"', html)
        return int(m.group(1)) if m else None

    def _parse_product(self, html: str, url: str) -> dict | None:
        if is_sold_out(html):
            return None
        scraped_at = self.now()

        # Title
        title_m = re.search(
            r'class="[^"]*product_title[^"]*"[^>]*>(.*?)</h1>', html, re.DOTALL | re.IGNORECASE
        )
        if not title_m:
            title_m = re.search(r'<h1[^>]*>(.*?)</h1>', html, re.DOTALL)
        if not title_m:
            return None
        name = html_module.unescape(re.sub(r"<[^>]+>", "", title_m.group(1)).strip())

        # Price — JSON-LD offer price is most reliable
        price: int | None = None
        price_m = re.search(r'"price"\s*:\s*"?([\d.]+)"?', html)
        if price_m:
            try:
                price = int(float(price_m.group(1)))
            except ValueError:
                pass
        if price is None:
            reg_m = re.search(
                r'woocommerce-Price-amount amount">\s*<bdi>\s*<span[^>]+>[^<]+</span>([\d,]+)',
                html,
            )
            if reg_m:
                price = int(reg_m.group(1).replace(",", ""))

        # Thumbnail — og:image is reliable on WooCommerce product pages
        thumb: str | None = None
        og_m = re.search(r'<meta property="og:image" content="([^"]+)"', html)
        if og_m and _PLACEHOLDER not in og_m.group(1):
            thumb = og_m.group(1)

        # Components — parse "Full Specifications" section
        components = self._extract_components(html)

        return {
            "name":          name,
            "price_pkr":     price,
            "url":           url,
            "source":        SOURCE,
            "scraped_at":    scraped_at,
            "thumbnail_url": thumb,
            "thumb_sm_url":  small_from_html(html, thumb),
            "components":    components,
        }

    def _extract_components(self, html: str) -> dict:
        components: dict[str, str] = {}
        specs = html.partition('id="specs"')[2].partition("</dl>")[0]
        for label, value in re.findall(r"<dt>(.*?)</dt>\s*<dd>.*?<b>(.*?)</b>", specs, re.DOTALL):
            # "Graphics (GPU)" -> "graphics"
            key = _LABEL_MAP.get(re.sub(r"\(.*", "", label).strip().lower())
            value = html_module.unescape(re.sub(r"<[^>]+>", "", value)).strip()
            if key and value:
                components.setdefault(key, value)
        return components


def main():
    scraper = ZestroScraper()
    results = scraper.scrape_all()
    print(f"\n[zestro] scraped {len(results)} prebuilts")
    for r in results[:3]:
        print(f"  {r['name']} — Rs.{r['price_pkr']:,}" if r['price_pkr'] else f"  {r['name']} — no price")
        if r["components"]:
            for k, v in r["components"].items():
                print(f"    {k}: {v}")
    if results:
        scraper.write_to_db(results)


if __name__ == "__main__":
    import os, sys
    sys.path.insert(0, os.path.normpath(os.path.join(os.path.dirname(__file__), "..", "..", "..")))
    main()
