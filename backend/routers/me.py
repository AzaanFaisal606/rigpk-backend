"""
/api/me: a signed-in user's saved builds and bookmarks.

Every route needs a valid Better Auth JWT (backend/auth.py). Another user's
build id is a 404, never a 403. Responses are `Cache-Control: private,
no-store` (backend/main.py's cache_control middleware).

Saved builds keep their own copy of each part (name, url, price_at_save, ...)
filled from `parts` on the server; the client only sends part ids and qty.
"""
from __future__ import annotations

import threading
import time
from datetime import datetime, timezone
from typing import Annotated, Literal, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictInt

from backend import live_check
from backend.auth import current_user_id
from backend.live_check import GOOD_STATUSES, SWAP_ATTEMPTS
from backend.deps import get_database
from db.database import Database

router = APIRouter(prefix="/api/me")

MAX_SAVED_BUILDS = 50
MAX_BOOKMARKS = 200
NAME_MAX = 80
RUN_CACHE_S = 600

SlotKey = Literal["cpu", "gpu", "ram", "motherboard", "psu", "case", "ssd", "cooling"]
SLOT_ORDER = ("cpu", "gpu", "ram", "motherboard", "psu", "case", "ssd", "cooling")

# A live-check result that says something about the part. blocked / error /
# unsupported mean "couldn't check": such a check carries the last good
# result's price/stock and its time as `last_good_at` (backend/live_check.py),
# and only that last good result takes part in the "newer of" rule.
_INFORMATIVE_CHECK = GOOD_STATUSES


class SlotIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: StrictInt
    qty: Annotated[StrictInt, Field(ge=1, le=4)] = 1


class NameIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Annotated[str, Field(min_length=1, max_length=NAME_MAX)]


class BuildIn(NameIn):
    slots: dict[SlotKey, SlotIn]


UserId = Annotated[str, Depends(current_user_id)]
Db = Annotated[Database, Depends(get_database)]


# ── helpers ─────────────────────────────────────────────────────────────────

def _clean_name(name: str) -> str:
    name = name.strip()
    if not name:
        raise HTTPException(status_code=422, detail="name must not be blank")
    return name


def _ordered_slots(slots: dict[str, SlotIn]) -> list[tuple[str, SlotIn]]:
    return [(s, slots[s]) for s in SLOT_ORDER if s in slots]


def _load_parts(db: Database, slots: dict[str, SlotIn]) -> dict[int, dict]:
    ids = [v.id for v in slots.values()]
    parts = db.get_parts_for_items(ids)
    missing = sorted({i for i in ids if i not in parts})
    if missing:
        raise HTTPException(status_code=400, detail=f"Unknown part id(s): {missing}")
    return parts


def _fresh_item(slot: str, qty: int, p: dict) -> dict:
    return {
        "slot": slot,
        "qty": qty,
        "part_id": p["id"],
        "source": p["source"],
        "url": p["url"],
        "name": p["name"],
        "category": p["category"],
        "thumbnail_url": p["thumbnail_url"],
        "price_at_save": p["latest_price"],
        "check": None,
    }


def _merge_items(old_items: list[dict], slots: dict[str, SlotIn], parts: dict[int, dict]) -> list[dict]:
    """Same (slot, part_id) keeps its snapshot, check and webx_id (qty may change);
    a new or swapped part is filled fresh from parts with check None."""
    old_by_slot = {it.get("slot"): it for it in old_items}
    out = []
    for slot, v in _ordered_slots(slots):
        old = old_by_slot.get(slot)
        if old is not None and old.get("part_id") == v.id:
            item = dict(old)
            item["qty"] = v.qty
        else:
            item = _fresh_item(slot, v.qty, parts[v.id])
        out.append(item)
    return out


def _parse_ts(value) -> Optional[datetime]:
    if not isinstance(value, str) or not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


# source -> (its newest ok run's start or None, cached at). Runs are weekly, so
# every request but one in ten minutes costs no extra row reads.
_run_cache: dict[str, tuple[Optional[str], float]] = {}
_run_lock = threading.Lock()
_monotonic = time.monotonic


def _reset_run_cache() -> None:
    with _run_lock:
        _run_cache.clear()


def _last_ok_runs(db: Database, sources: set[str]) -> dict[str, Optional[str]]:
    now = _monotonic()
    with _run_lock:
        out = {s: hit[0] for s in sources
               if (hit := _run_cache.get(s)) is not None and now - hit[1] < RUN_CACHE_S}
    missing = sorted(sources - out.keys())
    if missing:
        found = db.last_ok_runs(missing)
        with _run_lock:
            for s in missing:
                out[s] = found.get(s)
                _run_cache[s] = (out[s], now)
    return out


