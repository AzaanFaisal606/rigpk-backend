"""
HTTP for the live availability check: same identity as the batch scrapers,
different failure handling.

Why not BaseScraper.fetch(): it was built for a weekly batch run and its
choices are wrong for a request a user is waiting on.

  * Timeouts: CONNECT_TIMEOUT=45s, READ_DEADLINE=90s. Here a request gets a
    few seconds and never outlives the check's overall deadline.
  * Retries: 4 attempts, 2**n backoff on 5xx/timeouts and 8s..120s backoff on
    429 (Retry-After honoured up to 300s). Here: one attempt. A user can click
    again; a stalled build can't be un-stalled.
  * Breaker: 3 consecutive 403s or 2 failed 429 fetches mark the host blocked
    *for the life of the process*, and only reset_host_state() clears it. In a
    long-running API server that would switch a retailer off until the next
    deploy. Here a 403/429/challenge puts the host on a timed cooldown instead:
    checks during it answer `blocked` with no network I/O, then it clears.
  * Errors: fetch() wraps every HTTP failure in RuntimeError and drops the
    body, so a Cloudflare challenge can't be told from a dead URL without
    digging into __cause__. Here every response comes back classified.

What is kept: the exact User-Agent and default headers (BaseScraper.HEADERS:
never a browser UA, never Python-urllib), and per-host pacing of
REQUEST_DELAY x U(0.8, 1.6) with one request in flight per host. The state is
this module's own, not base_scraper's _host_state, so the API process's live
checks and a scrape running in the same process can't trip each other's
breaker. It is process-wide: every check in the process shares one pacing
budget per host.
"""
from __future__ import annotations

import gzip
import random
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from dataclasses import dataclass, field
from typing import Callable

from scrapers.base_scraper import BaseScraper

REQUEST_TIMEOUT = 6.0          # connect + each socket read, capped by the deadline
MIN_REQUEST_BUDGET = 0.75      # don't start a request with less time than this left
MAX_BODY_BYTES = 4_000_000     # a zah product page is ~0.3 MB; anything near this is wrong
COOLDOWN_403 = 300.0           # seconds a host stays `blocked` after a 403 / challenge
COOLDOWN_429 = 60.0            # default when a 429 has no usable Retry-After
COOLDOWN_CAP = 600.0

HEADERS = {**BaseScraper.HEADERS, "Accept-Encoding": "gzip"}


class LiveFetchError(Exception):
    """Anything that isn't an answer: timeout, 5xx, bad body. Status `error`."""


class DeadlineExceeded(LiveFetchError):
    """Not enough time left in the check to start (or finish) this request."""


class NotFound(LiveFetchError):
    """404 / 410: the retailer says the URL is gone. Status `not_found`."""


class Blocked(LiveFetchError):
    """403, 429, a Cloudflare challenge, or a host still cooling down. Status `blocked`."""


class Unauthorized(LiveFetchError):
    """401. Only the webx API uses it, to mean the bearer token expired."""


@dataclass
class Response:
    status: int
    headers: dict[str, str]     # lower-cased names
    body: str
    url: str                    # final URL after redirects


# transport(url, headers, timeout, read_deadline) -> (status, headers, body_bytes, final_url).
# Must return HTTP error statuses rather than raise; raises only for network
# failures (URLError, socket.timeout, TimeoutError). Tests swap it out.
Transport = Callable[[str, dict, float, float], "tuple[int, dict, bytes, str]"]


def urllib_transport(url: str, headers: dict, timeout: float, read_deadline: float):
    req = urllib.request.Request(url, headers=headers)
    try:
        resp = urllib.request.urlopen(req, timeout=timeout)
    except urllib.error.HTTPError as e:
        try:
            body = e.read(MAX_BODY_BYTES)
        except Exception:
            body = b""
        return e.code, {k.lower(): v for k, v in (e.headers or {}).items()}, body, url
    with resp:
        chunks, size = [], 0
        while chunk := resp.read(65536):
            chunks.append(chunk)
            size += len(chunk)
            if size > MAX_BODY_BYTES:
                raise LiveFetchError(f"body over {MAX_BODY_BYTES} bytes")
            if time.monotonic() > read_deadline:
                raise TimeoutError("read deadline")
        return resp.status, {k.lower(): v for k, v in resp.headers.items()}, b"".join(chunks), resp.geturl()


def request_url(url: str) -> str:
    """
    The URL as bytes urllib can send. Stored URLs can hold raw non-ASCII
    (czone's "ryzen™"); http.client refuses those. Existing %xx escapes are
    kept. Only the request is encoded: the stored URL is never rewritten.
    """
    return urllib.parse.quote(url, safe=":/?#[]@!$&'()*+,;=%~")


_CHALLENGE_MARKERS = (
    "<title>just a moment...</title>",
    "<title>attention required! | cloudflare</title>",
    "/cdn-cgi/challenge-platform/",
    "cf-error-details",
)


