"""
Per-caller service tokens (auth plan step 1): dealer-hub-backend has its own token
here, bank-finder has its own token for dealer-hub, and the old shared
SERVICE_TOKEN keeps working, with a warning, until it's switched off.
"""
import asyncio
import logging

import httpx
import pytest
from fastapi.testclient import TestClient

import app.main as main
from app.core.config import get_settings
from app.integrations import dealer_hub
from tests.test_findback_safeguards import PAYLOAD, client  # noqa: F401  (fixture)

DEALER_HUB_TOKEN = "dealer-hub-to-bank-finder"


@pytest.fixture
def own_token(monkeypatch):
    monkeypatch.setattr(get_settings(), "token_from_dealer_hub", DEALER_HUB_TOKEN)


@pytest.mark.anonymous_customer
def test_dealer_hub_token_is_a_service_call_and_logged(client, own_token, caplog):  # noqa: F811
    with caplog.at_level(logging.INFO, logger="app.core.security"):
        resp = client.post("/findback", json=PAYLOAD, headers={"X-Service-Token": DEALER_HUB_TOKEN})
    assert resp.status_code == 200 and "prequal" in resp.json()  # the dealer view
    assert "service call from dealer-hub: POST /findback" in caplog.text
    assert DEALER_HUB_TOKEN not in caplog.text


@pytest.mark.anonymous_customer
def test_shared_token_still_works_with_a_warning(client, own_token, caplog):  # noqa: F811
    with caplog.at_level(logging.INFO, logger="app.core.security"):
        resp = client.post("/findback", json=PAYLOAD, headers={"X-Service-Token": "test-service-token"})
    assert resp.status_code == 200 and "prequal" in resp.json()
    assert any(r.levelno == logging.WARNING and "shared SERVICE_TOKEN" in r.getMessage() for r in caplog.records)


@pytest.mark.anonymous_customer
def test_shared_token_refused_after_switch_over(client, own_token, monkeypatch):  # noqa: F811
    monkeypatch.setattr(get_settings(), "accept_shared_service_token", False)
    resp = client.post("/findback", json=PAYLOAD, headers={"X-Service-Token": "test-service-token"})
    assert resp.status_code == 401  # not a service call, and no customer session either
    assert client.credit.calls == 0


@pytest.mark.anonymous_customer
@pytest.mark.parametrize("token", [b"", b"wrong", "ünïcode".encode()])
def test_credit_report_refuses_unknown_tokens(own_token, token):
    resp = TestClient(main.app).get("/applications/1/credit-report", params={"dealer_id": "DLR-1"},
                                    headers={"X-Service-Token": token})
    assert resp.status_code == 401


def _dealer_hub_sees(monkeypatch):
    seen = {}

    def handler(request):
        seen["token"] = request.headers.get("x-service-token")
        return httpx.Response(200, json={"bank_ids": []})

    real_client = httpx.AsyncClient
    monkeypatch.setattr(dealer_hub.httpx, "AsyncClient", lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw))
    asyncio.run(dealer_hub.get_dealer_bank_ids("DLR-1"))
    return seen["token"]


def test_dealer_hub_gets_bank_finders_own_token(monkeypatch):
    monkeypatch.setattr(get_settings(), "token_to_dealer_hub", "bank-finder-to-dealer-hub")
    assert _dealer_hub_sees(monkeypatch) == "bank-finder-to-dealer-hub"


def test_dealer_hub_falls_back_to_the_shared_token(monkeypatch):
    assert _dealer_hub_sees(monkeypatch) == "test-service-token"
