from __future__ import annotations
import json
import logging
import re
import time
from typing import Any, Optional
from fastapi import APIRouter, Query, HTTPException, Response, Depends
from pydantic import BaseModel

from db.database import Database
from backend.deps import get_database
from backend.constants import VALID_CATEGORIES, VALID_SOURCES

router = APIRouter(prefix="/api")
logger = logging.getLogger(__name__)


class PartItem(BaseModel):
    id: int
    source: str
    name: str
    category: str
    url: str
    thumbnail_url: Optional[str]
    # ~180px variant for list views; null means use thumbnail_url.
    thumb_sm_url: Optional[str] = None
    price_pkr: Optional[int]
    last_seen_at: Optional[str] = None
    specs: Optional[dict[str, Any]] = None
    # "Used" / "Open Box" / "Refurbished"; null means new.
    condition: Optional[str] = None
    # Held: the last scrape of its source could not re-check it.
    stale: bool = False


class PartsResponse(BaseModel):
    items: list[PartItem]
    total: int


class SourceHealth(BaseModel):
    stale: bool
    last_run_at: Optional[str] = None
    last_success_at: Optional[str] = None
    last_products: Optional[int] = None
    before_active: Optional[int] = None
    after_active: Optional[int] = None
    last_swept: Optional[int] = None
    last_error: Optional[str] = None


class StatsResponse(BaseModel):
    total_parts: int
    total_price_rows: int
    by_source: dict[str, int]
    by_category: dict[str, int]
    sources: dict[str, SourceHealth]


class SearchIndexResponse(BaseModel):
    srcs: list[str]
    rows: list[list]
    version: str


# ---------------------------------------------------------------------------
# _safe_error: deny-by-default classifier (fix round 2).
#
# Round 1 was still architecturally a strip-list ("redact everything that
# looks like a secret/path, keep the rest") — and a strip-list is always one
# pattern behind. Both of the round-2 review's breaks exploited the same
# structural gap: `_LONG_TOKEN_RE`'s char class excluded `.` and `%`, so a
# secret or path chopped into short runs by dots (a hostname) or
# percent-escapes (an encoded path) sailed through every pattern untouched;
# a unicode homoglyph would evade the ASCII-only path/SQL patterns the same
# way. No amount of pattern-adding closes that class of gap, because the
# function was still built to pass input through by default and only
# subtract known-bad shapes from it.
#
# This version never passes input through. It classifies the leading
# exception-type name (or a known literal phrase) against
# `_KNOWN_ERROR_PREFIXES` below and returns ONLY the matched constant
# string — never a slice, never a substitution, never any byte of the
# original. The `error` text stored in scrape_runs and surfaced through
# `source_health()` into `/api/stats` is produced entirely by this repo's
# own scrapers (scrapers/exceptions.py, scrapers/base_scraper.py,
# scrapers/health.py), so its useful shapes are
# a small, known set: `ScrapeIncomplete: ...`, `HostBlocked: ...`,
# `RuntimeError: Failed to fetch ...: HTTP 403`, `TimeoutError: ...`,
# `returned 0 products`/`returned 0 prebuilts`, `blocked: ...` and
# `sweep held: ...` (scrapers/health.py), `host blocked mid-run: ...` (old rows).
# Anything that doesn't match one of those shapes — however it's
# structured, ASCII or not — falls straight through to
# `_SAFE_ERROR_FALLBACK`.
_KNOWN_ERROR_PREFIXES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"^HostBlocked\b"),
     "Site blocked automated requests during this run"),
    (re.compile(r"^(?:blocked:|host blocked mid-run\b)"),
     "Site blocked automated requests during this run"),
    (re.compile(r"^sweep held:"),
     "Too many listings went missing — older ones kept while we check"),
    (re.compile(r"^ScrapeIncomplete\b"),
     "Scrape did not finish — some pages could not be read"),
    (re.compile(r"^TimeoutError\b"),
     "Site did not respond in time"),
    (re.compile(r"^returned 0 (?:products|prebuilts)$"),
     "Scraper completed but found no listings"),
)
# RuntimeError is scrapers/base_scraper.py's fetch()-failure type. Some of
# those carry an HTTP status worth surfacing on the STALE ribbon (403 vs. a
# generic failure is a genuinely different diagnosis) — allowed only as a
# narrow field extracted with a strict pattern and re-emitted into OUR OWN
# template below, never copied from the input.
_RUNTIME_ERROR_RE = re.compile(r"^RuntimeError\b")
_HTTP_STATUS_RE = re.compile(r"\b([45]\d{2})\b")
_RUNTIME_ERROR_FALLBACK = "Repeated fetch failures against this site"