def _site(part: Optional[dict], last_ok_run: Optional[str]) -> Optional[dict]:
    """
    What the website says, dated by the newer of the row's own time
    (delisted_at if inactive, else last_seen_at) and its source's last ok
    scrape. An ok run confirms every part of its source: it saw it, or it left
    it delisted (seeing it would have reactivated it), and it holds none back
    (a hold fails the run). last_seen_at alone isn't
    enough for active parts either: a midweek run stamps the weekly date.
    """
    if part is None:
        return None
    as_of = part["last_seen_at"] if part["is_active"] else part["delisted_at"]
    own_at, run_at = _parse_ts(as_of), _parse_ts(last_ok_run)
    if run_at is not None and (own_at is None or run_at > own_at):
        as_of = last_ok_run
    return {"price_pkr": part["latest_price"], "is_active": part["is_active"], "as_of": as_of,
            "stale": part["stale"]}


def _current(item: dict, site: Optional[dict]) -> Optional[dict]:
    """
    The price to show: the newer of the user's live check and the site's last
    scrape (`_site`). An out-of-stock part keeps its last known price. A
    "couldn't check" result counts as its last good result, dated last_good_at
    (or not at all).
    """
    check = item.get("check") if isinstance(item.get("check"), dict) else None
    if check is not None and check.get("status") not in _INFORMATIVE_CHECK:
        good_at = check.get("last_good_at")
        check = {**check, "checked_at": good_at} if good_at else None
    check_at = _parse_ts(check.get("checked_at")) if check else None
    site_at = _parse_ts(site["as_of"]) if site else None
    site_price = site["price_pkr"] if site else None
    check_price = check.get("price_pkr") if check else None

    if check is not None and check_at is not None and (site_at is None or check_at >= site_at):
        prices = (check_price, site_price, item.get("price_at_save"))
        in_stock = bool(check.get("in_stock"))      # not_found carries in_stock None
        as_of, source = check.get("checked_at"), "check"
    elif site is not None:
        prices = (site_price, check_price, item.get("price_at_save"))
        in_stock = site["is_active"] and site_price is not None
        as_of, source = site["as_of"], "site"
    else:
        return None
    price = next((p for p in prices if p is not None), None)
    return {"price_pkr": price, "in_stock": in_stock, "as_of": as_of, "from": source}


def with_current(db: Database, builds: list[dict]) -> list[dict]:
    """
    Add `current` and `site` to every item, with one parts read for all the builds.
    Also used for agent builds (routers/agent_builds.py): same item shape.
    """
    parts = db.get_parts_for_items([it["part_id"] for b in builds for it in b["items"]])
    runs = _last_ok_runs(db, {p["source"] for p in parts.values()})
    for b in builds:
        items = []
        for it in b["items"]:
            part = parts.get(it["part_id"])
            site = _site(part, runs.get(part["source"]) if part else None)
            # thumb_sm_url comes from the live row: the stored snapshot predates it.
            thumb_sm = part.get("thumb_sm_url") if part else it.get("thumb_sm_url")
            items.append({**it, "thumb_sm_url": thumb_sm, "current": _current(it, site), "site": site})
        b["items"] = items
    return builds


def _detail(db: Database, build: dict) -> dict:
    return with_current(db, [build])[0]


def _own_build(db: Database, user_id: str, build_id: int) -> dict:
    build = db.get_saved_build(user_id, build_id)
    if build is None:
        raise HTTPException(status_code=404, detail="Build not found")
    return build


# ── saved builds ────────────────────────────────────────────────────────────

@router.get("/builds")
def list_builds(user_id: UserId, db: Db):
    return {"builds": with_current(db, db.list_saved_builds(user_id))}


def _schedule_webx_ids(tasks: BackgroundTasks, db: Database, user_id: str, build: dict) -> None:
    """czone/junaid items without a webx_id get one looked up after the response."""
    if live_check.needs_webx_ids(build["items"]):
        tasks.add_task(live_check.resolve_build_webx_ids, db, user_id, build["id"])


@router.post("/builds", status_code=201)
def create_build(body: BuildIn, user_id: UserId, db: Db, tasks: BackgroundTasks):
    name = _clean_name(body.name)
    if db.count_saved_builds(user_id) >= MAX_SAVED_BUILDS:
        raise HTTPException(status_code=409, detail=f"You can save up to {MAX_SAVED_BUILDS} builds")
    parts = _load_parts(db, body.slots)
    items = [_fresh_item(slot, v.qty, parts[v.id]) for slot, v in _ordered_slots(body.slots)]
    build_id = db.create_saved_build(user_id, name, items)
    build = _own_build(db, user_id, build_id)
    _schedule_webx_ids(tasks, db, user_id, build)
    return _detail(db, build)


