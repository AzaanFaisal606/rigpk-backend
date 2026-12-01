"""
check_parts(): ask each part's retailer, right now, whether it is in stock and
what it costs. Nothing here touches the database: results go back to the
caller only and must never be written to `parts` / `price_log`.

    check_parts([{"part_id": 12, "source": "czone.com.pk", "url": "https://…"}, …])
    -> [{"part_id": 12, "status": "ok", "price_pkr": 19990, "in_stock": True,
         "checked_at": "2026-12-01T18:20:03+00:00", "detail": ""}, …]

Status:
    ok           the retailer answered. in_stock is True/False; price_pkr is an
                 int when in stock, None when out of stock or the price is
                 hidden / "call for price" (same rule as the scrapers)
    not_found    404/410, or the store no longer has a product at that URL
    blocked      403, 429, a Cloudflare challenge, or the host is cooling down
                 after one of those (no request sent)
    error        timeout, deadline, 5xx, unparseable reply, anything else
    unsupported  no live method for that source
price_pkr and in_stock are None for every status but ok.

Concurrency: one worker per retailer, so retailers are asked in parallel and
parts at the same retailer one after another, paced like the scrapers. czone
and junaid share the webx API host and its pacing. The whole call returns by
`deadline` seconds (plus a small grace); a part that hasn't been answered by
then is `error` "deadline", never a stall.
"""
from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import datetime, timezone
from typing import Callable, Iterable

from scrapers.live.fetch import LiveFetcher
from scrapers.live.fetch import LiveFetchError
from scrapers.live.sources import (Ctx, Item, Outcome, ShopifyLookup, WebxLookup, WebxSession,
                                   WooLookup, ZahPageLookup, clean_webx_id, error, interpret_czone,
                                   interpret_junaid, webx_path)
from scrapers.woo.stores import (AmdHouseScraper, RbtScraper, RedTechScraper, TechArcScraper,
                                 TechMatchedScraper)

DEFAULT_DEADLINE = 10.0
GRACE = 0.5                       # for a worker to hand back what it has after the deadline

STATUSES = ("ok", "not_found", "blocked", "error", "unsupported")

# run_all.py keys -> the `source` value stored in `parts`
SOURCE_ALIASES = {
    "amd": "amdhouse.pk", "rbt": "rbtechngames.com", "redtech": "redtech.pk",
    "tech": "techarc.pk", "techmatched": "techmatched.pk", "pakbyte": "pakbyte.pk",
    "zah": "zahcomputers.pk", "czone": "czone.com.pk", "junaid": "junaidtech.pk",
}


def normalize_source(source: str) -> str:
    s = (source or "").strip().lower()
    s = SOURCE_ALIASES.get(s, s)
    return s[4:] if s.startswith("www.") else s