def looks_like_challenge(headers: dict, body: str) -> bool:
    if headers.get("cf-mitigated"):
        return True
    head = body[:20000].lower()
    return any(m in head for m in _CHALLENGE_MARKERS)


def _decode(body: bytes, headers: dict) -> str:
    enc = (headers.get("content-encoding") or "").lower()
    if enc == "gzip":
        body = gzip.decompress(body)
    elif enc == "deflate":
        body = zlib.decompress(body)
    return body.decode("utf-8", errors="ignore")


@dataclass
class _Host:
    lock: threading.Lock = field(default_factory=threading.Lock)
    last_request: float = 0.0
    cooldown_until: float = 0.0
    cooldown_reason: str = ""


class LiveFetcher:
    def __init__(
        self,
        transport: Transport = urllib_transport,
        request_delay: float = BaseScraper.REQUEST_DELAY,
        timeout: float = REQUEST_TIMEOUT,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        jitter: Callable[[float, float], float] = random.uniform,
    ):
        self.transport = transport
        self.request_delay = request_delay
        self.timeout = timeout
        self.clock = clock
        self.sleep = sleep
        self.jitter = jitter
        self._hosts: dict[str, _Host] = {}
        self._hosts_lock = threading.Lock()

    def _host(self, host: str) -> _Host:
        with self._hosts_lock:
            return self._hosts.setdefault(host, _Host())

    def cooldown_remaining(self, host: str) -> float:
        return max(0.0, self._host(host.lower()).cooldown_until - self.clock())

    def get(self, url: str, *, deadline: float, headers: dict | None = None) -> Response:
        """
        One paced GET. Returns a 2xx Response; raises NotFound, Blocked,
        Unauthorized, DeadlineExceeded or LiveFetchError for everything else.
        `deadline` is a clock() value.
        """
        target = request_url(url)
        host = urllib.parse.urlsplit(target).netloc.lower()
        st = self._host(host)
        self._check_cooldown(host, st)

        remaining = deadline - self.clock()
        if remaining < MIN_REQUEST_BUDGET or not st.lock.acquire(timeout=remaining):
            raise DeadlineExceeded(f"no time left to query {host}")
        try:
            self._check_cooldown(host, st)       # another thread may have tripped it while we queued
            wait = 0.0
            if st.last_request:
                gap = self.request_delay * self.jitter(0.8, 1.6)
                wait = max(0.0, st.last_request + gap - self.clock())
            if self.clock() + wait + MIN_REQUEST_BUDGET > deadline:
                raise DeadlineExceeded(f"pacing for {host} would pass the deadline")
            if wait:
                self.sleep(wait)
            st.last_request = self.clock()
            timeout = min(self.timeout, max(0.1, deadline - self.clock()))
            req_headers = {**HEADERS, **(headers or {})}
            try:
                status, resp_headers, raw, final = self.transport(
                    target, req_headers, timeout, time.monotonic() + timeout)
            except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError) as e:
                raise LiveFetchError(f"{host}: {type(e).__name__}: {getattr(e, 'reason', e)}") from e
        finally:
            st.lock.release()

        try:
            body = _decode(raw, resp_headers)
        except (OSError, zlib.error) as e:
            raise LiveFetchError(f"{host}: undecodable body: {e}") from e
        return self._classify(host, st, Response(status, resp_headers, body, final))

    def _check_cooldown(self, host: str, st: _Host) -> None:
        left = st.cooldown_until - self.clock()
        if left > 0:
            raise Blocked(f"{host} {st.cooldown_reason}; cooling down {left:.0f}s more")

    def _cool(self, st: _Host, seconds: float, reason: str) -> None:
        st.cooldown_until = self.clock() + min(seconds, COOLDOWN_CAP)
        st.cooldown_reason = reason

    def _classify(self, host: str, st: _Host, r: Response) -> Response:
        if r.status in (404, 410):
            raise NotFound(f"{host}: HTTP {r.status}")
        if r.status == 401:
            raise Unauthorized(f"{host}: HTTP 401")
        if r.status == 429:
            self._cool(st, _retry_after(r.headers) or COOLDOWN_429, "answered 429")
            raise Blocked(f"{host}: HTTP 429 (rate limited)")
        challenge = looks_like_challenge(r.headers, r.body)
        if r.status == 403 or (challenge and r.status in (200, 503)):
            what = "Cloudflare challenge" if challenge else "HTTP 403"
            self._cool(st, COOLDOWN_403, f"answered {what}")
            raise Blocked(f"{host}: {what} (HTTP {r.status})")
        if not 200 <= r.status < 300:
            raise LiveFetchError(f"{host}: HTTP {r.status}")
        return r


def _retry_after(headers: dict) -> float | None:
    raw = headers.get("retry-after")
    try:
        return float(raw) if raw else None
    except ValueError:
        return None
