"""
Shared exceptions for scraper orchestration.

Kept dependency-free (no imports from base_scraper or any scraper module) so
every scraper and run_all.py can import from here without risking a cycle.
"""


class ScrapeIncomplete(Exception):
    """
    A scrape ran but could not finish: pages failed, a loop bound was hit, a
    token could not be extracted, or the host blocked us mid-run.

    The distinction that matters is between "this source genuinely has fewer
    products now" and "we could not see all of them". Only the first should
    ever reach the freshness sweep. Returning a short list instead of raising
    is what produced the techmatched amputation (653 -> 254 -> 163).

    `partial_results` carries whatever was collected before the fault, so the
    fresh prices still reach the database. `failed_categories` names the ones
    that could not be read in full; None means it can't be told, so all of them.
    """

    def __init__(self, *args, partial_results: list[dict] | None = None,
                 failed_categories: set[str] | None = None):
        super().__init__(*args)
        self.partial_results = partial_results
        self.failed_categories = failed_categories
