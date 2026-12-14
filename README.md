# KOTU ReturnDesk

A mobile-first uniform returns portal and role-gated operations backend for **KOTU's online school uniform store**, implementing [`API_CONTRACT.md`](API_CONTRACT.md) in full.

- **Parents** sign in via phone OTP, inspect order return eligibility (15-day post-delivery window), preview exact integer-paise GST refund breakdowns (5% vs 18%, intra-state Haryana CGST/SGST vs inter-state IGST), lodge idempotent return tickets, and track status on a 360 px mobile screen.
- **KOTU Staff** (`SUPPORT`, `WAREHOUSE`, `ADMIN`) search and filter tickets, advance tickets through a concurrency-safe state machine, compare live **iThink** and **ShipDelight** reverse-pickup rates in parallel with 2-second timeouts, and issue **exactly-once** **Razorpay** refunds.

---

## Quick Start (One Command)

### Prerequisites
- Docker & Docker Compose v2
- Python 3.10+ (only if running `mocks/mock_server.py` directly on your host; alternatively use the built-in `--profile mocks` service below)

### Option A — Mock services on host + One-command Docker Compose (matches Candidate Kit)

1. **Terminal 1 — Start the mock couriers & Razorpay service on port `9100`:**
   ```bash
   python3 mocks/mock_server.py --port 9100
   ```

2. **Terminal 2 — Start PostgreSQL, Backend API (`:8000`), and Parent Portal (`:3000`):**
   ```bash
   docker compose up --build
   ```
   *(Optional: copy `.env.example` to `.env` if you want to customize environment variables; safe defaults are wired into `docker-compose.yml` so a fresh clone boots with zero manual setup.)*

### Option B — Everything inside Docker (including mocks on `:9100`)

```bash
docker compose --profile mocks up --build
```

Once booted (migrations and seed data run automatically on startup):
- **Parent Portal & Staff Desk Web App:** http://localhost:3000
- **Backend API & OpenAPI Docs:** http://localhost:8000/api/health · http://localhost:8000/docs
- **Mock Services (iThink, ShipDelight, Razorpay):** http://localhost:9100/health

---

## Demo & Seeded Credentials

### Parent Portal (http://localhost:3000)
When `SEED_DEMO_DATA=true` (default) and `APP_ENV=test` (default):
- **Demo Phone:** `9000012345` (or `+91 90000 12345`)
- **Test OTP:** `123456`
- Includes 4 demo orders covering: intra-state Haryana (`HR`) mixed 5%/18% items, inter-state Delhi (`DL`), not-yet-delivered (`NOT_DELIVERED`), and >15-day expired window (`OUTSIDE_RETURN_WINDOW`).

### Seeded Staff Accounts (API & Staff Desk tab at http://localhost:3000)
| Role | Email | Password | Capabilities |
|---|---|---|---|
| `SUPPORT` | `support@kotu.test` | `Support@123` | List/search tickets, approve (`LODGED → WAREHOUSE_PENDING`) or reject with note (`LODGED → REJECTED`), view courier rates |
| `WAREHOUSE` | `warehouse@kotu.test` | `Warehouse@123` | List/search tickets, compare courier rates, mark inspected (`WAREHOUSE_PENDING → TO_BE_REFUNDED`) |
| `ADMIN` | `admin@kotu.test` | `Admin@123` | All transitions, courier rates, and Razorpay payout (`POST /api/staff/tickets/{id}/refund` → `CLOSED`) |

---

## Running Tests

### 1. Unit Tests (GST Refund Rules, Exact Paise Conversion, Phone E.164, Eligibility)
Run inside the running `api` container:
```bash
docker compose exec api pytest
```
Or directly on the host with standard-library `unittest` (no `pip install` needed):
```bash
cd backend && python3 -m unittest discover -v -s tests
```

### 2. Public Smoke Suite (5 acceptance smoke tests)
```bash
cd public_tests
pip install -r requirements.txt
CANDIDATE_URL=http://localhost:8000 MOCK_URL=http://localhost:9100 pytest -q
```

### 3. Full Contract, Security, Concurrency & Failure-Mode Verifier (stdlib only)
```bash
python3 scripts/verify_full_contract.py
```

---

## Project Layout

```text
returndesk/
├── backend/
│   ├── Dockerfile
│   ├── requirements.txt
│   ├── app/
│   │   ├── main.py              # FastAPI lifespan (wait DB -> migrate -> pool -> seed)
│   │   ├── config.py            # Environment settings
│   │   ├── db.py                # psycopg3 connection pool & transaction context
│   │   ├── migrate.py           # Advisory-locked SQL migration runner
│   │   ├── migrations/
│   │   │   └── 001_init.sql     # PostgreSQL schema, constraints & indexes
│   │   ├── errors.py            # Uniform {"error": {"code", "message"}} handlers
│   │   ├── money.py             # Exact Decimal-based rupee -> integer paise parser
│   │   ├── phone.py             # Indian mobile E.164 (+91XXXXXXXXXX) normaliser
│   │   ├── gst.py               # Pure integer-paise KOTU GST & pro-rata refund engine
│   │   ├── eligibility.py       # 15-day return window & returnable quantity logic
│   │   ├── security.py          # PBKDF2-SHA256 passwords, HS256 JWTs, Shopify HMAC
│   │   ├── deps.py              # Auth/RBAC dependencies, strict JSON & NUL-byte guard
│   │   ├── schemas.py           # Strict Pydantic v2 request schemas
│   │   ├── seed.py              # Idempotent staff & optional demo order seeding
│   │   ├── routers/             # health, webhooks, auth, customer, staff endpoints
│   │   └── services/            # shopify, orders, tickets, staff, couriers, razorpay
│   └── tests/
│       └── test_gst.py          # Unit tests for GST calculation & domain helpers
├── web/
│   ├── Dockerfile               # nginx:1.27-alpine serving static UI + /api proxy
│   ├── nginx.conf
│   └── public/                  # 360 px mobile-first Parent Portal & Staff Desk
├── docs/
│   ├── WRITEUP.md               # Assignment write-up source
│   ├── WRITEUP.pdf              # Write-up deliverable (PDF)
│   └── WRITEUP.docx             # Write-up deliverable (DOCX)
├── scripts/
│   └── verify_full_contract.py  # End-to-end contract, concurrency & fault verifier
├── mocks/mock_server.py         # Provided mock iThink, ShipDelight & Razorpay server
├── public_tests/                # Provided 5 public acceptance smoke tests
├── docker-compose.yml
└── .env.example
```

