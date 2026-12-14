# KOTU ReturnDesk — Engineering Write-Up

---

## 1. Solution Overview

**KOTU ReturnDesk** is a full-stack returns management system built for KOTU's online uniform store. It implements `API_CONTRACT.md` strictly across three Dockerised services orchestrated with a single `docker compose up --build` command:

1. **PostgreSQL 16 (`db`)**: Stores orders, order lines, webhook delivery IDs, staff accounts, OTP challenges, return tickets, frozen per-line GST refund breakdowns, state-transition audit events, and idempotent Razorpay payout records. Money is stored exclusively as `BIGINT` paise and timestamps as UTC `TIMESTAMPTZ`.
2. **FastAPI + psycopg 3 Backend (`api`, port `8000`)**:
   - Runs an advisory-locked forward SQL migration runner (`app/migrate.py`) and idempotent seed script (`app/seed.py`) automatically at container startup.
   - Uses explicit parameterised SQL rather than an ORM so row-level locks (`SELECT ... FOR UPDATE`), `ON CONFLICT` upserts, and atomic payout claims are transparent and auditable.
   - Isolates pure business rules (`app/money.py`, `app/phone.py`, `app/gst.py`, `app/eligibility.py`) from HTTP and database code so every paisa calculation is deterministically unit-tested.
3. **Mobile-First Parent Portal & Staff Desk (`web`, port `3000`)**:
   - Served by `nginx:1.27-alpine`, which reverse-proxies `/api/*` to `api:8000`.
   - Built specifically for a **360 px mobile viewport** (46 px touch targets, 16 px inputs to prevent mobile browser focus zoom, zero horizontal overflow, integer-only rupee formatting) walking parents through **OTP Login → My Orders → Request Return → Review Refund & GST Breakdown → Track Status**, plus a built-in **Staff Desk** switcher for interactive triage, courier comparison, and refund payout testing.

---

## 2. Edge Cases Handled and How

