#!/usr/bin/env python3
"""Comprehensive 60-check contract, security, concurrency & failure-mode verifier.

Uses Python 3.10+ stdlib only, so it runs on any host without installing packages.
Env:
  CANDIDATE_URL   default http://localhost:8000
  MOCK_URL        default http://localhost:9100
  WEBHOOK_SECRET  default kotu_test_secret
"""
from __future__ import annotations

import base64
import concurrent.futures
import datetime as dt
import hashlib
import hmac
import json
import os
import random
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

BASE = os.environ.get("CANDIDATE_URL", "http://localhost:8000").rstrip("/")
MOCK = os.environ.get("MOCK_URL", "http://localhost:9100").rstrip("/")
SECRET = os.environ.get("WEBHOOK_SECRET", "kotu_test_secret")

STAFF = {
    "SUPPORT": ("support@kotu.test", "Support@123"),
    "WAREHOUSE": ("warehouse@kotu.test", "Warehouse@123"),
    "ADMIN": ("admin@kotu.test", "Admin@123"),
}


def now_utc() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def iso(t: dt.datetime) -> str:
    return t.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def rand_phone10() -> str:
    return random.choice("6789") + "".join(random.choice("0123456789") for _ in range(9))


def rand_id() -> int:
    return random.randint(10**11, 10**12 - 1)


