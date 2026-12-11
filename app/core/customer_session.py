"""
Who the signed-in customer is: the gateway's access token (Hydra, via oauth2-proxy)
and/or the session cookie atoloan-backend issues at sign-in, per AUTH_MODE
(config.py). Read-only here: sessions and accounts live in the shared
customer_sessions / users tables.
"""
import hashlib
import logging

from atoloans_auth_client import AuthError, AuthUnavailable, TokenVerifier
from fastapi import HTTPException, Request
from sqlalchemy import text

from app.core.config import get_settings
from app.db import get_engine

logger = logging.getLogger(__name__)
_MODES = ("cookie", "both", "token")
_verifier: TokenVerifier | None = None

CUSTOMER_COOKIE = "atoloan_customer_session"

# Must match atoloan-backend's app/services/customer_auth.PROFILE_COLUMNS
PROFILE_COLUMNS = ("email", "first_name", "last_name", "phone_number", "address", "city", "state", "zipcode")


def _token_hash(token: str) -> str:
    # Same hash atoloan-backend stores in customer_sessions.token_hash
    return hashlib.sha256(token.encode()).hexdigest()


def token_verifier() -> TokenVerifier:
    global _verifier
    if _verifier is None:
        settings = get_settings()
        if not settings.auth_issuer:
            raise RuntimeError("AUTH_ISSUER must be set when AUTH_MODE is both or token")
        _verifier = TokenVerifier(issuer=settings.auth_issuer, audience=settings.auth_audience)
    return _verifier


def _gateway_token(request: Request) -> str | None:
    scheme, _, credentials = (request.headers.get("authorization") or "").partition(" ")
    if scheme.lower() == "bearer" and credentials.strip():
        return credentials.strip()
    return (request.headers.get("x-auth-request-access-token") or "").strip() or None


async def _account(account_id: str) -> dict | None:
    if not account_id.isdigit():
        return None
    async with get_engine().connect() as conn:
        row = (
            await conn.execute(
                text(f"SELECT {', '.join(PROFILE_COLUMNS)} FROM users "
                     "WHERE id = :i AND status = 'active' AND last_login_at IS NOT NULL"),
                {"i": int(account_id)},
            )
        ).mappings().first()
    return dict(row) if row else None


async def optional_customer(request: Request) -> dict | None:
    """The signed-in customer's profile, or None (no credentials, or unknown,
    revoked, expired or disabled). A bad gateway token is never rescued by a cookie."""
    mode = get_settings().auth_mode
    if mode not in _MODES:
        raise RuntimeError(f"AUTH_MODE must be one of {_MODES}")
    if mode in ("both", "token"):
        access_token = _gateway_token(request)
        if access_token:
            try:
                principal = await token_verifier().verify(access_token)
            except AuthError as exc:
                logger.info("gateway token refused: %s", exc.reason)
                return None
            except AuthUnavailable as exc:
                raise HTTPException(status_code=503, detail="sign-in check unavailable") from exc
            return await _account(principal.sub) if principal.typ == "customer" else None
    if mode == "token":
        return None
    token = request.cookies.get(CUSTOMER_COOKIE)
    if not token:
        return None
    async with get_engine().connect() as conn:
        row = (
            await conn.execute(
                text(f"""
                    SELECT {", ".join("u." + c for c in PROFILE_COLUMNS)}
                    FROM customer_sessions s JOIN users u ON u.email = s.email
                    WHERE s.token_hash = :h AND s.revoked_at IS NULL AND s.expires_at > NOW()
                      AND u.status = 'active'
                """),
                {"h": _token_hash(token)},
            )
        ).mappings().first()
    return dict(row) if row else None