| Area | Edge Case | How It Is Handled |
|---|---|---|
| **Money & GST Arithmetic** | IEEE-754 float drift (`float("1299.10") * 100 == 129909.99999999999`) & Python banker's `round(2.5) == 2` | Webhook JSON numbers parse via `Decimal` (`parse_float=Decimal`); `rupees_to_paise` rejects floats/booleans/sub-paisa fractions. All division uses integer half-up rounding: `(2 * numerator + denominator) // (2 * denominator)`. |
| **GST ₹2,500 Slab Boundary** | Multi-unit discount producing fractional-paisa unit price (e.g. 2 units for ₹5,000.01 = ₹2,500.005/unit) or exact ₹2,500.00 boundary | Evaluated without division via cross-multiplication: `line_paid_paise > 250_000 * quantity`. Exact ₹2,500.00 gets 5%; ₹2,500.005 gets 18%; `product_type == "BELT"` always gets 18%. |
| **Odd Tax Split in Haryana** | Odd GST paisa total (e.g. 51 paise tax on intra-state `HR` order) | `cgst = tax // 2` (`25`), `sgst = tax - cgst` (`26`), `igst = 0`, guaranteeing `taxable + cgst + sgst + igst == amount_paise` for every integer amount. |
| **Shopify Webhook Retries & Updates** | Retried `X-Shopify-Webhook-Id` vs updated order with new webhook ID; whitespace tampering | HMAC-SHA256 is verified in constant time (`hmac.compare_digest`) against the **raw** request bytes before JSON parsing. `webhook_deliveries` claims `webhook_id` via `INSERT ... ON CONFLICT DO NOTHING`: duplicates return `duplicate: true` with zero side effects; new webhook IDs upsert the order and lines. |
| **Phone Formats** | `+91 98765 43210`, `09876543210`, `919876543210`, `(+91) 98765-43210`, non-Indian `+1...`, landlines starting `0–5` | `normalize_phone` validates allowed punctuation, verifies an explicit `+` prefix is `+91`, strips trunk prefixes (`0`, `91`, `091`, `0091`), enforces `^[6-9]\d{9}$`, and stores canonical `+91XXXXXXXXXX`. |
| **Security & Ownership Leaks** | Customer probing another customer's `order_id`, `ticket_id`, or `Idempotency-Key`; forged `alg: none` JWTs; `\u0000` NUL bytes; timing user enumeration | Foreign orders/tickets return `404 ORDER_NOT_FOUND` / `404 TICKET_NOT_FOUND` (indistinguishable from missing IDs). Idempotency keys are scoped to `(customer_phone, idempotency_key)`. JWT decode pins `algorithms=["HS256"]`. Unknown staff emails verify against a precomputed `DUMMY_PASSWORD_HASH`. JSON parser rejects `NaN`/`Infinity`/`\x00` with `400`. |
| **Concurrent Return Lodging** | Two simultaneous requests trying to return the last eligible unit, or splitting the same `line_item_id` across two entries in `items` | Repeated `line_item_id` entries are coalesced before validation. `create_ticket` locks the `orders` row (`SELECT ... FOR UPDATE`), re-checks the idempotency key under the lock, then checks `returnable_quantity` — preventing both double-spends and false `422` errors on concurrent same-key retries. |
| **Literal Staff Search** | `q` containing SQL `LIKE` wildcards (`%`, `_`, `\`) or quotes (`'`), or huge `page` causing `BIGINT` `OFFSET` overflow | Uses parameterised `strpos(lower(o.name), lower(%s)) > 0`, which has no wildcards or escape characters. Short-circuits when `offset >= total`. |
| **Concurrent State Transitions** | Two staff members clicking Approve/Reject simultaneously; rejected units needing to become returnable again | Row lock (`SELECT ... FOR UPDATE` on `tickets`) ensures one request commits `200` and the second sees the updated status and returns `409 INVALID_TRANSITION`. `units_in_open_tickets` excludes `status = 'REJECTED'`, immediately restoring returnable balance. |
| **Hanging or Failing Couriers** | One courier sleeping 6 s (`slow` mode) or returning HTTP 500 (`error` mode) | DB connection is released first; both couriers are queried concurrently via `asyncio.gather` wrapped in `asyncio.wait_for(..., timeout=2.0)`. Even a 6 s hang resolves in ~2.0 s (< 3 s requirement) with `reason: "TIMEOUT"`, while healthy quotes are sorted by `(rate_paise, eta_days)`. |
| **Concurrent Admin Refunds** | Two admins clicking Refund simultaneously (different `Idempotency-Key`s) during Razorpay's 400 ms network window, or retrying after a `502` | Two-phase claim protocol: Transaction 1 locks the ticket for < 1 ms, checks `refund_requests` for replay, verifies `TO_BE_REFUNDED`, and writes `refund_claim_key` before releasing the DB lock. A concurrent second admin sees the active claim and immediately gets `409 INVALID_STATE` with zero extra Razorpay calls. On `502 REFUND_FAILED`, the claim is cleared so the ticket stays `TO_BE_REFUNDED` and retryable. |
| **Mobile Double-Taps** | Parent tapping "Send OTP" or "Confirm & Lodge Return" twice on a slow mobile network | Single-flight `state.busy` UI lock disables buttons immediately on tap, paired with a draft-scoped `Idempotency-Key` (`UUIDv4`) persisted across network retries. |

---

## 3. Decisions Where the Contract Was Silent

1. **Token Format**: Signed `HS256` JWTs (`12h` default TTL) carrying `sub`, `role`, `iat`, `exp`, and `phone` (customers).
2. **Ticket IDs**: Positive 64-bit integers (`BIGSERIAL`), validated strictly as ASCII digits in URL paths.
3. **15-Day Window Exact Boundary**: `now - delivered_at > 15 days` is `OUTSIDE_RETURN_WINDOW`; `<= 15 days` (`15 × 24h`) is eligible.
4. **Staff Pagination Bounds**: `page_size` values above `100` are clamped to `100` (*"capped at 100"*); `page < 1`, `page_size < 1`, or unknown `status` values return `422 VALIDATION_ERROR`.
5. **Retry After `502 REFUND_FAILED`**: Only `200` refund responses are stored in `refund_requests`, allowing an admin (or client retry) to re-attempt a failed payout once Razorpay recovers.
6. **Additive Portal Endpoints**: Added `POST /api/tickets/preview` (dry-run validation + GST calculation for the parent's review screen) and `GET /api/me/tickets` (list customer's own tickets), plus extra metadata fields on Ticket objects (permitted by contract §5).

---

## 4. Known Gaps

1. **Mid-Flight Crash Between Razorpay HTTP Success and Local Commit**: If Razorpay creates the refund (`rfnd_...`) and the API container crashes or loses TCP connectivity before Transaction 2 commits `status = 'CLOSED'`, the ticket remains `TO_BE_REFUNDED` with a stamped `refund_claim_key` until the stale-claim TTL expires. Every Razorpay call already attaches `notes: {"ticket_id": <id>}` specifically to support reconciliation, but automated background reconciliation against Razorpay's `GET /payments/{id}/refunds` API is not yet wired up.
2. **Stateless Token Revocation & Rate Limiting**: JWTs remain valid until `exp` unless `JWT_SECRET` rotates, and there is no per-IP / per-phone sliding-window rate limiter on `/api/auth/otp/request` or `/api/auth/staff/login` (only a 5-attempt cap per live OTP in non-test mode).
3. **Real SMS Delivery**: Outside `APP_ENV=test`, OTPs are hashed in `otp_codes` and emitted via a structured log stub (`send_sms`) rather than an integrated DLT-registered Indian SMS provider (e.g. MSG91 / Gupshup).
4. **Order-Level vs Shipment-Level `delivered_at`**: Following the simplified webhook payload, `delivered_at` is tracked once per order rather than per split fulfillment.

---

## 5. What I Would Do Better With More Time

- **Reconciliation Worker & Razorpay Idempotency/Webhooks**: Add a background worker (and `refund.processed` webhook receiver) that reconciles tickets stuck with a stale `refund_claim_key` by querying Razorpay's refunds for `notes.ticket_id == ticket.id` before ever issuing a new refund request.
- **Automated Reverse-Pickup Booking & AWB Tracking**: Persist the warehouse's chosen courier quote, call `POST /{courier}/pickup` to generate an AWB, display pickup AWB & courier tracking link in the Parent Portal, and auto-advance sub-states from courier webhooks.
- **Rate Limiting & Refresh/Session Store**: Add Redis or PostgreSQL bucketed rate limiting on OTP requests and staff logins, plus server-side session revocation (`jti` denylist or opaque hashed session tokens).
- **Automated Browser & Load Tests**: Add Playwright end-to-end tests locked to a `360×800` mobile viewport and `locust`/`k6` concurrency benchmarks in CI.

---

## 6. Integrating Technology in Retail (Uniform & Apparel Context)

1. **School-Specific Size Recommendation & Child Growth Modelling (Preventing `WRONG_SIZE` Returns)**:
   In school uniform e-commerce, `WRONG_SIZE` is the #1 return driver, especially right before a new academic term. By combining each school's garment spec chart (chest/waist/length measurements per SKU) with a parent's prior KOTU purchase history and standard age/height growth curves ("Your child wore Size 30 last April; 84% of students move to Size 32 this term"), checkout prompts can prevent size mismatches before dispatch.
2. **Instant Inventory-Backed Size Exchanges (Integrating OMS/Fynd Live Stock)**:
   When a uniform doesn't fit two days before school reopens, a parent wants the right size fast — not a 5-day refund cycle. Integrating live SKU inventory (such as Fynd's style inventory API) into ReturnDesk lets parents convert a return into an instant 1-tap size exchange, placing a soft hold on the replacement size immediately once the reverse courier scans pickup at the doorstep.
