"""Seed data, applied at every boot (idempotent).

* The three staff users from the contract (passwords stored hashed). Existing users are
  left untouched, so a changed password survives restarts.
* Optional demo orders (SEED_DEMO_DATA=true) for phone 9000012345 so the parent portal can
  be tried right away. Their delivery dates are refreshed relative to "now" on each boot.
"""
from __future__ import annotations

import datetime as dt
import json
import logging

from .config import settings
from .db import transaction
from .security import hash_password
from .services.orders import ingest_order
from .services.shopify import parse_order
from .timeutil import iso_utc, utcnow

log = logging.getLogger("returndesk.seed")

STAFF_USERS = (
    ("support@kotu.test", "Support@123", "SUPPORT"),
    ("warehouse@kotu.test", "Warehouse@123", "WAREHOUSE"),
    ("admin@kotu.test", "Admin@123", "ADMIN"),
)

DEMO_PHONE = "+919000012345"


def seed_staff() -> None:
    with transaction() as conn:
        for email, password, role in STAFF_USERS:
            exists = conn.execute("SELECT 1 FROM staff_users WHERE email = %s", (email,)).fetchone()
            if not exists:
                conn.execute(
                    "INSERT INTO staff_users (email, password_hash, role) VALUES (%s, %s, %s)"
                    " ON CONFLICT (email) DO NOTHING",
                    (email, hash_password(password), role),
                )
                log.info("Seeded staff user %s (%s)", email, role)


def _demo_orders(now: dt.datetime) -> list[dict]:
    def ago(days: float) -> str:
        return iso_utc(now - dt.timedelta(days=days))

    return [
        {
            "id": 900000000001, "name": "#KOTU-DEMO-1001", "phone": DEMO_PHONE, "email": "demo.parent@example.com",
            "created_at": ago(7), "delivered_at": ago(3), "razorpay_payment_id": "pay_DEMO000000001",
            "shipping_address": {"province_code": "HR", "city": "Faridabad", "zip": "121002"},
            "line_items": [
                {"id": 900000000101, "sku": "SNS-SHIRT-WHT-32", "title": "SNS Shirt White - 32",
                 "product_type": "SHIRT", "quantity": 2, "price": "1299.00", "total_discount": "0.00"},
                {"id": 900000000102, "sku": "SNS-BELT-BLK-M", "title": "SNS Belt Black - M",
                 "product_type": "BELT", "quantity": 1, "price": "499.00", "total_discount": "0.00"},
                {"id": 900000000103, "sku": "SNS-BLAZER-NVY-38", "title": "SNS Blazer Navy - 38",
                 "product_type": "BLAZER", "quantity": 1, "price": "3299.00", "total_discount": "300.00"},
            ],
        },
        {
            "id": 900000000002, "name": "#KOTU-DEMO-1002", "phone": DEMO_PHONE, "email": "demo.parent@example.com",
            "created_at": ago(9), "delivered_at": ago(5), "razorpay_payment_id": "pay_DEMO000000002",
            "shipping_address": {"province_code": "DL", "city": "New Delhi", "zip": "110017"},
            "line_items": [
                {"id": 900000000201, "sku": "SNS-TROUSER-GRY-28", "title": "SNS Trouser Grey - 28",
                 "product_type": "TROUSER", "quantity": 1, "price": "1499.00", "total_discount": "150.00"},
            ],
        },
        {
            "id": 900000000003, "name": "#KOTU-DEMO-1003", "phone": DEMO_PHONE, "email": "demo.parent@example.com",
            "created_at": ago(1), "delivered_at": None, "razorpay_payment_id": "pay_DEMO000000003",
            "shipping_address": {"province_code": "HR", "city": "Faridabad", "zip": "121002"},
            "line_items": [
                {"id": 900000000301, "sku": "SNS-SHIRT-WHT-34", "title": "SNS Shirt White - 34",
                 "product_type": "SHIRT", "quantity": 1, "price": "1299.00", "total_discount": "0.00"},
            ],
        },
        {
            "id": 900000000004, "name": "#KOTU-DEMO-1004", "phone": DEMO_PHONE, "email": "demo.parent@example.com",
            "created_at": ago(40), "delivered_at": ago(30), "razorpay_payment_id": "pay_DEMO000000004",
            "shipping_address": {"province_code": "HR", "city": "Faridabad", "zip": "121002"},
            "line_items": [
                {"id": 900000000401, "sku": "SNS-TROUSER-GRY-26", "title": "SNS Trouser Grey - 26",
                 "product_type": "TROUSER", "quantity": 2, "price": "1499.00", "total_discount": "0.00"},
            ],
        },
    ]


def seed_demo_orders() -> None:
    with transaction() as conn:
        for payload in _demo_orders(utcnow()):
            ingest_order(conn, parse_order(payload), json.dumps(payload), webhook_id=None)
    log.info("Demo orders ready for phone %s (OTP 123456 when APP_ENV=test)", DEMO_PHONE)


def run_seed() -> None:
    seed_staff()
    if settings.seed_demo_data:
        seed_demo_orders()

