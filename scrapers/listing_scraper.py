"""
Shared skeleton for the paginated HTML listing scrapers. Only zah's HTML
scraper uses it now: the other retailers read JSON (scrapers/catalog.py).
run_listing_cli() below is shared by all of them.

The listing scrapers previously carried their own copy of: the pagination
loop, the consecutive-failure bound, the total-count extraction, the
out-of-stock/card-splitting boilerplate and a main() smoke test. The copies
had drifted — some broke on the first page error and silently returned
whatever they had, some tolerated three failures before doing the same, and
four had byte-identical "of X results" extractors. Every bug found in one
had to be fixed in the others by hand, which is how several of them survived
this long (see docs/audit/scrapers.md).

Subclasses supply the site-specific parts via four hooks and nothing else:
    card_blocks(html)   -> the raw HTML broken into one string per product
    parse_card(block)   -> one card's HTML -> a product dict, or None to skip
    extract_total(html) -> the "N products" count on page 1, or None
    next_page_url(url, page) -> the URL for page N

`scrape(url)` is the template method: it drives fetch/pagination/bounds and
calls the hooks above. `_parse_page(html)` is kept as a public seam (not just
`card_blocks`+`parse_card` inlined) because it is the unit the parser test
suite pins per retailer — every subclass gets it for free from `card_blocks`
and `parse_card`, but a subclass with an irregular page shape can still
override it directly instead of forcing an awkward `card_blocks` split.
"""
import sys
from collections import Counter
from typing import Iterable, Optional

from scrapers.base_scraper import BaseScraper, is_http_404
from scrapers.catalog import shortfall_slack
from scrapers.exceptions import ScrapeIncomplete