_SAFE_ERROR_FALLBACK = "An internal error occurred"
# Backstop only — every branch above already returns a short hand-written
# constant, so this can never actually bite. Kept in case a phrase is ever
# lengthened without re-checking this file.
_SAFE_ERROR_MAX_LEN = 120

# Every string _safe_error can return that is NOT the templated HTTP-status
# phrase — exported for tests to assert output is drawn only from this
# allowlist (plus `_HTTP_STATUS_PHRASE_RE` for the one templated case).
_FIXED_SAFE_ERROR_MESSAGES: frozenset[str] = frozenset(
    {phrase for _, phrase in _KNOWN_ERROR_PREFIXES}
    | {_RUNTIME_ERROR_FALLBACK, _SAFE_ERROR_FALLBACK}
)
_HTTP_STATUS_PHRASE_RE = re.compile(r"^Fetch failed — site returned HTTP [45]\d{2}$")

# ---------------------------------------------------------------------------
# Per-source rate limit on the full-detail log line below.
#
# /api/stats is public, and keepwarm.yml used to ping it every 10 minutes
# (144x/day) on top of real traffic — that schedule is disabled now, and the
# endpoint is cached above, but the reasoning still holds for real traffic.
# While a source stays broken,
# get_stats() calls _safe_error() once per source per request, and it used to
# unconditionally log the untruncated error every single call — ~1000 lines a
# week of exactly the content this classifier exists to keep out of the
# public response. Logging once per (source, exact error text) per window
# keeps the full detail available server-side without the flood; a *new*
# error text for a source still logs immediately, since that's a genuinely
# new thing to know about.
# ---------------------------------------------------------------------------
_ERROR_LOG_WINDOW_SECONDS = 3600
_last_logged_source_error: dict[str, tuple[str, float]] = {}


def _should_log_for_source(source: str, stripped: str) -> bool:
    """
    True at most once per (source, exact error text) per
    _ERROR_LOG_WINDOW_SECONDS; True immediately again if `stripped` differs
    from what was last logged for this source. Updates the bookkeeping as a
    side effect of the check (module-level, one process per API instance).
    """
    now = time.monotonic()
    cached = _last_logged_source_error.get(source)
    if cached is not None:
        cached_error, cached_at = cached
        if cached_error == stripped and (now - cached_at) < _ERROR_LOG_WINDOW_SECONDS:
            return False
    _last_logged_source_error[source] = (stripped, now)
    return True


