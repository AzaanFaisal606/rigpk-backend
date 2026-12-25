"""
Live stock and price for a list of parts: {part id: result}, one build at a time.

Two ways to ask, same answer:
    ask_render()   the API on Render (needs BUILDS_CHECK_KEY). What the workflows
                   use: one process asks the stores, for users and for us.
    ask_here()     scrapers.live in this process. For local runs, needs no server.

Neither raises for a store or a server that doesn't answer: those parts come
back as "error", which the callers treat as "couldn't check".
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from typing import Callable

DEFAULT_API = "https://ppc-pakistan.onrender.com"
DEADLINE = 45.0             # seconds per build; 8 parts at one webx store take about 20
WAKE_TRIES = 6
CHECK_TRIES = 3
RETRY_WAIT = 10.0
GOOD = ("ok", "not_found")

Ask = Callable[[list[int]], dict[int, dict]]


def _failed(ids: list[int], detail: str) -> dict[int, dict]:
    return {i: {"part_id": i, "status": "error", "price_pkr": None, "in_stock": None, "checked_at": None,
                "detail": detail} for i in ids}


def remembering(ask: Ask) -> Ask:
    """Builds share parts: ask for each one once per run. A failed answer is asked again next time."""
    known: dict[int, dict] = {}

    def wrapped(ids: list[int]) -> dict[int, dict]:
        missing = [i for i in ids if i not in known]
        fresh = ask(missing) if missing else {}
        known.update({i: r for i, r in fresh.items() if r["status"] in GOOD})
        return {i: known.get(i) or fresh[i] for i in ids}
    return wrapped


def ask_here(parts: list[dict]) -> Ask:
    from scrapers.live import check_parts

    by_id = {p["id"]: p for p in parts}

    def ask(ids: list[int]) -> dict[int, dict]:
        items = [{"part_id": i, "source": by_id[i]["source"], "url": by_id[i]["url"]} for i in ids]
        return {r["part_id"]: r for r in check_parts(items, deadline=DEADLINE)}
    return remembering(ask)


def ask_render() -> Ask:
    base = (os.getenv("BUILDS_API_URL") or DEFAULT_API).rstrip("/")
    key = os.getenv("BUILDS_CHECK_KEY", "").strip()
    if not key:
        raise SystemExit("BUILDS_CHECK_KEY is not set, so the live check can't be asked for.")
    if not _wake(base):
        print("WARNING: the API didn't wake up; nothing can be checked live.")
        return lambda ids: _failed(ids, "the API didn't answer")
    return remembering(lambda ids: _ask_render(base, key, ids))


def _wake(base: str) -> bool:
    """The free server sleeps. Waking takes up to a minute and resets connections meanwhile."""
    for n in range(WAKE_TRIES):
        try:
            # Touches no database, so waking it costs no row reads.
            with urllib.request.urlopen(f"{base}/openapi.json", timeout=60) as resp:
                if resp.status == 200:
                    return True
        except OSError as e:                # URLError, a reset and a timeout are all OSErrors
            print(f"waking the API, try {n + 1}: {e}")
        if n < WAKE_TRIES - 1:
            time.sleep(RETRY_WAIT)
    return False


def _ask_render(base: str, key: str, ids: list[int]) -> dict[int, dict]:
    req = urllib.request.Request(
        f"{base}/api/internal/live-check", method="POST",
        data=json.dumps({"part_ids": ids, "deadline": DEADLINE}).encode(),
        headers={"Content-Type": "application/json", "X-Builds-Key": key})
    why = ""
    for n in range(CHECK_TRIES):
        try:
            with urllib.request.urlopen(req, timeout=DEADLINE + 45) as resp:
                got = {r["part_id"]: r for r in json.loads(resp.read())["results"]}
            return {**_failed(ids, "missing from the answer"), **{i: got[i] for i in ids if i in got}}
        except urllib.error.HTTPError as e:
            why = f"the API answered HTTP {e.code}"
            if e.code < 500:                # a wrong key or a missing endpoint won't fix itself
                break
        except (OSError, ValueError, KeyError, TypeError) as e:
            why = f"no answer from the API ({type(e).__name__})"
        if n < CHECK_TRIES - 1:
            time.sleep(RETRY_WAIT)          # safe to repeat: it only asks, and answers are cached
    print(f"WARNING: live check failed: {why}")
    return _failed(ids, why)
