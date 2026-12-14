"""
KOTU ReturnDesk acceptance suite - shared fixtures, helpers and weighted scoring.

Env:
  CANDIDATE_URL   base URL of the candidate app       (default http://localhost:8000)
  MOCK_URL        base URL of mock_server.py          (default http://localhost:9100)
  WEBHOOK_SECRET  must equal the app's SHOPIFY_WEBHOOK_SECRET (default kotu_test_secret)
  SCORE_REPORT    where to write the JSON score report (default score_report.json)
"""
import base64
import datetime as dt
import hashlib
import hmac
import json
import os
import random
import uuid
from collections import defaultdict

import httpx
import pytest

BASE = os.environ.get("CANDIDATE_URL", "http://localhost:8000").rstrip("/")
MOCK = os.environ.get("MOCK_URL", "http://localhost:9100").rstrip("/")
SECRET = os.environ.get("WEBHOOK_SECRET", "kotu_test_secret")

STAFF = {
    "SUPPORT": ("support@kotu.test", "Support@123"),
    "WAREHOUSE": ("warehouse@kotu.test", "Warehouse@123"),
    "ADMIN": ("admin@kotu.test", "Admin@123"),
}
TEST_OTP = "123456"


# --------------------------------------------------------------------------- helpers
def now_utc():
    return dt.datetime.now(dt.timezone.utc)


def iso(t):
    return t.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def rand_phone10():
    return "9" + "".join(random.choice("0123456789") for _ in range(9))


def rand_id():
    return random.randint(10**11, 10**12 - 1)


def err_code(resp):
    try:
        return resp.json()["error"]["code"]
    except Exception:
        return None


class Api:
    def __init__(self):
        self.c = httpx.Client(base_url=BASE, timeout=15)

    def req(self, method, path, token=None, **kw):
        headers = kw.pop("headers", {}) or {}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return self.c.request(method, path, headers=headers, **kw)

    # ---- webhook
    def send_order(self, order, webhook_id=None, secret=SECRET, tamper=None):
        raw = json.dumps(order, separators=(",", ":")).encode()
        sig = base64.b64encode(hmac.new(secret.encode(), raw, hashlib.sha256).digest()).decode()
        if tamper is not None:
            raw = tamper(raw)
        return self.c.post(
            "/api/webhooks/shopify/orders",
            content=raw,
            headers={
                "Content-Type": "application/json",
                "X-Shopify-Hmac-Sha256": sig,
                "X-Shopify-Webhook-Id": webhook_id or str(uuid.uuid4()),
            },
        )

    # ---- auth
    def customer_token(self, phone):
        r = self.c.post("/api/auth/otp/request", json={"phone": phone})
        assert r.status_code == 200, f"otp/request failed: {r.status_code} {r.text}"
        r = self.c.post("/api/auth/otp/verify", json={"phone": phone, "otp": TEST_OTP})
        assert r.status_code == 200, f"otp/verify failed: {r.status_code} {r.text}"
        return r.json()["token"]

    def staff_token(self, role):
        email, pw = STAFF[role]
        r = self.c.post("/api/auth/staff/login", json={"email": email, "password": pw})
        assert r.status_code == 200, f"staff login failed for {role}: {r.status_code} {r.text}"
        return r.json()["token"]

    # ---- tickets
    def create_ticket(self, token, body, key=None):
        return self.req("POST", "/api/tickets", token, json=body,
                        headers={"Idempotency-Key": key or str(uuid.uuid4())})

    def transition(self, token, tid, to, note=None):
        body = {"to": to}
        if note is not None:
            body["note"] = note
        return self.req("POST", f"/api/staff/tickets/{tid}/transition", token, json=body)


class Mock:
    def __init__(self):
        self.c = httpx.Client(base_url=MOCK, timeout=10)

    def reset(self):
        self.c.post("/__control/reset").raise_for_status()

    def config(self, patch):
        self.c.post("/__control/config", json=patch).raise_for_status()

    def calls(self, service=None):
        calls = self.c.get("/__control/calls").json()["calls"]
        return [c for c in calls if service is None or c["service"] == service]


