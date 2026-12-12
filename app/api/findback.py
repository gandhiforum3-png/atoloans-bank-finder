"""
POST /findback: 700Credit soft-pull pre-qualification, bank matching, and saving
the loan application. Moved from atoloan-backend; request and response are unchanged.
"""
import asyncio
import logging
from contextlib import asynccontextmanager
from datetime import datetime, timezone

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from sqlalchemy import text

from app.core import service_auth
from app.core.config import get_settings
from app.core.customer_session import optional_customer
from app.core.security import client_ip as _client_ip
from app.db import get_engine
from app.integrations.dealer_hub import get_dealer_bank_ids
from app.integrations.seven_hundred import SevenHundredCreditClient
from app.services.application_email import send_application_summary_email
from app.services.applied_for import build_applied_for, dti_band
from app.services.bank_finder import find_matching_banks, get_term_options_for_offer
from app.services.credit_report import sign_report_link
from app.services.loan_applications import save_findback_result

logger = logging.getLogger(__name__)

router = APIRouter(tags=["findback"])

_BUREAUS = {"TU", "XPN", "EFX"}
DEALER_TOKEN_HEADER = "x-dealer-access-token"
_MAX_PULLS_PER_APPLICANT_PER_DAY = 3
_MAX_PULLS_PER_ACCOUNT_PER_DAY = 3
_MAX_PULLS_PER_DEALER_PER_DAY = 200


@router.post("/findback")
async def findback(
    request: Request,
    background_tasks: BackgroundTasks,
    customer: dict | None = Depends(optional_customer),
) -> dict:
    return await _findback(request, background_tasks, customer)


@asynccontextmanager
async def one_pull_at_a_time(keys: list[str]):
    """Hold advisory locks (applicant, and the account for customer pulls) for
    the whole pull, so the daily-cap checks and the saved row can't be raced by
    parallel requests. A second pull is refused at once rather than queued, so
    a burst can't tie up the connection pool.

    No per-dealer lock — it would serialize a whole dealership, and the 200/day
    dealer cap can only overshoot by the dealer's own concurrency. Count dealer
    pulls atomically (one SQL statement) if any dealer goes over the cap."""
    async with get_engine().connect() as conn, conn.begin():
        for key in keys:
            locked = await conn.scalar(text("SELECT pg_try_advisory_xact_lock(hashtext(:key))"), {"key": key})
            if not locked:
                raise HTTPException(
                    status_code=429, detail="a credit check for this applicant is already running — wait for it to finish"
                )
        yield


async def _findback(
    request: Request, background_tasks: BackgroundTasks, customer: dict | None
) -> dict:
    """
    Submit a pre-qualification request to 700Credit then run the bank finder
    to return the best rate offer alongside the credit result.

    Callers: dealer-hub acting for a dealer (its service token, scope softpull:run,
    plus the dealer's own token in X-Dealer-Access-Token), or a signed-in customer.
    Never anonymous, never both. A customer's email always comes from their token's
    account; a dealer pull's dealer_id only from the dealer's token.

    The bank finder step is best-effort: if parameters are missing or the DB
    is unavailable the endpoint still returns the 700Credit result.
    """
    dealer = None
    if request.headers.get(DEALER_TOKEN_HEADER):
        dealer = await service_auth.dealer_call(request, "softpull:run")
    elif customer is None:
        raise HTTPException(status_code=401, detail="sign in required")
    service_caller = dealer is not None
    customer_email = None if service_caller else customer["email"]

    payload = await request.json()
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="invalid request body")

    original_payload = dict(payload) if isinstance(payload, dict) else {}

    # Support nested contactInfo shape sent by the frontend
    if isinstance(payload, dict) and isinstance(payload.get("contactInfo"), dict):
        contact = payload["contactInfo"]
        payload = {
            "first_name": contact.get("firstName"),
            "last_name": contact.get("lastName"),
            "email": contact.get("email"),
            "phone_number": contact.get("phone"),
            "address": contact.get("address"),
            "city": contact.get("city"),
            "state": contact.get("state"),
            "zip_code": contact.get("zip"),
            "bureau": payload.get("bureau"),
            "ssn": payload.get("ssn"),
            "app_modified": payload.get("app_modified"),
        }

    if customer_email:
        payload["email"] = customer_email

    required = ["first_name", "last_name", "address", "city", "state", "zip_code", "email"]
    missing = [k for k in required if not payload.get(k)]
    if missing:
        raise HTTPException(
            status_code=400,
            detail=f"missing required fields: {', '.join(missing)}",
        )

    bureau = payload.get("bureau") or "TU"
    if bureau not in _BUREAUS:
        raise HTTPException(status_code=400, detail="bureau must be one of TU, XPN, EFX")

    # FCRA: no pull without the consumer's authorization
    if original_payload.get("consent") is not True:
        raise HTTPException(status_code=400, detail="the applicant's consent to a soft credit check is required")

    # dealer_id only from the dealer's own signed token: a customer can't attribute a
    # pull to a dealer, and dealer-hub can't attribute one to another dealer
    dealer_id = dealer.dealer_id if dealer else None
    if dealer and original_payload.get("dealer_id") not in (None, "", dealer_id):
        raise HTTPException(status_code=403, detail="dealer_id doesn't match the dealer's token")
    client_ip = _client_ip(request)

    keys = [f"credit-pull-applicant:{payload['first_name']}|{payload['last_name']}|{payload['zip_code']}".lower()]
    if customer_email:
        keys.append(f"credit-pull:{customer_email}")
    async with one_pull_at_a_time(keys):
        return await _pull(
            payload, original_payload, bureau, service_caller,
            customer_email, dealer_id, client_ip, background_tasks,
        )


