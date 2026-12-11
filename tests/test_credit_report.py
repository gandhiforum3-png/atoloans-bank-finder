"""
The 700Credit credit report iFrame: parsing, retrieval by Transid, signing, and
who may get a link — dealer-hub only, and only for that dealer's own pulls.
"""
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient

import app.main as main
from app.api import credit_report as credit_report_module
from app.api import findback as findback_module
from app.core.config import get_settings
from app.integrations.seven_hundred import SevenHundredCreditClient
from app.models.prequal_result import PrequalResult
from app.services import credit_report as link_service
from tests.tokens import dealer_headers, dealer_token, service_token

SERVICE = dealer_headers()
UNSIGNED = "https://www.700creditsolution.com/XmlGatewayIframe.aspx?url=03907880-fff1&user=IFRAMEPS"
SIGNED = UNSIGNED + "&expiresAt=2026-12-09T18:54:33.3645730Z&signedBy=DealerHubDLR000001&signature=abc"

_XML = """<?xml version="1.0" encoding="utf-8"?><Results><XML_Report><Transid>700D1</Transid></XML_Report>
<custom_report><![CDATA[ <html><IFRAME ID="FRMXGI" SRC="HTTPS://WWW.700CREDITSOLUTION.COM/XMLGATEWAYIFRAME.ASPX?URL=0390&AMP;USER=IFRAMEPS" HEIGHT="580"></IFRAME></html>]]></custom_report></Results>"""


# --- 700Credit client --------------------------------------------------------

def test_iframe_url_is_unescaped():
    client = SevenHundredCreditClient(account="A", password="P")
    url = client._parse_prequal_response(_XML).iframe_url
    assert url == "HTTPS://WWW.700CREDITSOLUTION.COM/XMLGATEWAYIFRAME.ASPX?URL=0390&USER=IFRAMEPS"


def test_retrieve_report_asks_for_transid_of_this_account(monkeypatch):
    sent = {}

    def fake_post(url, data=None, headers=None, timeout=None):
        sent.update(url=url, data=data)
        return SimpleNamespace(ok=True, text=_XML, raise_for_status=lambda: None)

    monkeypatch.setattr("app.integrations.seven_hundred.requests.post", fake_post)
    report = SevenHundredCreditClient(account="ACCT", password="PW").retrieve_report("700D1")

    assert sent["url"].endswith("/Request")
    assert sent["data"]["PASS"] == "109"
    assert sent["data"]["REF"] == "700D1-ACCT"
    assert report.iframe_url.startswith("HTTPS://")


# --- signing ------------------------------------------------------------------

def test_sign_report_link_reads_expiry_and_tags_the_dealer():
    client = MagicMock()
    client.sign_iframe_url.return_value = SIGNED

    link = link_service.sign_report_link(client, UNSIGNED, "DLR-000001")

    assert link == {"url": SIGNED, "expires_at": "2026-12-09T18:54:33.364573Z"}
    _, kwargs = client.sign_iframe_url.call_args
    assert kwargs["signed_by"] == "DealerHubDLR000001"
    assert 1 <= kwargs["duration_minutes"] <= 30


def test_sign_report_link_falls_back_to_short_expiry():
    client = MagicMock()
    client.sign_iframe_url.return_value = UNSIGNED + "&signature=abc"
    link = link_service.sign_report_link(client, UNSIGNED, None)
    assert link["expires_at"].endswith("Z")


def test_sign_report_link_refuses_plain_http():
    with pytest.raises(ValueError):
        link_service.sign_report_link(MagicMock(), UNSIGNED.replace("https", "http"), "D1")


# --- POST /findback -------------------------------------------------------------

class _Conn:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


@pytest.fixture
def findback_client(monkeypatch):
    class FakeCredit:
        sign_fails = False

        def __init__(self, **_):
            pass

        def send_prequalify(self, **_):
            return PrequalResult(raw_xml="<x/>", result_code="0", score=712, iframe_url=UNSIGNED, transid="700D1")

        def sign_iframe_url(self, url, **_):
            if FakeCredit.sign_fails:
                raise RuntimeError("700Credit down")
            return SIGNED

    monkeypatch.setattr(findback_module, "SevenHundredCreditClient", FakeCredit)
    monkeypatch.setattr(findback_module, "save_findback_result", AsyncMock(return_value=7))
    eng = MagicMock()
    eng.begin = lambda: _Conn()
    monkeypatch.setattr(findback_module, "get_engine", lambda: eng)
    c = TestClient(main.app)
    c.credit = FakeCredit
    return c


PAYLOAD = {
    "first_name": "Jane", "last_name": "Doe", "email": "jane@example.com",
    "address": "1 Main St", "city": "SF", "state": "CA", "zip_code": "94102",
    "consent": True, "dealer_id": "DLR-000001",
}


