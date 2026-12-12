"""
Service tokens (auth plan step 4): dealer-hub calls with a Hydra-issued service token
(audience atoloans-bank-finder, a scope per route) plus the dealer's own token, which
alone says which dealer; this service calls dealer-hub with its own token.
"""
import asyncio
import logging

import httpx
import pytest
from atoloans_auth_client import ServiceTokenError

from app.core import service_auth
from app.integrations import dealer_hub
from tests.test_findback_safeguards import PAYLOAD, client  # noqa: F401  (fixture)
from tests.tokens import DEALER, customer_token, dealer_headers, dealer_token, service_token


@pytest.mark.anonymous_customer
def test_dealer_call_is_logged_with_the_caller_and_dealer(client, caplog):  # noqa: F811
    headers = dealer_headers()
    with caplog.at_level(logging.INFO, logger="app.core.service_auth"):
        resp = client.post("/findback", json=PAYLOAD, headers=headers)
    assert resp.status_code == 200 and "prequal" in resp.json()  # the dealer view
    assert f"service call from dealer-hub: POST /findback (dealer {DEALER})" in caplog.text
    assert headers["Authorization"][7:] not in caplog.text and headers["X-Dealer-Access-Token"] not in caplog.text
    assert client.save.call_args.kwargs["dealer_id"] == DEALER


@pytest.mark.anonymous_customer
@pytest.mark.parametrize("service,status", [
    (service_token(client="bank-finder"), 403),                          # another service
    (service_token(scopes=["creditreports:read"]), 403),                 # another scope
    (service_token(aud="atoloans-api"), 401),                            # for another service
    (dealer_token(aud="atoloans-bank-finder"), 403),                     # a person's token, even for this audience
    ("not-a-jwt", 401),
])
def test_only_dealer_hubs_pull_token(client, service, status):  # noqa: F811
    resp = client.post("/findback", json=PAYLOAD, headers=dealer_headers(service=service))
    assert resp.status_code == status
    assert client.credit.calls == 0


@pytest.mark.anonymous_customer
@pytest.mark.parametrize("dealer", [
    "",                                                  # none
    "garbage",                                           # forged
    dealer_token(aud="atoloans-bank-finder"),            # not a dealer-api token
    customer_token(aud="atoloans-dealer-api"),           # a customer's, not a dealer's
    dealer_token(dealer_id=None),                        # says no dealer
])
def test_the_dealers_own_token_is_required(client, dealer):  # noqa: F811
    headers = {"Authorization": f"Bearer {service_token()}", "X-Dealer-Access-Token": dealer}
    resp = client.post("/findback", json=PAYLOAD, headers=headers)
    assert resp.status_code == 401
    assert client.credit.calls == 0


@pytest.mark.anonymous_customer
def test_a_service_token_alone_is_not_a_caller(client):  # noqa: F811
    resp = client.post("/findback", json=PAYLOAD, headers={"Authorization": f"Bearer {service_token()}"})
    assert resp.status_code == 401
    assert client.credit.calls == 0


@pytest.mark.anonymous_customer
def test_body_dealer_id_must_be_the_tokens(client):  # noqa: F811
    resp = client.post("/findback", json={**PAYLOAD, "dealer_id": "DLR-000002"}, headers=dealer_headers())
    assert resp.status_code == 403
    assert client.credit.calls == 0
    ok = client.post("/findback", json={**PAYLOAD, "dealer_id": DEALER}, headers=dealer_headers())
    assert ok.status_code == 200 and client.save.call_args.kwargs["dealer_id"] == DEALER


def test_through_the_customer_gateway_a_dealer_header_is_refused(client):  # noqa: F811
    # A customer adding a (stolen) dealer token on the public host: never a dealer call
    headers = {**dealer_headers(), "X-Auth-Request-Access-Token": customer_token()}
    resp = client.post("/findback", json=PAYLOAD, headers=headers)
    assert resp.status_code == 401
    assert client.credit.calls == 0


@pytest.mark.anonymous_customer
def test_a_customer_token_with_a_dealer_header_is_refused(client):  # noqa: F811
    headers = {"Authorization": f"Bearer {customer_token(aud='atoloans-bank-finder')}", "X-Dealer-Access-Token": dealer_token()}
    assert client.post("/findback", json=PAYLOAD, headers=headers).status_code == 403
    assert client.credit.calls == 0


@pytest.mark.anonymous_customer
def test_no_issuer_is_a_503(client, monkeypatch):  # noqa: F811
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "auth_issuer", "")
    real = service_auth.service_verifier.__globals__["_verifier"]  # the conftest's stand-in
    monkeypatch.setattr(service_auth, "_verifier", lambda audience: (service_auth._issuer(), real(audience))[1])
    service_auth._requirement.cache_clear()
    assert client.post("/findback", json=PAYLOAD, headers=dealer_headers()).status_code == 503


@pytest.mark.anonymous_customer
def test_old_service_token_is_nothing(client):  # noqa: F811
    resp = client.post("/findback", json=PAYLOAD, headers={"X-Service-Token": "anything"})
    assert resp.status_code == 401


# --- this service's own calls to dealer-hub ---

class FakeSource:
    def __init__(self, error=None):
        self.asked, self.error = [], error

    async def headers(self, audience, scopes):
        self.asked.append((audience, tuple(scopes)))
        if self.error:
            raise self.error
        return {"Authorization": "Bearer bank-finder-token"}


def _dealer_hub_sees(monkeypatch, source):
    monkeypatch.setattr(service_auth, "token_source", lambda: source)
    seen = {}

    def handler(request):
        seen["auth"] = request.headers.get("authorization")
        seen["old"] = request.headers.get("x-service-token")
        return httpx.Response(200, json={"bank_ids": [3]})

    real_client = httpx.AsyncClient
    monkeypatch.setattr(dealer_hub.httpx, "AsyncClient", lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw))
    return asyncio.run(dealer_hub.get_dealer_bank_ids("DLR-1")), seen


def test_dealer_hub_gets_bank_finders_own_service_token(monkeypatch):
    source = FakeSource()
    ids, seen = _dealer_hub_sees(monkeypatch, source)
    assert ids == [3]
    assert seen == {"auth": "Bearer bank-finder-token", "old": None}
    assert source.asked == [("atoloans-dealer-api", ("banknetwork:read",))]


@pytest.mark.parametrize("error", [ServiceTokenError("token refused: invalid_client"), ValueError("no secret")])
def test_no_service_token_means_dealer_hub_is_unavailable(monkeypatch, error):
    with pytest.raises(dealer_hub.DealerHubUnavailableError):
        _dealer_hub_sees(monkeypatch, FakeSource(error=error))
