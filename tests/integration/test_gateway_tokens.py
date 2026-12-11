"""
The customer check behind /findback with the gateway's access token (auth plan
step 3), against the real database; tokens signed with a local ES256 key.
"""
import asyncio
import json
import time
import uuid

import httpx
import jwt
import pytest
from atoloans_auth_client import TokenVerifier
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool
from starlette.requests import Request

import app.core.customer_session as customer_session
import app.db as db
from app.core.config import get_settings
from tests.integration.conftest import db_available

_REAL_TOKEN_VERIFIER = customer_session.token_verifier

pytestmark = pytest.mark.skipif(not db_available(), reason="local Postgres not reachable")

ISSUER = "https://auth.atoloans.test"
KEY = ec.generate_private_key(ec.SECP256R1())


def _transport(state):
    def handler(request):
        if state.get("down"):
            return httpx.Response(503)
        jwk = json.loads(jwt.algorithms.ECAlgorithm.to_jwk(KEY.public_key()))
        return httpx.Response(200, json={"keys": [{**jwk, "kid": "k1", "alg": "ES256", "use": "sig"}]})
    return httpx.MockTransport(handler)


def _token(sub, typ="customer", key=KEY):
    now = int(time.time())
    return jwt.encode({"iss": ISSUER, "aud": ["atoloans-api"], "sub": str(sub), "client_id": "customer-web", "iat": now,
                       "exp": now + 300, "jti": uuid.uuid4().hex, "typ": typ}, key, algorithm="ES256", headers={"kid": "k1"})


def _request(headers=None, cookie=None):
    raw = [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()]
    if cookie:
        raw.append((b"cookie", f"atoloan_customer_session={cookie}".encode()))
    return Request({"type": "http", "headers": raw, "method": "POST", "path": "/findback"})


def _run(coro):
    async def go():
        db._engine = create_async_engine(db.get_database_url(), poolclass=NullPool)
        try:
            return await coro
        finally:
            await db._engine.dispose()
            db._engine = None
    return asyncio.run(go())


@pytest.fixture
def state(monkeypatch):
    s = {}
    verifier = TokenVerifier(issuer=ISSUER, audience="atoloans-api", transport=_transport(s))
    monkeypatch.setattr(customer_session, "token_verifier", lambda: verifier)
    return s


@pytest.fixture
def account():
    email = f"bf-gw-{uuid.uuid4().hex[:10]}@example.com"

    async def create(conn):
        return await conn.scalar(text("INSERT INTO users (email, first_name, last_name, last_login_at) "
                                      "VALUES (:e, 'Gate', 'Way', NOW()) RETURNING id"), {"e": email})

    async def with_conn(fn):
        async with db.get_engine().begin() as conn:
            return await fn(conn)

    account_id = _run(with_conn(create))
    yield {"id": account_id, "email": email}
    _run(with_conn(lambda conn: conn.execute(text("DELETE FROM users WHERE email = :e"), {"e": email})))


def test_gateway_token_identifies_the_customer(state, account):
    customer = _run(customer_session.optional_customer(_request({"X-Auth-Request-Access-Token": _token(account["id"])})))
    assert customer["email"] == account["email"]


@pytest.mark.parametrize("make", [lambda a: _token(a["id"], typ="dealer"),
                                  lambda a: _token(a["id"], key=ec.generate_private_key(ec.SECP256R1())),
                                  lambda a: _token(999999999), lambda a: "junk"])
def test_bad_tokens_are_nobody(state, account, make):
    assert _run(customer_session.optional_customer(_request({"Authorization": f"Bearer {make(account)}"}))) is None


def test_jwks_down_is_503(state, account):
    state["down"] = True
    with pytest.raises(HTTPException) as exc:
        _run(customer_session.optional_customer(_request({"X-Auth-Request-Access-Token": _token(account["id"])})))
    assert exc.value.status_code == 503


def test_no_token_is_nobody_and_the_old_session_cookie_is_ignored(state, account):
    assert _run(customer_session.optional_customer(_request())) is None
    assert _run(customer_session.optional_customer(_request(cookie="a-session-from-before-the-gateway"))) is None


def test_no_issuer_configured_is_503(account, monkeypatch):
    monkeypatch.setattr(get_settings(), "auth_issuer", "")
    monkeypatch.setattr(customer_session, "_verifier", None)
    monkeypatch.setattr(customer_session, "token_verifier", _REAL_TOKEN_VERIFIER)
    with pytest.raises(HTTPException) as exc:
        _run(customer_session.optional_customer(_request({"X-Auth-Request-Access-Token": _token(account["id"])})))
    assert exc.value.status_code == 503
