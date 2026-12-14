# KOTU ReturnDesk — API Contract (v1.0, 5-hour edition)

Your backend **must** implement this contract exactly. An automated acceptance suite checks it, and you will **not**
see that suite in full. A small public subset is in `public_tests/`. Paths, field names, status codes and error codes
are part of the contract. Treat this like a spec from a partner team.

Anything not specified here is your decision. Write it down in your README under **Decisions**.

**Suggested build order** (if time runs short, a correct core beats a shaky everything):
§2 webhook → §3 auth → §4 orders → §5 tickets + GST → §6–7 staff list + state machine → §8 courier rates → §9 refund.

---

## 0. Conventions

| Topic | Rule |
|---|---|
| Base path | `/api` |
| Format | JSON in, JSON out |
| Money | **Integer paise** everywhere in *your* API. Shopify sends rupee strings (`"1299.00"`). Convert them exactly, never through floats. |
| Time | ISO-8601 UTC |
| Auth | `Authorization: Bearer <token>`. You choose the token format. |
| Errors | Every non-2xx response: `{"error": {"code": "UPPER_SNAKE", "message": "human readable"}}` |
| Unauthenticated | `401 UNAUTHENTICATED` (missing, malformed or tampered token) |
| Wrong role | `403 FORBIDDEN` |
| Bad JSON body | `400` (never `500`) |
| Unknown enum / missing field | `422 VALIDATION_ERROR` |
| Ticket IDs | Integer or string, your choice. Used as-is in URLs. |

### Environment variables your app must read

| Variable | Purpose |
|---|---|
| `SHOPIFY_WEBHOOK_SECRET` | HMAC secret for Shopify webhooks |
| `COURIER_ITHINK_URL` | Base URL of the iThink Logistics API |
| `COURIER_SHIPDELIGHT_URL` | Base URL of the ShipDelight API |
| `RAZORPAY_API_URL` | Base URL of the Razorpay API |
| `APP_ENV` | When `test`, every OTP is `123456` and no SMS is sent |

### Seeded staff users (must exist after first boot)

| Email | Password | Role |
|---|---|---|
| support@kotu.test | Support@123 | SUPPORT |
| warehouse@kotu.test | Warehouse@123 | WAREHOUSE |
| admin@kotu.test | Admin@123 | ADMIN |

(These are test credentials. Store them hashed like any other password.)

---

## 1. Health

`GET /api/health` → `200 {"status": "ok"}`

---

## 2. Shopify order webhook

`POST /api/webhooks/shopify/orders` (no bearer auth)

Headers:
- `X-Shopify-Hmac-Sha256`: `base64( HMAC-SHA256(SHOPIFY_WEBHOOK_SECRET, raw_request_body) )`
- `X-Shopify-Webhook-Id`: unique per delivery. Shopify retries, so the same id can arrive more than once.

Body (simplified Shopify order):
```json
{
  "id": 550123456789,
  "name": "#KOTU1042",
  "phone": "+919876543210",
  "email": "parent@example.com",
  "created_at": "2026-12-01T10:00:00Z",
  "delivered_at": "2026-12-05T10:00:00Z",
  "razorpay_payment_id": "pay_N1a2b3c4d5e6f7",
  "shipping_address": {"province_code": "HR", "city": "Faridabad", "zip": "121002"},
  "line_items": [
    {"id": 1111, "sku": "SNS-SHIRT-WHT-32", "title": "SNS Shirt White - 32", "product_type": "SHIRT",
     "quantity": 2, "price": "1299.00", "total_discount": "0.00"}
  ]
}
```
- `delivered_at` may be `null` (not delivered yet).
- `price` is per unit and **includes GST**. `total_discount` covers the whole line (all units).

| Case | Response |
|---|---|
| Missing or invalid signature (verify against the **raw** body) | `401 INVALID_SIGNATURE` |
| Unparseable or invalid payload | `400 INVALID_PAYLOAD` |
| New delivery | `200 {"order_id": <id>, "duplicate": false}` |
| Same `X-Shopify-Webhook-Id` again | `200 {"order_id": <id>, "duplicate": true}`, with no side effects |
| Same order `id`, new webhook id (order updated) | Upsert the order → `200 … "duplicate": false` |

**Phone normalisation.** Store phones as E.164 `+91XXXXXXXXXX`. Accept `+91 98765 43210`, `919876543210`,
`09876543210`, `98765-43210` and similar. A valid Indian mobile number has 10 digits and starts with 6–9.

---

## 3. Authentication