def _safe_error(error: str | None, *, source: str | None = None) -> str | None:
    """
    Deny-by-default classifier for the `error` text stored in scrape_runs
    and surfaced through source_health() into /api/stats, which drives the
    landing page's STALE ribbon reason. /api/stats is public.

    A reader needs to know *which class of failure* happened, not the free
    text, so this matches the leading exception-type name (or a known
    literal phrase, see `_KNOWN_ERROR_PREFIXES`) and returns the mapped
    constant string — or, for RuntimeError, a template filled with an HTTP
    status code that was itself validated against `_HTTP_STATUS_RE` before
    being re-emitted. No byte of the original input is ever part of the
    response. Anything unrecognised — including inputs specifically crafted
    to evade a pattern list — falls through to `_SAFE_ERROR_FALLBACK`.

    The full, untruncated text is (a) logged server-side via `logger.error`
    right here, and (b) written verbatim to the scrape_runs row by
    `Database.record_scrape_run`. This function only guards what leaves the
    `/api/stats` response boundary — storage and logs are unaffected.

    `source`, when given, rate-limits that server-side log via
    `_should_log_for_source` — see its docstring. Callers that don't pass one
    (direct/unit calls) always log, same as before this existed.

    `None` means "no error" (the DB column was NULL / the run succeeded)
    and is passed through as `None`. Any other falsy-after-strip value — an
    empty string, an exception whose str() was empty, a whitespace-only
    message — still means an error happened, so it maps to the generic
    fallback rather than silently vanishing.
    """
    if error is None:
        return None

    stripped = error.strip()
    if not stripped:
        if source is None or _should_log_for_source(source, stripped):
            logger.error("scrape run failed with an empty error message")
        return _SAFE_ERROR_FALLBACK

    if source is None or _should_log_for_source(source, stripped):
        logger.error("scrape run error (full detail, pre-redaction): %s", stripped)

    first = stripped.splitlines()[0].strip()
    if not first:
        return _SAFE_ERROR_FALLBACK[:_SAFE_ERROR_MAX_LEN]

    for pattern, phrase in _KNOWN_ERROR_PREFIXES:
        if pattern.search(first):
            return phrase[:_SAFE_ERROR_MAX_LEN]

    if _RUNTIME_ERROR_RE.search(first):
        status_match = _HTTP_STATUS_RE.search(first)
        if status_match:
            return f"Fetch failed — site returned HTTP {status_match.group(1)}"[:_SAFE_ERROR_MAX_LEN]
        return _RUNTIME_ERROR_FALLBACK[:_SAFE_ERROR_MAX_LEN]

    return _SAFE_ERROR_FALLBACK[:_SAFE_ERROR_MAX_LEN]


# ---------------------------------------------------------------------------
# /api/stats is public, has no parameters, and its answer only changes once a
# week when the scrape runs — yet every hit used to reach the database. Under
# Turso's row-read billing that is the most expensive kind of endpoint to leave
# uncached: identical work, charged every time, for a number nobody is watching
# change. One process-wide snapshot with a TTL collapses a day of requests into
# a handful of queries.
#
# Deliberately a plain module global rather than functools.lru_cache: the value
# has to expire on time, and the `db` dependency is not a hashable cache key.
# Worst case under concurrency is two workers computing it at once, which is
# harmless.
# ---------------------------------------------------------------------------
_STATS_TTL_SECONDS = 3600
_stats_cache: tuple[dict, float] | None = None


def reset_stats_cache() -> None:
    """
    Drop the cached snapshot. Exists for the tests: the cache is process-wide
    by design, so without this one test's seeded database would answer the
    next test's request.
    """
    global _stats_cache
    _stats_cache = None


@router.get("/stats", response_model=StatsResponse)
def get_stats(db: Database = Depends(get_database)):
    global _stats_cache

    now = time.monotonic()
    if _stats_cache is not None:
        cached, cached_at = _stats_cache
        if (now - cached_at) < _STATS_TTL_SECONDS:
            return cached

    data = db.stats()
    for source_name, health in data["sources"].items():
        health["last_error"] = _safe_error(health.get("last_error"), source=source_name)
    _stats_cache = (data, now)
    return data


@router.get("/parts/filters", response_model=dict[str, list[str]])
def get_filter_options(category: str = Query(...), db: Database = Depends(get_database)):
    if category not in VALID_CATEGORIES:
        raise HTTPException(status_code=400, detail=f"Unknown category '{category}'")
    return db.get_filter_options(category)


