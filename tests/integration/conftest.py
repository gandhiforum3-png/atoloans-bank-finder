"""
Shared fixtures for integration tests: a real Postgres (the atoloan database,
with the schema atoloan-backend's scripts/run_migrations.py creates).
"""
import asyncio
import hashlib
import secrets

import pytest  # noqa: F401


def db_available() -> bool:
    """Postgres reachable and carrying atoloan-backend's schema."""
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine

    from app.db import get_database_url

    async def probe():
        engine = create_async_engine(get_database_url())
        try:
            async with engine.connect() as conn:
                return bool(await conn.scalar(text("SELECT to_regclass('public.customer_sessions') IS NOT NULL")))
        except Exception:
            return False
        finally:
            await engine.dispose()

    return asyncio.run(probe())


async def create_session(conn, email: str) -> str:
    """Sign a customer in the way atoloan-backend's /auth/verify-code does (users row +
    customer_sessions row holding the token's SHA-256) and return the cookie value."""
    from sqlalchemy import text

    await conn.execute(
        text("INSERT INTO users (email, first_name, last_name, last_login_at) VALUES (:e, '', '', NOW()) "
             "ON CONFLICT (email) DO UPDATE SET last_login_at = NOW()"),
        {"e": email},
    )
    token = secrets.token_urlsafe(32)
    await conn.execute(
        text("INSERT INTO customer_sessions (token_hash, email, expires_at) VALUES (:h, :e, NOW() + INTERVAL '12 hours')"),
        {"h": hashlib.sha256(token.encode()).hexdigest(), "e": email},
    )
    return token