def http_req(
    base: str,
    method: str,
    path: str,
    *,
    json_body: object = ...,
    raw_body: bytes | None = None,
    headers: dict[str, str] | None = None,
    token: str | None = None,
    timeout: float = 15.0,
) -> tuple[int, dict | None, str]:
    hdrs = dict(headers or {})
    if token:
        hdrs["Authorization"] = f"Bearer {token}"
    data = raw_body
    if json_body is not ...:
        data = json.dumps(json_body, separators=(",", ":")).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(f"{base}{path}", data=data, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            text = resp.read().decode("utf-8", errors="replace")
            status = resp.status
    except urllib.error.HTTPError as exc:
        text = exc.read().decode("utf-8", errors="replace")
        status = exc.code
    try:
        parsed = json.loads(text)
    except Exception:
        parsed = None
    return status, parsed, text


def err_code(body: dict | None) -> str | None:
    if isinstance(body, dict) and isinstance(body.get("error"), dict):
        msg = body["error"].get("message")
        assert isinstance(msg, str) and msg, f"error missing message: {body}"
        return body["error"].get("code")
    return None


def mock_reset() -> None:
    st, _, txt = http_req(MOCK, "POST", "/__control/reset", json_body={})
    assert st == 200, f"mock reset failed: {st} {txt}"


def mock_config(patch: dict) -> None:
    st, _, txt = http_req(MOCK, "POST", "/__control/config", json_body=patch)
    assert st == 200, f"mock config failed: {st} {txt}"


def mock_calls(service: str | None = None) -> list[dict]:
    st, body, _ = http_req(MOCK, "GET", "/__control/calls")
    assert st == 200 and body
    return [c for c in body["calls"] if service is None or c["service"] == service]


def send_webhook(order: object, *, webhook_id: str | None = None, secret: str = SECRET, raw_override: bytes | None = None):
    raw = raw_override if raw_override is not None else json.dumps(order, separators=(",", ":")).encode("utf-8")
    sig = base64.b64encode(hmac.new(secret.encode(), raw, hashlib.sha256).digest()).decode()
    return http_req(
        BASE,
        "POST",
        "/api/webhooks/shopify/orders",
        raw_body=raw,
        headers={
            "Content-Type": "application/json",
            "X-Shopify-Hmac-Sha256": sig,
            "X-Shopify-Webhook-Id": webhook_id or str(uuid.uuid4()),
        },
    )


def make_order(
    *,
    phone: str | None = None,
    delivered_days_ago: float | None = 2.0,
    province: str = "HR",
    zip_code: str = "121002",
    lines: list[dict] | None = None,
    oid: int | None = None,
) -> tuple[dict, str]:
    p10 = rand_phone10()
    phone_str = phone if phone is not None else f"+91{p10}"
    order_id = oid or rand_id()
    if lines is None:
        lines = [
            {
                "id": rand_id(),
                "sku": "SNS-SHIRT-WHT-32",
                "title": "SNS Shirt White - 32",
                "product_type": "SHIRT",
                "quantity": 2,
                "price": "1299.00",
                "total_discount": "0.00",
            },
            {
                "id": rand_id(),
                "sku": "SNS-BELT-BLK-M",
                "title": "SNS Belt Black - M",
                "product_type": "BELT",
                "quantity": 1,
                "price": "499.00",
                "total_discount": "0.00",
            },
        ]
    delivered = None if delivered_days_ago is None else iso(now_utc() - dt.timedelta(days=delivered_days_ago))
    return (
        {
            "id": order_id,
            "name": f"#KOTU{order_id % 1000000}",
            "phone": phone_str,
            "email": "parent@example.com",
            "created_at": iso(now_utc() - dt.timedelta(days=5)),
            "delivered_at": delivered,
            "razorpay_payment_id": f"pay_{uuid.uuid4().hex[:14]}",
            "shipping_address": {"province_code": province, "city": "Faridabad", "zip": zip_code},
            "line_items": lines,
        },
        p10,
    )


def customer_login(phone: str) -> str:
    st, b, t = http_req(BASE, "POST", "/api/auth/otp/request", json_body={"phone": phone})
    assert st == 200 and b == {"sent": True}, f"otp request failed: {st} {t}"
    st, b, t = http_req(BASE, "POST", "/api/auth/otp/verify", json_body={"phone": phone, "otp": "123456"})
    assert st == 200 and b and isinstance(b.get("token"), str), f"otp verify failed: {st} {t}"
    return b["token"]


def staff_tokens() -> dict[str, str]:
    out = {}
    for role, (email, pw) in STAFF.items():
        st, b, t = http_req(BASE, "POST", "/api/auth/staff/login", json_body={"email": email, "password": pw})
        assert st == 200 and b and b.get("role") == role, f"staff login {role} failed: {st} {t}"
        assert "password" not in json.dumps(b).lower()
        out[role] = b["token"]
    return out


def run_all() -> None:
    passed = 0

    def check(name: str, fn) -> None:
        nonlocal passed
        mock_reset()
        fn()
        passed += 1
        print(f"  [PASS {passed:02d}] {name}")

    print(f"Verifying KOTU ReturnDesk API at {BASE} (mocks at {MOCK})...")

    # 1. Health
    check("GET /api/health returns 200 ok", lambda: (
        (lambda st, b, _: (assert_eq(st, 200), assert_eq(b, {"status": "ok"})))(*http_req(BASE, "GET", "/api/health"))
    ))

    staff = staff_tokens()

    # 2. Auth & conventions
    def test_auth_errors():
        for hdr in ({}, {"Authorization": "Basic abc"}, {"Authorization": "Bearer"}, {"Authorization": "Bearer bad.jwt.tok"}):
            st, b, _ = http_req(BASE, "GET", "/api/me/orders", headers=hdr)
            assert_eq(st, 401)
            assert_eq(err_code(b), "UNAUTHENTICATED")
        # alg:none forged JWT
        none_hdr = base64.urlsafe_b64encode(b'{"alg":"none","typ":"JWT"}').decode().rstrip("=")
        none_pay = base64.urlsafe_b64encode(b'{"sub":"staff:1","role":"ADMIN","iat":1,"exp":9999999999}').decode().rstrip("=")
        st, b, _ = http_req(BASE, "GET", "/api/staff/tickets", token=f"{none_hdr}.{none_pay}.")
        assert_eq(st, 401)
        assert_eq(err_code(b), "UNAUTHENTICATED")

    check("Missing, malformed, tampered and alg:none tokens return 401 UNAUTHENTICATED", test_auth_errors)

    def test_bad_json():
        for raw in (b"", b"{bad", b'{"phone": NaN}', b'{"phone": "98765\x0043210"}'):
            st, b, _ = http_req(
                BASE, "POST", "/api/auth/otp/request", raw_body=raw, headers={"Content-Type": "application/json"}
            )
            assert_eq(st, 400)
            assert err_code(b) is not None

    check("Malformed JSON, NaN and NUL bytes return 400 (never 500)", test_bad_json)

    # 3. Webhook signature, dedup, upsert & phone formats
    def test_webhook_hmac():
        order, _ = make_order()
        st, b, _ = http_req(BASE, "POST", "/api/webhooks/shopify/orders", json_body=order)
        assert_eq(st, 401)
        assert_eq(err_code(b), "INVALID_SIGNATURE")

        st, b, _ = send_webhook(order, secret="wrong_secret")
        assert_eq(st, 401)
        assert_eq(err_code(b), "INVALID_SIGNATURE")

        # Tampered whitespace after signing
        raw = json.dumps(order).encode()
        sig = base64.b64encode(hmac.new(SECRET.encode(), raw, hashlib.sha256).digest()).decode()
        st, b, _ = http_req(
            BASE,
            "POST",
            "/api/webhooks/shopify/orders",
            raw_body=raw + b" ",
            headers={"Content-Type": "application/json", "X-Shopify-Hmac-Sha256": sig},
        )
        assert_eq(st, 401)
        assert_eq(err_code(b), "INVALID_SIGNATURE")

        # Valid HMAC over unparseable JSON -> 400 INVALID_PAYLOAD
        bad_raw = b"{not-json"
        bad_sig = base64.b64encode(hmac.new(SECRET.encode(), bad_raw, hashlib.sha256).digest()).decode()
        st, b, _ = http_req(
            BASE,
            "POST",
            "/api/webhooks/shopify/orders",
            raw_body=bad_raw,
            headers={"Content-Type": "application/json", "X-Shopify-Hmac-Sha256": bad_sig},
        )
        assert_eq(st, 400)
        assert_eq(err_code(b), "INVALID_PAYLOAD")

    check("Webhook enforces raw-body HMAC (401) before payload parsing (400)", test_webhook_hmac)

    def test_webhook_dedup_and_upsert():
        wid = str(uuid.uuid4())
        order, p10 = make_order(delivered_days_ago=None)
        order["phone"] = f"0{p10}"
        st, b, _ = send_webhook(order, webhook_id=wid)
        assert_eq(st, 200)
        assert_eq(b, {"order_id": order["id"], "duplicate": False})

        # Same webhook id again with modified body -> duplicate:true, NO side effects!
        mutated = dict(order, delivered_at=iso(now_utc() - dt.timedelta(days=1)))
        st, b, _ = send_webhook(mutated, webhook_id=wid)
        assert_eq(st, 200)
        assert_eq(b, {"order_id": order["id"], "duplicate": True})

        tok = customer_login(f"(+91) {p10[:5]}-{p10[5:]}")
        _, orders_b, _ = http_req(BASE, "GET", "/api/me/orders", token=tok)
        found = [o for o in orders_b["orders"] if o["order_id"] == order["id"]][0]
        assert found["delivered_at"] is None
        assert_eq(found["lines"][0]["ineligible_reason"], "NOT_DELIVERED")

        # New webhook id for same order id -> upserts delivered_at, duplicate:false
        st, b, _ = send_webhook(mutated, webhook_id=str(uuid.uuid4()))
        assert_eq(st, 200)
        assert_eq(b, {"order_id": order["id"], "duplicate": False})
        _, orders_b, _ = http_req(BASE, "GET", "/api/me/orders", token=tok)
        found = [o for o in orders_b["orders"] if o["order_id"] == order["id"]][0]
        assert found["delivered_at"] is not None
        assert found["lines"][0]["eligible"] is True

    check("Webhook deduplicates retries without side effects, upserts updates, and normalises phones", test_webhook_dedup_and_upsert)

    # 4. Auth edge cases
    def test_otp_and_staff_login_errors():
        for bad_phone in ("12345", "5876543210", "+1 9876543210", "abcdefghij"):
            st, b, _ = http_req(BASE, "POST", "/api/auth/otp/request", json_body={"phone": bad_phone})
            assert_eq(st, 422)
            assert_eq(err_code(b), "INVALID_PHONE")

        p10 = rand_phone10()
        http_req(BASE, "POST", "/api/auth/otp/request", json_body={"phone": p10})
        st, b, _ = http_req(BASE, "POST", "/api/auth/otp/verify", json_body={"phone": p10, "otp": "000000"})
        assert_eq(st, 401)
        assert_eq(err_code(b), "INVALID_OTP")

        st, b, _ = http_req(BASE, "POST", "/api/auth/staff/login", json_body={"email": "admin@kotu.test", "password": "wrong"})
        assert_eq(st, 401)
        assert_eq(err_code(b), "INVALID_CREDENTIALS")

        st, b, _ = http_req(BASE, "POST", "/api/auth/staff/login", json_body={"email": "nobody@kotu.test", "password": "wrong"})
        assert_eq(st, 401)
        assert_eq(err_code(b), "INVALID_CREDENTIALS")

    check("OTP and staff login reject invalid phones (422), bad OTPs (401), and bad credentials (401)", test_otp_and_staff_login_errors)

    # 5. Customer isolation & eligibility rules
    def test_customer_orders_and_eligibility():
        # Staff blocked from /api/me/orders
        st, b, _ = http_req(BASE, "GET", "/api/me/orders", token=staff["SUPPORT"])
        assert_eq(st, 403)
        assert_eq(err_code(b), "FORBIDDEN")

        p10 = rand_phone10()
        o_undeliv, _ = make_order(phone=p10, delivered_days_ago=None)
        o_old, _ = make_order(phone=p10, delivered_days_ago=15.05)
        o_ok, _ = make_order(phone=p10, delivered_days_ago=14.9)
        for o in (o_undeliv, o_old, o_ok):
            assert_eq(send_webhook(o)[0], 200)

        tok = customer_login(p10)
        other_tok = customer_login(rand_phone10())
        _, other_orders, _ = http_req(BASE, "GET", "/api/me/orders", token=other_tok)
        assert_eq(other_orders["orders"], [])

        _, my_orders, _ = http_req(BASE, "GET", "/api/me/orders", token=tok)
        by_id = {o["order_id"]: o for o in my_orders["orders"]}
        assert_eq(by_id[o_undeliv["id"]]["lines"][0]["ineligible_reason"], "NOT_DELIVERED")
        assert_eq(by_id[o_old["id"]]["lines"][0]["ineligible_reason"], "OUTSIDE_RETURN_WINDOW")
        assert_eq(by_id[o_ok["id"]]["lines"][0]["eligible"], True)

        # Trying to lodge against undelivered / old / other customer's order
        st, b, _ = http_req(
            BASE, "POST", "/api/tickets", token=tok, headers={"Idempotency-Key": str(uuid.uuid4())},
            json_body={"order_id": o_undeliv["id"], "type": "RETURN", "reason": "OTHER",
                       "items": [{"line_item_id": o_undeliv["line_items"][0]["id"], "quantity": 1}]},
        )
        assert_eq(st, 422)
        assert_eq(err_code(b), "NOT_DELIVERED")

        st, b, _ = http_req(
            BASE, "POST", "/api/tickets", token=tok, headers={"Idempotency-Key": str(uuid.uuid4())},
            json_body={"order_id": o_old["id"], "type": "RETURN", "reason": "OTHER",
                       "items": [{"line_item_id": o_old["line_items"][0]["id"], "quantity": 1}]},
        )
        assert_eq(st, 422)
        assert_eq(err_code(b), "OUTSIDE_RETURN_WINDOW")

        st, b, _ = http_req(
            BASE, "POST", "/api/tickets", token=other_tok, headers={"Idempotency-Key": str(uuid.uuid4())},
            json_body={"order_id": o_ok["id"], "type": "RETURN", "reason": "OTHER",
                       "items": [{"line_item_id": o_ok["line_items"][0]["id"], "quantity": 1}]},
        )
        assert_eq(st, 404)
        assert_eq(err_code(b), "ORDER_NOT_FOUND")

    check("Customer isolation, 15-day window, NOT_DELIVERED and cross-customer 404 ORDER_NOT_FOUND", test_customer_orders_and_eligibility)

    # 6. Lodging validation, GST live checks, idempotency & concurrency
    def test_lodge_validation_and_gst():
        lines = [
            {"id": 7101, "sku": "SHIRT", "title": "Shirt", "product_type": "SHIRT", "quantity": 2, "price": "1299.00", "total_discount": "0.00"},
            {"id": 7102, "sku": "BELT", "title": "Belt", "product_type": "BELT", "quantity": 1, "price": "499.00", "total_discount": "0.00"},
            {"id": 7103, "sku": "BLZ-5", "title": "Blazer 2500", "product_type": "BLAZER", "quantity": 1, "price": "2800.00", "total_discount": "300.00"},
            {"id": 7104, "sku": "BLZ-18", "title": "Blazer 2500.01", "product_type": "BLAZER", "quantity": 1, "price": "2800.00", "total_discount": "299.99"},
        ]
        p10 = rand_phone10()
        order, _ = make_order(phone=p10, province="HR", lines=lines)
        assert_eq(send_webhook(order)[0], 200)
        tok = customer_login(p10)

        # Missing Idempotency-Key
        st, b, _ = http_req(
            BASE, "POST", "/api/tickets", token=tok,
            json_body={"order_id": order["id"], "type": "RETURN", "reason": "OTHER", "items": [{"line_item_id": 7101, "quantity": 1}]},
        )
        assert_eq(st, 400)
        assert_eq(err_code(b), "IDEMPOTENCY_KEY_REQUIRED")

        # EXCHANGE out of scope -> 422 VALIDATION_ERROR
        st, b, _ = http_req(
            BASE, "POST", "/api/tickets", token=tok, headers={"Idempotency-Key": str(uuid.uuid4())},
            json_body={"order_id": order["id"], "type": "EXCHANGE", "reason": "WRONG_SIZE", "items": [{"line_item_id": 7101, "quantity": 1}]},
        )
        assert_eq(st, 422)
        assert_eq(err_code(b), "VALIDATION_ERROR")

        # Unknown line_item_id -> 422 VALIDATION_ERROR
        st, b, _ = http_req(
            BASE, "POST", "/api/tickets", token=tok, headers={"Idempotency-Key": str(uuid.uuid4())},
            json_body={"order_id": order["id"], "type": "RETURN", "reason": "WRONG_SIZE", "items": [{"line_item_id": 999999, "quantity": 1}]},
        )
        assert_eq(st, 422)
        assert_eq(err_code(b), "VALIDATION_ERROR")

        # Duplicate line_item_id in items trying to return 1 + 1 = 2 units of a 1-unit belt -> 422 QUANTITY_EXCEEDS_RETURNABLE
        st, b, _ = http_req(
            BASE, "POST", "/api/tickets", token=tok, headers={"Idempotency-Key": str(uuid.uuid4())},
            json_body={"order_id": order["id"], "type": "RETURN", "reason": "WRONG_SIZE",
                       "items": [{"line_item_id": 7102, "quantity": 1}, {"line_item_id": 7102, "quantity": 1}]},
        )
        assert_eq(st, 422)
        assert_eq(err_code(b), "QUANTITY_EXCEEDS_RETURNABLE")

        # Valid multi-line lodge with idempotency key
        idem = str(uuid.uuid4())
        payload = {
            "order_id": order["id"],
            "type": "RETURN",
            "reason": "WRONG_SIZE",
            "items": [
                {"line_item_id": 7101, "quantity": 1},
                {"line_item_id": 7102, "quantity": 1},
                {"line_item_id": 7103, "quantity": 1},
                {"line_item_id": 7104, "quantity": 1},
            ],
        }
        st, t1, _ = http_req(BASE, "POST", "/api/tickets", token=tok, headers={"Idempotency-Key": idem}, json_body=payload)
        assert_eq(st, 201)
        rl_by_id = {l["line_item_id"]: l for l in t1["refund"]["lines"]}
        assert_eq(rl_by_id[7101], {"line_item_id": 7101, "quantity": 1, "amount_paise": 129900, "gst_rate": 5, "taxable_paise": 123714, "cgst_paise": 3093, "sgst_paise": 3093, "igst_paise": 0})
        assert_eq(rl_by_id[7102]["gst_rate"], 18)
        assert_eq(rl_by_id[7103]["gst_rate"], 5)   # ₹2,500.00 -> 5%
        assert_eq(rl_by_id[7104]["gst_rate"], 18)  # ₹2,500.01 -> 18%

        # Replay with same Idempotency-Key even though belt/blazers now have 0 returnable units!
        st2, t2, _ = http_req(BASE, "POST", "/api/tickets", token=tok, headers={"Idempotency-Key": idem}, json_body=payload)
        assert st2 in (200, 201)
        assert_eq(t2["id"], t1["id"])

    check("Ticket validation, GST rules (HR CGST/SGST, BELT 18%, ₹2500 boundary), and idempotency replay", test_lodge_validation_and_gst)

    def test_concurrent_lodging_race():
        p10 = rand_phone10()
        lid = rand_id()
        order, _ = make_order(phone=p10, lines=[
            {"id": lid, "sku": "S", "title": "Shirt", "product_type": "SHIRT", "quantity": 1, "price": "1000.00", "total_discount": "0.00"}
        ])
        assert_eq(send_webhook(order)[0], 200)
        tok = customer_login(p10)
        body = {"order_id": order["id"], "type": "RETURN", "reason": "DEFECTIVE", "items": [{"line_item_id": lid, "quantity": 1}]}

        # 8 concurrent requests with DIFFERENT keys for 1 returnable unit -> exactly 1 wins (201), 7 get 422!
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
            futs = [
                ex.submit(http_req, BASE, "POST", "/api/tickets", token=tok, headers={"Idempotency-Key": str(uuid.uuid4())}, json_body=body)
                for _ in range(8)
            ]
            results = [f.result() for f in futs]
        wins = [r for r in results if r[0] == 201]
        losses = [r for r in results if r[0] == 422 and err_code(r[1]) == "QUANTITY_EXCEEDS_RETURNABLE"]
        assert_eq(len(wins), 1)
        assert_eq(len(losses), 7)

    check("Concurrent return requests on the last returnable unit allow at most 1 ticket (FOR UPDATE)", test_concurrent_lodging_race)

    # 7. Ticket read isolation, staff search with SQL meta-chars, state machine & concurrency
    def test_ticket_read_and_staff_search():
        p10 = rand_phone10()
        order, _ = make_order(phone=p10)
        assert_eq(send_webhook(order)[0], 200)
        tok = customer_login(p10)
        other_tok = customer_login(rand_phone10())
        lid = order["line_items"][0]["id"]
        st, t, _ = http_req(
            BASE, "POST", "/api/tickets", token=tok, headers={"Idempotency-Key": str(uuid.uuid4())},
            json_body={"order_id": order["id"], "type": "RETURN", "reason": "WRONG_SIZE", "items": [{"line_item_id": lid, "quantity": 1}]},
        )
        assert_eq(st, 201)

        # Own customer reads -> 200; other customer -> 404 TICKET_NOT_FOUND; staff -> 200
        assert_eq(http_req(BASE, "GET", f"/api/tickets/{t['id']}", token=tok)[0], 200)
        st_other, b_other, _ = http_req(BASE, "GET", f"/api/tickets/{t['id']}", token=other_tok)
        assert_eq(st_other, 404)
        assert_eq(err_code(b_other), "TICKET_NOT_FOUND")
        assert_eq(http_req(BASE, "GET", f"/api/tickets/{t['id']}", token=staff["WAREHOUSE"])[0], 200)

        # Literal q search: %, _, ', \ must NOT act as SQL wildcards or throw errors!
        for meta in ("%", "_", "'", "\\", "' OR '1'='1"):
            qs = urllib.parse.urlencode({"q": meta, "page_size": 500})
            st_s, b_s, _ = http_req(BASE, "GET", f"/api/staff/tickets?{qs}", token=staff["SUPPORT"])
            assert_eq(st_s, 200)
            assert_eq(b_s["page_size"], 100)  # capped at 100!
            assert_eq(b_s["total"], 0)

        # Searching by order name or phone substring finds exactly this ticket
        for q_hit in (order["name"], p10):
            qs = urllib.parse.urlencode({"q": q_hit})
            st_s, b_s, _ = http_req(BASE, "GET", f"/api/staff/tickets?{qs}", token=staff["SUPPORT"])
            assert_eq(st_s, 200)
            assert_eq(b_s["total"], 1)
            assert_eq(b_s["items"][0]["id"], t["id"])

    check("GET /api/tickets/{id} isolation, page_size=100 cap, and literal SQL-wildcard-proof staff search", test_ticket_read_and_staff_search)

    def test_state_machine_and_rejection_restores_units():
        p10 = rand_phone10()
        lid = rand_id()
        order, _ = make_order(phone=p10, lines=[
            {"id": lid, "sku": "S", "title": "Shirt", "product_type": "SHIRT", "quantity": 1, "price": "1299.00", "total_discount": "0.00"}
        ])
        assert_eq(send_webhook(order)[0], 200)
        tok = customer_login(p10)

        _, t, _ = http_req(
            BASE, "POST", "/api/tickets", token=tok, headers={"Idempotency-Key": str(uuid.uuid4())},
            json_body={"order_id": order["id"], "type": "RETURN", "reason": "QUALITY_ISSUE", "items": [{"line_item_id": lid, "quantity": 1}]},
        )
        tid = t["id"]

        # Wrong role: WAREHOUSE cannot approve LODGED -> WAREHOUSE_PENDING
        st, b, _ = http_req(BASE, "POST", f"/api/staff/tickets/{tid}/transition", token=staff["WAREHOUSE"], json_body={"to": "WAREHOUSE_PENDING"})
        assert_eq(st, 403)
        assert_eq(err_code(b), "FORBIDDEN")

        # Illegal jump: SUPPORT cannot jump LODGED -> TO_BE_REFUNDED
        st, b, _ = http_req(BASE, "POST", f"/api/staff/tickets/{tid}/transition", token=staff["SUPPORT"], json_body={"to": "TO_BE_REFUNDED"})
        assert_eq(st, 409)
        assert_eq(err_code(b), "INVALID_TRANSITION")

        # Rejection requires note
        st, b, _ = http_req(BASE, "POST", f"/api/staff/tickets/{tid}/transition", token=staff["SUPPORT"], json_body={"to": "REJECTED", "note": "   "})
        assert_eq(st, 422)
        assert_eq(err_code(b), "NOTE_REQUIRED")

        # Reject with note -> units become returnable again!
        st, b, _ = http_req(BASE, "POST", f"/api/staff/tickets/{tid}/transition", token=staff["SUPPORT"], json_body={"to": "REJECTED", "note": "Worn item"})
        assert_eq(st, 200)
        assert_eq(b["status"], "REJECTED")

        # Re-lodge same 1 unit -> succeeds!
        st2, t2, _ = http_req(
            BASE, "POST", "/api/tickets", token=tok, headers={"Idempotency-Key": str(uuid.uuid4())},
            json_body={"order_id": order["id"], "type": "RETURN", "reason": "QUALITY_ISSUE", "items": [{"line_item_id": lid, "quantity": 1}]},
        )
        assert_eq(st2, 201)
        tid2 = t2["id"]

        # Concurrent transition race: 8 threads try LODGED -> WAREHOUSE_PENDING; 1 gets 200, 7 get 409!
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
            futs = [
                ex.submit(http_req, BASE, "POST", f"/api/staff/tickets/{tid2}/transition", token=staff["SUPPORT"], json_body={"to": "WAREHOUSE_PENDING"})
                for _ in range(8)
            ]
            res = [f.result() for f in futs]
        assert_eq(sum(1 for r in res if r[0] == 200), 1)
        assert_eq(sum(1 for r in res if r[0] == 409 and err_code(r[1]) == "INVALID_TRANSITION"), 7)

        # SUPPORT cannot move WAREHOUSE_PENDING -> TO_BE_REFUNDED (403); WAREHOUSE can (200)
        st, b, _ = http_req(BASE, "POST", f"/api/staff/tickets/{tid2}/transition", token=staff["SUPPORT"], json_body={"to": "TO_BE_REFUNDED"})
        assert_eq(st, 403)
        assert_eq(err_code(b), "FORBIDDEN")

        st, b, _ = http_req(BASE, "POST", f"/api/staff/tickets/{tid2}/transition", token=staff["WAREHOUSE"], json_body={"to": "TO_BE_REFUNDED"})
        assert_eq(st, 200)
        assert_eq(b["status"], "TO_BE_REFUNDED")

        # ADMIN cannot transition TO_BE_REFUNDED -> CLOSED via /transition (409 INVALID_TRANSITION)
        st, b, _ = http_req(BASE, "POST", f"/api/staff/tickets/{tid2}/transition", token=staff["ADMIN"], json_body={"to": "CLOSED"})
        assert_eq(st, 409)
        assert_eq(err_code(b), "INVALID_TRANSITION")

    check("Role-gated state machine, rejection note & unit restoration, and concurrent transition race (1x200, 7x409)", test_state_machine_and_rejection_restores_units)

    # 8. Courier rate comparison: normal, slow (2s timeout), error
    def test_courier_rates_parallel_and_timeouts():
        p10 = rand_phone10()
        order, _ = make_order(phone=p10, zip_code="400001")
        assert_eq(send_webhook(order)[0], 200)
        tok = customer_login(p10)
        lid = order["line_items"][0]["id"]
        _, t, _ = http_req(
            BASE, "POST", "/api/tickets", token=tok, headers={"Idempotency-Key": str(uuid.uuid4())},
            json_body={"order_id": order["id"], "type": "RETURN", "reason": "WRONG_SIZE", "items": [{"line_item_id": lid, "quantity": 2}]},
        )
        tid = t["id"]

        # Invalid state while LODGED -> 409 INVALID_STATE
        st, b, _ = http_req(BASE, "GET", f"/api/staff/tickets/{tid}/courier-rates", token=staff["WAREHOUSE"])
        assert_eq(st, 409)
        assert_eq(err_code(b), "INVALID_STATE")

        http_req(BASE, "POST", f"/api/staff/tickets/{tid}/transition", token=staff["SUPPORT"], json_body={"to": "WAREHOUSE_PENDING"})

        # Both OK -> sorted cheapest first (SHIPDELIGHT 7600, ITHINK 8900), weight = 500 * 2 = 1000g
        st, b, _ = http_req(BASE, "GET", f"/api/staff/tickets/{tid}/courier-rates", token=staff["WAREHOUSE"])
        assert_eq(st, 200)
        assert_eq([r["courier"] for r in b["rates"]], ["SHIPDELIGHT", "ITHINK"])
        assert_eq(b["unavailable"], [])
        call = mock_calls("ithink.rates")[-1]["body"]
        assert_eq(call, {"pickup_pincode": "400001", "delivery_pincode": "121001", "weight_grams": 1000})

        # iThink hangs (6s) -> endpoint returns within ~2.1s (< 3.0s) with TIMEOUT!
        mock_config({"couriers": {"ithink": {"mode": "slow", "slow_seconds": 6}}})
        t0 = time.monotonic()
        st, b, _ = http_req(BASE, "GET", f"/api/staff/tickets/{tid}/courier-rates", token=staff["WAREHOUSE"])
        elapsed = time.monotonic() - t0
        assert_eq(st, 200)
        assert elapsed < 3.1, f"courier-rates took too long ({elapsed:.2f}s) when iThink hung"
        assert_eq([r["courier"] for r in b["rates"]], ["SHIPDELIGHT"])
        assert_eq(b["unavailable"], [{"courier": "ITHINK", "reason": "TIMEOUT"}])

        # ShipDelight errors (500) and iThink OK
        mock_reset()
        mock_config({"couriers": {"shipdelight": {"mode": "error"}}})
        st, b, _ = http_req(BASE, "GET", f"/api/staff/tickets/{tid}/courier-rates", token=staff["WAREHOUSE"])
        assert_eq(st, 200)
        assert_eq([r["courier"] for r in b["rates"]], ["ITHINK"])
        assert_eq(b["unavailable"], [{"courier": "SHIPDELIGHT", "reason": "ERROR"}])

    check("Parallel courier quotes sort rates, enforce 2s timeout (<3s total), and classify TIMEOUT vs ERROR", test_courier_rates_parallel_and_timeouts)

    # 9. Razorpay Refund: RBAC, 502 retryability, idempotency, and concurrent double-admin click!
    def test_razorpay_refund_exactly_once():
        p10 = rand_phone10()
        order, _ = make_order(phone=p10)
        assert_eq(send_webhook(order)[0], 200)
        tok = customer_login(p10)
        lid = order["line_items"][0]["id"]
        _, t, _ = http_req(
            BASE, "POST", "/api/tickets", token=tok, headers={"Idempotency-Key": str(uuid.uuid4())},
            json_body={"order_id": order["id"], "type": "RETURN", "reason": "DEFECTIVE", "items": [{"line_item_id": lid, "quantity": 1}]},
        )
        tid = t["id"]

        # RBAC: SUPPORT & WAREHOUSE get 403 FORBIDDEN
        for rname in ("SUPPORT", "WAREHOUSE"):
            st, b, _ = http_req(
                BASE, "POST", f"/api/staff/tickets/{tid}/refund", token=staff[rname],
                headers={"Idempotency-Key": str(uuid.uuid4())},
            )
            assert_eq(st, 403)
            assert_eq(err_code(b), "FORBIDDEN")

        # Missing Idempotency-Key -> 400 IDEMPOTENCY_KEY_REQUIRED
        st, b, _ = http_req(BASE, "POST", f"/api/staff/tickets/{tid}/refund", token=staff["ADMIN"])
        assert_eq(st, 400)
        assert_eq(err_code(b), "IDEMPOTENCY_KEY_REQUIRED")

        # Wrong state (LODGED) -> 409 INVALID_STATE
        st, b, _ = http_req(
            BASE, "POST", f"/api/staff/tickets/{tid}/refund", token=staff["ADMIN"],
            headers={"Idempotency-Key": str(uuid.uuid4())},
        )
        assert_eq(st, 409)
        assert_eq(err_code(b), "INVALID_STATE")

        # Advance to TO_BE_REFUNDED
        http_req(BASE, "POST", f"/api/staff/tickets/{tid}/transition", token=staff["SUPPORT"], json_body={"to": "WAREHOUSE_PENDING"})
        http_req(BASE, "POST", f"/api/staff/tickets/{tid}/transition", token=staff["WAREHOUSE"], json_body={"to": "TO_BE_REFUNDED"})

        # Razorpay error -> 502 REFUND_FAILED, ticket stays TO_BE_REFUNDED
        mock_config({"razorpay": {"mode": "error"}})
        retry_key = str(uuid.uuid4())
        st, b, _ = http_req(
            BASE, "POST", f"/api/staff/tickets/{tid}/refund", token=staff["ADMIN"],
            headers={"Idempotency-Key": retry_key},
        )
        assert_eq(st, 502)
        assert_eq(err_code(b), "REFUND_FAILED")
        _, cur, _ = http_req(BASE, "GET", f"/api/tickets/{tid}", token=staff["ADMIN"])
        assert_eq(cur["status"], "TO_BE_REFUNDED")
        assert cur["refund_id"] is None

        # Recover Razorpay and fire 8 CONCURRENT admin refund clicks with DIFFERENT keys!
        mock_reset()
        keys = [retry_key] + [str(uuid.uuid4()) for _ in range(7)]
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
            futs = [
                ex.submit(
                    http_req, BASE, "POST", f"/api/staff/tickets/{tid}/refund",
                    token=staff["ADMIN"], headers={"Idempotency-Key": k},
                )
                for k in keys
            ]
            outcomes = list(zip(keys, (f.result() for f in futs)))

        winners = [(k, r) for k, r in outcomes if r[0] == 200]
        losers = [(k, r) for k, r in outcomes if r[0] == 409]
        assert_eq(len(winners), 1)
        assert_eq(len(losers), 7)
        assert_eq(len(mock_calls("razorpay.refund")), 1)  # CRITICAL: paid out EXACTLY ONCE!

        win_key, (_, win_ticket, _) = winners[0]
        assert_eq(win_ticket["status"], "CLOSED")
        assert win_ticket["refund_id"].startswith("rfnd_")

        # Replay with winning Idempotency-Key -> 200 same response, NO second Razorpay call!
        st_rep, b_rep, _ = http_req(
            BASE, "POST", f"/api/staff/tickets/{tid}/refund", token=staff["ADMIN"],
            headers={"Idempotency-Key": win_key},
        )
        assert_eq(st_rep, 200)
        assert_eq(b_rep["refund_id"], win_ticket["refund_id"])
        assert_eq(len(mock_calls("razorpay.refund")), 1)

        # Another admin tries again with a new key after CLOSED -> 409 INVALID_STATE, NO second call!
        st_late, b_late, _ = http_req(
            BASE, "POST", f"/api/staff/tickets/{tid}/refund", token=staff["ADMIN"],
            headers={"Idempotency-Key": str(uuid.uuid4())},
        )
        assert_eq(st_late, 409)
        assert_eq(err_code(b_late), "INVALID_STATE")
        assert_eq(len(mock_calls("razorpay.refund")), 1)

    check("Razorpay refund RBAC, 502 recovery, idempotency replay, and 8-way concurrent single-payout guarantee", test_razorpay_refund_exactly_once)

    print(f"\nALL {passed} CONTRACT VERIFICATION SUITES PASSED!")


def assert_eq(actual: object, expected: object) -> None:
    assert actual == expected, f"Expected {expected!r}, got {actual!r}"


if __name__ == "__main__":
    try:
        run_all()
    except Exception as exc:
        print(f"\nVERIFICATION FAILED: {exc}", file=sys.stderr)
        raise