@router.get("/search-index", response_model=SearchIndexResponse)
def get_search_index(response: Response, category: str = Query(...), db: Database = Depends(get_database)):
    if category not in VALID_CATEGORIES:
        raise HTTPException(status_code=400, detail=f"Invalid category '{category}'")
    payload = db.search_index(category)
    # Cloudflare fronts Render, so repeat hits are served from edge cache and
    # the client revalidates cheaply with If-None-Match.
    response.headers["ETag"] = f'"{payload["version"]}"'
    response.headers["Cache-Control"] = "public, max-age=3600, stale-while-revalidate=3600"
    return payload


class PartDetails(BaseModel):
    overview: Optional[str] = None
    highlights: list[str] = []
    # Retailer rows as [group | null, label, value], labels as the store wrote them.
    specs: list[list[Optional[str]]] = []


class PartDetailsWithStock(PartDetails):
    # The part as it is now, so a popup opened from an old list can correct
    # itself. Null for an unknown id.
    is_active: Optional[bool] = None
    price_pkr: Optional[int] = None
    stale: bool = False


class PartPage(PartItem):
    is_active: bool
    details: PartDetails


class SitemapPart(BaseModel):
    id: int
    name: str
    last_seen_at: Optional[str] = None


_SITEMAP_CACHE = "public, max-age=3600, stale-while-revalidate=86400"

# Anything that says whether a part is in stock: short, and never served stale.
_STOCK_CACHE = "public, max-age=300"

# Each uncached sitemap call reads every indexable part (~4 x 7.7k rows with
# the COUNT check). Cloudflare's cache is keyed by URL, so a query string
# would bypass it; this in-process copy can't be busted that way.
_SITEMAP_TTL_SECONDS = 3600
_sitemap_cache: tuple[list[dict], float] | None = None


def reset_sitemap_cache() -> None:
    """For tests: the cache is process-wide by design."""
    global _sitemap_cache
    _sitemap_cache = None


@router.get("/parts/sitemap", response_model=list[SitemapPart])
def get_parts_sitemap(response: Response, db: Database = Depends(get_database)):
    """
    Every part page worth indexing (active, priced, has retailer content).
    Read by the frontend sitemap, which rebuilds once a day.
    """
    global _sitemap_cache
    now = time.monotonic()
    if _sitemap_cache is not None and (now - _sitemap_cache[1]) < _SITEMAP_TTL_SECONDS:
        response.headers["Cache-Control"] = _SITEMAP_CACHE
        return _sitemap_cache[0]
    try:
        rows = db.list_indexable_parts()
    except RuntimeError:
        logger.exception("sitemap parts short read")
        raise HTTPException(status_code=503, detail="sitemap temporarily unavailable")
    _sitemap_cache = (rows, now)
    response.headers["Cache-Control"] = _SITEMAP_CACHE
    return rows


@router.get("/parts/{part_id}", response_model=PartPage)
def get_part_page(part_id: int, response: Response, db: Database = Depends(get_database)):
    """
    One listing with its details, for the server-rendered part page. Inactive
    parts come back with is_active False (the page 404s them); unknown ids 404.
    """
    if part_id <= 0:
        raise HTTPException(status_code=400, detail="part_id must be a positive integer")
    p = db.get_part_page(part_id)
    if p is None:
        raise HTTPException(status_code=404, detail="part not found")
    response.headers["Cache-Control"] = _STOCK_CACHE
    return p


@router.get("/parts/{part_id}/details", response_model=PartDetailsWithStock)
def get_part_details(part_id: int, response: Response, db: Database = Depends(get_database)):
    """
    Retailer description plus current stock and price, for the product popup.
    A part with no stored row (zah page not fetched yet, unknown id) gets empty
    details, not a 404: the popup already has the part itself from the list it
    was opened from, and shows "no details from this retailer".
    """
    if part_id <= 0:
        raise HTTPException(status_code=400, detail="part_id must be a positive integer")
    p = db.get_part_page(part_id)
    response.headers["Cache-Control"] = _STOCK_CACHE
    if p is None:
        return PartDetailsWithStock()
    return {**p["details"], "is_active": p["is_active"], "price_pkr": p["price_pkr"], "stale": p["stale"]}


