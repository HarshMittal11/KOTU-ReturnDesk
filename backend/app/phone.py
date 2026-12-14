"""Indian mobile number normalisation to E.164 (+91XXXXXXXXXX)."""
from __future__ import annotations

import re

# Digits and common phone punctuation; an optional '+' may appear once before any digits.
_ALLOWED = re.compile(r"^[\s(]*\+?[\d\s\-().]+$")
_NATIONAL = re.compile(r"^[6-9]\d{9}$")


def normalize_phone(raw: object) -> str | None:
    """Return '+91XXXXXXXXXX' for a valid Indian mobile number, else None.

    Accepted: '9876543210', '+91 98765 43210', '919876543210', '09876543210',
    '98765-43210', '0091 9876543210'.
    Rejected: letters, a '+' anywhere but first, a non-+91 country code, wrong length,
    and numbers not starting with 6, 7, 8 or 9 (a valid mobile has 10 national digits).
    """
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        raw = str(raw)
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text or len(text) > 32 or not _ALLOWED.match(text):
        return None

    digits = re.sub(r"\D", "", text)
    if "+" in text:
        # An explicit international prefix must be India's.
        if len(digits) != 12 or not digits.startswith("91"):
            return None
        national = digits[2:]
    elif len(digits) == 10:
        national = digits
    elif len(digits) == 11 and digits.startswith("0"):
        national = digits[1:]  # trunk prefix: 09876543210
    elif len(digits) == 12 and digits.startswith("91"):
        national = digits[2:]  # 919876543210
    elif len(digits) == 13 and digits.startswith("091"):
        national = digits[3:]
    elif len(digits) == 14 and digits.startswith("0091"):
        national = digits[4:]  # international dialling prefix
    else:
        return None

    if not _NATIONAL.match(national):
        return None
    return "+91" + national
