"""
Live availability check for a saved build (POST /api/me/builds/{id}/check).

ask_stores() asks the retailers through `scrapers.live`, with the cache below.
run_build_check() adds the user limits and writes each result into that build's
items (`check`) plus `last_checked_at` and `check_count`. It never writes
`parts` or `price_log`. The write merges into the items as they are by then,
compare-and-swap, so a save or rename made while the retailers were being asked
is kept.

Limits and cache (numbers from the accounts spec):
- one check per build per COOLDOWN_S, from the row's `last_checked_at`, so it
  holds across restarts and workers;
- DAILY_LIMIT checks per user per rolling 24 h, in-process (a speed bump like
  the share limiter in backend/routers/builds.py; resets on restart);
- a CACHE_TTL_S in-process cache of results keyed (source, url), shared by all
  users, so many people checking one part ask the retailer once. Only `ok` and
  `not_found` are cached; a cached result keeps its original `checked_at`.
A rejected request (404, 429) never calls a retailer and never counts.

Stored `check` per item (merge_check):
- `ok` / `not_found`: the core's result as is:
  {status, price_pkr, in_stock, checked_at, detail}.
- `blocked` / `error` / `unsupported` ("couldn't check"): the new status,
  detail and checked_at, but price_pkr and in_stock carried over from the
  last ok / not_found result, plus `last_good_at` = that result's checked_at
  (null, with price/stock null, if there never was one). So a failed check
  never wipes a good price, and the "newer of" rule in backend/routers/me.py
  can still date the good data correctly.

webx ids: czone/junaid cost two API calls per part until the product id is
known. After a save, resolve_build_webx_ids() (a BackgroundTasks job) looks
the ids up and writes `webx_id` into those items; check_parts then skips the
URL lookup. The write is compare-and-swap on the items it read, so a save or
check that lands meanwhile is never overwritten (the job just gives up).
"""
from __future__ import annotations

import logging
import math
import threading
from datetime import datetime, timezone

from fastapi import HTTPException

from db.database import Database
from scrapers.live import check_parts, resolve_webx_id  # noqa: F401  (patched in tests)
from scrapers.live.check import normalize_source

logger = logging.getLogger(__name__)

COOLDOWN_S = 120
DAILY_LIMIT = 30
DAY_S = 24 * 3600
CACHE_TTL_S = 300
CACHE_MAX = 5000
CHECK_DEADLINE = 10.0
SWAP_ATTEMPTS = 5

GOOD_STATUSES = ("ok", "not_found")
WEBX_SOURCES = ("czone.com.pk", "junaidtech.pk")

_lock = threading.Lock()
_cache: dict[tuple[str, str], tuple[dict, float]] = {}   # (source, url) -> (result, stored at)
_user_hits: dict[str, list[float]] = {}                   # user_id -> check times (epoch s)
_inflight: set[tuple[str, int]] = set()


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%S.%fZ")      # same format as db/accounts.py


def _parse_ts(value) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _reset_cache() -> None:
    with _lock:
        _cache.clear()


def _reset_state() -> None:
    """Forget the cache, the daily counters and in-flight checks (tests)."""
    with _lock:
        _cache.clear()
        _user_hits.clear()
        _inflight.clear()


def _too_many(retry_after: float, detail: str) -> HTTPException:
    return HTTPException(status_code=429, detail=detail,
                         headers={"Retry-After": str(max(1, math.ceil(retry_after)))})


# ── stored check ────────────────────────────────────────────────────────────

def merge_check(prev: dict | None, result: dict) -> dict:
    """The `check` to store, given the item's previous check and a new core result."""
    status = result.get("status")
    if status in GOOD_STATUSES:
        return {
            "status": status,
            "price_pkr": result.get("price_pkr"),
            "in_stock": result.get("in_stock"),
            "checked_at": result.get("checked_at"),
            "detail": result.get("detail") or "",
        }
    prev = prev if isinstance(prev, dict) else None
    if prev is not None and prev.get("status") in GOOD_STATUSES:
        good_at = prev.get("checked_at")
    elif prev is not None:
        good_at = prev.get("last_good_at")
    else:
        good_at = None
    return {
        "status": status,
        "price_pkr": prev.get("price_pkr") if good_at else None,
        "in_stock": prev.get("in_stock") if good_at else None,
        "checked_at": result.get("checked_at"),
        "detail": result.get("detail") or "",
        "last_good_at": good_at,
    }


# ── the check ───────────────────────────────────────────────────────────────

def _key(item: dict) -> tuple[str, str]:
    return normalize_source(str(item.get("source") or "")), str(item.get("url") or "").strip()


def _admit(user_id: str, build: dict, now: datetime) -> None:
    """Raise 429 if this check may not run; otherwise count it and mark it in flight."""
    last = _parse_ts(build.get("last_checked_at"))
    if last is not None:
        wait = COOLDOWN_S - (now - last).total_seconds()
        if wait > 0:
            raise _too_many(wait, f"This build was checked less than {COOLDOWN_S // 60} minutes ago")
    t = now.timestamp()
    with _lock:
        if (user_id, build["id"]) in _inflight:
            raise _too_many(CHECK_DEADLINE, "A check of this build is already running")
        hits = [h for h in _user_hits.get(user_id, ()) if t - h < DAY_S]
        if len(hits) >= DAILY_LIMIT:
            _user_hits[user_id] = hits
            raise _too_many(hits[0] + DAY_S - t, f"You can run {DAILY_LIMIT} live checks a day")
        hits.append(t)
        _user_hits[user_id] = hits
        if len(_user_hits) > 10_000:                    # drop users with no hit in the window
            for u in [u for u, hs in _user_hits.items() if not hs or t - hs[-1] >= DAY_S]:
                del _user_hits[u]
        _inflight.add((user_id, build["id"]))


