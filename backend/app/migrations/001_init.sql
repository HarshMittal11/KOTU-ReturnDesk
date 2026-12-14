-- KOTU ReturnDesk - initial schema.
-- Money is always BIGINT paise. Times are TIMESTAMPTZ (stored in UTC).

CREATE TABLE staff_users (
    id             BIGSERIAL PRIMARY KEY,
    email          TEXT NOT NULL UNIQUE,              -- stored lower-case
    password_hash  TEXT NOT NULL,                     -- pbkdf2_sha256$iterations$salt$hash
    role           TEXT NOT NULL CHECK (role IN ('SUPPORT', 'WAREHOUSE', 'ADMIN')),
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Orders arrive from the Shopify webhook and are upserted by Shopify's order id.
CREATE TABLE orders (
    id                   BIGINT PRIMARY KEY,           -- Shopify order id
    name                 TEXT NOT NULL,                -- e.g. #KOTU1042
    phone                TEXT NOT NULL,                -- normalised E.164 (+91XXXXXXXXXX)
    email                TEXT,
    created_at           TIMESTAMPTZ,
    delivered_at         TIMESTAMPTZ,                  -- NULL = not delivered yet
    razorpay_payment_id  TEXT,
    province_code        TEXT NOT NULL,
    city                 TEXT,
    zip                  TEXT NOT NULL,
    raw_payload          JSONB NOT NULL,               -- last payload received, for audit/debugging
    first_seen_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at           TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX orders_phone_idx ON orders (phone);

CREATE TABLE order_lines (
    order_id              BIGINT NOT NULL REFERENCES orders (id) ON DELETE CASCADE,
    line_item_id          BIGINT NOT NULL,
    position              INT NOT NULL,
    sku                   TEXT,
    title                 TEXT,
    product_type          TEXT,
    quantity              INT NOT NULL CHECK (quantity > 0),
    unit_price_paise      BIGINT NOT NULL CHECK (unit_price_paise >= 0),   -- GST inclusive
    total_discount_paise  BIGINT NOT NULL CHECK (total_discount_paise >= 0),-- whole line
    active                BOOLEAN NOT NULL DEFAULT TRUE, -- FALSE when a later webhook dropped the line
    PRIMARY KEY (order_id, line_item_id)
);

-- Shopify retries deliveries; X-Shopify-Webhook-Id makes a retry a no-op.
CREATE TABLE webhook_deliveries (
    webhook_id   TEXT PRIMARY KEY,
    topic        TEXT NOT NULL,
    order_id     BIGINT NOT NULL,
    received_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- One live OTP per phone (only used outside APP_ENV=test).
CREATE TABLE otp_codes (
    phone       TEXT PRIMARY KEY,
    code_hash   TEXT NOT NULL,
    expires_at  TIMESTAMPTZ NOT NULL,
    attempts    INT NOT NULL DEFAULT 0,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE tickets (
    id                   BIGSERIAL PRIMARY KEY,
    order_id             BIGINT NOT NULL REFERENCES orders (id),
    customer_phone       TEXT NOT NULL,               -- who lodged it (scopes the idempotency key)
    type                 TEXT NOT NULL CHECK (type IN ('RETURN')),
    reason               TEXT NOT NULL CHECK (reason IN ('WRONG_SIZE', 'DEFECTIVE', 'QUALITY_ISSUE', 'OTHER')),
    note                 TEXT,
    status               TEXT NOT NULL DEFAULT 'LODGED'
                         CHECK (status IN ('LODGED', 'WAREHOUSE_PENDING', 'TO_BE_REFUNDED', 'CLOSED', 'REJECTED')),
    refund_amount_paise  BIGINT NOT NULL CHECK (refund_amount_paise >= 0),
    refund_id            TEXT,                        -- Razorpay refund id once paid
    refund_claim_key     TEXT,                        -- set while one refund request owns the payout
    refund_claimed_at    TIMESTAMPTZ,
    idempotency_key      TEXT NOT NULL,
    created_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT tickets_idempotency_uq UNIQUE (customer_phone, idempotency_key),
    -- A CLOSED ticket must carry its refund id.
    CONSTRAINT tickets_closed_has_refund CHECK (status <> 'CLOSED' OR refund_id IS NOT NULL)
);
CREATE INDEX tickets_list_idx ON tickets (created_at DESC, id DESC);
CREATE INDEX tickets_order_idx ON tickets (order_id);
CREATE INDEX tickets_status_idx ON tickets (status);
CREATE UNIQUE INDEX tickets_refund_id_uq ON tickets (refund_id) WHERE refund_id IS NOT NULL;

-- Refund breakdown is computed once, at lodging time, and frozen here.
CREATE TABLE ticket_items (
    ticket_id      BIGINT NOT NULL REFERENCES tickets (id) ON DELETE CASCADE,
    line_item_id   BIGINT NOT NULL,
    position       INT NOT NULL,
    quantity       INT NOT NULL CHECK (quantity > 0),
    amount_paise   BIGINT NOT NULL,
    gst_rate       INT NOT NULL,
    taxable_paise  BIGINT NOT NULL,
    cgst_paise     BIGINT NOT NULL,
    sgst_paise     BIGINT NOT NULL,
    igst_paise     BIGINT NOT NULL,
    PRIMARY KEY (ticket_id, line_item_id)
);

-- Audit trail of every status change (also drives the parent's status tracker).
CREATE TABLE ticket_events (
    id           BIGSERIAL PRIMARY KEY,
    ticket_id    BIGINT NOT NULL REFERENCES tickets (id) ON DELETE CASCADE,
    from_status  TEXT,
    to_status    TEXT NOT NULL,
    actor_role   TEXT NOT NULL,
    actor_ref    TEXT,
    note         TEXT,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX ticket_events_ticket_idx ON ticket_events (ticket_id, id);

-- Stored responses of successful refund calls, so a retry with the same
-- Idempotency-Key replays the response without calling Razorpay again.
CREATE TABLE refund_requests (
    ticket_id        BIGINT NOT NULL REFERENCES tickets (id),
    idempotency_key  TEXT NOT NULL,
    response_status  INT NOT NULL,
    response_body    JSONB NOT NULL,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (ticket_id, idempotency_key)
);

