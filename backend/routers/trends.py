from __future__ import annotations
import logging
import threading
import time
from typing import Optional
from fastapi import APIRouter, HTTPException, Query, Depends, Response
from pydantic import BaseModel

from db.database import Database
from backend.deps import get_database
from backend.constants import VALID_CATEGORIES

router = APIRouter(prefix="/api/trends")
logger = logging.getLogger(__name__)

# Categories that have trend data (model axis for gpu/cpu, spec axis for ram).
_TREND_CATEGORIES = {"gpu", "cpu", "ram"}


class TrendPoint(BaseModel):
    scrape_date: str
    center_price: int
    min_price: int
    max_price: int
    sample_count: int
    median_price: Optional[int] = None


class TrendGroup(BaseModel):
    group_key: str
    latest_price: int
    min_price: int
    max_price: int
    sample_count: int
    # Real prices on the latest date; null until the next trend rebuild.
    median_price: Optional[int] = None
    low_price: Optional[int] = None
    high_price: Optional[int] = None
    thumbnail_url: Optional[str] = None
    thumb_sm_url: Optional[str] = None
    series: list[TrendPoint]


class TrendGroupsResponse(BaseModel):
    category: str
    groups: list[TrendGroup]


def _validate(category: str) -> None:
    if category not in VALID_CATEGORIES:
        raise HTTPException(status_code=400, detail=f"Invalid category: {category}")
    if category not in _TREND_CATEGORIES:
        raise HTTPException(
            status_code=400,
            detail=f"No trends tracked for category: {category}",
        )


@router.get("/groups", response_model=TrendGroupsResponse)
def list_trend_groups(category: str = Query(...), db: Database = Depends(get_database)):
    """
    All trend groups for a category, each with its full price series, latest
    center/min/max and a representative thumbnail. One round-trip per category
    so the trends page can render a whole list (whitelist-filtered client-side).
    """
    _validate(category)
    groups = db.list_trend_groups(category)
    # full series for every group, bucketed by group_key
    series_rows = db.get_price_trends(category)
    by_group: dict[str, list[TrendPoint]] = {}
    for r in series_rows:
        by_group.setdefault(r["group_key"], []).append(
            TrendPoint(
                scrape_date=r["scrape_date"],
                center_price=r["center_price"],
                min_price=r["min_price"],
                max_price=r["max_price"],
                sample_count=r["sample_count"],
                median_price=r.get("median_price"),
            )
        )
    # Series are capped to the most recent scrapes (db._TREND_MAX_DATES), so a
    # model that hasn't been listed since before that window has no points left.
    # Drop it rather than render a row with a price and an empty chart.
    out = [
        TrendGroup(
            group_key=g["group_key"],
            latest_price=g["latest_price"],
            min_price=g["min_price"],
            max_price=g["max_price"],
            sample_count=g["sample_count"],
            median_price=g.get("median_price"),
            low_price=g.get("low_price"),
            high_price=g.get("high_price"),
            thumbnail_url=g.get("thumbnail_url"),
            thumb_sm_url=g.get("thumb_sm_url"),
            series=by_group[g["group_key"]],
        )
        for g in groups
        if by_group.get(g["group_key"])
    ]
    return TrendGroupsResponse(category=category, groups=out)


class ModelLast(BaseModel):
    date: str
    price_pkr: int
    source: str
    thumbnail_url: Optional[str] = None
    thumb_sm_url: Optional[str] = None


class ModelLows(BaseModel):
    model: str
    vram: Optional[str] = None
    # [scrape date, lowest price], oldest first.
    points: list[tuple[str, int]]
    # All-time, so "lowest seen" stays true once `points` drops its oldest dates.
    first: tuple[str, int]
    low: tuple[str, int]
    high: tuple[str, int]
    last: ModelLast


class ModelLowsResponse(BaseModel):
    category: str
    # Every scrape date in the window, so a gap in `points` reads as "not listed".
    dates: list[str]
    groups: list[ModelLows]


# One read covers a category's whole price_log slice (~35k row reads), so it is
# kept in-process, out of reach of cache-busting query strings. Keyed on the
# newest scrape stamp: the site refreshes its pages once, right after a scrape,
# and must not be handed the numbers from before it.
_LOWS_CATEGORIES = {"gpu", "cpu"}
# Short, because a read that lands between a scrape's price write and its sweep
# still counts the listings about to be delisted.
_LOWS_TTL_SECONDS = 600
_lows_cache: dict[str, tuple[str | None, float, dict]] = {}
# After a scrape many model pages rebuild at once and all ask for this. One
# reads the database, the rest wait here for its answer.
_lows_lock = threading.Lock()


def reset_lows_cache() -> None:
    """For tests: the cache is process-wide by design."""
    _lows_cache.clear()


@router.get("/lows", response_model=ModelLowsResponse)
def list_model_lows(
    response: Response, category: str = Query(...), db: Database = Depends(get_database),
):
    """
    Lowest listed price per scrape date for every GPU or CPU model, and the last
    listing seen of each: the model pages' chart and "last seen" price.
    """
    if category not in _LOWS_CATEGORIES:
        raise HTTPException(status_code=400, detail="category must be gpu or cpu")
    stamp = db.latest_scrape_stamp()
    with _lows_lock:
        now = time.monotonic()
        hit = _lows_cache.get(category)
        if hit is None or hit[0] != stamp or now - hit[1] >= _LOWS_TTL_SECONDS:
            try:
                data = db.list_model_lows(category)
            except RuntimeError:
                logger.exception("model lows short read")
                raise HTTPException(status_code=503, detail="price history temporarily unavailable")
            hit = (stamp, now, {"category": category, **data})
            _lows_cache[category] = hit
    response.headers["Cache-Control"] = "public, max-age=300"
    return hit[2]


@router.get("", response_model=list[TrendPoint])
def get_trend_series(
    category: str = Query(...),
    group_key: str = Query(...),
    db: Database = Depends(get_database),
):
    """Single group's price series (one model/spec over time)."""
    _validate(category)
    rows = db.get_price_trends(category, group_key=group_key)
    if not rows:
        raise HTTPException(status_code=404, detail="No trend data for group")
    return [
        TrendPoint(
            scrape_date=r["scrape_date"],
            center_price=r["center_price"],
            min_price=r["min_price"],
            max_price=r["max_price"],
            sample_count=r["sample_count"],
            median_price=r.get("median_price"),
        )
        for r in rows
    ]
