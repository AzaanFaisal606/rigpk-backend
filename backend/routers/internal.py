"""
Private endpoint for the scheduled builds checks: live stock and price of parts
we track, asked from this server so that it shares one cache and one pacing per
retailer with the saved-build checks (backend/live_check.py).

It takes part ids only and looks the store and URL up itself, so it can't be
pointed at anything else. Off (404) unless BUILDS_CHECK_KEY is set. Nothing is
parsed or looked up before the key has matched.
"""
from __future__ import annotations

import hmac
import os
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, StrictInt, ValidationError

from backend import live_check
from backend.deps import get_database
from db.database import Database

router = APIRouter(prefix="/api/internal", include_in_schema=False)

KEY_ENV = "BUILDS_CHECK_KEY"
KEY_HEADER = "X-Builds-Key"
MAX_PARTS = 10              # one build is 8
MAX_DEADLINE = 60.0


class CheckIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    part_ids: Annotated[list[StrictInt], Field(min_length=1, max_length=MAX_PARTS)]
    # Longer than a user gets: 8 parts at one webx store take about 20 s.
    deadline: Annotated[float, Field(ge=1, le=MAX_DEADLINE)] = 45.0


async def _authorised(request: Request) -> CheckIn:
    key = os.getenv(KEY_ENV, "").strip()
    if not key:
        raise HTTPException(status_code=404, detail="Not Found")
    if not hmac.compare_digest(request.headers.get(KEY_HEADER, "").encode(), key.encode()):
        raise HTTPException(status_code=401, detail="Unauthorized")
    try:
        return CheckIn.model_validate_json(await request.body())
    except ValidationError as e:
        raise HTTPException(status_code=422, detail=e.errors(include_url=False, include_input=False,
                                                             include_context=False)) from None


@router.post("/live-check")
def check_parts_live(body: Annotated[CheckIn, Depends(_authorised)], db: Annotated[Database, Depends(get_database)]):
    ids = list(dict.fromkeys(body.part_ids))
    parts = db.get_parts_for_items(ids)
    if missing := [i for i in ids if i not in parts]:
        raise HTTPException(status_code=400, detail=f"Unknown part id(s): {missing}")
    items = [{"part_id": i, "source": parts[i]["source"], "url": parts[i]["url"]} for i in ids]
    found = live_check.ask_stores(items, live_check._utcnow(), body.deadline)
    # A cached result carries the id of whichever part was asked first at that URL.
    return {"results": [{**found[live_check._key(it)], "part_id": it["part_id"]} for it in items]}
