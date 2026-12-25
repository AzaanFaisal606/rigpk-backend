#!/usr/bin/env python3
"""
Refresh the site's caches of scraped data after a scrape writes the DB.

The frontend keeps scraped data until told otherwise, under two tags
(frontend/lib/catalog-cache.ts), each refreshed its own way:

- `catalog`, the stored pages (home, trends, part, model and budget pages, the
  sitemap): marked stale. Each page rebuilds once, on its next visit, and serves
  the old copy meanwhile: an instant page beats waiting for Render to wake, and
  each rebuild is an ISR write (Vercel Hobby allows 200k write units a month).
- `catalog-live`, the data behind pages rendered on every visit (market lists,
  prebuilts): deleted, so the next visit waits for fresh data. Marked stale, it
  would still be served once, delisted parts included.

It calls Vercel's REST API rather than a route on the site, because the site's
firewall challenges non-browser clients.

Run it after any scrape that wrote production data (scrape.yml and rerun.yml do
this themselves). After a local run, e.g. `python run_all.py zah`:

    python scripts/refresh_site_cache.py

`--tag agent-builds` marks only that tag stale (the curated builds feed, which
changes without a scrape) and leaves the two above alone.

Env: VERCEL_TOKEN (secret) and VERCEL_TEAM_ID, from .env or GitHub secrets.
VERCEL_PROJECT defaults to ppc-frontend. Both calls are always tried; exits 1
when either failed, so the workflow step can report it.
"""

import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

try:
    from dotenv import load_dotenv
    load_dotenv(override=False)
except Exception:
    pass

# Must match the tags in frontend/lib/catalog-cache.ts.
CATALOG_TAG = "catalog"
LIVE_TAG = "catalog-live"
BUILDS_TAG = "agent-builds"
DEFAULT_PROJECT = "ppc-frontend"
API_URL = "https://api.vercel.com/v1/edge-cache"
# (Vercel action, tag)
STEPS = (
    ("invalidate-by-tags", CATALOG_TAG),
    ("dangerously-delete-by-tags", LIVE_TAG),
)


def build_request(token: str, team_id: str, project: str,
                  action: str, tag: str) -> urllib.request.Request:
    qs = urllib.parse.urlencode({"projectIdOrName": project, "teamId": team_id})
    body = json.dumps({"tags": [tag], "target": "production"}).encode()
    return urllib.request.Request(
        f"{API_URL}/{action}?{qs}",
        data=body,
        method="POST",
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
    )


def refresh(token: str, team_id: str, project: str, action: str, tag: str,
            opener=urllib.request.urlopen) -> None:
    """Run one action on one tag; raises RuntimeError on any failure."""
    req = build_request(token, team_id, project, action, tag)
    try:
        with opener(req, timeout=30) as resp:
            if resp.status != 200:
                raise RuntimeError(f"Vercel returned HTTP {resp.status}")
    except urllib.error.HTTPError as e:
        # The body says why (bad token, wrong team); it carries no secrets.
        detail = e.read().decode(errors="replace")[:300]
        raise RuntimeError(f"Vercel returned HTTP {e.code}: {detail}") from e
    except urllib.error.URLError as e:
        raise RuntimeError(f"could not reach Vercel: {e.reason}") from e


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag", choices=(BUILDS_TAG,), help="refresh only this tag (default: all scraped data)")
    args = ap.parse_args(argv or [])
    steps = (("invalidate-by-tags", args.tag),) if args.tag else STEPS
    token = os.getenv("VERCEL_TOKEN", "").strip()
    team_id = os.getenv("VERCEL_TEAM_ID", "").strip()
    project = os.getenv("VERCEL_PROJECT", "").strip() or DEFAULT_PROJECT
    if not token or not team_id:
        print("ERROR: VERCEL_TOKEN and VERCEL_TEAM_ID must be set; "
              "the site keeps serving its old pages until this runs.")
        return 1
    failed = False
    for action, tag in steps:
        try:
            refresh(token, team_id, project, action, tag)
            print(f"{action} '{tag}' on {project}: done")
        except RuntimeError as e:
            failed = True
            print(f"ERROR: site cache refresh failed: {action} '{tag}': {e}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
