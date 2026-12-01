"""
Per-retailer live lookups. Each one takes the stored `url` of a part, asks
the retailer about that one product, and turns the answer into an Outcome
using the weekly scraper's own rules (its parse_item where it has one), so a
live answer and the next scrape agree on price and on what counts as "in
stock".

    source            method                                        requests per check
    5 Woo stores      Store API ?slug=a,b,c (batched, 10 per call)  1 per retailer
    pakbyte.pk        Shopify /products/<handle>.js                 1 per part
    zahcomputers.pk   product page HTML (Store API 403s)            1 per part
    czone, junaid     webx API: GetURLType -> GetProductDetail      1 per part (+1 the
                      bearer token from Web/GetWebInfo, cached      first time a URL is
                      until it expires (15 min)                     seen, +1 per token)

Details and measurements: docs/live-check.md.
"""
from __future__ import annotations

import base64
import html as _html
import json
import re
import threading
import time
import urllib.parse
from dataclasses import dataclass
from typing import Callable

from scrapers.czone.scraper import CzoneAllScraper
from scrapers.live.fetch import (Blocked, DeadlineExceeded, LiveFetchError, LiveFetcher,
                                 NotFound, Unauthorized)
from scrapers.pakbyte.scraper import PakByteScraper
from scrapers.woo.base import WooStoreScraper


@dataclass(frozen=True)
class Item:
    part_id: object
    source: str
    url: str
    webx_id: str | None = None   # czone/junaid product id, when the caller already knows it


@dataclass
class Outcome:
    status: str                  # ok | not_found | blocked | error | unsupported
    price_pkr: int | None = None
    in_stock: bool | None = None
    detail: str = ""


def ok(price: int | None, in_stock: bool, detail: str = "") -> Outcome:
    return Outcome("ok", price if in_stock else None, in_stock, detail)


def not_found(detail: str) -> Outcome:
    return Outcome("not_found", detail=detail)


def error(detail: str) -> Outcome:
    return Outcome("error", detail=detail)


Emit = Callable[[Item, Outcome], None]


@dataclass
class Ctx:
    fetcher: LiveFetcher
    deadline: float              # fetcher.clock() value


def _last_segment(url: str) -> str:
    path = urllib.parse.urlsplit(url).path.rstrip("/")
    return path.rsplit("/", 1)[-1]


def _json(body: str):
    # techarc prefixes replies with a UTF-8 BOM (see WooStoreScraper.scrape)
    return json.loads(body.lstrip("﻿"))


# ----------------------------------------------------------------------
# WooCommerce Store API: amd, rbt, redtech, tech, techmatched (zah parked)
# ----------------------------------------------------------------------

class WooLookup:
    """
    GET {BASE}/wp-json/wc/store/v1/products?slug=<s1>,<s2>,...

    The Store API takes a comma-separated slug list, so a build's parts at one
    store cost one request. The default page size is 10, so slugs go 10 per
    call and per_page is never sent (rbt's and redtech's robots.txt disallow
    `?per_page=` as the first parameter; slug-first would be fine, but there's
    no need). An unknown, unpublished or renamed slug is simply absent from
    the list: not_found.
    """

    BATCH = 10

    def __init__(self, scraper_cls: type[WooStoreScraper]):
        self.scraper = scraper_cls()

    def api_url(self, slugs: list[str]) -> str:
        # Slugs are compared decoded; WordPress re-encodes non-ASCII post_names
        # itself, so sending the stored %xx form would double-encode it.
        return (f"{self.scraper.BASE}/wp-json/wc/store/v1/products?"
                + urllib.parse.urlencode({"slug": ",".join(slugs)}))

    def run(self, items: list[Item], ctx: Ctx, emit: Emit) -> None:
        by_slug: dict[str, list[Item]] = {}
        for it in items:
            slug = urllib.parse.unquote(_last_segment(it.url)).lower()
            if not slug:
                emit(it, error("no product slug in url"))
                continue
            by_slug.setdefault(slug, []).append(it)

        slugs = list(by_slug)
        for i in range(0, len(slugs), self.BATCH):
            chunk = slugs[i:i + self.BATCH]
            try:
                body = ctx.fetcher.get(self.api_url(chunk), deadline=ctx.deadline).body
                products = _json(body)
                if not isinstance(products, list):
                    raise ValueError(f"expected a JSON list, got {type(products).__name__}")
            except LiveFetchError as e:
                for slug in chunk:
                    for it in by_slug[slug]:
                        emit(it, outcome_for(e))
                continue
            except ValueError as e:
                for slug in chunk:
                    for it in by_slug[slug]:
                        emit(it, error(f"bad Store API reply: {e}"))
                continue

            found = {urllib.parse.unquote(str(p.get("slug") or "")).lower(): p
                     for p in products if isinstance(p, dict)}
            for slug in chunk:
                product = found.get(slug)
                outcome = self.interpret(product) if product else not_found("slug not in the store")
                for it in by_slug[slug]:
                    emit(it, outcome)

    def interpret(self, product: dict) -> Outcome:
        row = self.scraper.parse_item(product)
        if row is not None:
            return ok(row["price_pkr"], True)
        if not product.get("is_in_stock"):
            return ok(None, False, "out of stock")
        prices = product.get("prices") or {}
        try:
            price = int(prices["price"]) // 10 ** int(prices.get("currency_minor_unit") or 0)
        except (KeyError, TypeError, ValueError):
            return error("unparseable price")
        if price <= 0:
            return ok(None, False, "call for price")
        return error("product has no name or permalink")


