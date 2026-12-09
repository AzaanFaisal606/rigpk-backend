"""
Small list thumbnails (`thumb_sm_url`).

List views show images at 88px CSS at most, so about 180px wide covers 2x
screens. `thumbnail_url` stays the large image (the part popup uses it); this
module only finds a smaller variant the retailer already serves. It never
guesses a URL: a WordPress size has to be listed in a srcset, and a Shopify
size comes from the CDN's documented `width` parameter.

A result equal to the stored thumbnail is dropped (None): the frontend falls
back to `thumbnail_url`, so storing it twice saves nothing.
"""

import html as _html
import re
import urllib.parse
from typing import Optional

# 88px CSS at 2x, rounded up.
MIN_WIDTH = 180
# A stored thumbnail at most this wide is already a list-sized file.
SMALL_ENOUGH = 300

_IMG_RE = re.compile(r"<img\b[^>]*>", re.IGNORECASE)
# `(?<![-\w])`: the real srcset, not a lazy-loader's data-srcset.
_SRCSET_ATTR_RE = re.compile(r'(?<![-\w])srcset="([^"]+)"', re.IGNORECASE)
_SRC_ATTR_RE = re.compile(r'(?<![-\w])(?:src|data-src|data-large_image)="([^"]+)"', re.IGNORECASE)
_WP_SIZE_RE = re.compile(r"-\d+x\d+(?=\.\w+$)")
_WP_SIZE_CAPTURE_RE = re.compile(r"-(\d+)x\d+\.\w+$")


def _pick(srcset: Optional[str], min_width: int) -> tuple[int, str] | None:
    best: tuple[int, str] | None = None
    for part in (srcset or "").split(","):
        bits = part.strip().split()
        if len(bits) != 2 or not bits[1].endswith("w") or not bits[1][:-1].isdigit():
            continue
        width = int(bits[1][:-1])
        if width >= min_width and (best is None or width < best[0]):
            best = (width, bits[0])
    return best


def pick_srcset(srcset: Optional[str], min_width: int = MIN_WIDTH) -> Optional[str]:
    """The URL of the narrowest `NNNw` candidate at least `min_width` wide."""
    best = _pick(srcset, min_width)
    return best[1] if best else None


def small_variant(srcset: Optional[str], thumbnail: Optional[str]) -> Optional[str]:
    """
    pick_srcset(), or None when it is no smaller than `thumbnail`: the same
    URL, or not narrower than the thumbnail's own `-WxH` size (amdhouse and
    rbt store a 247x247 crop that the full image's srcset doesn't list).
    """
    m = _WP_SIZE_CAPTURE_RE.search(thumbnail or "")
    # Already a small WordPress size (amdhouse and rbt store a 247x247 crop):
    # any srcset entry is the full image's other sizes, no lighter.
    if m and int(m.group(1)) <= SMALL_ENOUGH:
        return None
    best = _pick(srcset, MIN_WIDTH)
    if not best or best[1] == thumbnail:
        return None
    if m and best[0] >= int(m.group(1)):
        return None
    return best[1]


def shopify_width(url: Optional[str], width: int = MIN_WIDTH) -> Optional[str]:
    """`url` with the Shopify CDN `width` parameter set, other params kept."""
    if not url:
        return None
    parts = urllib.parse.urlsplit(url)
    query = [(k, v) for k, v in urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
             if k != "width"]
    query.append(("width", str(width)))
    return urllib.parse.urlunsplit(parts._replace(query=urllib.parse.urlencode(query)))


def _same_image(url: str) -> str:
    """`url` without its WordPress `-WxH` size suffix."""
    return _WP_SIZE_RE.sub("", url)


def small_from_html(page: str, image_url: Optional[str]) -> Optional[str]:
    """
    The small variant of `image_url` from the srcset of the <img> on `page`
    that shows it (a product page's gallery image is its og:image, maybe in
    another WordPress size). None when that <img> has no srcset.
    """
    if not image_url:
        return None
    image_url = _html.unescape(image_url)
    want = _same_image(image_url)
    for tag in _IMG_RE.findall(page):
        m = _SRCSET_ATTR_RE.search(tag)
        if not m:
            continue
        srcset = _html.unescape(m.group(1))
        urls = {c.strip().split()[0] for c in srcset.split(",") if c.strip()}
        urls.update(_html.unescape(u) for u in _SRC_ATTR_RE.findall(tag))
        if any(_same_image(u) == want for u in urls):
            return small_variant(srcset, image_url)
    return None
