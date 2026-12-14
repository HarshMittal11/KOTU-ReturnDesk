#!/usr/bin/env python3
"""
KOTU ReturnDesk - mock external services (stdlib only, Python 3.10+).

Simulates the third-party systems the ReturnDesk backend must integrate with:

  Couriers      POST /ithink/rates   POST /shipdelight/rates
  Razorpay      POST /razorpay/payments/{payment_id}/refund
  (It also serves pickup and Fynd inventory endpoints. Those are not part of this assignment.)

Point your app at it with:
  COURIER_ITHINK_URL=http://<host>:9100/ithink
  COURIER_SHIPDELIGHT_URL=http://<host>:9100/shipdelight
  RAZORPAY_API_URL=http://<host>:9100/razorpay

Control endpoints (used by the test suite; you may use them while developing):
  POST /__control/reset              -> restore defaults, clear call log
  POST /__control/config   {json}    -> deep-merge into config (see DEFAULT_CONFIG)
  GET  /__control/calls              -> every call received since last reset

Run:  python3 mock_server.py --port 9100
"""
import argparse
import copy
import json
import re
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

DEFAULT_CONFIG = {
    # mode: "ok" | "slow" (sleeps slow_seconds then answers) | "error" (HTTP 500)
    "couriers": {
        "ithink": {"mode": "ok", "rate_paise": 8900, "eta_days": 3, "slow_seconds": 6, "pickup_mode": "ok"},
        "shipdelight": {"mode": "ok", "rate_paise": 7600, "eta_days": 4, "slow_seconds": 6, "pickup_mode": "ok"},
    },
    # style -> {sku: available_units}
    "inventory": {
        "SNS-SHIRT-WHT": {"SNS-SHIRT-WHT-28": 5, "SNS-SHIRT-WHT-30": 0, "SNS-SHIRT-WHT-32": 12, "SNS-SHIRT-WHT-34": 1},
        "SNS-TROUSER-GRY": {"SNS-TROUSER-GRY-26": 4, "SNS-TROUSER-GRY-28": 4, "SNS-TROUSER-GRY-30": 0},
        "SNS-BLAZER-NVY": {"SNS-BLAZER-NVY-36": 2, "SNS-BLAZER-NVY-38": 0, "SNS-BLAZER-NVY-40": 3},
        "SNS-BELT-BLK": {"SNS-BELT-BLK-S": 10, "SNS-BELT-BLK-M": 10},
    },
    # mode: "ok" | "error"; delay_seconds widens race windows on purpose
    "razorpay": {"mode": "ok", "delay_seconds": 0.4},
}

_lock = threading.Lock()
_state = {"config": copy.deepcopy(DEFAULT_CONFIG), "calls": []}


def _merge(dst, src):
    for k, v in src.items():
        if isinstance(v, dict) and isinstance(dst.get(k), dict):
            _merge(dst[k], v)
        else:
            dst[k] = v


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # keep output quiet
        pass

    # ---------- helpers ----------
    def _body(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        try:
            return json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            return {"__invalid_json__": raw.decode(errors="replace")}

    def _send(self, status, payload):
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _record(self, service, body):
        with _lock:
            _state["calls"].append({
                "service": service, "method": self.command, "path": self.path,
                "body": body, "at": time.time(),
            })

    # ---------- routing ----------
    def do_GET(self):
        if self.path == "/__control/calls":
            with _lock:
                return self._send(200, {"calls": list(_state["calls"])})
        m = re.fullmatch(r"/fynd/styles/([A-Za-z0-9\-]+)/inventory", self.path)
        if m:
            style = m.group(1)
            self._record("fynd.inventory", {"style": style})
            with _lock:
                inv = _state["config"]["inventory"].get(style)
            if inv is None:
                return self._send(404, {"error": "STYLE_NOT_FOUND"})
            return self._send(200, {"style": style, "items": [{"sku": s, "available": q} for s, q in inv.items()]})
        if self.path == "/health":
            return self._send(200, {"status": "ok"})
        self._send(404, {"error": "NOT_FOUND"})

    def do_POST(self):
        body = self._body()
        if self.path == "/__control/reset":
            with _lock:
                _state["config"] = copy.deepcopy(DEFAULT_CONFIG)
                _state["calls"] = []
            return self._send(200, {"ok": True})
        if self.path == "/__control/config":
            with _lock:
                _merge(_state["config"], body)
            return self._send(200, {"ok": True})

        m = re.fullmatch(r"/(ithink|shipdelight)/(rates|pickup)", self.path)
        if m:
            courier, action = m.groups()
            self._record(f"{courier}.{action}", body)
            with _lock:
                cfg = dict(_state["config"]["couriers"][courier])
            mode = cfg["mode"] if action == "rates" else cfg["pickup_mode"]
            if mode == "slow":
                time.sleep(cfg["slow_seconds"])
            if mode == "error":
                return self._send(500, {"error": "UPSTREAM_FAILURE"})
            if action == "rates":
                missing = [k for k in ("pickup_pincode", "delivery_pincode", "weight_grams") if k not in body]
                if missing:
                    return self._send(400, {"error": "MISSING_FIELDS", "fields": missing})
                return self._send(200, {"rate_paise": cfg["rate_paise"], "eta_days": cfg["eta_days"]})
            prefix = "ITK" if courier == "ithink" else "SDL"
            return self._send(200, {"awb": f"{prefix}{uuid.uuid4().int % 10**10:010d}"})

        m = re.fullmatch(r"/razorpay/payments/([A-Za-z0-9_]+)/refund", self.path)
        if m:
            self._record("razorpay.refund", {"payment_id": m.group(1), **body})
            with _lock:
                cfg = dict(_state["config"]["razorpay"])
            time.sleep(cfg.get("delay_seconds", 0))
            if cfg["mode"] == "error":
                return self._send(500, {"error": {"code": "SERVER_ERROR"}})
            if not isinstance(body.get("amount"), int) or body["amount"] <= 0:
                return self._send(400, {"error": {"code": "BAD_REQUEST_ERROR", "description": "amount must be positive integer paise"}})
            return self._send(200, {"id": f"rfnd_{uuid.uuid4().hex[:14]}", "entity": "refund",
                                    "amount": body["amount"], "payment_id": m.group(1), "status": "processed"})
        self._send(404, {"error": "NOT_FOUND"})


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=9100)
    a = ap.parse_args()
    srv = ThreadingHTTPServer((a.host, a.port), Handler)
    srv.daemon_threads = True
    print(f"KOTU mock services listening on http://{a.host}:{a.port}")
    srv.serve_forever()


if __name__ == "__main__":
    main()
