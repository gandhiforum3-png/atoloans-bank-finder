"""
The customer session cookie atoloan-backend issues is honoured here, against the
shared customer_sessions / users tables: a live session can run /findback,
a revoked, expired or disabled one can't.
"""
import asyncio
import uuid
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

import app.db as db
from app.api import findback as findback_module
from app.core.customer_session import CUSTOMER_COOKIE
from app.main import app
from app.models.prequal_result import PrequalResult
from tests.integration.conftest import create_session, db_available

pytestmark = [pytest.mark.skipif(not db_available(), reason="local Postgres not reachable"), pytest.mark.anonymous_customer]


def _run(fn):
    async def wrapped():
        try:
            async with db.get_engine().begin() as conn:
                return await fn(conn)
        finally:
            await db.get_engine().dispose()
            db._engine = None

    db._engine = None
    return asyncio.run(wrapped())


@pytest.fixture
def email():
    address = f"session-{uuid.uuid4().hex[:10]}@example.com"
    yield address

    async def cleanup(conn):
        await conn.execute(text("DELETE FROM customer_sessions WHERE email = :e"), {"e": address})
        await conn.execute(text("DELETE FROM users WHERE email = :e"), {"e": address})

    _run(cleanup)


@pytest.fixture
def findback(monkeypatch):
    """POST /findback with a cookie; 700Credit and the save are faked. Returns (status, saved_kwargs)."""
    save = AsyncMock(return_value=1)

    class FakeCredit:
        def __init__(self, **_):
            pass

        def send_prequalify(self, **_):
            return PrequalResult(raw_xml="<x/>", result_code="0")

    monkeypatch.setattr(findback_module, "SevenHundredCreditClient", FakeCredit)
    monkeypatch.setattr(findback_module, "save_findback_result", save)
    payload = {"first_name": "Jane", "last_name": "Doe", "address": "1 Main St", "city": "SF",
               "state": "CA", "zip_code": "94102", "consent": True, "email": "typed@example.com"}

    def call(token):
        db._engine = None
        with TestClient(app) as client:
            if token:
                client.cookies.set(CUSTOMER_COOKIE, token)
            return client.post("/findback", json=payload).status_code, save.await_args

    return call


def test_live_session_runs_a_pull_as_that_customer(email, findback):
    token = _run(lambda c: create_session(c, email))
    status, saved = findback(token)
    assert status == 200
    # The account's email comes from the session, never from the request body
    assert saved.kwargs["email"] == email and saved.kwargs["customer_email"] == email


def test_no_or_unknown_cookie_is_refused(findback):
    assert findback(None)[0] == 401
    assert findback("not-a-session")[0] == 401


@pytest.mark.parametrize(
    "spoil",
    [
        "UPDATE customer_sessions SET revoked_at = NOW() WHERE email = :e",
        "UPDATE customer_sessions SET expires_at = NOW() - INTERVAL '1 minute' WHERE email = :e",
        "UPDATE users SET status = 'disabled' WHERE email = :e",
    ],
)
def test_revoked_expired_or_disabled_session_is_refused(email, findback, spoil):
    token = _run(lambda c: create_session(c, email))
    _run(lambda c: c.execute(text(spoil), {"e": email}))
    assert findback(token)[0] == 401