3. **Serialized Garment QR Tags & Computer-Vision Warehouse QC**:
   Printing a low-cost serialized QR code on the wash-care label links every physical shirt, blazer, or belt to its production batch, stitching vendor, and order line. At the Faridabad warehouse bench, scanning one QR tag opens the exact return ticket, guides a 10-second mobile QC checklist with photo capture, and feeds real-time defect analytics (`DEFECTIVE` / `QUALITY_ISSUE` rates by fabric lot and vendor) back to procurement.
4. **School-Calendar Demand Sensing & Pre-Kitted Fulfilment**:
   School uniform demand is sharply seasonal and predictable by school admission rosters and weather shifts (summer vs winter blazer transitions). Integrating school partnership enrollment counts with historical SKU size curves lets warehouse ops pre-pack grade-wise uniform bundles and position safety stock in regional dark stores for same-day delivery during back-to-school peaks.

---

## 7. AI Tools Used

- **Google Antigravity (AI Coding Assistant — Claude / Gemini models)**: Used to accelerate project scaffolding, cross-check every endpoint and error code against `API_CONTRACT.md`, draft the mobile CSS layout, and build the 60-check concurrency/fault-injection verification script (`scripts/verify_full_contract.py`).
- Every architectural choice, SQL constraint, integer-paise GST formula, and concurrency protocol was designed, reviewed, tested against live Docker containers, and verified line by line.

