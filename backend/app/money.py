"""Money helpers. Rule: money is an int number of paise everywhere inside the app.

Shopify sends rupee amounts as strings ("1299.00"). Converting through float is wrong
(float("1299.10") * 100 == 129909.99999999999), so we parse the decimal text exactly.
"""
from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation

_DECIMAL_TEXT = re.compile(r"^\d+(\.\d+)?$")
_ONE_PAISA = Decimal("0.01")


def rupees_to_paise(value: object) -> int:
    """Convert a non-negative rupee amount to integer paise, exactly.

    Accepts: str ("1299.00", "1299.5", "1299"), int (rupees) and Decimal (the webhook body
    is parsed with parse_float=Decimal so JSON numbers never become floats).
    Rejects: floats, booleans, negatives, more than 2 significant decimal places, junk.
    """
    if isinstance(value, bool) or isinstance(value, float):
        raise ValueError("amount must be a decimal string, not a float/bool")
    if isinstance(value, int):
        amount = Decimal(value)
    elif isinstance(value, Decimal):
        amount = value
    elif isinstance(value, str):
        text = value.strip()
        if not _DECIMAL_TEXT.match(text):
            raise ValueError(f"not a rupee amount: {value!r}")
        try:
            amount = Decimal(text)
        except InvalidOperation as exc:  # pragma: no cover - regex already guards this
            raise ValueError(f"not a rupee amount: {value!r}") from exc
    else:
        raise ValueError(f"unsupported amount type: {type(value).__name__}")

    if not amount.is_finite() or amount < 0:
        raise ValueError(f"amount must be a finite, non-negative number: {value!r}")
    if amount != amount.quantize(_ONE_PAISA):
        raise ValueError(f"amount has fractions of a paisa: {value!r}")
    return int(amount * 100)