def _cached(key: tuple[str, str], t: float) -> dict | None:
    hit = _cache.get(key)
    if hit is not None and t - hit[1] < CACHE_TTL_S:
        return hit[0]
    return None


def _remember(results: dict[tuple[str, str], dict], t: float) -> None:
    with _lock:
        if len(_cache) + len(results) > CACHE_MAX:
            for k in [k for k, (_, at) in _cache.items() if t - at >= CACHE_TTL_S]:
                del _cache[k]
            while len(_cache) + len(results) > CACHE_MAX and _cache:
                _cache.pop(next(iter(_cache)))
        for k, r in results.items():
            if r.get("status") in GOOD_STATUSES:
                _cache[k] = (r, t)


def ask_stores(items: list[dict], now: datetime, deadline: float | None = None) -> dict[tuple[str, str], dict]:
    """
    Live results for {part_id, source, url[, webx_id]} items, keyed by _key(item).
    Shared by saved builds and the private endpoint (backend/routers/internal.py),
    so both use one cache and one pacing per retailer. No limits of its own: the
    caller decides who may ask. Blocks up to `deadline` (+grace).
    """
    t = now.timestamp()
    found: dict[tuple[str, str], dict] = {}
    to_ask: list[dict] = []
    asked: set[tuple[str, str]] = set()
    with _lock:
        for it in items:
            k = _key(it)
            hit = _cached(k, t)
            if hit is not None:
                found[k] = hit
            elif k not in asked:
                asked.add(k)
                req = {"part_id": it.get("part_id"), "source": it.get("source"), "url": it.get("url")}
                if it.get("webx_id"):
                    req["webx_id"] = it["webx_id"]
                to_ask.append(req)

    if to_ask:
        results = check_parts(to_ask, deadline=CHECK_DEADLINE if deadline is None else deadline)
        fresh = {_key(req): res for req, res in zip(to_ask, results)}
        _remember(fresh, t)
        found.update(fresh)
    return found


def _store_results(db: Database, user_id: str, build_id: int,
                   found: dict[tuple[str, str], dict], checked_at: str) -> dict:
    """
    Merge results into the build's current items (matched by source + url; an
    item that was swapped in meanwhile has no result and stays as it is).
    Returns the row as stored. 404 if the build is gone.
    """
    for _ in range(SWAP_ATTEMPTS):
        read = db.read_build_for_swap(user_id, build_id)
        if read is None:
            raise HTTPException(status_code=404, detail="Build not found")
        build, raw = read
        if build["last_checked_at"] == checked_at:
            return build        # our own write, replayed after its reply was lost: count it once
        items = []
        for it in build["items"]:
            res = found.get(_key(it))
            items.append({**it, "check": merge_check(it.get("check"), res)} if res else it)
        stored = db.set_build_checks(user_id, build_id, items, checked_at, expected=raw)
        if stored is not None:
            return stored
    raise HTTPException(status_code=503, detail="The build kept changing, please retry")


def run_build_check(db: Database, user_id: str, build_id: int) -> dict:
    """
    Live-check one of the user's saved builds and store the results in it.
    Returns the build as it ends up stored (raw items, as get_saved_build does).
    404 if the build isn't the user's; 429 (with Retry-After) on a limit.
    Blocks up to CHECK_DEADLINE (+grace): call from a worker thread.
    """
    build = db.get_saved_build(user_id, build_id)
    if build is None:
        raise HTTPException(status_code=404, detail="Build not found")
    now = _utcnow()
    _admit(user_id, build, now)
    try:
        found = ask_stores(build["items"], now)
        return _store_results(db, user_id, build_id, found, _iso(now))
    finally:
        with _lock:
            _inflight.discard((user_id, build_id))


# ── webx ids, after a save ──────────────────────────────────────────────────

def needs_webx_ids(items: list[dict]) -> bool:
    return any(_key(it)[0] in WEBX_SOURCES and not it.get("webx_id") for it in items)


def resolve_build_webx_ids(db: Database, user_id: str, build_id: int) -> None:
    """
    BackgroundTasks job: write `webx_id` into the build's czone/junaid items
    that lack one. Best effort; any failure just leaves the items as they were
    (the check then resolves the URL itself).
    """
    try:
        build = db.get_saved_build(user_id, build_id)
        if build is None:
            return
        items = build["items"]
        ids: dict[tuple[str, str], int] = {}
        for it in items:
            k = _key(it)
            if k[0] in WEBX_SOURCES and not it.get("webx_id") and k not in ids:
                pid = resolve_webx_id(it.get("source"), it.get("url"))
                if pid:
                    ids[k] = pid
        if not ids:
            return
        new_items = [{**it, "webx_id": ids[_key(it)]}
                     if _key(it) in ids and not it.get("webx_id") else it for it in items]
        if not db.set_build_items_if_unchanged(user_id, build_id, items, new_items):
            logger.info("webx ids for build %s skipped: it changed meanwhile", build_id)
    except Exception:
        logger.exception("webx id resolution failed for build %s", build_id)
