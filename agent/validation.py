"""Vendor validation: GSTIN format + checksum, registration status, MSME details."""
from __future__ import annotations

import re
from dataclasses import dataclass

GSTIN_RE = re.compile(r"^[0-3][0-9][A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")
_CHARS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"

VALID = "Valid"
INVALID = "Invalid"
NOT_APPLICABLE = "Not Applicable"
REQUIRES_REVIEW = "Requires Review"


def gstin_checksum_char(first14: str) -> str:
    """Standard GSTIN mod-36 check character for the first 14 characters."""
    total = 0
    for i, ch in enumerate(first14):
        val = _CHARS.index(ch) * (1 if i % 2 == 0 else 2)
        total += val // 36 + val % 36
    return _CHARS[(36 - total % 36) % 36]


def is_valid_gstin_format(gstin: str) -> bool:
    gstin = (gstin or "").strip().upper()
    if not GSTIN_RE.match(gstin):
        return False
    return gstin_checksum_char(gstin[:14]) == gstin[14]


@dataclass
class VendorCheck:
    vendor_id: str
    result: str
    reasons: list[str]


def validate_vendor(vendor: dict) -> VendorCheck:
    """Return Valid / Invalid / Not Applicable / Requires Review for one vendor row."""
    vid = vendor["vendor_id"]
    gstin = (vendor.get("gstin") or "").strip().upper()
    status = (vendor.get("gst_status") or "").strip().title()
    reasons: list[str] = []

    if not gstin:
        return VendorCheck(vid, NOT_APPLICABLE, ["Vendor is not GST-registered (no GSTIN on file)"])

    if not is_valid_gstin_format(gstin):
        return VendorCheck(vid, INVALID, ["GSTIN fails format or checksum validation"])

    if status in {"Cancelled", "Inactive"}:
        return VendorCheck(vid, INVALID, [f"GST registration is {status.lower()}"])

    if status != "Active":
        reasons.append(f"GST registration status is '{status or 'unknown'}'")

    msme = (vendor.get("msme") or "").strip().lower()
    if msme == "yes" and not (vendor.get("udyam_no") or "").strip():
        reasons.append("Marked MSME but no Udyam registration number on file")

    return VendorCheck(vid, REQUIRES_REVIEW if reasons else VALID, reasons or ["GSTIN valid and registration active"])
