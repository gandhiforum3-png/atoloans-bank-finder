"""
Request helpers. Who is calling is decided by tokens: dealer-hub's service token plus
the dealer's own (service_auth.py), or a signed-in customer's (customer_session.py).
"""
from fastapi import Request


def client_ip(request: Request) -> str | None:
    # ingress-nginx sets X-Real-IP to the connecting address (not client-controlled)
    return request.headers.get("x-real-ip") or (request.client.host if request.client else None)
