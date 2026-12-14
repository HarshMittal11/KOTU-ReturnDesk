"""Orders: idempotent webhook ingestion and the customer's "my orders" view."""
from __future__ import annotations

import datetime as dt

import psycopg

from ..eligibility import RETURN_WINDOW, line_ineligible_reason, returnable_quantity
from ..gst import line_paid_paise
from ..timeutil import iso_utc
from .shopify import ParsedOrder


def ingest_order(
    conn: psycopg.Connection, order: ParsedOrder, raw_json: str, webhook_id: str | None
) -> tuple[int, bool]:
    """Store a webhook delivery. Returns (order_id, duplicate).

    1. Claim the webhook id with INSERT ... ON CONFLICT DO NOTHING. If the row already
       exists this delivery is a retry: return the original order id and change nothing.
       Two concurrent copies of the same delivery serialise on the primary key, so exactly
       one of them does the work.
    2. Upsert the order and its lines (same order id + new webhook id = order updated).
    Everything runs in the caller's transaction, so a failure leaves no trace.
    """
    if webhook_id:
        claimed = conn.execute(
            "INSERT INTO webhook_deliveries (webhook_id, topic, order_id) VALUES (%s, 'orders', %s)"
            " ON CONFLICT (webhook_id) DO NOTHING RETURNING webhook_id",
            (webhook_id, order.id),
        ).fetchone()
        if claimed is None:
            row = conn.execute(
                "SELECT order_id FROM webhook_deliveries WHERE webhook_id = %s", (webhook_id,)
            ).fetchone()
            return int(row["order_id"]), True

    conn.execute(
        """
        INSERT INTO orders (id, name, phone, email, created_at, delivered_at, razorpay_payment_id,
                            province_code, city, zip, raw_payload)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb)
        ON CONFLICT (id) DO UPDATE SET
            name = EXCLUDED.name, phone = EXCLUDED.phone, email = EXCLUDED.email,
            created_at = EXCLUDED.created_at, delivered_at = EXCLUDED.delivered_at,
            razorpay_payment_id = EXCLUDED.razorpay_payment_id,
            province_code = EXCLUDED.province_code, city = EXCLUDED.city, zip = EXCLUDED.zip,
            raw_payload = EXCLUDED.raw_payload, updated_at = now()
        """,
        (
            order.id, order.name, order.phone, order.email, order.created_at, order.delivered_at,
            order.razorpay_payment_id, order.province_code, order.city, order.zip, raw_json,
        ),
    )
    for line in order.lines:
        conn.execute(
            """
            INSERT INTO order_lines (order_id, line_item_id, position, sku, title, product_type,
                                     quantity, unit_price_paise, total_discount_paise, active)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, TRUE)
            ON CONFLICT (order_id, line_item_id) DO UPDATE SET
                position = EXCLUDED.position, sku = EXCLUDED.sku, title = EXCLUDED.title,
                product_type = EXCLUDED.product_type, quantity = EXCLUDED.quantity,
                unit_price_paise = EXCLUDED.unit_price_paise,
                total_discount_paise = EXCLUDED.total_discount_paise, active = TRUE
            """,
            (
                order.id, line.line_item_id, line.position, line.sku, line.title, line.product_type,
                line.quantity, line.unit_price_paise, line.total_discount_paise,
            ),
        )
    # Lines missing from the latest payload are deactivated, not deleted, so tickets that
    # already reference them keep their history.
    conn.execute(
        "UPDATE order_lines SET active = FALSE WHERE order_id = %s AND NOT (line_item_id = ANY(%s))",
        (order.id, [l.line_item_id for l in order.lines]),
    )
    return order.id, False


def units_in_open_tickets(conn: psycopg.Connection, order_ids: list[int]) -> dict[tuple[int, int], int]:
    """{(order_id, line_item_id): units already in this order's non-REJECTED tickets}."""
    if not order_ids:
        return {}
    rows = conn.execute(
        """
        SELECT t.order_id, ti.line_item_id, SUM(ti.quantity) AS units
        FROM ticket_items ti JOIN tickets t ON t.id = ti.ticket_id
        WHERE t.order_id = ANY(%s) AND t.status <> 'REJECTED'
        GROUP BY t.order_id, ti.line_item_id
        """,
        (order_ids,),
    ).fetchall()
    return {(r["order_id"], r["line_item_id"]): int(r["units"]) for r in rows}


def active_lines(conn: psycopg.Connection, order_ids: list[int]) -> list[dict]:
    if not order_ids:
        return []
    return conn.execute(
        "SELECT * FROM order_lines WHERE order_id = ANY(%s) AND active ORDER BY order_id, position",
        (order_ids,),
    ).fetchall()


def list_customer_orders(conn: psycopg.Connection, phone: str, now: dt.datetime) -> list[dict]:
    orders = conn.execute(
        "SELECT * FROM orders WHERE phone = %s ORDER BY created_at DESC NULLS LAST, id DESC", (phone,)
    ).fetchall()
    order_ids = [o["id"] for o in orders]
    used = units_in_open_tickets(conn, order_ids)
    lines_by_order: dict[int, list[dict]] = {}
    for line in active_lines(conn, order_ids):
        lines_by_order.setdefault(line["order_id"], []).append(line)

    result = []
    for o in orders:
        lines_out = []
        for line in lines_by_order.get(o["id"], []):
            returnable = returnable_quantity(line["quantity"], used.get((o["id"], line["line_item_id"]), 0))
            reason = line_ineligible_reason(o["delivered_at"], now, returnable)
            paid = line_paid_paise(line["unit_price_paise"], line["quantity"], line["total_discount_paise"])
            lines_out.append(
                {
                    "line_item_id": line["line_item_id"],
                    "sku": line["sku"],
                    "title": line["title"],
                    "quantity": line["quantity"],
                    "returnable_quantity": returnable,
                    "eligible": reason is None,
                    "ineligible_reason": reason,
                    # extra (allowed by the contract) - used by the parent portal
                    "product_type": line["product_type"],
                    "unit_price_paise": line["unit_price_paise"],
                    "line_paid_paise": paid,
                }
            )
        result.append(
            {
                "order_id": o["id"],
                "name": o["name"],
                "delivered_at": iso_utc(o["delivered_at"]),
                "lines": lines_out,
                # extras
                "created_at": iso_utc(o["created_at"]),
                "return_window_ends_at": iso_utc(o["delivered_at"] + RETURN_WINDOW)
                if o["delivered_at"]
                else None,
            }
        )
    return result
