"""
Signed links to 700Credit's dealer-facing credit report iFrame (PREQUALIFY
addendum, "Signed URL Interface"). Only dealer-hub ever receives one: the
report shows the full credit file, score and tier.

A signed link opens without further auth until it expires, so it is never
stored — dealer-hub asks for a fresh one each time a dealer opens the report.
"""
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlsplit

from app.integrations.seven_hundred import SevenHundredCreditClient

LINK_MINUTES = 10  # 700Credit allows 1–30


def sign_report_link(client: SevenHundredCreditClient, unsigned_url: str, dealer_id: str | None) -> dict:
    """{"url", "expires_at"} for the report iFrame. Blocking (requests) — call via asyncio.to_thread."""
    if urlsplit(unsigned_url).scheme.lower() != "https":
        raise ValueError("700Credit returned a non-HTTPS report URL")
    signed = client.sign_iframe_url(
        unsigned_url, signed_by=_signed_by(dealer_id), duration_minutes=LINK_MINUTES
    )
    if urlsplit(signed).scheme.lower() != "https":
        raise ValueError("700Credit returned a non-HTTPS signed URL")
    return {"url": signed, "expires_at": _expires_at(signed)}


def _signed_by(dealer_id: str | None) -> str:
    # 700Credit records this with the signature; letters and digits only
    return ("DealerHub" + re.sub(r"[^A-Za-z0-9]", "", dealer_id or ""))[:50]


def _expires_at(signed_url: str) -> str:
    """The signature's expiresAt, as ISO 8601 UTC; if it can't be read, a minute
    short of the requested duration so the UI never trusts a dead link."""
    query = {k.lower(): v for k, v in parse_qs(urlsplit(signed_url).query).items()}
    raw = (query.get("expiresat") or [""])[0]
    # 700Credit sends 7 fractional digits ("…33.3645730Z"); Python takes up to 6
    match = re.fullmatch(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.(\d+))?Z?", raw.strip())
    if match:
        fraction = (match.group(2) or "0")[:6]
        when = datetime.fromisoformat(f"{match.group(1)}.{fraction}").replace(tzinfo=timezone.utc)
    else:
        when = datetime.now(timezone.utc) + timedelta(minutes=LINK_MINUTES - 1)
    return when.isoformat().replace("+00:00", "Z")
