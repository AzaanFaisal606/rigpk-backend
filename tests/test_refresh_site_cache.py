"""scripts/refresh_site_cache.py: the request it sends and how it fails.

No network: every call goes through a fake opener.
"""

import io
import json
from email.message import Message
import urllib.error
import urllib.parse
from pathlib import Path

import pytest

from scripts import refresh_site_cache as rsc


class _Resp:
    def __init__(self, status: int):
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _opener(status=200, raises=None, seen=None):
    def opener(req, timeout):
        if seen is not None:
            seen.append(req)
        if raises is not None:
            raise raises
        return _Resp(status)
    return opener


def test_request_targets_production_catalog_tag():
    seen = []
    rsc.refresh("tok", "team_x", "ppc-frontend", "invalidate-by-tags", "catalog", opener=_opener(seen=seen))
    (req,) = seen
    url = urllib.parse.urlparse(req.full_url)
    assert url.netloc == "api.vercel.com"
    assert url.path == "/v1/edge-cache/invalidate-by-tags"
    assert urllib.parse.parse_qs(url.query) == {
        "projectIdOrName": ["ppc-frontend"], "teamId": ["team_x"]}
    assert req.get_method() == "POST"
    assert req.get_header("Authorization") == "Bearer tok"
    assert json.loads(req.data) == {"tags": ["catalog"], "target": "production"}


def test_tags_match_frontend_constants():
    ts = Path(__file__).resolve().parents[1] / "frontend" / "lib" / "catalog-cache.ts"
    if not ts.exists():  # frontend is a separate repo; absent in a backend-only checkout
        pytest.skip("frontend checkout not present")
    assert f'export const CATALOG_TAG = "{rsc.CATALOG_TAG}";' in ts.read_text()
    assert f'export const LIVE_TAG = "{rsc.LIVE_TAG}";' in ts.read_text()


def test_non_200_raises():
    with pytest.raises(RuntimeError, match="HTTP 202"):
        rsc.refresh("tok", "team_x", "ppc-frontend", "invalidate-by-tags", "catalog", opener=_opener(status=202))


def test_http_error_carries_reason():
    err = urllib.error.HTTPError("u", 403, "Forbidden", Message(), io.BytesIO(b'{"error":"bad token"}'))
    with pytest.raises(RuntimeError, match="403.*bad token"):
        rsc.refresh("tok", "team_x", "ppc-frontend", "invalidate-by-tags", "catalog", opener=_opener(raises=err))


def test_network_error_raises():
    with pytest.raises(RuntimeError, match="could not reach"):
        rsc.refresh("tok", "team_x", "ppc-frontend", "invalidate-by-tags", "catalog", opener=_opener(raises=urllib.error.URLError("down")))


def test_main_fails_without_credentials(monkeypatch, capsys):
    monkeypatch.delenv("VERCEL_TOKEN", raising=False)
    monkeypatch.delenv("VERCEL_TEAM_ID", raising=False)
    assert rsc.main() == 1
    assert "VERCEL_TOKEN" in capsys.readouterr().out


@pytest.mark.parametrize("broken", [(), ("catalog",), ("catalog-live",), ("catalog", "catalog-live")])
def test_main_tries_both_and_names_what_failed(monkeypatch, capsys, broken):
    monkeypatch.setenv("VERCEL_TOKEN", "tok")
    monkeypatch.setenv("VERCEL_TEAM_ID", "team_x")
    calls = []

    def fake(token, team_id, project, action, tag):
        calls.append((action, tag))
        if tag in broken:
            raise RuntimeError("Vercel returned HTTP 500")
    monkeypatch.setattr(rsc, "refresh", fake)
    assert rsc.main() == (1 if broken else 0)
    assert calls == [("invalidate-by-tags", "catalog"), ("dangerously-delete-by-tags", "catalog-live")]
    errors = [line for line in capsys.readouterr().out.splitlines() if line.startswith("ERROR")]
    assert len(errors) == len(broken)
    assert all(f"'{tag}'" in line for tag, line in zip(broken, errors))


def test_a_named_tag_is_the_only_one_refreshed(monkeypatch):
    monkeypatch.setenv("VERCEL_TOKEN", "tok")
    monkeypatch.setenv("VERCEL_TEAM_ID", "team_x")
    calls = []
    monkeypatch.setattr(rsc, "refresh", lambda token, team, project, action, tag: calls.append((action, tag)))
    assert rsc.main(["--tag", "agent-builds"]) == 0
    assert calls == [("invalidate-by-tags", "agent-builds")]
