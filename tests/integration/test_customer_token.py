"""
/findback with a customer's access token, against the shared users table: a live
token for an active account runs the pull as that account; an expired token, or a
disabled or closed account, can't.
"""
import asyncio
import uuid
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

import app.db as db
from app.api import findback as findback_module
from app.main import app
from app.models.prequal_result import PrequalResult
from tests.integration.conftest import TOKEN_HEADER, db_available, make_token, sign_in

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
        await conn.execute(text("DELETE FROM users WHERE email = :e"), {"e": address})

    _run(cleanup)


@pytest.fixture
def findback(monkeypatch):
    """POST /findback with a token; 700Credit and the save are faked. Returns (status, saved_kwargs)."""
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
            headers = {TOKEN_HEADER: token} if token else {}
            return client.post("/findback", json=payload, headers=headers).status_code, save.await_args

    return call


def test_live_token_runs_a_pull_as_that_customer(email, findback):
    token = _run(lambda c: sign_in(c, email))
    status, saved = findback(token)
    assert status == 200
    # The account's email comes from the account, never from the request body
    assert saved.kwargs["email"] == email and saved.kwargs["customer_email"] == email


def test_no_or_bad_token_is_refused(findback):
    assert findback(None)[0] == 401
    assert findback("not-a-token")[0] == 401


def test_expired_token_is_refused(email, findback):
    account_id = _run(lambda c: c.scalar(text("INSERT INTO users (email, first_name, last_name, last_login_at) "
                                              "VALUES (:e, '', '', NOW()) RETURNING id"), {"e": email}))
    assert findback(make_token(account_id, exp_in=-120))[0] == 401


@pytest.mark.parametrize(
    "spoil",
    [
        "UPDATE users SET status = 'disabled' WHERE email = :e",
        "DELETE FROM users WHERE email = :e",  # closed
    ],
)
def test_disabled_or_closed_account_is_refused_with_a_live_token(email, findback, spoil):
    token = _run(lambda c: sign_in(c, email))
    _run(lambda c: c.execute(text(spoil), {"e": email}))
    assert findback(token)[0] == 401
