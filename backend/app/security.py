"""Passwords, bearer tokens, OTP hashing and webhook signatures."""
from __future__ import annotations

import base64
import datetime as dt
import hashlib
import hmac
import os
import secrets

import jwt

from .config import settings

# ---------------------------------------------------------------- passwords
# PBKDF2-HMAC-SHA256 from the standard library: salted, slow, constant-time compared.
_PBKDF2_ITERATIONS = 240_000


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, _PBKDF2_ITERATIONS)
    return "pbkdf2_sha256${}${}${}".format(
        _PBKDF2_ITERATIONS, base64.b64encode(salt).decode(), base64.b64encode(digest).decode()
    )


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, iterations, salt_b64, hash_b64 = stored.split("$")
        if scheme != "pbkdf2_sha256":
            return False
        salt = base64.b64decode(salt_b64)
        expected = base64.b64decode(hash_b64)
        digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, int(iterations))
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(digest, expected)


# A real hash to verify against when the email does not exist, so a login attempt
# for an unknown email takes as long as one for a known email (no user enumeration by timing).
DUMMY_PASSWORD_HASH = hash_password(secrets.token_urlsafe(16))

# ---------------------------------------------------------------- tokens (JWT HS256)
ROLE_CUSTOMER = "CUSTOMER"
STAFF_ROLES = ("SUPPORT", "WAREHOUSE", "ADMIN")
_ALGORITHM = "HS256"


def issue_token(*, subject: str, role: str, phone: str | None = None) -> str:
    now = dt.datetime.now(dt.timezone.utc)
    claims = {
        "sub": subject,
        "role": role,
        "iat": now,
        "exp": now + dt.timedelta(hours=settings.token_ttl_hours),
    }
    if phone:
        claims["phone"] = phone
    return jwt.encode(claims, settings.jwt_secret, algorithm=_ALGORITHM)


def decode_token(token: str) -> dict:
    """Raises jwt.PyJWTError for anything malformed, tampered, expired or signed with another alg."""
    return jwt.decode(
        token,
        settings.jwt_secret,
        algorithms=[_ALGORITHM],  # pinning the algorithm blocks "alg: none" / alg-confusion attacks
        options={"require": ["sub", "role", "exp", "iat"]},
    )


# ---------------------------------------------------------------- OTP
def hash_otp(phone: str, code: str) -> str:
    """OTPs are stored as keyed hashes, never in plain text."""
    return hmac.new(settings.jwt_secret.encode(), f"{phone}:{code}".encode(), hashlib.sha256).hexdigest()


def generate_otp() -> str:
    return f"{secrets.randbelow(1_000_000):06d}"


# ---------------------------------------------------------------- Shopify webhook HMAC
def verify_shopify_hmac(raw_body: bytes, header_value: str | None, secret: str) -> bool:
    """X-Shopify-Hmac-Sha256 == base64(HMAC-SHA256(secret, raw body)), compared in constant time."""
    if not secret or not header_value:
        return False
    expected = base64.b64encode(hmac.new(secret.encode(), raw_body, hashlib.sha256).digest())
    try:
        provided = header_value.strip().encode("ascii")
    except UnicodeEncodeError:
        return False
    return hmac.compare_digest(expected, provided)