def test_dealer_hub_pull_returns_signed_report_link(findback_client):
    body = findback_client.post("/findback", json=PAYLOAD, headers=SERVICE).json()
    assert body["credit_report"]["url"] == SIGNED
    assert "iframe_url" not in body["prequal"]


def test_customer_pull_never_gets_report_link(findback_client):
    body = findback_client.post("/findback", json=PAYLOAD).json()
    assert "credit_report" not in body
    assert UNSIGNED not in str(body)


def test_signing_failure_does_not_fail_the_pull(findback_client):
    findback_client.credit.sign_fails = True
    resp = findback_client.post("/findback", json=PAYLOAD, headers=SERVICE)
    assert resp.status_code == 200
    assert "credit_report" not in resp.json()
    assert resp.json()["application_id"] == 7


# --- GET /applications/{id}/credit-report ------------------------------------

@pytest.fixture
def report_client(monkeypatch):
    state = SimpleNamespace(row=SimpleNamespace(dealer_id="DLR-000001", prequal_transid="700D1"), iframe=UNSIGNED, retrieved=[])

    class FakeCredit:
        def __init__(self, **_):
            pass

        def retrieve_report(self, transid):
            state.retrieved.append(transid)
            return PrequalResult(raw_xml="<x/>", iframe_url=state.iframe, result_code="1021")

        def sign_iframe_url(self, url, **_):
            return SIGNED

    conn = MagicMock()
    conn.execute = AsyncMock(side_effect=lambda *a, **k: MagicMock(first=lambda: state.row))
    ctx = MagicMock(__aenter__=AsyncMock(return_value=conn), __aexit__=AsyncMock(return_value=False))
    monkeypatch.setattr(credit_report_module, "get_engine", lambda: MagicMock(connect=lambda: ctx))
    monkeypatch.setattr(credit_report_module, "SevenHundredCreditClient", FakeCredit)
    s = get_settings()
    monkeypatch.setattr(s, "sevencredit_client_id", "cid")
    monkeypatch.setattr(s, "sevencredit_client_secret", "csecret")
    c = TestClient(main.app)
    c.state = state
    return c


URL = "/applications/7/credit-report?dealer_id=DLR-000001"


def test_report_link_for_own_application(report_client):
    resp = report_client.get(URL, headers=SERVICE)
    assert resp.status_code == 200
    assert resp.json()["url"] == SIGNED
    assert resp.headers["cache-control"] == "no-store"
    assert report_client.state.retrieved == ["700D1"]


def test_report_link_needs_service_token(report_client):
    # A signed-in customer (the default test session) is not enough
    assert report_client.get(URL).status_code == 401
    assert report_client.get(URL, headers={"Authorization": "Bearer wrong", "X-Dealer-Access-Token": dealer_token()}).status_code == 401
    assert report_client.state.retrieved == []


def test_report_link_needs_the_report_scope_and_a_dealer(report_client):
    pull_only = service_token(scopes=["softpull:run"])
    assert report_client.get(URL, headers=dealer_headers(service=pull_only)).status_code == 403
    assert report_client.get(URL, headers={"Authorization": f"Bearer {service_token()}"}).status_code == 401
    assert report_client.state.retrieved == []


def test_report_dealer_comes_from_the_dealers_token(report_client):
    # The token's dealer, not the query's: another dealer's id in the query is refused
    assert report_client.get(URL, headers=dealer_headers("DLR-000002")).status_code == 403
    # Without the query parameter the token's dealer is used
    assert report_client.get("/applications/7/credit-report", headers=SERVICE).status_code == 200
    # Another dealer's token, no query: their own applications only (this one is DLR-000001's)
    assert report_client.get("/applications/7/credit-report", headers=dealer_headers("DLR-000002")).status_code == 404


@pytest.mark.parametrize("row", [
    None,                                                                      # no such application
    SimpleNamespace(dealer_id="DLR-OTHER", prequal_transid="700D1"),           # another dealer's
    SimpleNamespace(dealer_id=None, prequal_transid="700D1"),                  # customer self-service
    SimpleNamespace(dealer_id="DLR-000001", prequal_transid=None),             # pull never recorded a Transid
])
def test_report_link_404s_without_revealing_why(report_client, row):
    report_client.state.row = row
    resp = report_client.get(URL, headers=SERVICE)
    assert resp.status_code == 404
    assert report_client.state.retrieved == []


def test_report_gone_at_700credit_is_404(report_client):
    report_client.state.iframe = None
    assert report_client.get(URL, headers=SERVICE).status_code == 404


def test_report_link_needs_signing_credentials(report_client, monkeypatch):
    monkeypatch.setattr(get_settings(), "sevencredit_client_secret", "")
    assert report_client.get(URL, headers=SERVICE).status_code == 503
