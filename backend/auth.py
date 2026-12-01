"""
JWT verification for /api/me.

The browser gets a short-lived JWT from Better Auth's jwt plugin (on Vercel)
and sends it as `Authorization: Bearer`. We verify it locally against the
public keys Better Auth stores in the `jwks` table in Turso. We do not fetch
/api/auth/jwks over HTTP: Vercel Bot Protection would challenge Render's
server-side request and fail every call.

Rules:
- Only EdDSA (Ed25519) is accepted, the jwt plugin's default. The algorithm
  list is fixed here, never taken from the token, so `alg: none` and
  HS256-with-the-public-key tokens fail.
- `kid` must name a key in `jwks`. Keys are cached in-process for 6 h; an
  unknown kid triggers at most one reload per 60 s (so a rotated-in key works
  without a restart, and junk kids can't make us hammer Turso).
- `iss` / `aud` must equal AUTH_ISSUER / AUTH_AUDIENCE (both are Better
  Auth's BETTER_AUTH_URL). If either env var is unset every token fails:
  fail closed.
- `exp` and a non-empty `sub` are required. `sub` is the Better Auth user id.

Any token problem is a 401. A database failure while loading keys is not a
token problem and propagates (503 on a timeout, see backend/main.py).
"""
from __future__ import annotations

import logging
import os
import threading
import time

import jwt
from fastapi import Depends, HTTPException, Request

from backend.deps import get_database
from db.database import Database

logger = logging.getLogger(__name__)

_ALGORITHMS = ["EdDSA"]
_KEY_TTL = 6 * 3600          # seconds a loaded key set is trusted
_MISS_RELOAD_INTERVAL = 60   # min seconds between reloads caused by an unknown kid
_LEEWAY = 30                 # seconds of clock skew allowed on exp/iat/nbf

_lock = threading.Lock()
_keys: dict[str, jwt.PyJWK] = {}
_loaded_at: float | None = None
_last_miss_reload: float | None = None


def _reset_key_cache() -> None:
    """Forget loaded keys (tests)."""
    global _keys, _loaded_at, _last_miss_reload
    with _lock:
        _keys = {}
        _loaded_at = None
        _last_miss_reload = None


def _load_keys(db: Database) -> dict[str, jwt.PyJWK]:
    keys: dict[str, jwt.PyJWK] = {}
    for row in db.get_jwks_public_keys():
        alg = row.get("alg") or "EdDSA"   # null on rows from older Better Auth = EdDSA
        jwk = dict(row["public_jwk"])
        if alg not in _ALGORITHMS or jwk.get("kty") != "OKP" or jwk.get("crv") != "Ed25519":
            continue
        jwk["kid"] = row["kid"]
        jwk["alg"] = alg
        try:
            keys[row["kid"]] = jwt.PyJWK(jwk)
        except jwt.PyJWTError as exc:
            logger.warning("skipping unusable jwks row %r: %s", row["kid"], exc)
    return keys


def _key_for(kid: str, db: Database) -> jwt.PyJWK | None:
    global _keys, _loaded_at, _last_miss_reload
    now = time.monotonic()
    with _lock:
        stale = _loaded_at is None or now - _loaded_at > _KEY_TTL
        key = None if stale else _keys.get(kid)
        if key is not None:
            return key
        if not stale:
            if _last_miss_reload is not None and now - _last_miss_reload < _MISS_RELOAD_INTERVAL:
                return None
            _last_miss_reload = now
    # DB I/O outside the lock; a concurrent duplicate reload is harmless.
    keys = _load_keys(db)
    with _lock:
        _keys = keys
        _loaded_at = time.monotonic()
    return keys.get(kid)


def _unauthorized() -> HTTPException:
    return HTTPException(
        status_code=401,
        detail="Not signed in",
        headers={"WWW-Authenticate": "Bearer"},
    )


def current_user_id(request: Request, db: Database = Depends(get_database)) -> str:
    """FastAPI dependency: the verified Better Auth user id, or 401."""
    header = request.headers.get("authorization", "")
    scheme, _, token = header.partition(" ")
    token = token.strip()
    if scheme.lower() != "bearer" or not token:
        raise _unauthorized()

    issuer = os.getenv("AUTH_ISSUER")
    audience = os.getenv("AUTH_AUDIENCE")
    if not issuer or not audience:
        logger.error("AUTH_ISSUER / AUTH_AUDIENCE not set; rejecting every /api/me token")
        raise _unauthorized()

    try:
        head = jwt.get_unverified_header(token)
    except jwt.PyJWTError:
        raise _unauthorized()
    kid = head.get("kid")
    if head.get("alg") not in _ALGORITHMS or not isinstance(kid, str) or not kid:
        raise _unauthorized()

    key = _key_for(kid, db)
    if key is None:
        raise _unauthorized()

    try:
        claims = jwt.decode(
            token,
            key.key,
            algorithms=_ALGORITHMS,
            audience=audience,
            issuer=issuer,
            leeway=_LEEWAY,
            options={"require": ["exp", "iss", "aud", "sub"]},
        )
    except jwt.PyJWTError:
        raise _unauthorized()

    sub = claims.get("sub")
    if not isinstance(sub, str) or not sub:
        raise _unauthorized()
    return sub
