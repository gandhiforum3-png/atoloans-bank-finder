"""
Resolve the customer session cookie that atoloan-backend issues at sign-in
(/auth/verify-code). Read-only here: sessions are created, refreshed and revoked
by atoloan-backend; this service only checks them against the shared
customer_sessions / users tables.
"""
import hashlib

from fastapi import Request
from sqlalchemy import text

from app.db import get_engine

CUSTOMER_COOKIE = "atoloan_customer_session"

# Must match atoloan-backend's app/services/customer_auth.PROFILE_COLUMNS
PROFILE_COLUMNS = ("email", "first_name", "last_name", "phone_number", "address", "city", "state", "zipcode")


def _token_hash(token: str) -> str:
    # Same hash atoloan-backend stores in customer_sessions.token_hash
    return hashlib.sha256(token.encode()).hexdigest()


async def optional_customer(request: Request) -> dict | None:
    """The signed-in customer's profile, or None (no cookie, unknown, revoked, expired or disabled)."""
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