# ----------------------------------------------------------------------
# pakbyte.pk: Shopify
# ----------------------------------------------------------------------

class ShopifyLookup:
    """
    GET https://www.pakbyte.pk/products/<handle>.js

    `.js` (not `.json`) because only it carries per-variant `available`.
    Prices there are integer paisa. The answer is reshaped into the
    products.json item PakByteScraper.parse_item reads, so stock and price
    follow the scraper's rule: in stock = any variant available, price = the
    cheapest available variant. The stored path already has the handle
    percent-encoded the way the storefront links it, so it is reused as is.
    """

    BASE = "https://www.pakbyte.pk"

    def __init__(self):
        self.scraper = PakByteScraper()

    def run(self, items: list[Item], ctx: Ctx, emit: Emit) -> None:
        for it in items:
            emit(it, self.check(it, ctx))

    def check(self, it: Item, ctx: Ctx) -> Outcome:
        path = urllib.parse.urlsplit(it.url).path.rstrip("/")
        if "/products/" not in path:
            return error("not a /products/ url")
        try:
            r = ctx.fetcher.get(f"{self.BASE}{path}.js", deadline=ctx.deadline,
                                headers={"Accept": "application/json"})
            product = json.loads(r.body)
        except LiveFetchError as e:
            return outcome_for(e)
        except ValueError as e:
            return error(f"bad product JSON: {e}")
        return self.interpret(product)

    def interpret(self, product: dict) -> Outcome:
        variants = product.get("variants") or []
        if not variants:
            return error("product has no variants")
        item = {
            "handle": product.get("handle"),
            "title": product.get("title"),
            "images": [],
            "variants": [
                {"available": bool(v.get("available")),
                 "price": _paisa_to_str(v.get("price"))}
                for v in variants
            ],
        }
        row = self.scraper.parse_item(item)
        if row is not None:
            return ok(row["price_pkr"], True)
        if not any(v.get("available") for v in variants):
            return ok(None, False, "sold out")
        return ok(None, False, "call for price")


def _paisa_to_str(p) -> str | None:
    try:
        p = int(p)
    except (TypeError, ValueError):
        return None
    return f"{p // 100}.{p % 100:02d}"


# ----------------------------------------------------------------------
# zahcomputers.pk: product page HTML
# ----------------------------------------------------------------------

