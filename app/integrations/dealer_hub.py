"""
Client for dealer-hub-backend's server-to-server endpoints: called with this service's
own token from Hydra (audience atoloans-dealer-api, scope banknetwork:read).
"""
import logging
from urllib.parse import quote

import httpx
from atoloans_auth_client import ServiceTokenError

from app.core import service_auth
from app.core.config import get_settings

logger = logging.getLogger(__name__)


SCOPES = ("banknetwork:read",)


class DealerHubUnavailableError(Exception):
    pass


async def get_dealer_bank_ids(dealer_id: str) -> list[int]:
    """Bank ids in the dealer's network. Empty = the dealer hasn't picked any banks."""
    settings = get_settings()
    url = f"{settings.dealer_hub_base_url.rstrip('/')}/internal/dealers/{quote(dealer_id, safe='')}/bank-ids"
    try:
        headers = await service_auth.token_source().headers(service_auth.DEALER_AUDIENCE, SCOPES)
    except (ServiceTokenError, ValueError) as exc:  # Hydra refused us, or AUTH_CLIENT_SECRET unset
        logger.error("no service token for dealer-hub: %s", exc)
        raise DealerHubUnavailableError(str(exc)) from exc
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            response = await client.get(url, headers=headers)
            response.raise_for_status()
        return [int(i) for i in response.json()["bank_ids"]]
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        logger.exception("dealer-hub bank network lookup failed")
        raise DealerHubUnavailableError(str(exc)) from exc