@router.get("/builds/{build_id}")
def get_build(build_id: int, user_id: UserId, db: Db):
    return _detail(db, _own_build(db, user_id, build_id))


@router.put("/builds/{build_id}")
def update_build(build_id: int, body: BuildIn, user_id: UserId, db: Db, tasks: BackgroundTasks):
    name = _clean_name(body.name)
    # Compare-and-swap: a check or webx id written since the read is merged in, not wiped.
    for _ in range(SWAP_ATTEMPTS):
        read = db.read_build_for_swap(user_id, build_id)
        if read is None:
            raise HTTPException(status_code=404, detail="Build not found")
        old, raw = read
        old_by_slot = {it.get("slot"): it.get("part_id") for it in old["items"]}
        new_slots = {s: v for s, v in body.slots.items() if old_by_slot.get(s) != v.id}
        parts = _load_parts(db, new_slots)
        items = _merge_items(old["items"], body.slots, parts)
        build = db.update_saved_build(user_id, build_id, name, items, expected=raw)
        if build is not None:
            _schedule_webx_ids(tasks, db, user_id, build)
            return _detail(db, build)
    raise HTTPException(status_code=503, detail="The build kept changing, please retry")


@router.patch("/builds/{build_id}")
def rename_build(build_id: int, body: NameIn, user_id: UserId, db: Db):
    build = db.rename_saved_build(user_id, build_id, _clean_name(body.name))
    if build is None:
        raise HTTPException(status_code=404, detail="Build not found")
    return _detail(db, build)


@router.get("/builds/{build_id}/parts")
def get_builder_parts(build_id: int, user_id: UserId, db: Db):
    """
    The build as the builder loads it: full parts at website price and stock
    (never live-check data), delisted ones included and flagged. A slot whose
    part row is gone is left out.
    """
    build = _own_build(db, user_id, build_id)
    parts = db.get_builder_parts([it["part_id"] for it in build["items"]])
    return {
        "id": build["id"],
        "name": build["name"],
        "slots": {it["slot"]: {"part": parts[it["part_id"]], "qty": it["qty"]}
                  for it in build["items"] if it["part_id"] in parts},
    }


@router.post("/builds/{build_id}/check")
def check_build(build_id: int, user_id: UserId, db: Db):
    """
    Live availability: ask each part's retailer now, store the results in this
    build (each item's `check`, plus `last_checked_at`) and return the build
    like GET does. 429 + Retry-After within 2 min of the last check or past 30
    checks a day. Plain `def`: runs in the threadpool, blocks up to ~10 s.
    """
    return _detail(db, live_check.run_build_check(db, user_id, build_id))


@router.delete("/builds/{build_id}")
def delete_build(build_id: int, user_id: UserId, db: Db):
    if not db.delete_saved_build(user_id, build_id):
        raise HTTPException(status_code=404, detail="Build not found")
    return {"deleted": True}


# ── bookmarks ───────────────────────────────────────────────────────────────

@router.get("/bookmarks/ids")
def bookmark_ids(user_id: UserId, db: Db):
    return {"ids": db.list_bookmark_ids(user_id)}


@router.get("/bookmarks")
def list_bookmarks(user_id: UserId, db: Db):
    return {"parts": db.list_bookmarks(user_id)}


@router.put("/bookmarks/{part_id}")
def add_bookmark(part_id: int, user_id: UserId, db: Db):
    part = db.get_parts_for_items([part_id]).get(part_id)
    if part is None:
        raise HTTPException(status_code=404, detail="Part not found")
    gone = not part["is_active"] or part["latest_price"] is None
    # Re-adding stays idempotent, but whether this one is already bookmarked
    # only matters when it would be refused; otherwise skip the extra read.
    if (gone or db.count_bookmarks(user_id) >= MAX_BOOKMARKS) and part_id not in db.list_bookmark_ids(user_id):
        if gone:
            raise HTTPException(status_code=410, detail="Part is out of stock")
        raise HTTPException(status_code=409, detail=f"You can bookmark up to {MAX_BOOKMARKS} parts")
    db.add_bookmark(user_id, part_id)
    return {"part_id": part_id, "bookmarked": True}


@router.delete("/bookmarks/{part_id}")
def remove_bookmark(part_id: int, user_id: UserId, db: Db):
    db.remove_bookmark(user_id, part_id)
    return {"part_id": part_id, "bookmarked": False}


# ── account ─────────────────────────────────────────────────────────────────

@router.delete("/data")
def delete_my_data(user_id: UserId, db: Db):
    """Called by the frontend's delete-account flow before Better Auth deletes the user."""
    db.delete_user_data(user_id)
    return {"deleted": True}
