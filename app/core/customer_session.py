"""
Who the signed-in customer is: their access token from atoloans-auth (Hydra), passed
by the gateway (oauth2-proxy) as X-Auth-Request-Access-Token, or sent as
Authorization: Bearer. Read-only here: accounts live in the shared users table, and
are re-read on every request, so a disabled or closed account is refused at once.
"""
import logging

from atoloans_auth_client import AuthError, AuthUnavailable, TokenVerifier
from fastapi import HTTPException, Request
from sqlalchemy import text

from app.core.config import get_settings
from app.db import get_engine

logger = logging.getLogger(__name__)
_verifier: TokenVerifier | None = None

# Must match atoloan-backend's app/services/customer_auth.PROFILE_COLUMNS
PROFILE_COLUMNS = ("email", "first_name", "last_name", "phone_number", "address", "city", "state", "zipcode")


def token_verifier() -> TokenVerifier:
    global _verifier
    if _verifier is None:
        settings = get_settings()
        if not settings.auth_issuer:
            logger.error("AUTH_ISSUER is not set: customer sign-in is unavailable")
            raise HTTPException(status_code=503, detail="sign-in check unavailable")
        _verifier = TokenVerifier(issuer=settings.auth_issuer, audience=settings.auth_audience,
                                  jwks_url=settings.auth_jwks_url or None)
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
    """The signed-in customer's profile, or None (no token, a bad one, or an
    account that is unknown, disabled or closed)."""
    # dealer-hub acting for a dealer (service_auth.py): never a customer, whatever else it carries
    if request.headers.get("x-dealer-access-token"):
        return None
    access_token = _gateway_token(request)
    if not access_token:
        return None
    try:
        principal = await token_verifier().verify(access_token)
    except AuthError as exc:
        logger.info("access token refused: %s", exc.reason)
        return None
    except AuthUnavailable as exc:
        raise HTTPException(status_code=503, detail="sign-in check unavailable") from exc
    return await _account(principal.sub) if principal.typ == "customer" else None
