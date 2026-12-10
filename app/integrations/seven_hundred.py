from __future__ import annotations

import html
import logging
import os
import re
from datetime import datetime, timedelta, timezone
from typing import Optional, Literal
import defusedxml.ElementTree as ET
from defusedxml import DefusedXmlException

import requests

from app.models.prequal_result import PrequalResult

logger = logging.getLogger(__name__)


class SevenHundredCreditClient:
    TEST_GATEWAY = "https://gateway.700creditsolution.com"
    PROD_GATEWAY = "https://gateway.700dealer.com"

    def __init__(
        self,
        account: str,
        password: str,
        *,
        environment: Literal["test", "prod"] = "test",
        client_id: Optional[str] = None,
        client_secret: Optional[str] = None,
        timeout: int = 15,
    ) -> None:
        self.account = account
        self.password = password
        self.timeout = timeout

        if environment == "prod":
            self.base_url = self.PROD_GATEWAY
        else:
            self.base_url = self.TEST_GATEWAY

        self.request_url = f"{self.base_url}/Request"
        self.client_id = client_id
        self.client_secret = client_secret
        self._access_token: Optional[str] = None
        self._token_expiry: Optional[datetime] = None

    @classmethod
    def from_env(cls) -> "SevenHundredCreditClient":
        account = os.getenv("SEVENCREDIT_ACCOUNT")
        password = os.getenv("SEVENCREDIT_PASSWORD")
        if not account or not password:
            raise ValueError("SEVENCREDIT_ACCOUNT and SEVENCREDIT_PASSWORD are required")
        return cls(
            account=account,
            password=password,
            environment=os.getenv("SEVENCREDIT_ENV", "test"),
            client_id=os.getenv("SEVENCREDIT_CLIENT_ID"),
            client_secret=os.getenv("SEVENCREDIT_CLIENT_SECRET"),
        )

    def send_prequalify(
        self,
        *,
        first_name: str,
        last_name: str,
        address: str,
        city: str,
        state: str,
        zip_code: str,
        bureau: Literal["TU", "XPN", "EFX"] = "TU",
        ssn: Optional[str] = None,
        app_modified: bool = False,
    ) -> PrequalResult:
        name_value = f"{first_name} {last_name}"

        data = {
            "ACCOUNT": self.account,
            "PASSWD": self.password,
            "PASS": "2",
            "PROCESS": "PCCREDIT",
            "PRODUCT": "PREQUALIFY",
            "BUREAU": bureau,
            "NAME": name_value,
            "ADDRESS": address,
            "CITY": city,
            "STATE": state,
            "ZIP": zip_code,
        }

        if ssn:
            data["SSN"] = ssn
        if app_modified:
            data["APP_MODIFIED"] = "Y"

        headers = {}
        if self.client_id and self.client_secret:
            headers["Authorization"] = f"Bearer {self._get_access_token()}"

        resp = requests.post(self.request_url, data=data, headers=headers, timeout=self.timeout)
        if not resp.ok:
            logger.error(
                # never the body: an error response can echo the applicant's PII
                "700Credit prequalify request failed: status=%s account_set=%s password_set=%s",
                resp.status_code, bool(self.account), bool(self.password),
            )
        resp.raise_for_status()
        return self._parse_prequal_response(resp.text)

    def retrieve_report(self, transid: str) -> PrequalResult:
        """A previously pulled report by its Transid (addendum section XI) — returns
        the original response, including a fresh iFrame URL, without a new bureau
        inquiry. REF is the Transid followed by "-" and the account that pulled it."""
        if not transid:
            raise ValueError("transid is required.")
        data = {
            "ACCOUNT": self.account,
            "PASSWD": self.password,
            "PASS": "109",
            "PROCESS": "PCCREDIT",
            "REF": f"{transid}-{self.account}",
        }
        headers = {}
        if self.client_id and self.client_secret:
            headers["Authorization"] = f"Bearer {self._get_access_token()}"
        resp = requests.post(self.request_url, data=data, headers=headers, timeout=self.timeout)
        if not resp.ok:
            logger.error("700Credit report retrieval failed: status=%s", resp.status_code)
        resp.raise_for_status()
        return self._parse_prequal_response(resp.text)

    def sign_iframe_url(
        self,
        unsigned_url: str,
        *,
        signed_by: str = "DealerApp",
        duration_minutes: int = 10,
    ) -> str:
        if not self.client_id or not self.client_secret:
            raise ValueError("client_id and client_secret must be provided to sign URLs.")
        if not unsigned_url:
            raise ValueError("unsigned_url is required.")
        if not isinstance(duration_minutes, int) or not (1 <= duration_minutes <= 30):
            raise ValueError("duration must be an integer between 1 and 30 minutes.")
        if not re.fullmatch(r"[A-Za-z0-9]+", signed_by):
            raise ValueError("signed_by must be alphanumeric only.")

        token = self._get_access_token()
        sign_url = f"{self.base_url}/.auth/sign"
        headers = {"Authorization": f"Bearer {token}"}
        payload = {
            "url": unsigned_url,
            "duration": duration_minutes,
            "signedBy": signed_by,
        }

        res = requests.post(sign_url, json=payload, headers=headers, timeout=self.timeout)
        res.raise_for_status()
        data = res.json()
        return data["url"]

    def _get_access_token(self) -> str:
        if self._access_token and self._token_expiry:
            if datetime.now(timezone.utc) < self._token_expiry - timedelta(minutes=1):
                return self._access_token

        token_url = f"{self.base_url}/.auth/token"
        payload = {"ClientId": self.client_id, "ClientSecret": self.client_secret}
        res = requests.post(token_url, json=payload, timeout=self.timeout)
        if not res.ok:
            logger.error(
                "700Credit token request failed: status=%s client_id_set=%s client_secret_set=%s",
                res.status_code, bool(self.client_id), bool(self.client_secret),
            )
        res.raise_for_status()
        data = res.json()

        self._access_token = data["access_token"]
        expires_in = int(data.get("expires_in", 3600))
        self._token_expiry = datetime.now(timezone.utc) + timedelta(seconds=expires_in)
        return self._access_token

    def _parse_prequal_response(self, xml_text: str) -> PrequalResult:
        result = PrequalResult(raw_xml=xml_text)
        try:
            root = ET.fromstring(xml_text)
        except (ET.ParseError, DefusedXmlException):  # malformed, or entity/DTD tricks
            return result

        error_el = root.find(".//Creditsystem_Error")
        if error_el is not None:
            result.result_code = error_el.get("id")
            result.result_description = error_el.get("message")
            return result

        xml_report = root.find(".//XML_Report")
        if xml_report is not None:
            transid_el = xml_report.find("Transid")
            token_el = xml_report.find("Token")
            if transid_el is not None:
                result.transid = transid_el.text or None
            if token_el is not None:
                result.token = token_el.text or None

        prescreen = root.find(".//Prescreen_Report")
        if prescreen is not None:
            rc = prescreen.find("ResultCode")
            rd = prescreen.find("ResultDescription")
            tier = prescreen.find("Tier")
            score = prescreen.find("Score")
            score_range = prescreen.find("ScoreRange")

            if rc is not None:
                result.result_code = rc.text or None
            if rd is not None:
                result.result_description = rd.text or None
            if tier is not None:
                result.tier = tier.text or None
            if score is not None and (score.text or "").strip().isdigit():
                result.score = int(score.text.strip())
            if score_range is not None:
                result.score_range = score_range.text or None

        # Sum existing monthly debt obligations (revolving + mortgage +
        # installment) for debt-to-income matching. Absent for no-hit/error
        # results, in which case monthly_debt stays None.
        summary_700 = root.find(".//_700Credit_Summary")
        if summary_700 is not None:
            monthly_debt_total = 0.0
            found_any = False
            for category in ("Revolving", "Mortgage", "Installment"):
                pay_el = summary_700.find(f"{category}/Total_Monthly_Pay")
                if pay_el is not None and pay_el.text:
                    cleaned = pay_el.text.replace("$", "").replace(",", "").strip()
                    try:
                        monthly_debt_total += float(cleaned)
                        found_any = True
                    except ValueError:
                        logger.warning("Could not parse %s Total_Monthly_Pay: %s", category, pay_el.text)
            if found_any:
                result.monthly_debt = monthly_debt_total

        custom_report = root.find(".//custom_report")
        if custom_report is not None and custom_report.text:
            text = custom_report.text
            marker_idx = text.lower().find('src="')
            if marker_idx != -1:
                start = marker_idx + len('SRC="')
                end = text.find('"', start)
                if end != -1:
                    # The SRC is HTML-escaped inside the CDATA ("&AMP;USER=")
                    result.iframe_url = html.unescape(text[start:end])

        return result
