"""
/findback against the real database, with only 700Credit faked: a test lender
is matched, the best offer carries its term options, and the loan application
row is saved with that offer. Cleans up after itself.
"""
import asyncio
import uuid
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

import app.db as db
from app.api import findback as findback_module
from app.main import app
from app.models.prequal_result import PrequalResult
from tests.integration.conftest import db_available
from tests.tokens import dealer_headers

pytestmark = [
    pytest.mark.skipif(not db_available(), reason="local Postgres not reachable"),
    pytest.mark.real_applicant_limit,
    pytest.mark.real_pull_lock,
]

BANK = f"ZZ Findback Test CU {uuid.uuid4().hex[:6]}"
LAST_NAME = f"Tester{uuid.uuid4().hex[:6]}"


def _sql(statement, **params):
    async def run():
        engine = create_async_engine(db.get_database_url(), poolclass=NullPool)
        try:
            async with engine.begin() as conn:
                result = await conn.execute(text(statement), params)
                return result.mappings().all() if result.returns_rows else None
        finally:
            await engine.dispose()

    return asyncio.run(run())


@pytest.fixture
def lender():
    """A nationwide, approved test lender: one Used program, one tier, two terms."""
    bank_id = _sql(
        "INSERT INTO bank_info (name, approval_status, accept_out_region_loans) VALUES (:n, 'approved', true) RETURNING bank_id",
        n=BANK,
    )[0]["bank_id"]
    program = _sql(
        "INSERT INTO loan_program_items (bank_id, item_type, program_name, vehicle_type) "
        "VALUES (:b, 'program', 'Used Auto', 'Used') RETURNING loan_program_id", b=bank_id,
    )[0]["loan_program_id"]
    tier = _sql(
        "INSERT INTO loan_program_items (bank_id, item_type, parent_id, program_name, tier_name, min_credit_score, max_credit_score) "
        "VALUES (:b, 'tier', :p, 'Used Auto', 'A', 700, 850) RETURNING loan_program_id", b=bank_id, p=program,
    )[0]["loan_program_id"]
    for months, rate in ((60, "1.25%"), (72, "1.50%")):  # far below any real lender, so it ranks first
        _sql(
            "INSERT INTO loan_program_items (bank_id, item_type, parent_id, program_name, vehicle_type, tier_name, "
            "min_credit_score, max_credit_score, term_in_months, min_loan_amount, max_loan_amount, rate, rate_value) "
            "VALUES (:b, 'term', :t, 'Used Auto', 'Used', 'A', 700, 850, :m, 1000, 100000, :r, :rv)",
            b=bank_id, t=tier, m=months, r=rate, rv=float(rate.rstrip("%")),
        )
    yield bank_id
    _sql("DELETE FROM loan_applications WHERE last_name = :l", l=LAST_NAME)
    _sql("DELETE FROM users WHERE email = :e", e=f"{LAST_NAME.lower()}@example.com")
    _sql("DELETE FROM loan_program_items WHERE bank_id = :b", b=bank_id)
    _sql("DELETE FROM bank_info WHERE bank_id = :b", b=bank_id)


def test_dealer_pull_matches_lender_returns_terms_and_saves(lender, monkeypatch):
    class FakeCredit:
        def __init__(self, **_):
            pass

        def send_prequalify(self, **_):
            return PrequalResult(raw_xml="<x/>", result_code="0", score=750, monthly_debt=500.0)

    monkeypatch.setattr(findback_module, "SevenHundredCreditClient", FakeCredit)
    monkeypatch.setattr(findback_module, "_send_summary_email_task", lambda **_: None)
    monkeypatch.setattr(db, "_engine", create_async_engine(db.get_database_url(), poolclass=NullPool))

    payload = {
        "first_name": "Ada", "last_name": LAST_NAME, "email": f"{LAST_NAME.lower()}@example.com",
        "address": "1 Main St", "city": "San Francisco", "state": "CA", "zip_code": "94102", "consent": True,
        "answers": {"vehicle-price": "30000", "vehicle-type": "Used", "vehicle-mileage": "40000", "monthly-income": "6000"},
        "otherDownPayment": "5000",
    }
    # dealer-hub acting for a dealer whose bank network holds this lender
    monkeypatch.setattr(findback_module, "get_dealer_bank_ids", AsyncMock(return_value=[lender]))
    resp = TestClient(app).post("/findback", json=payload, headers=dealer_headers())

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["prequal"]["score"] == 750
    best = body["best_bank"]
    assert best["bank_id"] == lender and best["interest_rate"] == "1.25%" and best["tier_name"] == "A"
    assert {t["term_in_months"] for t in best["term_options"]} == {60, 72}
    assert lender in [b["bank_id"] for b in body["matched_banks"]]

    row = _sql(
        "SELECT bank_id, bank_name, interest_rate, credit_score, down_payment, dti_band, applied_for, prequal_bureau "
        "FROM loan_applications WHERE id = :i", i=body["application_id"],
    )[0]
    assert (row["bank_id"], row["bank_name"], row["interest_rate"]) == (lender, BANK, "1.25%")
    assert row["credit_score"] == 750 and float(row["down_payment"]) == 5000.0
    assert row["dti_band"] == "healthy"  # 500 / 6000 = 8%
    assert row["applied_for"]["loan_amount"] == 25000.0
    assert row["prequal_bureau"] == "TU"  # the default when none is chosen
