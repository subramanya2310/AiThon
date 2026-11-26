"""Live GSTIN registration status from the GST portal's public Search Taxpayer page.

The portal protects this lookup with a CAPTCHA. This module does NOT solve or bypass it:
a person must read the CAPTCHA image and type the answer, supplied through the
`solve_captcha` callback. Use it for low-volume, human-attended checks only; for bulk or
unattended checks use a GSP / verification-API provider instead.

Endpoints (observed from the portal's own front-end, may change without notice):
  GET  https://services.gst.gov.in/services/captcha         -> PNG, sets session cookie
  POST https://services.gst.gov.in/services/api/search/tp   -> {"gstin", "captcha"}
"""
from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from http.cookiejar import CookieJar
from typing import Callable

from .validation import is_valid_gstin_format

BASE_URL = "https://services.gst.gov.in/services"
CAPTCHA_URL = f"{BASE_URL}/captcha"
SEARCH_URL = f"{BASE_URL}/api/search/tp"
TIMEOUT_S = 20
MAX_CAPTCHA_ATTEMPTS = 3

ACTIVE = "Active"
UNKNOWN = "Unknown"

# Portal error codes seen in its front-end script.
_ERR_INVALID_GSTIN = {"SWEB_9032", "SWEB_9035"}
_ERR_CAPTCHA = {"SWEB_9000", "SWEB_9034"}
_ERR_NOT_FOUND = {"SWEB_9021", "SWEB_8000"}


@dataclass
class GstStatus:
    gstin: str
    status: str                 # Active / Cancelled / Suspended / Inactive / ... / Unknown
    legal_name: str = ""
    trade_name: str = ""
    reg_date: str = ""
    error: str = ""

    @property
    def is_active(self) -> bool:
        return self.status == ACTIVE


def normalise_status(raw: str | None) -> str:
    """Map the portal's status text to a short value; 'Cancelled ...' variants -> 'Cancelled'."""
    s = (raw or "").strip()
    if not s:
        return UNKNOWN
    if s.lower().startswith("cancelled"):
        return "Cancelled"
    return s.title() if s.lower() in {"active", "inactive", "suspended"} else s


def parse_response(gstin: str, data: dict) -> GstStatus:
    """Turn a portal JSON response into a GstStatus. Never guesses a status."""
    code = data.get("errorCode")
    if code in _ERR_INVALID_GSTIN:
        return GstStatus(gstin, UNKNOWN, error="Portal says GSTIN is invalid")
    if code in _ERR_NOT_FOUND:
        return GstStatus(gstin, UNKNOWN, error="GSTIN not found on portal")
    if code:
        return GstStatus(gstin, UNKNOWN, error=f"Portal error {code}")
    if not data.get("sts"):
        return GstStatus(gstin, UNKNOWN, error="Unexpected portal response (no status field)")
    return GstStatus(
        gstin=gstin,
        status=normalise_status(data.get("sts")),
        legal_name=data.get("lgnm") or "",
        trade_name=data.get("tradeNam") or "",
        reg_date=data.get("rgdt") or "",
    )


