"""Validate an uploaded list of (Vendor Number, GST Number) rows against IFS data and GST data.

IFS data  = data/vendors.csv (vendor master) + data/ifs_invoices.csv (invoices booked in IFS).
GST data  = GST status held on the vendor record + data/tax_filings.csv (what vendors filed).
For now these are CSV files standing in for the real IFS / GST sources.
"""
from __future__ import annotations

import csv
from pathlib import Path

from .validation import is_valid_gstin_format

DATA_DIR = Path(__file__).resolve().parent.parent / "data"

OK = "Valid"
MISMATCH = "GSTIN Mismatch"
INVALID = "Invalid GSTIN"
NOT_IN_IFS = "Vendor Not in IFS"
INACTIVE = "GST Not Active"


def read_csv(name: str) -> list[dict]:
    with open(DATA_DIR / name, newline="", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def validate_rows(rows: list[dict]) -> list[dict]:
    """rows: [{"vendor_id": "V001", "gstin": "27AAAAA0000A1Z2"}, ...] -> one result dict per row."""
    vendors = {v["vendor_id"].strip().upper(): v for v in read_csv("vendors.csv")}
    invoices = read_csv("ifs_invoices.csv")
    filings = read_csv("tax_filings.csv")

    results = []
    for i, row in enumerate(rows, start=1):
        vid = str(row.get("vendor_id") or "").strip().upper()
        gstin = str(row.get("gstin") or "").strip().upper()
        reasons: list[str] = []
        result = OK
        v = vendors.get(vid)

        if not vid:
            result, reasons = NOT_IN_IFS, ["Vendor Number is blank"]
        elif v is None:
            result, reasons = NOT_IN_IFS, [f"Vendor {vid} not found in IFS"]
        elif not is_valid_gstin_format(gstin):
            result, reasons = INVALID, ["GST Number fails format or checksum validation"]
        elif (v.get("gstin") or "").strip().upper() != gstin:
            result = MISMATCH
            reasons = [f"IFS holds {v.get('gstin') or 'no GSTIN'} for {vid}, file has {gstin}"]
        elif (v.get("gst_status") or "").strip().title() != "Active":
            result = INACTIVE
            reasons = [f"GST status on record is '{v.get('gst_status') or 'unknown'}'"]
        else:
            reasons = ["Vendor and GSTIN match IFS; GST registration active"]

        n_inv = sum(1 for x in invoices if x["vendor_id"].strip().upper() == vid)
        n_fil = sum(1 for x in filings if x["gstin"].strip().upper() == gstin)
        results.append({
            "row": i,
            "vendor_id": vid,
            "gstin": gstin,
            "vendor_name": (v or {}).get("name", ""),
            "result": result,
            "reasons": reasons,
            "ifs_invoices": n_inv,
            "gst_filings": n_fil,
        })
    return results
