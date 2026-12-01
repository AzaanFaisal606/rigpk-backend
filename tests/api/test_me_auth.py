"""JWT verification for /api/me: only a Better Auth EdDSA token from our jwks table gets in."""
import json
import time


ME_KID = "test-kid-1"  # tests/api/conftest.py

URL = "/api/me/bookmarks/ids"


def _get(client, token):
    return client.get(URL, headers={"Authorization": f"Bearer {token}"})


def test_valid_token_is_accepted(me_client, make_token):
    r = _get(me_client, make_token())
    assert r.status_code == 200
    assert r.json() == {"ids": []}


def test_missing_header_is_401(me_client):
    r = me_client.get(URL)
    assert r.status_code == 401
    assert r.headers["Cache-Control"] == "private, no-store"


def test_non_bearer_header_is_401(me_client, make_token):
    r = me_client.get(URL, headers={"Authorization": f"Basic {make_token()}"})
    assert r.status_code == 401


def test_garbage_token_is_401(me_client):
    assert _get(me_client, "not.a.jwt").status_code == 401


def test_expired_token_is_401(me_client, make_token):
    now = int(time.time())
    assert _get(me_client, make_token(iat=now - 7200, exp=now - 3600)).status_code == 401


def test_wrong_issuer_is_401(me_client, make_token):
    assert _get(me_client, make_token(iss="https://evil.test")).status_code == 401


def test_wrong_audience_is_401(me_client, make_token):
    assert _get(me_client, make_token(aud="https://evil.test")).status_code == 401


def test_unknown_kid_is_401(me_client, make_token):
    assert _get(me_client, make_token(headers={"kid": "nope"})).status_code == 401


def test_missing_kid_is_401(me_client, make_token):
    assert _get(me_client, make_token(headers={})).status_code == 401


def test_alg_none_is_401(me_client, make_token):
    token = make_token(key="", algorithm="none", headers={"kid": ME_KID})
    assert _get(me_client, token).status_code == 401


def test_hs256_signed_with_public_key_is_401(me_client, make_token, me_keys):
    _, public_jwk = me_keys
    for secret in (json.dumps(public_jwk), public_jwk["x"]):
        token = make_token(key=secret, algorithm="HS256", headers={"kid": ME_KID})
        assert _get(me_client, token).status_code == 401


def test_token_signed_by_another_key_is_401(me_client, make_token):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    token = make_token(key=Ed25519PrivateKey.generate())
    assert _get(me_client, token).status_code == 401


def test_missing_sub_is_401(me_client, make_token):
    assert _get(me_client, make_token(sub="")).status_code == 401


def test_unset_issuer_env_fails_closed(me_client, make_token, monkeypatch):
    monkeypatch.delenv("AUTH_ISSUER")
    assert _get(me_client, make_token()).status_code == 401


def test_new_key_is_picked_up_on_unknown_kid(me_client, make_token, seeded_db, me_keys):
    """A rotated-in key works without a restart: an unknown kid reloads jwks (rate-limited)."""
    import sqlite3

    assert _get(me_client, make_token()).status_code == 200  # cache now loaded
    _, public_jwk = me_keys
    conn = sqlite3.connect(seeded_db)
    conn.execute(
        'INSERT INTO "jwks" ("id", "publicKey", "privateKey", "createdAt", "alg", "crv") '
        "VALUES ('kid-2', ?, 'x', '2026-12-01T00:00:00Z', 'EdDSA', 'Ed25519')",
        (json.dumps(public_jwk),),
    )
    conn.commit()
    conn.close()
    assert _get(me_client, make_token(headers={"kid": "kid-2"})).status_code == 200


def test_unknown_kid_reload_is_rate_limited(me_client, make_token, monkeypatch):
    import backend.auth as auth

    calls = []
    real = auth._load_keys

    def counting(db):
        calls.append(1)
        return real(db)

    monkeypatch.setattr(auth, "_load_keys", counting)
    auth._reset_key_cache()
    assert _get(me_client, make_token()).status_code == 200
    for _ in range(5):
        assert _get(me_client, make_token(headers={"kid": "nope"})).status_code == 401
    # initial load + at most one reload for the unknown kid
    assert len(calls) <= 2


def test_non_eddsa_jwks_row_is_ignored(me_client, make_token, seeded_db):
    import sqlite3

    conn = sqlite3.connect(seeded_db)
    conn.execute('UPDATE "jwks" SET "alg" = \'RS256\'')
    conn.commit()
    conn.close()
    import backend.auth as auth

    auth._reset_key_cache()
    assert _get(me_client, make_token()).status_code == 401
