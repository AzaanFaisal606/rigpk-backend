"""
Router tests against a seeded tmp DB.

The repo had no TestClient at all, so every endpoint shipped untested — which
is how /api/parts could return HTTP 200 with an empty body on a misconfigured
deploy without anyone noticing.

Routes now take `db: Database = Depends(get_database)` (see `backend/deps.py`)
instead of building their own `Database` per request, so the fixture overrides
that dependency via `app.dependency_overrides` rather than monkeypatching a
`get_db` name inside each router module — the latter would silently stop
doing anything the moment the routers stopped calling `get_db` themselves.

The override hands out a `ThreadSafeDatabase` (the same wrapper production
uses), not a raw `Database`. That's not optional: FastAPI resolves each sync
`Depends()` callable via its own separate threadpool dispatch, independent of
the one used for the route handler body, so the thread that returns the
database is frequently not the thread that ends up calling methods on it —
confirmed by seeing this exact fixture crash with sqlite3's "created in a
thread can only be used in that same thread" on nothing more than a single
`/api/stats` call when it returned a raw `Database` built on the pytest
thread. `ThreadSafeDatabase` marshals every call onto its own dedicated owner
thread, so it tolerates being invoked from whichever worker thread FastAPI
picks — sequentially or, per test_connection_reuse.py's concurrency test,
from several threads firing requests at once.
"""
import pytest
from fastapi.testclient import TestClient

from db.database import Database
from backend.deps import ThreadSafeDatabase, get_database


@pytest.fixture(autouse=True)
def _reset_share_rate_limit():
    """
    `backend/routers/builds.py` keys its share-rate-limit bucket on client IP,
    and `TestClient` always presents the same IP ("testclient") — so without
    this, one test's requests count against the next test's budget. Real
    traffic doesn't have this problem (distinct IPs); this fixture just gives
    each test its own clean bucket, the same way a fresh dyno would start.
    """
    from backend.routers.builds import _RATE

    _RATE.clear()
    yield
    _RATE.clear()


@pytest.fixture
def seeded_db(tmp_path):
    db = Database(tmp_path / "api.db")
    db.upsert_products([
        {"name": f"Asus GeForce RTX 4060 {i}", "price_pkr": 80000 + i * 1000,
         "url": f"https://czone.com.pk/product/rtx-4060-{i}", "category": "gpu",
         "source": "czone", "scraped_at": "2026-08-14T00:00:00Z"}
        for i in range(30)
    ] + [
        {"name": f"AMD Ryzen 5 7600X {i}", "price_pkr": 60000 + i * 500,
         "url": f"https://czone.com.pk/product/r5-7600x-{i}", "category": "cpu",
         "source": "pakbyte", "scraped_at": "2026-08-14T00:00:00Z"}
        for i in range(10)
    ])
    db.close()
    yield tmp_path / "api.db"


@pytest.fixture
def client(seeded_db):
    import backend.main as main

    safe_db = ThreadSafeDatabase(seeded_db)
    main.app.dependency_overrides[get_database] = lambda: safe_db
    try:
        with TestClient(main.app) as c:
            yield c
    finally:
        main.app.dependency_overrides.pop(get_database, None)
        safe_db.close()


# ── /api/me fixtures (accounts) ─────────────────────────────────────────────
# A local Ed25519 key stands in for Better Auth's jwt plugin: its public half
# goes into the `jwks` table exactly as Better Auth writes it (no kid/alg in
# the JWK; kid is the row id), so backend/auth.py is exercised end to end
# without any network.

ME_ISSUER = "https://rigpk.test"
ME_AUDIENCE = "https://rigpk.test"
ME_KID = "test-kid-1"


def _b64url(raw: bytes) -> str:
    import base64

    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


@pytest.fixture
def me_keys():
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    private = Ed25519PrivateKey.generate()
    raw = private.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw
    )
    public_jwk = {"crv": "Ed25519", "x": _b64url(raw), "kty": "OKP"}
    return private, public_jwk


@pytest.fixture
def me_client(client, seeded_db, me_keys, monkeypatch):
    import json
    import sqlite3

    import backend.auth as auth

    monkeypatch.setenv("AUTH_ISSUER", ME_ISSUER)
    monkeypatch.setenv("AUTH_AUDIENCE", ME_AUDIENCE)
    _, public_jwk = me_keys
    conn = sqlite3.connect(seeded_db)
    conn.execute(
        'INSERT INTO "jwks" ("id", "publicKey", "privateKey", "createdAt", "expiresAt", "alg", "crv") '
        "VALUES (?, ?, ?, ?, NULL, 'EdDSA', 'Ed25519')",
        (ME_KID, json.dumps(public_jwk), '"ciphertext"', "2026-12-01T00:00:00.000Z"),
    )
    conn.commit()
    conn.close()
    auth._reset_key_cache()
    yield client
    auth._reset_key_cache()


@pytest.fixture
def make_token(me_keys):
    """make_token(sub="u1", **claim_overrides, headers=None, key=None, algorithm="EdDSA")."""
    import time

    import jwt

    private, _ = me_keys

    def _make(sub="user-a", *, headers=None, key=None, algorithm="EdDSA", **claims):
        now = int(time.time())
        payload = {
            "sub": sub, "iss": ME_ISSUER, "aud": ME_AUDIENCE,
            "iat": now, "exp": now + 900,
            "email": "x@example.com", "name": "X", "image": None,
        }
        payload.update(claims)
        hdrs = {"kid": ME_KID}
        if headers is not None:
            hdrs = headers
        return jwt.encode(payload, private if key is None else key, algorithm=algorithm, headers=hdrs)

    return _make



@pytest.fixture
def auth_header(make_token):
    def _h(sub="user-a"):
        return {"Authorization": f"Bearer {make_token(sub)}"}

    return _h


@pytest.fixture
def set_part(seeded_db):
    """set_part(part_id, **cols): set raw parts columns (is_active, last_seen_at, ...)."""
    import sqlite3

    def _set(part_id, **cols):
        conn = sqlite3.connect(seeded_db)
        sets = ", ".join(f"{k} = ?" for k in cols)
        conn.execute(f"UPDATE parts SET {sets} WHERE id = ?", (*cols.values(), part_id))
        conn.commit()
        conn.close()

    return _set


@pytest.fixture(autouse=True)
def _no_live_retailer_calls(monkeypatch):
    """
    /api/me saves schedule webx id resolution and /check calls the live core.
    Neither may reach a retailer from a test: both are stubbed here (resolve
    finds nothing, check_parts fails loudly) and the in-process limiter and
    cache start empty. test_me_check.py replaces them with recording stubs.
    """
    import backend.live_check as live_check

    def _no_check(items, deadline=10.0):
        raise AssertionError("check_parts called without a stub")

    monkeypatch.setattr(live_check, "check_parts", _no_check)
    monkeypatch.setattr(live_check, "resolve_webx_id", lambda source, url, deadline=10.0: None)
    import backend.routers.me as me

    live_check._reset_state()
    me._reset_run_cache()
    yield
    live_check._reset_state()
    me._reset_run_cache()