class ListingScraper(BaseScraper):
    MAX_PAGES = 200
    MAX_CONSECUTIVE_FAILURES = 3
    # Pages in a row whose every card was skipped, before giving up when the
    # site reports no total.
    MAX_SKIPPED_PAGES = 10

    # Set by each subclass to the value it stamps on every product's
    # "source" field — also used to label ScrapeIncomplete messages so a
    # failure log line names the retailer without a caller having to know it.
    SOURCE = ""

    # ---- subclass hooks -------------------------------------------------
    def card_blocks(self, html: str) -> Iterable[str]:
        raise NotImplementedError

    def parse_card(self, block: str) -> Optional[dict]:
        """Return a product dict, or None to skip an unidentifiable card."""
        raise NotImplementedError

    def extract_total(self, html: str) -> Optional[int]:
        return None

    def next_page_url(self, url: str, page: int) -> str:
        return f"{url}?page={page}" if page > 1 else url

    # ---- shared page parse, built from the two hooks above ---------------
    def _parse_page(self, html: str) -> list[dict]:
        results = []
        for block in self.card_blocks(html):
            item = self.parse_card(block)
            if item is not None:
                results.append(item)
        return results

    # ---- template method ------------------------------------------------
    def scrape(self, url: str) -> list[dict]:
        products: list[dict] = []
        seen: set[str] = set()
        failures = 0
        total: Optional[int] = None
        # Sticky, unlike `failures`: sets once and never resets on a later
        # success. `failures` exists to bound CONSECUTIVE failures, so a
        # later success deliberately clears it — but that same reset used
        # to also erase the memory that a page was skipped at all, so a
        # site that clamps out-of-range page numbers (or serves a
        # duplicate page next) could hit the normal "no new products"
        # `break` below with no exception raised, reporting a skipped page
        # as "there was nothing there" — see the class docstring's fetch
        # hazard and F6 in the audit.
        pages_skipped = False
        # Cards seen so far, sold-out ones included, and how many pages in a
        # row had cards but every one was skipped. Sold-out cards come back
        # as None, so a page of nothing but sold-out stock yields no new
        # products without being the end of the listing.
        cards_seen = 0
        skipped_run = 0

        for page in range(1, self.MAX_PAGES + 1):
            page_url = self.next_page_url(url, page)
            try:
                html = self.fetch(page_url)
                failures = 0
            except Exception as exc:
                # A 404 past page 1 is how a WooCommerce listing says "there
                # is no page N" — the normal end of a category, not a fault.
                # Counting it as a failure made short categories fail
                # deterministically: techmatched's SSD listing is a single
                # page of 16 products, so pages 2/3/4 all 404 and tripped
                # MAX_CONSECUTIVE_FAILURES every single run. Measured across
                # a full pass, that alone failed amdhouse, rbtechngames,
                # redtech and techmatched outright, at byte-identical page
                # numbers on repeat runs.
                #
                # `is_http_404` exists precisely to tell "page retired" from
                # "something is actually wrong"; this template method was the
                # one place that fetched pages and never consulted it.
                #
                # This must not set `pages_skipped`: a page that never
                # existed is not a page we failed to see. Page 1 is the
                # exception: a 404 there means the category URL is dead.
                if is_http_404(exc):
                    if page > 1:
                        break
                    raise ScrapeIncomplete(
                        f"{self.SOURCE}: {page_url} is a 404 (category renamed or removed)") from exc
                failures += 1
                pages_skipped = True
                if failures >= self.MAX_CONSECUTIVE_FAILURES:
                    raise ScrapeIncomplete(
                        f"{self.SOURCE}: {failures} consecutive page failures at page {page}",
                        partial_results=products) from exc
                continue

            if total is None:
                total = self.extract_total(html)

            items = self._parse_page(html)
            cards = max(len(items), len(list(self.card_blocks(html))))
            new = 0
            for item in items:
                if item["url"] in seen:
                    continue
                seen.add(item["url"])
                products.append(item)
                new += 1

            # A repeated page (past the end, the site serves page 1 again) adds nothing.
            if new or not items:
                cards_seen += cards

            if cards and not items:
                # Every card skipped (sold out). Keep paging while the site's
                # own count says there is more; with no count, give up after a
                # bounded run so a site that clamps page numbers can't loop.
                skipped_run += 1
                more = cards_seen < total if total is not None else skipped_run < self.MAX_SKIPPED_PAGES
                if more:
                    continue
                break
            skipped_run = 0
            if new == 0:
                break                       # no new products: end of listing
            if total is not None and len(products) >= total:
                break
        else:
            # A page cap this generous getting hit at all means the site is
            # serving "new" content forever (or is broken) — trust nothing
            # collected so far rather than deliver a harvest of unknown
            # shape. Deliberate asymmetry with the failures raise above: no
            # .partial_results here.
            raise ScrapeIncomplete(f"{self.SOURCE}: hit MAX_PAGES={self.MAX_PAGES} without finishing")

        if pages_skipped:
            # Reached a normal `break` (or ran out of pages to try) but at
            # least one page along the way was never actually fetched. A
            # page we never saw must not count as a page with nothing on
            # it — that reads as a clean, complete scrape to callers (see
            # run_all.py's `ok = bool(results) and error is None`), which
            # then runs the freshness sweep and delists whatever that
            # skipped page would have contributed.
            raise ScrapeIncomplete(
                f"{self.SOURCE}: at least one page failed to fetch before the scrape ended",
                partial_results=products)
        if total is not None and cards_seen < total - shortfall_slack(total):
            raise ScrapeIncomplete(f"{self.SOURCE}: saw {cards_seen} of {total} listing cards for {url}",
                                   partial_results=products)

        return products


# --------------------------------------------------------------------------
# Shared `python -m scrapers.<name>` entry point, for every part scraper.
# --------------------------------------------------------------------------

def run_listing_cli(scraper_cls, default_filter: str = "gpu") -> None:
    """Smoke test, no DB write: `default_filter`'s categories only, or every one with --all."""
    scraper = scraper_cls()
    counts: Counter = Counter()
    sample: list[dict] = []
    for slug, category in scraper_cls.CATEGORIES:
        if category != default_filter and "--all" not in sys.argv:
            continue
        print(f"\n[{category.upper()}] {slug}")
        try:
            products = scraper.scrape(slug)
        except ScrapeIncomplete as e:
            print(f"  INCOMPLETE: {e}")
            products = e.partial_results or []
        print(f"  => {len(products)} products")
        counts[category] += len(products)
        sample = sample or products[:3]

    if not sample:
        print("No products scraped.")
        sys.exit(1)

    print(f"\nTotal: {sum(counts.values())} products")
    for cat, n in sorted(counts.items()):
        print(f"  {cat:15s} {n}")
    print("\n--- sample products ---")
    for p in sample:
        print(f"  name:  {p['name'][:80]}")
        print(f"  price: {p['price_pkr']}")
        print(f"  url:   {p['url']}")
        print(f"  thumb: {(p['thumbnail_url'] or '')[:80]}")
        print()
    print("(no DB write — standalone smoke test)")
