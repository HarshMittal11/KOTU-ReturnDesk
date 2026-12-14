"""FastAPI dependencies: who is calling, what they may do, and safe body parsing.

FastAPI resolves dependencies in the order they appear in an endpoint's signature, so
`principal -> role check -> Idempotency-Key -> JSON body` gives a deterministic order:
401, then 403, then 400 IDEMPOTENCY_KEY_REQUIRED, then 400 bad JSON, then 422.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, TypeVar

import jwt
from fastapi import Depends, Request
from pydantic import BaseModel, ValidationError

from .errors import ApiError, bad_json, forbidden, unauthenticated, validation_error
from .security import ROLE_CUSTOMER, STAFF_ROLES, decode_token

MAX_IDEMPOTENCY_KEY_LENGTH = 255
_ID_RE = re.compile(r"[0-9]{1,19}")  # ASCII digits only (str.isdigit() accepts e.g. '²')


@dataclass(frozen=True)
class Principal:
    role: str  # CUSTOMER | SUPPORT | WAREHOUSE | ADMIN
    subject: str  # "customer:+91..." or "staff:<id>"
    phone: str | None = None  # customers only

    @property
    def is_customer(self) -> bool:
        return self.role == ROLE_CUSTOMER

    @property
    def is_staff(self) -> bool:
        return self.role in STAFF_ROLES


def get_principal(request: Request) -> Principal:
    header = request.headers.get("authorization")
    if not header:
        raise unauthenticated("Missing bearer token")
    scheme, _, token = header.strip().partition(" ")
    token = token.strip()
    if scheme.lower() != "bearer" or not token or " " in token:
        raise unauthenticated("Authorization header must be 'Bearer <token>'")
    try:
        claims = decode_token(token)
    except jwt.PyJWTError:
        raise unauthenticated("Invalid or expired token") from None

    role, subject, phone = claims.get("role"), claims.get("sub"), claims.get("phone")
    if role == ROLE_CUSTOMER and isinstance(phone, str) and phone:
        return Principal(role=role, subject=str(subject), phone=phone)
    if role in STAFF_ROLES:
        return Principal(role=role, subject=str(subject))
    raise unauthenticated("Invalid token claims")


def require_customer(principal: Principal = Depends(get_principal)) -> Principal:
    if not principal.is_customer:
        raise forbidden("Only customers can do this")
    return principal


def require_staff(principal: Principal = Depends(get_principal)) -> Principal:
    if not principal.is_staff:
        raise forbidden("Only KOTU staff can do this")
    return principal


def require_admin(principal: Principal = Depends(get_principal)) -> Principal:
    if principal.role != "ADMIN":
        raise forbidden("Only an ADMIN can issue refunds")
    return principal


def idempotency_key(request: Request) -> str:
    key = (request.headers.get("idempotency-key") or "").strip()
    if not key:
        raise ApiError(400, "IDEMPOTENCY_KEY_REQUIRED", "The Idempotency-Key header is required")
    if len(key) > MAX_IDEMPOTENCY_KEY_LENGTH:
        raise ApiError(400, "IDEMPOTENCY_KEY_REQUIRED", "Idempotency-Key is too long (max 255 characters)")
    return key


def _reject_constant(name: str) -> Any:
    raise ValueError(f"{name} is not valid JSON")


def _reject_nul(value: Any) -> Any:
    if isinstance(value, str):
        if "\x00" in value:
            raise ValueError("NUL character is not allowed")
    elif isinstance(value, list):
        for item in value:
            _reject_nul(item)
    elif isinstance(value, dict):
        for k, v in value.items():
            _reject_nul(k)
            _reject_nul(v)
    return value


def parse_json_bytes(raw: bytes, **loads_kwargs: Any) -> Any:
    """Strict JSON parsing: empty body, bad UTF-8, NUL bytes, NaN/Infinity -> ValueError."""
    if not raw or not raw.strip():
        raise ValueError("empty body")
    text = raw.decode("utf-8")  # UnicodeDecodeError is a ValueError
    return _reject_nul(json.loads(text, parse_constant=_reject_constant, **loads_kwargs))


async def raw_body(request: Request) -> bytes:
    return await request.body()


async def json_body(request: Request) -> Any:
    """Parsed JSON body. Anything unparseable is a 400 (never a 500)."""
    try:
        return parse_json_bytes(await request.body())
    except (ValueError, RecursionError):
        raise bad_json() from None


M = TypeVar("M", bound=BaseModel)


def validate(model: type[M], data: Any) -> M:
    """Validate parsed JSON against a pydantic model; any problem is 422 VALIDATION_ERROR."""
    if not isinstance(data, dict):
        raise validation_error("Request body must be a JSON object")
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        first = exc.errors()[0]
        field = ".".join(str(p) for p in first.get("loc", ())) or "body"
        raise validation_error(f"{field}: {first.get('msg', 'invalid value')}") from None


def parse_id(raw: str, not_found: ApiError) -> int:
    """Path ids: anything that is not a positive 64-bit integer simply does not exist."""
    if not _ID_RE.fullmatch(raw):
        raise not_found
    value = int(raw)
    if value <= 0 or value >= 2**63:
        raise not_found
    return value