### Customer (parent): phone OTP
- `POST /api/auth/otp/request` `{"phone": "9876543210"}` → `200 {"sent": true}`
  - Not a valid Indian mobile number → `422 INVALID_PHONE`
- `POST /api/auth/otp/verify` `{"phone": "...", "otp": "123456"}` → `200 {"token": "..."}`
  - Wrong OTP → `401 INVALID_OTP`

A customer sees only orders whose normalised phone matches their own.

### Staff: email and password
- `POST /api/auth/staff/login` `{"email", "password"}` → `200 {"token": "...", "role": "SUPPORT|WAREHOUSE|ADMIN"}`
  - Wrong credentials → `401 INVALID_CREDENTIALS`
  - Never return a password or hash in any response.

---

## 4. Customer: my orders

`GET /api/me/orders` (CUSTOMER only; staff get `403`)

```json
{"orders": [{
  "order_id": 550123456789, "name": "#KOTU1042", "delivered_at": "2026-12-05T10:00:00Z",
  "lines": [{"line_item_id": 1111, "sku": "SNS-SHIRT-WHT-32", "title": "SNS Shirt White - 32",
             "quantity": 2, "returnable_quantity": 2, "eligible": true, "ineligible_reason": null}]
}]}
```

| Rule | `ineligible_reason` |
|---|---|
| `delivered_at` is null | `NOT_DELIVERED` |
| More than **15 days** (15 × 24h) since `delivered_at` | `OUTSIDE_RETURN_WINDOW` |
| `returnable_quantity` = 0 | `FULLY_RETURNED` |

`returnable_quantity = quantity − units of that line in this order's tickets that are not REJECTED`.

---

## 5. Lodge a return (customer)

`POST /api/tickets` (CUSTOMER). The header `Idempotency-Key: <uuid>` is **required** (`400 IDEMPOTENCY_KEY_REQUIRED`).

```json
{"order_id": 550123456789,
 "type": "RETURN",
 "reason": "WRONG_SIZE | DEFECTIVE | QUALITY_ISSUE | OTHER",
 "items": [{"line_item_id": 1111, "quantity": 1}],
 "note": "optional"}
```
Only `RETURN` is in scope. Any other `type` → `422 VALIDATION_ERROR`.

Validation (the first rule that fails decides the response):
| Condition | Response |
|---|---|
| Bad enum, empty `items`, unknown line, quantity < 1 | `422 VALIDATION_ERROR` |
| Order doesn't exist **or doesn't belong to this customer** | `404 ORDER_NOT_FOUND` |
| Not delivered / outside the window | `422 NOT_DELIVERED` / `422 OUTSIDE_RETURN_WINDOW` |
| Quantity > returnable quantity | `422 QUANTITY_EXCEEDS_RETURNABLE` |

Success → `201` with the **Ticket**. If the same customer repeats the request with the **same** `Idempotency-Key`,
return the same ticket (`200` or `201`) and create nothing new.

### Ticket object
```json
{
  "id": 42, "order_id": 550123456789, "type": "RETURN", "reason": "WRONG_SIZE", "status": "LODGED",
  "items": [{"line_item_id": 1111, "quantity": 1}],
  "refund": {
    "amount_paise": 129900,
    "lines": [{"line_item_id": 1111, "quantity": 1, "amount_paise": 129900, "gst_rate": 5,
               "taxable_paise": 123714, "cgst_paise": 3093, "sgst_paise": 3093, "igst_paise": 0}]
  },
  "refund_id": null, "created_at": "2026-12-08T09:12:44Z"
}
```
Extra fields are fine.

### Refund and GST rules (KOTU business logic: implement these exactly)
Do all the maths in integer paise. "Round" means round **half up** to the nearest paisa.

1. `line_paid = price × quantity − total_discount`
2. Refund for `k` units of that line: `amount = round(line_paid × k / quantity)`
3. The GST rate is **18%** if `product_type == "BELT"` **or** the discounted unit price (`line_paid / quantity`) is
   **greater than ₹2,500**. Otherwise it is **5%**.
4. Prices include GST: `taxable = round(amount × 100 / (100 + rate))`, `tax = amount − taxable`
5. The warehouse is in Faridabad, Haryana. If `shipping_address.province_code == "HR"`:
   `cgst = floor(tax / 2)`, `sgst = tax − cgst`, `igst = 0`. Otherwise `igst = tax` and `cgst = sgst = 0`.
6. `refund.amount_paise` is the sum of the line amounts. Shipping is never refunded.

Worked example (the object above): a ₹1,299 shirt to HR, 1 unit → amount 129900, rate 5% →
taxable round(129900×100/105) = 123714, tax 6186 → CGST 3093 / SGST 3093.