def make_order(phone10=None, delivered_days_ago=3.0, province="DL", zip_code="110017", lines=None,
               phone_format=None, payment_id=None):
    """Build a simplified Shopify order payload. Money is rupee strings, like Shopify."""
    phone10 = phone10 or rand_phone10()
    phone = phone_format(phone10) if phone_format else f"+91{phone10}"
    oid = rand_id()
    if lines is None:
        lines = [
            {"sku": "SNS-SHIRT-WHT-32", "title": "SNS Shirt White - 32", "product_type": "SHIRT",
             "quantity": 2, "price": "1299.00", "total_discount": "0.00"},
            {"sku": "SNS-TROUSER-GRY-28", "title": "SNS Trouser Grey - 28", "product_type": "TROUSER",
             "quantity": 1, "price": "1499.00", "total_discount": "150.00"},
        ]
    line_items = []
    for ln in lines:
        li = dict(ln)
        li.setdefault("id", rand_id())
        line_items.append(li)
    delivered = None if delivered_days_ago is None else iso(now_utc() - dt.timedelta(days=delivered_days_ago))
    return {
        "id": oid,
        "name": f"#KOTU{oid % 100000}",
        "phone": phone,
        "email": f"parent{oid % 10000}@example.com",
        "created_at": iso(now_utc() - dt.timedelta(days=(delivered_days_ago or 0) + 4)),
        "delivered_at": delivered,
        "razorpay_payment_id": payment_id or f"pay_{uuid.uuid4().hex[:14]}",
        "shipping_address": {"province_code": province, "city": "Test City", "zip": zip_code},
        "line_items": line_items,
    }, phone10


# --------------------------------------------------------------------------- fixtures
@pytest.fixture(scope="session")
def api():
    return Api()


@pytest.fixture(scope="session")
def mock():
    return Mock()


@pytest.fixture(autouse=True)
def _reset_mocks(mock):
    mock.reset()
    yield


@pytest.fixture
def customer(api):
    """A customer with one delivered, eligible order. Returns dict(order, phone, token)."""
    order, phone = make_order()
    r = api.send_order(order)
    assert r.status_code == 200, f"webhook failed: {r.status_code} {r.text}"
    return {"order": order, "phone": phone, "token": api.customer_token(phone)}


@pytest.fixture(scope="session")
def staff(api):
    return {role: api.staff_token(role) for role in STAFF}


def lodge(api, customer, type_="RETURN", reason="WRONG_SIZE", line_index=0, qty=1, exchange_sku=None):
    li = customer["order"]["line_items"][line_index]
    item = {"line_item_id": li["id"], "quantity": qty}
    if exchange_sku:
        item["exchange_sku"] = exchange_sku
    r = api.create_ticket(customer["token"], {
        "order_id": customer["order"]["id"], "type": type_, "reason": reason, "items": [item]})
    assert r.status_code in (200, 201), f"ticket create failed: {r.status_code} {r.text}"
    return r.json()


def advance_to_warehouse(api, staff, ticket):
    r = api.transition(staff["SUPPORT"], ticket["id"], "WAREHOUSE_PENDING")
    assert r.status_code == 200, r.text


# --------------------------------------------------------------------------- scoring
def pytest_configure(config):
    config.addinivalue_line("markers", "weight(n): points this test is worth")
    config.addinivalue_line("markers", "critical: failing this is a red flag regardless of total score")


_results = []


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    rep = outcome.get_result()
    if rep.when == "call" or (rep.when == "setup" and rep.outcome != "passed"):
        w = item.get_closest_marker("weight")
        _results.append({
            "test": item.nodeid,
            "category": getattr(item.module, "CATEGORY", item.module.__name__),
            "weight": w.args[0] if w else 1,
            "critical": item.get_closest_marker("critical") is not None,
            "passed": rep.outcome == "passed",
            "doc": (item.function.__doc__ or "").strip().splitlines()[0] if item.function.__doc__ else "",
        })


def pytest_sessionfinish(session, exitstatus):
    if not _results:
        return
    by_cat = defaultdict(lambda: [0, 0])
    for r in _results:
        by_cat[r["category"]][1] += r["weight"]
        if r["passed"]:
            by_cat[r["category"]][0] += r["weight"]
    got = sum(v[0] for v in by_cat.values())
    total = sum(v[1] for v in by_cat.values())
    crit_fail = [r for r in _results if r["critical"] and not r["passed"]]
    report = {
        "candidate_url": BASE,
        "generated_at": iso(now_utc()),
        "score": got, "max": total, "percent": round(100 * got / total, 1) if total else 0,
        "categories": {k: {"score": v[0], "max": v[1]} for k, v in sorted(by_cat.items())},
        "critical_failures": [r["test"] for r in crit_fail],
        "tests": _results,
    }
    with open(os.environ.get("SCORE_REPORT", "score_report.json"), "w") as f:
        json.dump(report, f, indent=2)

    tw = session.config.get_terminal_reporter() if hasattr(session.config, "get_terminal_reporter") else None
    lines = ["", "=" * 64, " KOTU ReturnDesk - automated acceptance score", "=" * 64]
    for k, v in sorted(by_cat.items()):
        lines.append(f"  {k:<34} {v[0]:>4} / {v[1]:<4}")
    lines += ["-" * 64, f"  {'TOTAL':<34} {got:>4} / {total:<4}  ({report['percent']}%)"]
    if crit_fail:
        lines.append(f"  CRITICAL FAILURES ({len(crit_fail)}):")
        lines += [f"    x {r['test'].split('::')[-1]}  - {r['doc']}" for r in crit_fail]
    else:
        lines.append("  No critical failures.")
    lines.append("=" * 64)
    print("\n".join(lines))