@router.get("/parts", response_model=PartsResponse)
def get_parts(
    category:    Optional[str] = Query(None),
    source:      Optional[str] = Query(None),
    min_price:   Optional[int] = Query(None, ge=0),
    max_price:   Optional[int] = Query(None, ge=0),
    sort:        str           = Query("price_asc", pattern="^price_(asc|desc)$"),
    limit:       int           = Query(50, ge=1, le=100),
    offset:      int           = Query(0, ge=0),
    brand:       Optional[str] = Query(None),
    socket:      Optional[str] = Query(None),
    model:       Optional[str] = Query(None),
    vram:        Optional[str] = Query(None),
    ddr_type:    Optional[str] = Query(None),
    speed:       Optional[str] = Query(None),
    chipset:     Optional[str] = Query(None),
    wattage:     Optional[str] = Query(None),
    rating:      Optional[str] = Query(None),
    form_factor: Optional[str] = Query(None),
    cooling_type: Optional[str] = Query(None, alias="type"),
    exclude_type: Optional[str] = Query(None, description="Drop rows with this specs.type; untyped rows stay"),
    aio_size:    Optional[str] = Query(None),
    fan_size:    Optional[str] = Query(None),
    interface:   Optional[str] = Query(None),
    capacity:    Optional[str] = Query(None),
    screen_size: Optional[str] = Query(None),
    resolution:  Optional[str] = Query(None),
    refresh_rate: Optional[str] = Query(None),
    panel:       Optional[str] = Query(None),
    q:           Optional[str] = Query(None),
    ids:         Optional[str] = Query(None, description="Comma-separated part IDs, max 50"),
    include_specs: bool        = Query(True, description="Include the specs blob. Defaults True to match the currently-deployed frontend (PartPickerModal, checkCompatibility()); the market grid should opt out with include_specs=false once it's updated to not need it"),
    db:          Database      = Depends(get_database),
):
    if category and category not in VALID_CATEGORIES:
        raise HTTPException(status_code=400, detail=f"Invalid category '{category}'. Valid: {sorted(VALID_CATEGORIES)}")
    if source and source not in VALID_SOURCES:
        raise HTTPException(status_code=400, detail=f"Unknown source '{source}'")

    id_list: Optional[list[int]] = None
    if ids is not None:
        try:
            id_list = [int(x) for x in ids.split(",") if x.strip()]
        except ValueError:
            raise HTTPException(status_code=400, detail="ids must be comma-separated integers")
        if len(id_list) > 50:
            raise HTTPException(status_code=422, detail="ids accepts at most 50 values")

    raw_spec_filters = {
        "brand": brand, "socket": socket, "model": model, "vram": vram,
        "ddr_type": ddr_type, "speed": speed, "chipset": chipset,
        "wattage": wattage, "rating": rating, "form_factor": form_factor,
        "type": cooling_type, "aio_size": aio_size, "fan_size": fan_size,
        "interface": interface, "capacity": capacity,
        "screen_size": screen_size, "resolution": resolution,
        "refresh_rate": refresh_rate, "panel": panel,
    }
    specs_filter = {k: v for k, v in raw_spec_filters.items() if v is not None} or None

    items, total = db.list_parts(
        category=category,
        source=source,
        min_price=min_price,
        max_price=max_price,
        specs_filter=specs_filter,
        q=q,
        sort=sort,
        limit=limit,
        offset=offset,
        ids=id_list,
        include_specs=include_specs,
        exclude_type=exclude_type,
    )

    parsed_items = []
    for item in items:
        specs_raw = item.pop("specs", None)
        item["specs"] = json.loads(specs_raw) if specs_raw else None
        parsed_items.append(item)

    return {"items": parsed_items, "total": total}