---

## 6. Read a ticket

`GET /api/tickets/{id}` → Ticket. A customer can read only their own tickets. Any other ticket → `404 TICKET_NOT_FOUND`
(do not reveal that it exists). Staff can read all tickets.

## 7. Staff: list and state machine

`GET /api/staff/tickets?status=&q=&page=1&page_size=20` (SUPPORT, WAREHOUSE, ADMIN)
```json
{"items": [Ticket, ...], "page": 1, "page_size": 20, "total": 57}
```
- Newest first (`created_at` descending, then `id` descending)
- `q` = a **literal** substring match on the order name (e.g. `#KOTU1042`) or the customer phone. Characters like
  `%`, `_` and `'` are plain text.
- `page_size` is capped at 100.

`POST /api/staff/tickets/{id}/transition` `{"to": "STATUS", "note": "optional"}` → the updated Ticket

```
LODGED ──► WAREHOUSE_PENDING ──► TO_BE_REFUNDED ──(refund endpoint only)──► CLOSED
   └──► REJECTED
```

| From → To | Allowed roles | Extra rules |
|---|---|---|
| LODGED → WAREHOUSE_PENDING | SUPPORT, ADMIN | |
| LODGED → REJECTED | SUPPORT, ADMIN | `note` is required, else `422 NOTE_REQUIRED`. Rejected units become returnable again. |
| WAREHOUSE_PENDING → TO_BE_REFUNDED | WAREHOUSE, ADMIN | |

- Any other transition (including TO_BE_REFUNDED → CLOSED here) → `409 INVALID_TRANSITION`
- A legal transition by the wrong role → `403 FORBIDDEN`
- **Concurrency:** if two requests try the same transition at the same moment, exactly one succeeds. The other gets `409`.

---

## 8. Courier rate comparison (iThink + ShipDelight)

`GET /api/staff/tickets/{id}/courier-rates` (staff). The ticket must be `WAREHOUSE_PENDING`, else `409 INVALID_STATE`.

Call **both** couriers **in parallel**: `POST {COURIER_*_URL}/rates`
```json
{"pickup_pincode": "<order shipping zip>", "delivery_pincode": "121001", "weight_grams": 500 * total_units_in_ticket}
```
Courier response: `{"rate_paise": 8900, "eta_days": 3}`

Give each courier a **2-second timeout**. Return within about 3 seconds even when a courier hangs:
```json
{"rates": [{"courier": "SHIPDELIGHT", "rate_paise": 7600, "eta_days": 4},
           {"courier": "ITHINK", "rate_paise": 8900, "eta_days": 3}],
 "unavailable": [{"courier": "ITHINK", "reason": "TIMEOUT | ERROR"}]}
```
Sort by `rate_paise` ascending, then `eta_days` ascending. Courier names are `ITHINK` and `SHIPDELIGHT`.

---

## 9. Refund (Razorpay)

`POST /api/staff/tickets/{id}/refund` (ADMIN only). The header `Idempotency-Key` is required (`400 IDEMPOTENCY_KEY_REQUIRED`).
- The ticket must be `TO_BE_REFUNDED`, else `409 INVALID_STATE`
- Call `POST {RAZORPAY_API_URL}/payments/{razorpay_payment_id}/refund` `{"amount": <refund.amount_paise>, "notes": {"ticket_id": ...}}`
  → `{"id": "rfnd_…", "status": "processed", ...}`
- Success → `200` Ticket with `status: "CLOSED"` and `refund_id` set
- A retry with the same `Idempotency-Key` → the same response, **with no second Razorpay call**
- **If two admins click at the same moment (different keys), the money must go out exactly once.** The losing request gets `409`.
- Razorpay error → `502 REFUND_FAILED`. The ticket stays `TO_BE_REFUNDED` and can be retried.

---

## 10. Error code index

`UNAUTHENTICATED` · `FORBIDDEN` · `VALIDATION_ERROR` · `INVALID_SIGNATURE` · `INVALID_PAYLOAD` · `INVALID_PHONE` ·
`INVALID_OTP` · `INVALID_CREDENTIALS` · `ORDER_NOT_FOUND` · `TICKET_NOT_FOUND` · `NOT_DELIVERED` ·
`OUTSIDE_RETURN_WINDOW` · `QUANTITY_EXCEEDS_RETURNABLE` · `IDEMPOTENCY_KEY_REQUIRED` · `INVALID_TRANSITION` ·
`NOTE_REQUIRED` · `INVALID_STATE` · `REFUND_FAILED`
