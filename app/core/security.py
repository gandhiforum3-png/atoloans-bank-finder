"""
Who is calling: dealer-hub-backend (X-Service-Token) or a signed-in customer
(session cookie, see customer_session.py).
"""
import hmac

from fastapi import Request

from app.core.config import get_settings


def is_service_caller(x_service_token: str) -> bool:
    expected = get_settings().service_token
    # Fail closed: an unset token must never match an empty header.
    return bool(expected) and hmac.compare_digest(x_service_token, expected)


def client_ip(request: Request) -> str | None:
    # ingress-nginx sets X-Real-IP to the connecting address (not client-controlled)
    return request.headers.get("x-real-ip") or (request.client.host if request.client else None)
