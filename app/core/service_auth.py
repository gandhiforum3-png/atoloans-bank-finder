"""
Service tokens (auth plan step 4): calls from dealer-hub, and this service's own calls.

dealer-hub calls with a 5-minute token Hydra issued to its client (audience
atoloans-bank-finder, a scope per route) in Authorization: Bearer, plus the dealer's
own access token in X-Dealer-Access-Token: the dealer's token is the only source of
dealer_id. This service is the Hydra client AUTH_CLIENT_ID (bank-finder) and gets its
own token to read a dealer's bank network from dealer-hub.
"""
import logging
from functools import lru_cache

from atoloans_auth_client import Principal, ServiceTokenSource, TokenVerifier
from atoloans_auth_client.fastapi import ActingDealer, Authenticated
from fastapi import HTTPException, Request

from app.core.config import get_settings

logger = logging.getLogger(__name__)

AUDIENCE = "atoloans-bank-finder"         # service tokens for this service
DEALER_AUDIENCE = "atoloans-dealer-api"   # dealers' own tokens (and dealer-hub, which we call)
DEALER_HUB = "dealer-hub"


def _issuer() -> str:
    issuer = get_settings().auth_issuer
    if not issuer:
        logger.error("AUTH_ISSUER is not set: service and customer tokens can't be checked")
        raise HTTPException(status_code=503, detail="sign-in check unavailable")
    return issuer


@lru_cache
def _verifier(audience: str) -> TokenVerifier:
    return TokenVerifier(issuer=_issuer(), audience=audience, jwks_url=get_settings().auth_jwks_url or None)


def service_verifier() -> TokenVerifier:
    return _verifier(AUDIENCE)


def dealer_verifier() -> TokenVerifier:
    return _verifier(DEALER_AUDIENCE)


@lru_cache
def token_source() -> ServiceTokenSource:
    """ValueError if AUTH_ISSUER or AUTH_CLIENT_SECRET isn't set."""
    s = get_settings()
    return ServiceTokenSource(issuer=s.auth_issuer, client_id=s.auth_client_id, client_secret=s.auth_client_secret,
                              token_url=s.auth_token_url or None)


@lru_cache
def _requirement(scope: str) -> Authenticated:
    return Authenticated(service_verifier(), service=True, scopes={scope}, clients={DEALER_HUB})


@lru_cache
def _acting_dealer() -> ActingDealer:
    return ActingDealer(dealer_verifier())


async def dealer_call(request: Request, scope: str) -> Principal:
    """dealer-hub acting for a dealer: its service token with `scope`, and the dealer's
    own token. Returns the dealer's principal (dealer_id, roles); 401 / 403 / 503 otherwise."""
    # The customer gateway sets this on every request through the public ingress: a dealer
    # call comes from inside the cluster, never through it
    if request.headers.get("x-auth-request-access-token"):
        logger.info("refused a dealer call that came through the customer gateway: %s %s", request.method, request.url.path)
        raise HTTPException(status_code=401, detail="not authorized")
    caller = await _requirement(scope)(request)
    dealer = await _acting_dealer()(request)
    logger.info("service call from %s: %s %s (dealer %s)", caller.client_id, request.method, request.url.path, dealer.dealer_id)
    return dealer