class LiveChecker:
    """
    Holds the state that must outlive one call: the fetcher (per-host pacing
    and cooldowns) and the webx tokens / id cache. Use one per process; the
    module-level check_parts() does.
    """

    def __init__(self, fetcher: LiveFetcher | None = None, webx: WebxSession | None = None):
        self.fetcher = fetcher or LiveFetcher()
        self.webx = webx or WebxSession()
        self.lookups = {
            "amdhouse.pk": WooLookup(AmdHouseScraper),
            "rbtechngames.com": WooLookup(RbtScraper),
            "redtech.pk": WooLookup(RedTechScraper),
            "techarc.pk": WooLookup(TechArcScraper),
            "techmatched.pk": WooLookup(TechMatchedScraper),
            "pakbyte.pk": ShopifyLookup(),
            "zahcomputers.pk": ZahPageLookup(),
            "czone.com.pk": WebxLookup("www.czone.com.pk", interpret_czone, self.webx),
            "junaidtech.pk": WebxLookup("www.junaidtech.pk", interpret_junaid, self.webx),
        }

    def check_parts(self, items: Iterable[dict], deadline: float = DEFAULT_DEADLINE) -> list[dict]:
        clock: Callable[[], float] = self.fetcher.clock
        ctx = Ctx(self.fetcher, clock() + deadline)
        items = list(items)
        results: list[dict | None] = [None] * len(items)
        lock = threading.Lock()

        # Same URL twice in one build (2x RAM as two rows) is asked once.
        groups: dict[str, dict[str, list[int]]] = {}
        for i, raw in enumerate(items):
            source = normalize_source(str(raw.get("source") or ""))
            url = str(raw.get("url") or "").strip()
            if source not in self.lookups:
                results[i] = _result(raw.get("part_id"), Outcome("unsupported", detail=f"no live check for {source or 'empty source'}"))
            elif not url.startswith(("http://", "https://")):
                results[i] = _result(raw.get("part_id"), error("missing or relative url"))
            else:
                groups.setdefault(source, {}).setdefault(url, []).append(i)

        def emit_for(source: str):
            def emit(item: Item, outcome: Outcome) -> None:
                with lock:
                    for i in groups[source].get(item.url, []):
                        if results[i] is None:
                            results[i] = _result(items[i].get("part_id"), outcome)
            return emit

        def run(source: str) -> None:
            group = [Item(items[idxs[0]].get("part_id"), source, url, _webx_id(items, idxs))
                     for url, idxs in groups[source].items()]
            self.lookups[source].run(group, ctx, emit_for(source))

        if groups:
            pool = ThreadPoolExecutor(max_workers=len(groups), thread_name_prefix="live-check")
            futures = {pool.submit(run, s): s for s in groups}
            wait(futures, timeout=max(0.0, ctx.deadline - clock()) + GRACE)
            pool.shutdown(wait=False, cancel_futures=True)
            for fut, source in futures.items():
                crash = fut.exception() if fut.done() else None
                detail = (f"{type(crash).__name__}: {crash}" if crash
                          else "deadline: retailer did not answer in time")
                with lock:
                    for idxs in groups[source].values():
                        for i in idxs:
                            if results[i] is None:
                                results[i] = _result(items[i].get("part_id"), error(detail))
        return results  # type: ignore[return-value]

    def resolve_webx_id(self, source: str, url: str, deadline: float = DEFAULT_DEADLINE) -> int | None:
        """
        The webx product id behind a czone/junaid URL (GetURLType), or None:
        not a webx source, no product at that URL, or the API didn't answer.
        Never raises for a retailer problem. Costs a token (cached) + one call.
        """
        lookup = self.lookups.get(normalize_source(source))
        url = str(url or "").strip()
        if not isinstance(lookup, WebxLookup) or not url.startswith(("http://", "https://")):
            return None
        path = webx_path(url)
        if path == "/":
            return None
        pid = lookup.session.cached_id(lookup.domain, path)
        if pid is None:
            ctx = Ctx(self.fetcher, self.fetcher.clock() + deadline)
            try:
                pid, _ = lookup.resolve(path, ctx)
            except (LiveFetchError, ValueError):
                return None
        pid = clean_webx_id(pid)
        return int(pid) if pid else None


def _webx_id(items: list[dict], idxs: list[int]) -> str | None:
    """First usable `webx_id` among the rows that share one URL."""
    for i in idxs:
        pid = clean_webx_id(items[i].get("webx_id"))
        if pid:
            return pid
    return None


def _result(part_id, o: Outcome) -> dict:
    return {
        "part_id": part_id,
        "status": o.status,
        "price_pkr": o.price_pkr if o.status == "ok" else None,
        "in_stock": o.in_stock if o.status == "ok" else None,
        "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "detail": o.detail,
    }


_default: LiveChecker | None = None
_default_lock = threading.Lock()


def default_checker() -> LiveChecker:
    global _default
    with _default_lock:
        if _default is None:
            _default = LiveChecker()
        return _default


def resolve_webx_id(source: str, url: str, deadline: float = DEFAULT_DEADLINE) -> int | None:
    """LiveChecker.resolve_webx_id on the process-wide checker (shares its token/id caches)."""
    return default_checker().resolve_webx_id(source, url, deadline)


def check_parts(items: Iterable[dict], deadline: float = DEFAULT_DEADLINE) -> list[dict]:
    """
    Live price + stock for each {part_id, source, url[, webx_id]}, in input
    order. `webx_id` (czone/junaid product id) skips the GetURLType lookup. Never
    raises for a retailer problem; each part gets its own status. Blocks the
    calling thread for up to `deadline` (+0.5 s): call it from a worker thread
    (FastAPI: a plain `def` endpoint or run_in_threadpool).
    """
    return default_checker().check_parts(items, deadline)
