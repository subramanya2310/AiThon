"""Filing-cycle and ITC review deadline logic.

Assumptions (configurable, confirm with Finance):
- Monthly filers: return for month M is due on the 11th of month M+1.
- Quarterly (QRMP) filers: return for a quarter is due on the 13th of the month after quarter end.
- Internal ITC review deadline: the 18th of the month after the invoice month
  (a couple of days before the 20th GSTR-3B date).
"""
from __future__ import annotations

from datetime import date

MONTHLY_DUE_DAY = 11
QUARTERLY_DUE_DAY = 13
INTERNAL_REVIEW_DAY = 18
ALERT_WINDOW_DAYS = 5


def _next_month(y: int, m: int) -> tuple[int, int]:
    return (y + 1, 1) if m == 12 else (y, m + 1)


def filing_due_date(invoice_date: date, frequency: str) -> date:
    """Date by which the vendor is expected to have filed this invoice."""
    if (frequency or "").strip().lower() == "quarterly":
        q_end_month = ((invoice_date.month - 1) // 3 + 1) * 3
        y, m = _next_month(invoice_date.year, q_end_month)
        return date(y, m, QUARTERLY_DUE_DAY)
    y, m = _next_month(invoice_date.year, invoice_date.month)
    return date(y, m, MONTHLY_DUE_DAY)


def internal_review_deadline(invoice_date: date, frequency: str = "Monthly") -> date:
    """Finance's internal ITC review cut-off for this invoice.

    Never earlier than the vendor's own filing due date, otherwise the review
    would fall before the data can exist (quarterly filers).
    """
    y, m = _next_month(invoice_date.year, invoice_date.month)
    review = date(y, m, INTERNAL_REVIEW_DAY)
    due = filing_due_date(invoice_date, frequency)
    if review <= due:
        y2, m2 = _next_month(due.year, due.month)
        review = date(y2, m2, INTERNAL_REVIEW_DAY)
    return review


def days_to_review(invoice_date: date, frequency: str, as_of: date) -> int:
    return (internal_review_deadline(invoice_date, frequency) - as_of).days


def is_overdue(invoice_date: date, frequency: str, as_of: date) -> bool:
    return as_of > filing_due_date(invoice_date, frequency)
