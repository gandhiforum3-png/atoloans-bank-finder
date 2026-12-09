"""
What a customer applied for, kept with each loan application so their account can
show it back, plus a coarse debt-to-income band.

The DTI *ratio* and the report's monthly debt are never stored or returned here:
they come from the credit file, and an account holder can run a pull with someone
else's name and address. Only a three-step band ("healthy" / "elevated" / "high")
reaches the customer.
"""

# Upper bounds (inclusive) of each band, as DTI percentages
_HEALTHY_MAX = 36
_ELEVATED_MAX = 43

# Answer values the wizard sends; anything else is dropped rather than stored
_EMPLOYMENT = {"fulltime", "parttime", "tempseasonal", "selfemployed", "ssiretired", "military", "disability"}
_TIME_AT_JOB = {"over2years", "1-2years", "lessthanayear"}
_COSIGNER = {"by-myself", "with-cosigner"}


def dti_band(dti_ratio: float | None) -> str | None:
    """'healthy' (< 36%), 'elevated' (36–43%), 'high' (> 43%), or None when not computable."""
    if dti_ratio is None:
        return None
    if dti_ratio < _HEALTHY_MAX:
        return "healthy"
    if dti_ratio <= _ELEVATED_MAX:
        return "elevated"
    return "high"


def _known(value, allowed: set[str]) -> str | None:
    return value if isinstance(value, str) and value in allowed else None


def _number(value) -> float | None:
    return float(value) if isinstance(value, (int, float)) and value >= 0 else None


def build_applied_for(
    original_payload: dict,
    *,
    vehicle_type: str | None,
    vehicle_price: float | None,
    vehicle_mileage: int | None,
    down_payment: float | None,
    loan_amount: float | None,
    monthly_income: float | None,
) -> dict:
    """The applicant's own answers, already parsed by the findback resolvers. Free text
    (job title, contact details) is left out — the account page doesn't need it."""
    answers = original_payload.get("answers") if isinstance(original_payload.get("answers"), dict) else {}
    months = original_payload.get("timeAtJobMonths")
    return {
        "vehicle_type": vehicle_type,
        "vehicle_price": _number(vehicle_price),
        "vehicle_mileage": vehicle_mileage if vehicle_type == "Used" and isinstance(vehicle_mileage, int) else None,
        "down_payment": _number(down_payment),
        "loan_amount": _number(loan_amount),
        "monthly_income": _number(monthly_income),
        "employment": _known(answers.get("employment"), _EMPLOYMENT),
        "time_at_job": _known(answers.get("time-at-job"), _TIME_AT_JOB),
        "time_at_job_months": int(months) if str(months or "").isdigit() and 1 <= int(months) <= 11 else None,
        "cosigner": _known(answers.get("cosigner"), _COSIGNER),
    }
