"""
SR-1 against the real database: a signed-in account can run credit checks for
one person only — the one its first pull was for. 700Credit and SES are faked.
"""
import asyncio
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

import app.db as db
from app.api import findback as findback_module
from app.main import app
from app.models.prequal_result import PrequalResult
from tests.integration.conftest import create_session, db_available

pytestmark = [
    pytest.mark.skipif(not db_available(), reason="local Postgres not reachable"),
    pytest.mark.anonymous_customer,  # a real session cookie, checked against customer_sessions
    pytest.mark.real_applicant_limit,
    pytest.mark.real_pull_lock,
    pytest.mark.real_account_identity,
]

EMAIL = f"sr1-{uuid.uuid4().hex[:8]}@example.com"
OWNER = f"Owner{uuid.uuid4().hex[:6]}"
STRANGER = f"Stranger{uuid.uuid4().hex[:6]}"


def _sql(statement, **params):
    async def run():
        engine = create_async_engine(db.get_database_url(), poolclass=NullPool)
        try:
            async with engine.begin() as conn:
                if statement == "session":
                    return await create_session(conn, EMAIL)
                result = await conn.execute(text(statement), params)
                return result.mappings().all() if result.returns_rows else None
        finally:
            await engine.dispose()

    return asyncio.run(run())


@pytest.fixture
def browser(monkeypatch):
    class FakeCredit:
        def __init__(self, **_):
            pass

        def send_prequalify(self, **_):
            return PrequalResult(raw_xml="<x/>", result_code="0", score=720)

    monkeypatch.setattr(findback_module, "SevenHundredCreditClient", FakeCredit)
    monkeypatch.setattr(findback_module, "_send_summary_email_task", lambda **_: None)
    monkeypatch.setattr(db, "_engine", create_async_engine(db.get_database_url(), poolclass=NullPool))
    c = TestClient(app, headers={"Origin": "http://localhost:5173"})
    c.cookies.set("atoloan_customer_session", _sql("session"))
    yield c
    _sql("DELETE FROM loan_applications WHERE customer_email = :e", e=EMAIL)
    _sql("DELETE FROM customer_sessions WHERE email = :e", e=EMAIL)
    _sql("DELETE FROM users WHERE email = :e", e=EMAIL)


def _pull(c, last_name, first_name="Ada"):
    return c.post("/findback", json={
        "first_name": first_name, "last_name": last_name, "address": "1 Main St", "city": "San Francisco",
        "state": "CA", "zip_code": "94102", "consent": True,
    })


def test_account_is_locked_to_its_first_applicant(browser):
    assert _pull(browser, OWNER).status_code == 200
    assert _pull(browser, f"  {OWNER.upper()} ").status_code == 200  # same person, typed differently

    resp = _pull(browser, STRANGER)
    assert resp.status_code == 403

    names = [r["last_name"] for r in _sql("SELECT last_name FROM loan_applications WHERE customer_email = :e", e=EMAIL)]
    assert STRANGER not in names and len(names) == 2


def test_profile_edit_does_not_unlock(browser):
    assert _pull(browser, OWNER).status_code == 200
    _sql("UPDATE users SET first_name = 'Someone', last_name = :l WHERE email = :e", l=STRANGER, e=EMAIL)
    assert _pull(browser, STRANGER, first_name="Someone").status_code == 403


def test_profile_takes_the_locked_name(browser):
    _sql("UPDATE users SET first_name = 'Typed', last_name = 'Before' WHERE email = :e", e=EMAIL)
    assert _pull(browser, OWNER).status_code == 200
    row = _sql("SELECT first_name, last_name FROM users WHERE email = :e", e=EMAIL)[0]
    assert (row["first_name"], row["last_name"]) == ("Ada", OWNER)
