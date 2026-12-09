from __future__ import annotations
import json
from typing import Optional, Any
from fastapi import APIRouter, HTTPException, Query, Depends
from pydantic import BaseModel

from db.database import Database
from backend.deps import get_database

router = APIRouter(prefix="/api/prebuilts")


class PrebuiltItem(BaseModel):
    id: int
    name: str
    source: str
    url: str
    thumbnail_url: Optional[str]
    # ~180px variant for cards; null means use thumbnail_url.
    thumb_sm_url: Optional[str] = None
    price_pkr: Optional[int]
    components: Optional[dict[str, Any]]
    scraped_at: str
    # Held: the last scrape of its source could not re-check it.
    stale: bool = False


class PrebuiltDetail(PrebuiltItem):
    is_active: bool


class PrebuiltsResponse(BaseModel):
    items: list[PrebuiltItem]
    total: int


def _parse_components(raw: Any) -> Optional[dict]:
    if raw is None:
        return None
    if isinstance(raw, dict):
        return raw
    try:
        return json.loads(raw)
    except Exception:
        return None


def _row_to_item(row: dict) -> PrebuiltItem:
    return PrebuiltItem(
        id=row["id"],
        name=row["name"],
        source=row["source"],
        url=row["url"],
        thumbnail_url=row.get("thumbnail_url"),
        thumb_sm_url=row.get("thumb_sm_url"),
        price_pkr=row.get("price_pkr"),
        components=_parse_components(row.get("components")),
        scraped_at=row.get("scraped_at", ""),
        stale=bool(row.get("stale")),
    )


@router.get("", response_model=PrebuiltsResponse)
def list_prebuilts(
    source:     Optional[str] = Query(None),
    min_price:  Optional[int] = Query(None, ge=0),
    max_price:  Optional[int] = Query(None, ge=0),
    q:          Optional[str] = Query(None),
    cpu_brand:  Optional[str] = Query(None),   # "amd" | "intel"
    gpu_brand:  Optional[str] = Query(None),   # "amd" | "nvidia" | "intel"
    sort:       Optional[str] = Query(None, pattern="^price_(asc|desc)$"),   # "price_asc" | "price_desc"
    limit:      int           = Query(50, ge=1, le=200),
    offset:     int           = Query(0, ge=0),
    db:         Database      = Depends(get_database),
):
    items, total = db.list_prebuilts(
        source=source,
        min_price=min_price,
        max_price=max_price,
        q=q,
        cpu_brand=cpu_brand,
        gpu_brand=gpu_brand,
        sort=sort or "price_asc",
        limit=limit,
        offset=offset,
    )
    return PrebuiltsResponse(
        items=[_row_to_item(r) for r in items],
        total=total,
    )


@router.get("/{item_id}", response_model=PrebuiltDetail)
def get_prebuilt(item_id: int, db: Database = Depends(get_database)):
    """One prebuilt, delisted or not: links to it outlive the listing."""
    row = db.get_prebuilt(item_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Prebuilt not found")
    return PrebuiltDetail(**_row_to_item(row).model_dump(), is_active=bool(row["is_active"]))