---

## Decisions (Where `API_CONTRACT.md` Is Silent)

1. **Bearer Token Format (`JWT`, `HS256`, 12h TTL):**
   - Stateless `HS256` JWTs containing `sub`, `role` (`CUSTOMER | SUPPORT | WAREHOUSE | ADMIN`), `iat`, `exp`, and `phone` (for customers). Algorithm is pinned to `["HS256"]` on decode to block `alg: none` and algorithm-confusion attacks. If `JWT_SECRET` is unset, an ephemeral 48-byte random key is generated at startup.
2. **Ticket IDs:**
   - Auto-incrementing 64-bit positive integers (`BIGSERIAL`), accepted as integer path segments in URLs and passed in `notes.ticket_id` to Razorpay. Non-numeric or out-of-range ticket IDs in URLs return `404 TICKET_NOT_FOUND`.
3. **15-Day Return Window Boundary:**
   - The contract specifies *"More than 15 days (15 × 24h) since `delivered_at` → `OUTSIDE_RETURN_WINDOW`"*. An order at exactly `15 × 24h` (`now - delivered_at <= 15 days`) is treated as eligible; `1 microsecond` past `15 × 24h` is `OUTSIDE_RETURN_WINDOW`.
4. **GST ₹2,500 Threshold Comparison Without Division Rounding:**
   - *"discounted unit price (`line_paid / quantity`) is greater than ₹2,500"* is evaluated via exact cross-multiplication `line_paid_paise > 250_000 * quantity`, avoiding any intermediate division truncation (e.g. 2 units totalling ₹5,000.01 = ₹2,500.005/unit → 18% GST; ₹2,500.00/unit exactly → 5% GST).
5. **Duplicate `line_item_id` Entries in a Single `POST /api/tickets` Payload:**
   - Repeated `line_item_id` entries in `items` are coalesced by summing their requested quantities before checking `returnable_quantity` and computing pro-rata GST, so callers cannot bypass `QUANTITY_EXCEEDS_RETURNABLE` by splitting a line across two entries.
6. **Idempotency Scoping & Replay Semantics:**
   - Customer ticket idempotency (`POST /api/tickets`) is scoped per `(customer_phone, idempotency_key)` so one customer can never probe another customer's ticket by colliding keys. Replays return `200` with the original Ticket even if the line's `returnable_quantity` has since dropped to `0`.
   - Admin refund idempotency (`POST /api/staff/tickets/{id}/refund`) is scoped per `(ticket_id, idempotency_key)` and only caches `200` successes. Failed Razorpay attempts (`502 REFUND_FAILED`) release their in-flight claim so the ticket stays `TO_BE_REFUNDED` and can be retried with the same or a new key.
7. **Concurrent Admin Refunds Without Holding DB Locks Across Network I/O:**
   - Instead of holding a PostgreSQL `FOR UPDATE` transaction open during the external Razorpay HTTP call, the winning request atomically stamps `refund_claim_key` on the ticket in a sub-millisecond transaction, calls Razorpay outside any DB transaction, and then finalizes `status = 'CLOSED'` + `refund_id` + `refund_requests`. A second admin clicking concurrently with a different key immediately receives `409 INVALID_STATE` without issuing a second Razorpay request.
8. **`GET /api/staff/tickets` Query Edge Cases:**
   - `page_size > 100` is clamped to `100` (contract: *"`page_size` is capped at 100"*); `page < 1`, `page_size < 1`, or an unknown `status` enum returns `422 VALIDATION_ERROR`.
   - `q` uses PostgreSQL `strpos(lower(...), lower(%s)) > 0` rather than `LIKE`/`ILIKE`, so `%`, `_`, `\`, and `'` are always treated as literal plain-text characters.
9. **Additive Helper Endpoints for the Parent Portal UI:**
   - `POST /api/tickets/preview` (same validation and GST calculation as `POST /api/tickets`, without persisting) powers the *"Review refund with its GST breakdown"* screen before confirmation.
   - `GET /api/me/tickets` lets returning parents list their previously lodged tickets to jump into status tracking.
   - Extra fields (`order_name`, `note`, `updated_at`, `history`) are included on Ticket responses (explicitly permitted by contract §5: *"Extra fields are fine"*).

