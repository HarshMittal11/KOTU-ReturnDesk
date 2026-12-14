"""Return eligibility rules (API_CONTRACT.md section 4). Pure functions."""
from __future__ import annotations

import datetime as dt

RETURN_WINDOW = dt.timedelta(days=15)  # 15 x 24 h, measured from delivered_at

NOT_DELIVERED = "NOT_DELIVERED"
OUTSIDE_RETURN_WINDOW = "OUTSIDE_RETURN_WINDOW"
FULLY_RETURNED = "FULLY_RETURNED"


def order_ineligible_reason(delivered_at: dt.datetime | None, now: dt.datetime) -> str | None:
    """Order-level checks: delivered, and not more than 15 x 24 h ago (exactly 15 days is still OK)."""
    if delivered_at is None:
        return NOT_DELIVERED
    if now - delivered_at > RETURN_WINDOW:
        return OUTSIDE_RETURN_WINDOW
    return None


def returnable_quantity(quantity: int, units_in_open_tickets: int) -> int:
    """quantity - units of this line in this order's tickets that are not REJECTED (never below 0)."""
    return max(0, quantity - units_in_open_tickets)


def line_ineligible_reason(delivered_at: dt.datetime | None, now: dt.datetime, returnable: int) -> str | None:
    """First failing rule wins, in the contract's table order."""
    reason = order_ineligible_reason(delivered_at, now)
    if reason:
        return reason
    if returnable <= 0:
        return FULLY_RETURNED
    return None