class GstSession:
    """One portal session (cookie jar). Step 1: fetch_captcha(). Step 2: submit(gstin, answer).

    Split in two so a web page can show the CAPTCHA to a person between the steps.
    """

    def __init__(self) -> None:
        self._opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))
        # Plain, honest client headers. The portal's firewall rejects a faked browser
        # User-Agent + Referer combination but accepts an ordinary API client.
        self._headers = {"User-Agent": "VendorTaxTools/1.0", "Accept": "*/*"}

    def fetch_captcha(self) -> bytes:
        req = urllib.request.Request(CAPTCHA_URL, headers=self._headers)
        data = self._opener.open(req, timeout=TIMEOUT_S).read()
        if data[:4] != b"\x89PNG":
            raise OSError("GST portal did not return a CAPTCHA image (request was rejected)")
        return data

    def submit(self, gstin: str, answer: str) -> GstStatus | None:
        """Returns the status, or None if the portal rejected the CAPTCHA (fetch a new one and retry)."""
        gstin = (gstin or "").strip().upper()
        if not is_valid_gstin_format(gstin):
            return GstStatus(gstin, UNKNOWN, error="GSTIN fails format or checksum validation")
        body = json.dumps({"gstin": gstin, "captcha": (answer or "").strip()}).encode()
        req = urllib.request.Request(
            SEARCH_URL, data=body, method="POST",
            headers={**self._headers, "Content-Type": "application/json", "Accept": "application/json"},
        )
        try:
            data = json.loads(self._opener.open(req, timeout=TIMEOUT_S).read().decode("utf-8"))
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            return GstStatus(gstin, UNKNOWN, error=f"Portal request failed: {exc}")
        if data.get("errorCode") in _ERR_CAPTCHA:
            return None
        return parse_response(gstin, data)

    # ---- follow-up calls: use the same session after a successful submit() ----
    def _request_json(self, req: urllib.request.Request) -> dict:
        try:
            return json.loads(self._opener.open(req, timeout=TIMEOUT_S).read().decode("utf-8"))
        except json.JSONDecodeError as exc:
            raise PortalError("Unexpected response from the GST portal (it may have rejected the request)") from exc

    def _get_json(self, path: str, params: dict) -> dict:
        url = f"{BASE_URL}{path}?{urllib.parse.urlencode(params)}"
        return self._request_json(urllib.request.Request(url, headers={**self._headers, "Accept": "application/json"}))

    def _post_json(self, path: str, payload: dict) -> dict:
        req = urllib.request.Request(
            f"{BASE_URL}{path}", data=json.dumps(payload).encode(), method="POST",
            headers={**self._headers, "Content-Type": "application/json", "Accept": "application/json"},
        )
        return self._request_json(req)

    def fin_years(self, gstin: str) -> list[dict]:
        """Financial years the portal has filing data for, newest first: [{"label","value"}]."""
        data = self._get_json("/api/dropdownfinyear", {"gstin": gstin})
        if data.get("status") != 1:
            raise PortalError("The portal did not return financial years. Search the GSTIN again with a new CAPTCHA.")
        years = [{"label": str(y.get("year", "")), "value": str(y.get("value", y.get("year", "")))} for y in data.get("data") or []]
        return sorted(years, key=lambda y: y["label"][:4], reverse=True)

    def filing_table(self, gstin: str, fy_value: str) -> list[dict]:
        """Return-filing rows for one financial year (return type, period, filing date, mode, status)."""
        data = self._post_json("/api/search/taxpayerReturnDetails", {"gstin": gstin, "fy": fy_value})
        groups = data.get("filingStatus")
        if not groups:
            if data.get("errorCode") and data.get("errorCode") not in _ERR_NOT_FOUND:
                raise PortalError(f"Portal error {data['errorCode']}. Search the GSTIN again with a new CAPTCHA.")
            return []
        keep = ("rtntype", "fy", "taxp", "ret_prd", "retPrd", "dof", "mof", "status")
        return [{k: row.get(k, "") for k in keep} for row in groups[0] if isinstance(row, dict)]

    def filing_frequency(self, gstin: str, previous: bool = False) -> dict:
        """Monthly / Quarterly preference for each quarter of the current (or previous) financial year."""
        data = self._get_json("/api/search/taxpayerProfileDetails",
                              {"gstin": gstin, "toggle": "previous" if previous else "current"})
        quarters = {"Q1": "Not Applicable", "Q2": "Not Applicable", "Q3": "Not Applicable", "Q4": "Not Applicable"}
        if data.get("status") != 1:
            err = data.get("error") or {}
            raise PortalError(err.get("message") or "No filing frequency details available for this GSTIN")
        names = {"M": "Monthly", "Q": "Quarterly"}
        for item in (data.get("data") or {}).get("response") or []:
            if item.get("quarter") in quarters:
                quarters[item["quarter"]] = names.get(item.get("preference"), "Not Applicable")
        return quarters


class PortalError(Exception):
    """The GST portal answered, but not with usable data."""


def lookup_status(gstin: str, solve_captcha: Callable[[bytes], str]) -> GstStatus:
    """Look up one GSTIN. `solve_captcha(png_bytes)` must return what a person read from the image."""
    gstin = (gstin or "").strip().upper()
    if not is_valid_gstin_format(gstin):
        return GstStatus(gstin, UNKNOWN, error="GSTIN fails format or checksum validation")

    session = GstSession()
    for _ in range(MAX_CAPTCHA_ATTEMPTS):
        try:
            image = session.fetch_captcha()
        except (urllib.error.URLError, TimeoutError) as exc:
            return GstStatus(gstin, UNKNOWN, error=f"Portal request failed: {exc}")
        answer = (solve_captcha(image) or "").strip()
        if not answer:
            return GstStatus(gstin, UNKNOWN, error="No CAPTCHA entered")
        result = session.submit(gstin, answer)
        if result is not None:
            return result
    return GstStatus(gstin, UNKNOWN, error="CAPTCHA rejected too many times")


def cli_captcha_solver(png: bytes) -> str:
    """Save the CAPTCHA image to a temp file and ask the user to type it."""
    import os
    import tempfile

    path = os.path.join(tempfile.gettempdir(), "gst_captcha.png")
    with open(path, "wb") as f:
        f.write(png)
    try:
        os.startfile(path)  # Windows: open in default viewer
    except (AttributeError, OSError):
        print(f"Open this CAPTCHA image: {path}")
    return input("Type the CAPTCHA text: ")


if __name__ == "__main__":
    import sys

    result = lookup_status(sys.argv[1], cli_captcha_solver)
    print(result)
