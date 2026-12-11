"""
Who is calling: dealer-hub-backend (X-Service-Token) or a signed-in customer
(session cookie, see customer_session.py).

Service-to-service auth: each calling service has its own token
(TOKEN_FROM_<CALLER>, the same value as that caller's TOKEN_TO_<THIS SERVICE>;
atoloan/<env>/<caller>-to-<target> in Secrets Manager), so a leaked token opens
only that caller's routes, and every call is logged with who made it. The old
shared SERVICE_TOKEN is still accepted, with a warning, until
ACCEPT_SHARED_SERVICE_TOKEN=false.
"""
import hmac
import logging

from fastapi import Header, HTTPException, Request

from app.core.config import get_settings

logger = logging.getLogger(__name__)

SHARED_TOKEN = "shared SERVICE_TOKEN"


def _matches(sent: str, expected: str) -> bool:
    # Fail closed: an unset token must never match an empty header. Compared as
    # bytes, so a non-ASCII header is a mismatch rather than a TypeError.
    return bool(expected) and hmac.compare_digest(sent.encode(), expected.encode())


def service_caller(x_service_token: str) -> str | None:
    """Which service sent this X-Service-Token: its name, SHARED_TOKEN for the old
    shared SERVICE_TOKEN (only while ACCEPT_SHARED_SERVICE_TOKEN is on), or None."""
    settings = get_settings()
    for name, token in settings.inbound_service_tokens.items():
        if _matches(x_service_token, token):
            return name
    if settings.accept_shared_service_token and _matches(x_service_token, settings.service_token):
        return SHARED_TOKEN
    return None


def log_service_call(caller: str, request: Request) -> None:
    if caller == SHARED_TOKEN:
        # The switch-over gate: SERVICE_TOKEN can be deleted once this hasn't fired for 7 days
        logger.warning("service call with the shared SERVICE_TOKEN: %s %s", request.method, request.url.path)
    else:
        logger.info("service call from %s: %s %s", caller, request.method, request.url.path)


def require_service_token(request: Request, x_service_token: str = Header(default="")) -> str:
    """Route dependency: 401 unless a known service sent the call; returns its name."""
    caller = service_caller(x_service_token)
    if caller is None:
        raise HTTPException(status_code=401, detail="not authorized")
    log_service_call(caller, request)
    return caller


def client_ip(request: Request) -> str | None:
    # ingress-nginx sets X-Real-IP to the connecting address (not client-controlled)
    return request.headers.get("x-real-ip") or (request.client.host if request.client else None)