class ZahPageLookup:
    """
    GET the stored product URL (https://zahcomputers.pk/product/<slug>/).

    zah's Store API 403s us from everywhere since Oct 2026, so this is the only
    route. Read from the product block only (related-product cards on the page
    carry prices too):

      stock  <span class="ProductPage-module__…__stock" data-state="in|out">
             "In stock" / "Pre-order / Call"
      price  <span … id="pdpPriceDisplay">Rs 110,000</span>
             "Rs 0" = no price: the listing shows "Contact" and skips it

    JSON-LD `offers` is the fallback when those anchors are missing. It can't
    be the primary source: zah's JSON-LD says InStock for "Contact" items.
    """

    _STOCK_RE = re.compile(
        r'class="ProductPage-module__[^"]*__stock"[^>]*data-state="([a-z]+)"[^>]*>'
        r'(?:\s*<span[^>]*>\s*</span>)?\s*([^<]*?)\s*<')
    _PRICE_RE = re.compile(r'id="pdpPriceDisplay"[^>]*>([^<]*)<')
    _CANONICAL_RE = re.compile(r'<link[^>]+rel="canonical"[^>]+href="([^"]+)"')
    _LD_RE = re.compile(r'<script[^>]*application/ld\+json[^>]*>(.*?)</script>', re.S)

    def run(self, items: list[Item], ctx: Ctx, emit: Emit) -> None:
        for it in items:
            emit(it, self.check(it, ctx))

    def check(self, it: Item, ctx: Ctx) -> Outcome:
        if "/product/" not in urllib.parse.urlsplit(it.url).path:
            return error("not a /product/ url")
        try:
            r = ctx.fetcher.get(it.url, deadline=ctx.deadline)
        except LiveFetchError as e:
            return outcome_for(e)
        return self.interpret(r.body, it.url, r.url)

    def interpret(self, page: str, url: str, final_url: str | None = None) -> Outcome:
        canonical = self._CANONICAL_RE.search(page)
        stock = self._STOCK_RE.search(page)
        price_m = self._PRICE_RE.search(page)

        if stock and price_m:
            state, label = stock.group(1), _html.unescape(stock.group(2)).strip()
            price = _digits(price_m.group(1))
        else:
            offer = self._ld_offer(page)
            if offer is None:
                canon = canonical.group(1) if canonical else ""
                if final_url and _last_segment(final_url) != _last_segment(url):
                    return not_found(f"redirected to {final_url}")
                if canon and "/product/" not in canon:
                    return not_found(f"page is now {canon}")
                return error("no product block on the page")
            state = "in" if str(offer.get("availability", "")).endswith("/InStock") else "out"
            label = str(offer.get("availability", "")).rsplit("/", 1)[-1]
            price = _digits(str(offer.get("price", "")))

        moved = (f"redirected to {final_url}"
                 if final_url and _last_segment(final_url) != _last_segment(url) else "")
        if state != "in":
            return ok(None, False, ", ".join(filter(None, [label or "out of stock", moved])))
        if not price:
            return ok(None, False, ", ".join(filter(None, ["call for price", moved])))
        return ok(price, True, moved)

    def _ld_offer(self, page: str) -> dict | None:
        for m in self._LD_RE.finditer(page):
            try:
                doc = json.loads(m.group(1))
            except ValueError:
                continue
            nodes = doc.get("@graph", [doc]) if isinstance(doc, dict) else doc
            for node in nodes if isinstance(nodes, list) else []:
                t = node.get("@type") if isinstance(node, dict) else None
                if t == "Product" or (isinstance(t, list) and "Product" in t):
                    offers = node.get("offers")
                    if isinstance(offers, list):
                        offers = offers[0] if offers else None
                    if isinstance(offers, dict):
                        return offers
        return None


def _digits(text: str) -> int | None:
    text = text.split(".")[0] if re.fullmatch(r"\s*[\d,]+\.\d+\s*", text) else text
    d = re.sub(r"[^\d]", "", text)
    return int(d) if d else None


# ----------------------------------------------------------------------
# webx (czone, junaid): frontapi.mywebx.pk
# ----------------------------------------------------------------------

WEBX_API = "https://frontapi.mywebx.pk/api"
TOKEN_SLACK = 60.0               # refresh a token this long before it expires
TOKEN_FALLBACK_TTL = 600.0       # if a token's exp can't be read (webx issues 900s)
ID_CACHE_TTL = 24 * 3600.0
ID_CACHE_MAX = 4096


def _jwt_lifetime(token: str) -> float | None:
    """exp - iat of a JWT, in seconds. Measured against our own clock, so a
    skewed server clock can't make a fresh token look expired."""
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        claims = json.loads(base64.urlsafe_b64decode(payload))
        life = float(claims["exp"]) - float(claims["iat"])
        return life if life > 0 else None
    except Exception:
        return None


