"""Section 3: authentication (parent OTP, staff email + password)."""
from __future__ import annotations

import datetime as dt
import hmac
import logging
from typing import Any

from fastapi import APIRouter, Depends

from ..config import settings
from ..db import transaction
from ..deps import json_body, validate
from ..errors import ApiError, validation_error
from ..phone import normalize_phone
from ..schemas import StaffLoginIn
from ..security import (
    DUMMY_PASSWORD_HASH,
    ROLE_CUSTOMER,
    generate_otp,
    hash_otp,
    issue_token,
    verify_password,
)

log = logging.getLogger("returndesk.auth")
router = APIRouter(prefix="/auth", tags=["auth"])

TEST_OTP = "123456"
OTP_TTL = dt.timedelta(minutes=5)
OTP_MAX_ATTEMPTS = 5


def _phone_from(body: Any) -> str:
    if not isinstance(body, dict):
        raise validation_error("Request body must be a JSON object")
    if body.get("phone") in (None, ""):
        raise validation_error("phone: field required")
    phone = normalize_phone(body["phone"])
    if phone is None:
        raise ApiError(422, "INVALID_PHONE", "Enter a valid 10-digit Indian mobile number")
    return phone


def send_sms(phone: str, text: str) -> None:
    """SMS stub. No provider is wired up; in non-test modes the OTP is written to the log."""
    log.warning("SMS to %s: %s", phone, text)


@router.post("/otp/request")
def request_otp(body: Any = Depends(json_body)) -> dict:
    phone = _phone_from(body)
    if settings.is_test:
        # APP_ENV=test: the OTP is always 123456 and no SMS is sent.
        return {"sent": True}
    code = generate_otp()
    with transaction() as conn:
        conn.execute(
            """
            INSERT INTO otp_codes (phone, code_hash, expires_at, attempts, created_at)
            VALUES (%s, %s, %s, 0, now())
            ON CONFLICT (phone) DO UPDATE SET code_hash = EXCLUDED.code_hash,
                expires_at = EXCLUDED.expires_at, attempts = 0, created_at = now()
            """,
            (phone, hash_otp(phone, code), dt.datetime.now(dt.timezone.utc) + OTP_TTL),
        )
    send_sms(phone, f"{code} is your KOTU ReturnDesk login code. It expires in 5 minutes.")
    # Same answer whether or not the phone has orders: no account enumeration.
    return {"sent": True}


def _invalid_otp() -> ApiError:
    return ApiError(401, "INVALID_OTP", "The code is wrong or has expired")


@router.post("/otp/verify")
def verify_otp(body: Any = Depends(json_body)) -> dict:
    phone = _phone_from(body)
    otp = body.get("otp")
    if isinstance(otp, int) and not isinstance(otp, bool):
        otp = f"{otp:06d}"
    if not isinstance(otp, str) or not otp.strip():
        raise validation_error("otp: field required")
    otp = otp.strip()

    if settings.is_test:
        if not hmac.compare_digest(otp.encode(), TEST_OTP.encode()):
            raise _invalid_otp()
    else:
        # Decide inside the transaction, raise after it commits, so the attempt counter /
        # deletion is persisted even though the caller gets an error.
        ok = False
        with transaction() as conn:
            row = conn.execute("SELECT * FROM otp_codes WHERE phone = %s FOR UPDATE", (phone,)).fetchone()
            if row is None or row["expires_at"] < dt.datetime.now(dt.timezone.utc):
                pass
            elif row["attempts"] >= OTP_MAX_ATTEMPTS:
                conn.execute("DELETE FROM otp_codes WHERE phone = %s", (phone,))  # too many guesses
            elif not hmac.compare_digest(row["code_hash"], hash_otp(phone, otp)):
                conn.execute("UPDATE otp_codes SET attempts = attempts + 1 WHERE phone = %s", (phone,))
            else:
                conn.execute("DELETE FROM otp_codes WHERE phone = %s", (phone,))  # single use
                ok = True
        if not ok:
            raise _invalid_otp()

    return {"token": issue_token(subject=f"customer:{phone}", role=ROLE_CUSTOMER, phone=phone)}


@router.post("/staff/login")
def staff_login(body: Any = Depends(json_body)) -> dict:
    creds = validate(StaffLoginIn, body)
    with transaction() as conn:
        user = conn.execute(
            "SELECT id, password_hash, role FROM staff_users WHERE email = %s", (creds.email.strip().lower(),)
        ).fetchone()
    # Always run one hash verification so unknown emails are not faster than wrong passwords.
    ok = verify_password(creds.password, user["password_hash"] if user else DUMMY_PASSWORD_HASH)
    if not user or not ok:
        raise ApiError(401, "INVALID_CREDENTIALS", "Email or password is incorrect")
    token = issue_token(subject=f"staff:{user['id']}", role=user["role"])
    return {"token": token, "role": user["role"]}  # never the password or its hash
