"""
Shared fixtures for integration tests: a real Postgres (the atoloan database,
with the schema atoloan-backend's scripts/run_migrations.py creates).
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

TEST_ISSUER = "https://auth.atoloans.test"
TOKEN_HEADER = "X-Auth-Request-Access-Token"  # what the gateway passes on
# Fixed, not random: pytest loads this file as `conftest` and tests import it as
# tests.integration.conftest, so it can exist twice; both must sign with one key.
_KEY = ec.derive_private_key(0x5EED_70_7E57, ec.SECP256R1())


def db_available() -> bool:
    """Postgres reachable and carrying atoloan-backend's schema."""
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine

    from app.db import get_database_url

    async def probe():
        engine = create_async_engine(get_database_url())
        try:
            async with engine.connect() as conn:
                return bool(await conn.scalar(text("SELECT to_regclass('public.loan_applications') IS NOT NULL")))
        except Exception:
            return False
        finally:
            await engine.dispose()

    return asyncio.run(probe())


def jwks_transport(state: dict | None = None) -> httpx.MockTransport:
    """state["down"] = True makes the issuer answer 503."""
    state = state if state is not None else {}

    def handler(request):
        if state.get("down"):
            return httpx.Response(503)
        jwk = json.loads(jwt.algorithms.ECAlgorithm.to_jwk(_KEY.public_key()))
        return httpx.Response(200, json={"keys": [{**jwk, "kid": "k1", "alg": "ES256", "use": "sig"}]})

    return httpx.MockTransport(handler)


def make_token(sub, typ="customer", aud=("atoloans-api",), key=None, exp_in=300) -> str:
    now = int(time.time())
    claims = {"iss": TEST_ISSUER, "aud": list(aud), "sub": str(sub), "client_id": "customer-web", "iat": now,
              "nbf": now, "exp": now + exp_in, "jti": uuid.uuid4().hex, "scp": ["openid", "email"], "typ": typ}
    return jwt.encode(claims, key or _KEY, algorithm="ES256", headers={"kid": "k1"})


@pytest.fixture(autouse=True)
def gateway(monkeypatch):
    """Customer tokens are checked against TEST_ISSUER, whose JWKS is faked."""
    import app.core.customer_session as customer_session
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "auth_issuer", TEST_ISSUER)
    verifier = TokenVerifier(issuer=TEST_ISSUER, audience="atoloans-api", transport=jwks_transport())
    monkeypatch.setattr(customer_session, "token_verifier", lambda: verifier)


async def sign_in(conn, email: str) -> str:
    """Sign a customer in the way atoloans-auth does (the users row, last_login_at)
    and return an access token for that account."""
    from sqlalchemy import text

    account_id = await conn.scalar(
        text("INSERT INTO users (email, first_name, last_name, last_login_at) VALUES (:e, '', '', NOW()) "
             "ON CONFLICT (email) DO UPDATE SET last_login_at = NOW() RETURNING id"),
        {"e": email},
    )
    return make_token(account_id)