class WebxSession:
    """
    Per-store bearer tokens and URL -> productID ids, shared by every check in
    the process. Both webx stores answer on the same API host, so they share
    its pacing too.

    Token: GET /api/Web/GetWebInfo?Domain=<store host>&WebThemeID=0 — the call
    the storefront itself makes on load. Anonymous, ~17 KB, returns
    {tokens: {accessToken, refreshToken}}. The access token is a JWT scoped to
    the store (WebID claim) and lives 900 s (exp - iat). It is reused until
    TOKEN_SLACK before expiry; a 401 drops it and the call is retried once
    with a new one.

    ids: a product's id never changes for a URL, so a URL resolved once is
    remembered for ID_CACHE_TTL and later checks cost one request.
    """

    def __init__(self, wall_clock: Callable[[], float] = time.time):
        self.wall = wall_clock
        self._tokens: dict[str, tuple[str, float]] = {}
        self._ids: dict[tuple[str, str], tuple[str, float]] = {}
        self._lock = threading.Lock()
        self._token_locks: dict[str, threading.Lock] = {}

    def token(self, domain: str, ctx: Ctx, refresh: bool = False) -> str:
        with self._lock:
            lock = self._token_locks.setdefault(domain, threading.Lock())
        with lock:                                   # one GetWebInfo per store at a time
            cached = self._tokens.get(domain)
            if cached and not refresh and cached[1] - TOKEN_SLACK > self.wall():
                return cached[0]
            r = ctx.fetcher.get(
                f"{WEBX_API}/Web/GetWebInfo?" + urllib.parse.urlencode({"Domain": domain, "WebThemeID": "0"}),
                deadline=ctx.deadline, headers={"Accept": "application/json"})
            try:
                tok = json.loads(r.body)["tokens"]["accessToken"]
                if not tok:
                    raise KeyError("accessToken")
            except (ValueError, KeyError, TypeError) as e:
                raise LiveFetchError(f"no token in GetWebInfo for {domain}: {e}") from e
            self._tokens[domain] = (tok, self.wall() + (_jwt_lifetime(tok) or TOKEN_FALLBACK_TTL))
            return tok

    def drop_token(self, domain: str) -> None:
        self._tokens.pop(domain, None)

    def cached_id(self, domain: str, path: str) -> str | None:
        hit = self._ids.get((domain, path))
        if hit and hit[1] > self.wall():
            return hit[0]
        return None

    def remember_id(self, domain: str, path: str, pid: str) -> None:
        with self._lock:
            if len(self._ids) >= ID_CACHE_MAX:
                now = self.wall()
                for k in [k for k, v in self._ids.items() if v[1] <= now] or list(self._ids)[:ID_CACHE_MAX // 4]:
                    self._ids.pop(k, None)
            self._ids[(domain, path)] = (pid, self.wall() + ID_CACHE_TTL)


def webx_path(url: str) -> str:
    """
    The storefront path GetURLType expects, decoded. Stored junaid URLs carry a
    double slash (the scraper joins BASE + "/" + "/product/…"), czone ones can
    hold raw "™" or %xx: all of them reduce to one leading slash, decoded.
    """
    path = urllib.parse.unquote(urllib.parse.urlsplit(url).path)
    return "/" + path.lstrip("/")


class WebxLookup:
    """
    1. token (cached, see WebxSession)
    2. GET /api/Web/GetURLType?URL=<path>   -> {pageType: "product", itemID}
       (skipped when the id is cached)
    3. GET /api/Product/GetProductDetail?ProductID=<id>
       -> the same product object the listing API returns: productStock,
          productPrice, productURL, productName

    The detail endpoint is what the product page itself calls. Its row has the
    listing row's shape, so the scraper's parse rules apply unchanged.
    """

    def __init__(self, domain: str, interpret: Callable[[dict], Outcome], session: WebxSession):
        self.domain = domain
        self.interpret = interpret
        self.session = session

    def run(self, items: list[Item], ctx: Ctx, emit: Emit) -> None:
        for it in items:
            emit(it, self.check(it, ctx))

    def check(self, it: Item, ctx: Ctx) -> Outcome:
        path = webx_path(it.url)
        if path == "/":
            return error("no product path in url")
        try:
            pid = it.webx_id or self.session.cached_id(self.domain, path)
            if pid is None:
                pid, why = self.resolve(path, ctx)
                if pid is None:
                    return not_found(why)
            product = self._call(f"/Product/GetProductDetail?ProductID={urllib.parse.quote(pid)}", ctx)
        except LiveFetchError as e:
            return outcome_for(e)
        except ValueError as e:
            return error(f"bad webx reply: {e}")
        if not isinstance(product, dict) or not product.get("productID"):
            return not_found("webx has no product for this id")
        return self.interpret(product)

    def resolve(self, path: str, ctx: Ctx) -> tuple[str | None, str]:
        """GetURLType (following one redirect) -> (product id, "") or (None, why).
        A found id is remembered in the session. Raises LiveFetchError / ValueError."""
        data = self._call("/Web/GetURLType?" + urllib.parse.urlencode({"URL": path}), ctx)
        pid, why = _product_id(data)
        if pid is None and data and data.get("redirectURL"):
            target = webx_path(data["redirectURL"])
            data = self._call("/Web/GetURLType?" + urllib.parse.urlencode({"URL": target}), ctx)
            pid, why = _product_id(data)
        if pid is not None:
            self.session.remember_id(self.domain, path, pid)
        return pid, why

    def _call(self, endpoint: str, ctx: Ctx) -> dict | None:
        for attempt in (0, 1):
            token = self.session.token(self.domain, ctx, refresh=attempt == 1)
            try:
                r = ctx.fetcher.get(WEBX_API + endpoint, deadline=ctx.deadline, headers={
                    "Accept": "application/json",
                    "Authorization": f"Bearer {token}",
                    "Referer": f"https://{self.domain}/",
                })
            except Unauthorized:
                self.session.drop_token(self.domain)
                if attempt:
                    raise
                continue
            d = json.loads(r.body)
            if d.get("status") not in (None, "success"):
                raise ValueError(f"API status {d.get('status')!r}: {d.get('message')!r}")
            return d.get("data")
        raise LiveFetchError("unreachable")


def clean_webx_id(value) -> str | None:
    """A caller-supplied webx product id as the digit string the API takes, or None."""
    if isinstance(value, bool) or value is None:
        return None
    text = str(value).strip()
    return text if text.isdigit() and text.strip("0") else None


def _product_id(data: dict | None) -> tuple[str | None, str]:
    if not data or not data.get("pageType"):
        return None, "store has no page at this url"
    if data.get("pageType") != "product":
        return None, f"url is now a {data.get('pageType')} page"
    if str(data.get("isActive", "1")) == "0":
        return None, "product page is inactive"
    pid = str(data.get("itemID") or "")
    return (pid, "") if pid.isdigit() and pid != "0" else (None, "no product id for this url")


def _availability(product: dict) -> str:
    stock = product.get("productStock") or {}
    return stock.get("availability") or stock.get("stockStatus") or "unknown stock"


_czone = CzoneAllScraper()


def interpret_czone(product: dict) -> Outcome:
    """CzoneAllScraper.parse_item: instock and onorderonly are listed; isHidePrice -> None."""
    row = _czone.parse_item(product)
    stock = (product.get("productStock") or {}).get("stockStatus")
    if row is not None:
        notes = []
        if stock == "onorderonly":
            notes.append("on order only")
        if row["price_pkr"] is None:
            notes.append("price hidden" if str((product.get("productPrice") or {}).get("isHidePrice")) == "1"
                         else "no price")
        return Outcome("ok", row["price_pkr"], True, ", ".join(notes))
    if stock not in {"instock", "onorderonly"}:
        return ok(None, False, _availability(product))
    return error("product has no name or url")


def interpret_junaid(product: dict) -> Outcome:
    """
    JunaidTechScraper's rules (inline in _api_fetch; it has no parse_item):
    the listing is requested with stockStatus "1", so only `instock` rows are
    listed; price = price || salePrice || regularPrice. One addition: a price
    the store hides (isHidePrice = 1) is reported as None, as czone does. The
    junaid scraper ignores that flag; no junaid row had it set on 2026-12-01.
    """
    stock = (product.get("productStock") or {}).get("stockStatus")
    if stock != "instock":
        return ok(None, False, _availability(product))
    price_raw = product.get("productPrice") or {}
    price = None
    if isinstance(price_raw, dict):
        if str(price_raw.get("isHidePrice", "0")) == "1":
            return Outcome("ok", None, True, "price hidden")
        raw = price_raw.get("price") or price_raw.get("salePrice") or price_raw.get("regularPrice")
        try:
            price = int(float(raw)) if raw else None
        except (TypeError, ValueError):
            price = None
    elif isinstance(price_raw, (int, float)):
        price = int(price_raw)
    return Outcome("ok", price or None, True, "" if price else "no price")


# ----------------------------------------------------------------------

def outcome_for(exc: Exception) -> Outcome:
    if isinstance(exc, NotFound):
        return not_found(str(exc))
    if isinstance(exc, Blocked):
        return Outcome("blocked", detail=str(exc))
    if isinstance(exc, DeadlineExceeded):
        return error(f"deadline: {exc}")
    return error(str(exc))
