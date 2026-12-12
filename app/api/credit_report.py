"""
GET /applications/{id}/credit-report: a fresh signed link to the 700Credit
credit report iFrame for an application a dealer ran.

dealer-hub only, acting for a dealer: its service token (scope creditreports:read)
and the dealer's own token in X-Dealer-Access-Token, whose dealer_id is the only one
used. An application run by another dealer — or by a customer on the public site —
is a 404, the same as one that doesn't exist.

The report is fetched again from 700Credit by the stored Transid (no new bureau
inquiry), since the iFrame URL itself is never stored.
"""
import asyncio
import logging

from fastapi import APIRouter, HTTPException, Query, Request
from sqlalchemy import text

from app.core import service_auth
from app.core.config import get_settings
from app.db import get_engine
from app.integrations.seven_hundred import SevenHundredCreditClient
from app.services.credit_report import sign_report_link

logger = logging.getLogger(__name__)

router = APIRouter(tags=["credit-report"])

_NOT_FOUND = "no credit report for this application"


@router.get("/applications/{application_id}/credit-report")
async def credit_report_link(
    application_id: int,
    request: Request,
    dealer_id: str | None = Query(default=None, max_length=20),
) -> dict:
    dealer = await service_auth.dealer_call(request, "creditreports:read")
    # Optional, for callers that still send it: it must be the token's dealer
    if dealer_id and dealer_id != dealer.dealer_id:
        raise HTTPException(status_code=403, detail="dealer_id doesn't match the dealer's token")
    dealer_id = dealer.dealer_id

    try:
        async with get_engine().connect() as conn:
            row = (
                await conn.execute(
                    text("SELECT dealer_id, prequal_transid FROM loan_applications WHERE id = :id"),
                    {"id": application_id},
                )
            ).first()
    except Exception as exc:
        logger.exception("credit report lookup failed")
        raise HTTPException(status_code=503, detail="service temporarily unavailable") from exc

    if row is None or row.dealer_id != dealer_id or not row.prequal_transid:
        raise HTTPException(status_code=404, detail=_NOT_FOUND)

    s = get_settings()
    if not (s.sevencredit_account and s.sevencredit_password and s.sevencredit_client_id and s.sevencredit_client_secret):
        logger.error("credit report requested but SEVENCREDIT_* (incl. CLIENT_ID/SECRET) are not all set")
        raise HTTPException(status_code=503, detail="credit report viewing is not configured")
    client = SevenHundredCreditClient(
        account=s.sevencredit_account,
        password=s.sevencredit_password,
        environment=s.sevencredit_env,
        client_id=s.sevencredit_client_id,
        client_secret=s.sevencredit_client_secret,
    )

    try:
        report = await asyncio.to_thread(client.retrieve_report, row.prequal_transid)
    except Exception as exc:
        logger.exception("700Credit report retrieval failed application_id=%s", application_id)
        raise HTTPException(status_code=502, detail="700Credit is unavailable, try again") from exc

    if not report.iframe_url:
        # e.g. 1021 "Invalid or Expired TransId"; the code and message carry no applicant data
        logger.warning(
            "700Credit returned no report application_id=%s code=%s message=%s",
            application_id, report.result_code, report.result_description,
        )
        raise HTTPException(status_code=404, detail="700Credit no longer has a report for this application")

    try:
        link = await asyncio.to_thread(sign_report_link, client, report.iframe_url, dealer_id)
    except Exception as exc:
        logger.exception("signing the 700Credit report link failed application_id=%s", application_id)
        raise HTTPException(status_code=502, detail="700Credit is unavailable, try again") from exc

    # Who viewed whose credit report — ids only, no applicant data
    logger.info("credit report link issued application_id=%s dealer_id=%s", application_id, dealer_id)
    return link
