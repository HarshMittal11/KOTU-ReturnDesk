"""Shopify order payload -> validated, normalised order (money in paise, phone in E.164).

Kept free of database code so it can be unit tested on its own.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field

from ..money import rupees_to_paise
from ..phone import normalize_phone
from ..timeutil import parse_iso

MAX_BIGINT = 2**63 - 1


class InvalidPayload(ValueError):
    """The webhook body is not a usable order (-> 400 INVALID_PAYLOAD)."""


@dataclass(frozen=True)
class ParsedLine:
    line_item_id: int
    position: int
    sku: str | None
    title: str | None
    product_type: str | None
    quantity: int
    unit_price_paise: int
    total_discount_paise: int


@dataclass(frozen=True)
class ParsedOrder:
    id: int
    name: str
    phone: str
    email: str | None
    created_at: dt.datetime | None
    delivered_at: dt.datetime | None
    razorpay_payment_id: str | None
    province_code: str
    city: str | None
    zip: str
    lines: list[ParsedLine] = field(default_factory=list)


def _int(value: object, name: str, minimum: int = 1) -> int:
    # bool is a subclass of int in Python; true/false must not pass as 1/0.
    if isinstance(value, bool) or not isinstance(value, int):
        raise InvalidPayload(f"{name} must be an integer")
    if value < minimum or value > MAX_BIGINT:
        raise InvalidPayload(f"{name} is out of range")
    return value


def _opt_str(value: object, name: str, max_len: int = 500) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise InvalidPayload(f"{name} must be a string")
    value = value.strip()
    if len(value) > max_len:
        raise InvalidPayload(f"{name} is too long")
    return value or None


def _req_str(value: object, name: str, max_len: int = 500) -> str:
    # Pincodes sometimes arrive as numbers; accept plain integers for zip only.
    if name.endswith("zip") and isinstance(value, int) and not isinstance(value, bool):
        value = str(value)
    result = _opt_str(value, name, max_len)
    if not result:
        raise InvalidPayload(f"{name} is required")
    return result


def _opt_ts(value: object, name: str) -> dt.datetime | None:
    if value is None:
        return None
    try:
        return parse_iso(value)
    except (ValueError, TypeError):
        raise InvalidPayload(f"{name} must be an ISO-8601 timestamp or null") from None


def _paise(value: object, name: str) -> int:
    try:
        return rupees_to_paise(value)
    except ValueError as exc:
        raise InvalidPayload(f"{name}: {exc}") from None


def parse_order(data: object) -> ParsedOrder:
    if not isinstance(data, dict):
        raise InvalidPayload("order payload must be a JSON object")

    order_id = _int(data.get("id"), "id")
    name = _req_str(data.get("name"), "name", 100)
    phone = normalize_phone(data.get("phone"))
    if phone is None:
        raise InvalidPayload("phone is missing or not a valid Indian mobile number")

    address = data.get("shipping_address")
    if not isinstance(address, dict):
        raise InvalidPayload("shipping_address is required")
    province_code = _req_str(address.get("province_code"), "shipping_address.province_code", 10).upper()
    zip_code = _req_str(address.get("zip"), "shipping_address.zip", 20)

    raw_lines = data.get("line_items")
    if not isinstance(raw_lines, list) or not raw_lines:
        raise InvalidPayload("line_items must be a non-empty list")

    lines: list[ParsedLine] = []
    seen: set[int] = set()
    for position, raw in enumerate(raw_lines):
        label = f"line_items[{position}]"
        if not isinstance(raw, dict):
            raise InvalidPayload(f"{label} must be an object")
        line_id = _int(raw.get("id"), f"{label}.id")
        if line_id in seen:
            raise InvalidPayload(f"{label}.id is duplicated")
        seen.add(line_id)
        quantity = _int(raw.get("quantity"), f"{label}.quantity")
        unit_price = _paise(raw.get("price"), f"{label}.price")
        discount_raw = raw.get("total_discount")
        discount = _paise("0" if discount_raw is None else discount_raw, f"{label}.total_discount")
        if discount > unit_price * quantity:
            raise InvalidPayload(f"{label}.total_discount exceeds the line total")
        lines.append(
            ParsedLine(
                line_item_id=line_id,
                position=position,
                sku=_opt_str(raw.get("sku"), f"{label}.sku"),
                title=_opt_str(raw.get("title"), f"{label}.title"),
                product_type=_opt_str(raw.get("product_type"), f"{label}.product_type", 100),
                quantity=quantity,
                unit_price_paise=unit_price,
                total_discount_paise=discount,
            )
        )

    return ParsedOrder(
        id=order_id,
        name=name,
        phone=phone,
        email=_opt_str(data.get("email"), "email", 254),
        created_at=_opt_ts(data.get("created_at"), "created_at"),
        delivered_at=_opt_ts(data.get("delivered_at"), "delivered_at"),
        razorpay_payment_id=_opt_str(data.get("razorpay_payment_id"), "razorpay_payment_id", 100),
        province_code=province_code,
        city=_opt_str(address.get("city"), "shipping_address.city", 100),
        zip=zip_code,
        lines=lines,
    )


__all__ = ["InvalidPayload", "ParsedLine", "ParsedOrder", "parse_order"]