async def _pull(
    payload: dict,
    original_payload: dict,
    bureau: str,
    service_caller: bool,
    customer_email: str | None,
    dealer_id: str | None,
    client_ip: str | None,
    background_tasks: BackgroundTasks,
) -> dict:
    """Limits, the paid 700Credit pull, bank match and save — under the pull locks."""
    first_customer_pull = False
    if customer_email:
        # Not a daily cap, so SKIP_PULL_LIMITS doesn't lift it
        first_customer_pull = bool(await _enforce_account_identity(customer_email, payload))
    if _pull_limits_skipped():
        logger.warning("SKIP_PULL_LIMITS is on — daily credit-pull caps not enforced")
    else:
        await _enforce_applicant_limit(payload)
        if customer_email:
            await _enforce_account_limit(customer_email)
        if dealer_id:
            await _enforce_dealer_limit(dealer_id)

    try:
        s = get_settings()
        if not s.sevencredit_account or not s.sevencredit_password:
            raise ValueError("SEVENCREDIT_ACCOUNT and SEVENCREDIT_PASSWORD are required")
        client = SevenHundredCreditClient(
            account=s.sevencredit_account,
            password=s.sevencredit_password,
            environment=s.sevencredit_env,
            client_id=s.sevencredit_client_id or None,
            client_secret=s.sevencredit_client_secret or None,
        )
        # requests is blocking — off the event loop so a slow 700Credit can't stall every route
        result = await asyncio.to_thread(
            client.send_prequalify,
            first_name=payload["first_name"],
            last_name=payload["last_name"],
            address=payload["address"],
            city=payload["city"],
            state=payload["state"],
            zip_code=payload["zip_code"],
            bureau=bureau,
            ssn=payload.get("ssn"),
            app_modified=bool(payload.get("app_modified", False)),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("findback request failed")
        raise HTTPException(status_code=502, detail="findback request failed") from exc
    result.bureau = bureau

    # Only the summary goes back, and only to dealer-hub (the dealer certified
    # consent in an authenticated session). A signed-in customer only gets the
    # offer — returning the score would let an account holder look up a
    # stranger's credit with just a name + address. raw_xml and token never leave the server,
    # and the report iFrame only goes to dealer-hub, as a short-lived signed link.
    response: dict = {"prequal": result.public_dict()} if service_caller else {}
    if service_caller and result.iframe_url:
        try:
            response["credit_report"] = await asyncio.to_thread(
                sign_report_link, client, result.iframe_url, dealer_id
            )
        except Exception:
            # Best-effort: dealer-hub can still get one via GET /applications/{id}/credit-report
            logger.warning("Signing the 700Credit report link failed", exc_info=True)
    logger.info("findback 700Credit response received")

    # --- Bank Finder (best-effort, does not fail the request if unavailable) ---
    down_payment = _resolve_down_payment(original_payload)
    vehicle_price = _resolve_vehicle_price(original_payload)
    vehicle_type = _resolve_vehicle_type(original_payload)
    vehicle_mileage = _resolve_vehicle_mileage(original_payload)
    # No score from 700Credit (thin file, decline) = no match, rather than a guessed tier
    credit_score = result.score
    zipcode = payload.get("zip_code")

    # loan_amount is what actually gets financed — vehicle price minus down
    # payment — NOT the down payment itself. Loan program tiers (min/max
    # loan amount) are matched against this, not against down_payment.
    loan_amount = None
    if vehicle_price and vehicle_price > (down_payment or 0):
        loan_amount = vehicle_price - (down_payment or 0)

    # DTI ratio (existing monthly debt / monthly income, as a percentage) —
    # optional. Only computable when 700Credit returned trade line data
    # (result.monthly_debt) and the applicant provided monthly income.
    monthly_income = _resolve_monthly_income(original_payload)
    dti_ratio = None
    if result.monthly_debt is not None and monthly_income:
        dti_ratio = (result.monthly_debt / monthly_income) * 100

    # LTV ratio (loan_amount / vehicle_price, as a percentage) — used to apply
    # bank "ltv_threshold" rate adjustments. Only computable when we have
    # both a resolved loan_amount and vehicle_price (same guard as above).
    ltv_ratio = None
    if loan_amount and vehicle_price:
        ltv_ratio = (loan_amount / vehicle_price) * 100

    matched_banks: list = []
    best_offer = None
    if loan_amount and credit_score and zipcode:
        try:
            # A dealer's pull only matches banks in their network; if that can't
            # be fetched, offer nothing rather than a bank they don't work with.
            bank_ids = await get_dealer_bank_ids(dealer_id) if dealer_id else None
            async with get_engine().begin() as conn:
                matched_banks = await find_matching_banks(
                    conn,
                    dti_ratio=dti_ratio,
                    zipcode=str(zipcode),
                    loan_amount=float(loan_amount),
                    credit_score=int(credit_score),
                    ltv_ratio=ltv_ratio,
                    vehicle_type=vehicle_type,
                    vehicle_mileage=vehicle_mileage,
                    bank_ids=bank_ids,
                )
                best_offer = matched_banks[0] if matched_banks else None
                if best_offer:
                    try:
                        rate_delta = best_offer["effective_rate"] - best_offer["rate_value"]
                        best_offer["term_options"] = await get_term_options_for_offer(
                            conn,
                            bank_id=best_offer["bank_id"],
                            program_name=best_offer["program_name"],
                            tier_name=best_offer["tier_name"],
                            credit_score=int(credit_score),
                            loan_amount=float(loan_amount),
                            rate_delta=rate_delta,
                        )
                    except Exception:
                        logger.exception("Failed to load term options — best_bank still returned without them")
            if matched_banks:
                response["matched_banks"] = (
                    matched_banks if service_caller
                    else [_redact_credit_band(b) for b in matched_banks]
                )
                response["best_bank"] = best_offer if service_caller else _redact_credit_band(best_offer)
                logger.info(
                    "Bank finder: %d matching bank(s), best=%s at %s",
                    len(matched_banks), best_offer["bank_name"], best_offer["interest_rate"],
                )
            else:
                logger.warning("Bank finder: no eligible banks for zipcode=%s", zipcode)
        except Exception:
            logger.exception("Bank finder failed — skipping")
    else:
        missing_params = [
            p for p, v in [("loan_amount", loan_amount), ("credit_score", credit_score), ("zipcode", zipcode)]
            if not v
        ]
        logger.warning("Bank finder skipped — missing: %s", ", ".join(missing_params))

    # --- Persist user + loan application ---
    # The pull is already paid for, and this row is what the daily caps count
    # and the consent record — so one retry, and a loud log line if it's lost.
    consent_at = datetime.now(timezone.utc)
    for attempt in (1, 2):
        try:
            async with get_engine().begin() as conn:
                app_id = await save_findback_result(
                    conn,
                    email=payload["email"],
                    first_name=payload["first_name"],
                    last_name=payload["last_name"],
                    address=payload.get("address"),
                    city=payload.get("city"),
                    state=payload.get("state"),
                    zipcode=zipcode,
                    phone_number=payload.get("phone_number"),
                    down_payment=float(down_payment) if down_payment else None,
                    credit_score=int(credit_score) if credit_score else None,
                    prequal=result.to_dict(),
                    best_bank=best_offer,
                    customer_email=customer_email,
                    lock_profile_name=first_customer_pull,
                    dealer_id=dealer_id,
                    consent_at=consent_at,
                    client_ip=client_ip,
                    matched_banks=matched_banks or None,
                    applied_for=build_applied_for(
                        original_payload,
                        vehicle_type=vehicle_type,
                        vehicle_price=vehicle_price,
                        vehicle_mileage=vehicle_mileage,
                        down_payment=down_payment,
                        loan_amount=loan_amount,
                        monthly_income=monthly_income,
                    ),
                    dti_band=dti_band(dti_ratio),
                )
            response["application_id"] = app_id
            logger.info("Saved loan application id=%d", app_id)
            break
        except Exception:
            if attempt == 1:
                logger.warning("Saving loan application failed — retrying once", exc_info=True)
                continue
            # Enough to reconcile against 700Credit billing without logging the applicant
            logger.error(
                "UNRECORDED CREDIT PULL transid=%s dealer_id=%s customer=%s consent_at=%s client_ip=%s",
                result.transid, dealer_id, bool(customer_email), consent_at.isoformat(), client_ip,
                exc_info=True,
            )

    # No score, tier or band in the email: the address is a verified inbox (or
    # whatever a dealer typed), not proof that its owner is the person pulled.
    background_tasks.add_task(
        _send_summary_email_task,
        to_address=payload["email"],
        first_name=payload["first_name"],
        best_offer=best_offer,
    )

    return response


# ---------------------------------------------------------------------------
# Private helpers
# ---------------------------------------------------------------------------

_CREDIT_BAND_FIELDS = ("tier_name", "min_credit_score", "max_credit_score")


def _redact_credit_band(offer: dict) -> dict:
    """The tier and its score bounds reveal the applicant's credit band, so
    only dealer-hub (service caller) sees them — never a customer-facing client."""
    return {k: v for k, v in offer.items() if k not in _CREDIT_BAND_FIELDS}


def _send_summary_email_task(*, to_address: str, first_name: str, best_offer: dict | None) -> None:
    """Runs as a FastAPI background task, after the response is sent — a
    slow or failing email send must never delay or fail /findback itself."""
    try:
        send_application_summary_email(
            to_address=to_address,
            first_name=first_name,
            best_offer=best_offer,
        )
    except Exception:
        # No address in the log line: these records are the FCRA audit trail
        # and must stay free of applicant PII (see test_lost_save_is_logged).
        logger.exception("Failed to send application summary email")


def _pull_limits_skipped() -> bool:
    """Local testing only: SKIP_PULL_LIMITS is honoured only against 700Credit's
    test environment, so it can never lift the caps on real (paid) pulls."""
    s = get_settings()
    return s.skip_pull_limits and s.sevencredit_env == "test"


async def _count_recent_pulls(where: str, params: dict, what: str) -> int:
    """Pulls in the last 24h matching `where` (a fixed SQL fragment, values bound).
    Fails closed: an unchecked limit means unlimited paid credit pulls."""
    try:
        async with get_engine().connect() as conn:
            return await conn.scalar(
                text(f"SELECT COUNT(*) FROM loan_applications WHERE {where} AND created_at > NOW() - INTERVAL '1 day'"),
                params,
            )
    except Exception as exc:
        logger.exception("%s pull-limit check failed", what)
        raise HTTPException(status_code=503, detail="service temporarily unavailable") from exc


async def _enforce_applicant_limit(payload: dict) -> None:
    """Cap pulls per applicant (name + zip) per day, across all callers and IPs —
    per-IP ingress limits don't stop someone pulling one victim from many IPs."""
    recent = await _count_recent_pulls(
        "lower(first_name) = lower(:first_name) AND lower(last_name) = lower(:last_name) AND zipcode = :zipcode",
        {"first_name": payload["first_name"], "last_name": payload["last_name"], "zipcode": str(payload["zip_code"])},
        "applicant",
    )
    if recent >= _MAX_PULLS_PER_APPLICANT_PER_DAY:
        raise HTTPException(status_code=429, detail="too many credit checks for this applicant today, try again tomorrow")


async def _enforce_account_limit(email: str) -> None:
    """Cap pulls per signed-in account — a verified email proves who owns the
    account, not whose name they typed, so one account can't sweep strangers."""
    recent = await _count_recent_pulls("customer_email = :email", {"email": email}, "account")
    if recent >= _MAX_PULLS_PER_ACCOUNT_PER_DAY:
        raise HTTPException(status_code=429, detail="you've reached today's limit of credit checks")


def _person_key(first_name: str | None, last_name: str | None) -> tuple[str, str]:
    """Case- and spacing-insensitive name, so "Jane  Doe" and "jane doe" are one person."""
    return tuple(" ".join(str(n or "").split()).lower() for n in (first_name, last_name))


async def _enforce_account_identity(customer_email: str, payload: dict) -> bool:
    """An account pulls credit for one person only: the one its first pull was
    for. Without this, one signed-in account could pull any number of strangers
    (3 a day, every day) just by typing their names and addresses.

    Keyed on the account's saved pulls, not the editable profile, so changing
    the profile name or closing and reopening the account doesn't reset it.
    Runs under the account's pull lock, so two first pulls can't race.
    Fails closed, like the daily caps.

    True when this is the account's first pull (the one that sets the lock).
    A pull from a different address than the account's last one is allowed
    (people move) but logged."""
    try:
        async with get_engine().connect() as conn:
            first = (
                await conn.execute(
                    text(
                        "SELECT first_name, last_name FROM loan_applications "
                        "WHERE customer_email = :email ORDER BY created_at, id LIMIT 1"
                    ),
                    {"email": customer_email},
                )
            ).first()
            last = None
            if first is not None:
                last = (
                    await conn.execute(
                        text(
                            "SELECT address, zipcode FROM loan_applications "
                            "WHERE customer_email = :email ORDER BY created_at DESC, id DESC LIMIT 1"
                        ),
                        {"email": customer_email},
                    )
                ).first()
    except Exception as exc:
        logger.exception("account identity check failed")
        raise HTTPException(status_code=503, detail="service temporarily unavailable") from exc
    if first is None:
        return True
    if _person_key(*first) != _person_key(payload["first_name"], payload["last_name"]):
        logger.warning("customer pull refused: name differs from the account's earlier pulls")
        raise HTTPException(
            status_code=403,
            detail="credit checks on this account can only be run for the account holder",
        )
    if last is not None and _address_key(*last) != _address_key(payload.get("address"), payload.get("zip_code")):
        # No address or email in the line — the saved rows hold both for an investigation
        logger.info("customer pull from a different address than the account's last pull")
    return False


def _address_key(address: str | None, zipcode: str | None) -> tuple[str, str]:
    return " ".join(str(address or "").split()).lower(), str(zipcode or "").strip()


async def _enforce_dealer_limit(dealer_id: str) -> None:
    """Cap pulls per dealer per day — a stolen dealer login must not mean
    unlimited credit pulls (dealer pulls have no customer session)."""
    recent = await _count_recent_pulls("dealer_id = :dealer_id", {"dealer_id": dealer_id}, "dealer")
    if recent >= _MAX_PULLS_PER_DEALER_PER_DAY:
        logger.warning("dealer %s hit the daily credit-pull cap", dealer_id)
        raise HTTPException(status_code=429, detail="daily credit check limit reached for this dealership")


def _resolve_down_payment(original_payload: dict) -> float | None:
    """Extract a numeric down payment from the raw request payload."""
    value = original_payload.get("otherDownPayment")
    if value:
        try:
            return float(value)
        except (ValueError, TypeError):
            logger.warning("Invalid otherDownPayment: %s", value)

    answers = original_payload.get("answers", {})
    dp_range = answers.get("down-payment")
    if dp_range:
        try:
            s = str(dp_range)
            if "-" in s:
                lo, hi = s.split("-", 1)
                return (float(lo.strip()) + float(hi.strip())) / 2
            return float(s)
        except (ValueError, IndexError):
            logger.warning("Could not parse down-payment range: %s", dp_range)

    return None


def _resolve_vehicle_price(original_payload: dict) -> float | None:
    """Extract a numeric vehicle price from the raw request payload."""
    answers = original_payload.get("answers", {})
    price = answers.get("vehicle-price")
    if price:
        try:
            s = str(price)
            if "-" in s:
                lo, hi = s.split("-", 1)
                return (float(lo.strip()) + float(hi.strip())) / 2
            return float(s)
        except (ValueError, IndexError):
            logger.warning("Could not parse vehicle-price: %s", price)

    return None


def _resolve_vehicle_type(original_payload: dict) -> str | None:
    """Extract the vehicle type from the raw request payload. Must match
    one of the literal values loan_program_items.vehicle_type is stored
    as (see VehicleType in atoloans-rate-sheets app/models/rate_sheet.py) — anything else is
    treated as unset rather than guessed at."""
    answers = original_payload.get("answers", {})
    value = answers.get("vehicle-type")
    if value in ("New", "Used", "Certified Pre-Owned"):
        return value
    if value:
        logger.warning("Unrecognized vehicle-type: %s", value)
    return None


def _resolve_vehicle_mileage(original_payload: dict) -> int | None:
    """Extract a numeric vehicle mileage from the raw request payload."""
    answers = original_payload.get("answers", {})
    mileage = answers.get("vehicle-mileage")
    if mileage:
        try:
            return int(float(str(mileage)))
        except (ValueError, TypeError):
            logger.warning("Could not parse vehicle-mileage: %s", mileage)

    return None


def _resolve_monthly_income(original_payload: dict) -> float | None:
    """Extract a numeric monthly income from the raw request payload."""
    answers = original_payload.get("answers", {})
    income = answers.get("monthly-income")
    if income == "other":
        # "Other amount": the applicant typed it, like otherDownPayment
        income = original_payload.get("otherMonthlyIncome")
    if income:
        try:
            return float(str(income))
        except ValueError:
            logger.warning("Could not parse monthly-income: %s", income)

    return None
