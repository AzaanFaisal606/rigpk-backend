"""
GET /api/agent-builds: the current curated builds, for the site's feed.

Row reads per call: up to 12 builds, their parts by primary key (<= 96, shared
parts counted once), and the last good scrape of each store involved (cached
10 minutes, routers/me.py). About 120 at most, nothing that grows with the
catalogue. The CDN and the site cache it on top.
"""
from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends

from agent_builds.tiers import BY_KEY, TIERS
from backend.deps import get_database
from backend.routers.me import with_current
from db.database import Database

router = APIRouter(prefix="/api/agent-builds")

_ORDER = {t.key: i for i, t in enumerate(TIERS)}


@router.get("")
def list_agent_builds(db: Annotated[Database, Depends(get_database)]):
    rows = [b for b in db.list_agent_builds() if b["tier"] in BY_KEY]
    rows.sort(key=lambda b: _ORDER[b["tier"]])
    return {"builds": [_public(b) for b in with_current(db, rows)]}


def _public(b: dict) -> dict:
    tier = BY_KEY[b["tier"]]
    prices = [(it["current"] or {}).get("price_pkr") or it["price_at_save"] for it in b["items"]]
    sold_out = [it["slot"] for it in b["items"] if it["current"] and not it["current"]["in_stock"]]
    return {
        "tier": tier.key, "group": tier.group, "level": tier.level, "title": tier.name,
        "description": b["description"], "swaps": b["swaps"], "items": b["items"],
        "total_pkr": sum(prices), "total_at_publish": b["total_pkr"],
        # From the newer of the live check and the site, like each part's `current`.
        "status": "sold_out" if sold_out else "ok", "sold_out": sold_out,
        "published_at": b["published_at"], "last_checked_at": b["last_checked_at"],
    }
