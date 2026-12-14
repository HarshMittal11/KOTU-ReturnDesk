"""Tickets: lodging a return (with frozen GST breakdown), reading, and serialising."""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

import psycopg

from ..eligibility import order_ineligible_reason, returnable_quantity
from ..errors import ApiError, validation_error
from ..gst import OrderLineForRefund, RefundLine, compute_refund
from ..schemas import CreateTicketIn
from ..timeutil import iso_utc, utcnow
from .orders import units_in_open_tickets

_TICKET_SELECT = """
    SELECT t.id, t.order_id, t.type, t.reason, t.note, t.status, t.refund_amount_paise,
           t.refund_id, t.created_at, t.updated_at, o.name AS order_name, o.phone AS customer_phone_now
    FROM tickets t JOIN orders o ON o.id = t.order_id
"""


# ---------------------------------------------------------------- reading / serialising
def serialize_tickets(conn: psycopg.Connection, rows: list[dict], with_history: bool = False) -> list[dict]:
    """Turn ticket rows into contract Ticket objects, fetching items (and history) in batches."""
    if not rows:
        return []
    ids = [r["id"] for r in rows]
    items_by_ticket: dict[int, list[dict]] = {}
    for it in conn.execute(
        "SELECT * FROM ticket_items WHERE ticket_id = ANY(%s) ORDER BY ticket_id, position", (ids,)
    ).fetchall():
        items_by_ticket.setdefault(it["ticket_id"], []).append(it)

    history_by_ticket: dict[int, list[dict]] = {}
    if with_history:
        for ev in conn.execute(
            "SELECT * FROM ticket_events WHERE ticket_id = ANY(%s) ORDER BY ticket_id, id", (ids,)
        ).fetchall():
            history_by_ticket.setdefault(ev["ticket_id"], []).append(
                {
                    "from": ev["from_status"],
                    "to": ev["to_status"],
                    "by_role": ev["actor_role"],
                    "note": ev["note"],
                    "at": iso_utc(ev["created_at"]),
                }
            )

    out = []
    for r in rows:
        items = items_by_ticket.get(r["id"], [])
        ticket = {
            "id": r["id"],
            "order_id": r["order_id"],
            "type": r["type"],
            "reason": r["reason"],
            "status": r["status"],
            "items": [{"line_item_id": i["line_item_id"], "quantity": i["quantity"]} for i in items],
            "refund": {
                "amount_paise": r["refund_amount_paise"],
                "lines": [
                    {
                        "line_item_id": i["line_item_id"],
                        "quantity": i["quantity"],
                        "amount_paise": i["amount_paise"],
                        "gst_rate": i["gst_rate"],
                        "taxable_paise": i["taxable_paise"],
                        "cgst_paise": i["cgst_paise"],
                        "sgst_paise": i["sgst_paise"],
                        "igst_paise": i["igst_paise"],
                    }
                    for i in items
                ],
            },
            "refund_id": r["refund_id"],
            "created_at": iso_utc(r["created_at"]),
            # extras (allowed by the contract)
            "order_name": r["order_name"],
            "note": r["note"],
            "updated_at": iso_utc(r["updated_at"]),
        }
        if with_history:
            ticket["history"] = history_by_ticket.get(r["id"], [])
        out.append(ticket)
    return out


def load_ticket(
    conn: psycopg.Connection, ticket_id: int, *, customer_phone: str | None = None, with_history: bool = True
) -> dict | None:
    """A ticket by id. With customer_phone, only if it belongs to that customer (else None)."""
    sql = _TICKET_SELECT + " WHERE t.id = %s"
    params: list = [ticket_id]
    if customer_phone is not None:
        sql += " AND o.phone = %s"
        params.append(customer_phone)
    row = conn.execute(sql, params).fetchone()
    if row is None:
        return None
    return serialize_tickets(conn, [row], with_history=with_history)[0]


def list_customer_tickets(conn: psycopg.Connection, phone: str) -> list[dict]:
    rows = conn.execute(
        _TICKET_SELECT + " WHERE o.phone = %s ORDER BY t.created_at DESC, t.id DESC LIMIT 200", (phone,)
    ).fetchall()
    return serialize_tickets(conn, rows)


def add_event(
    conn: psycopg.Connection, ticket_id: int, from_status: str | None, to_status: str,
    actor_role: str, actor_ref: str | None, note: str | None,
) -> None:
    conn.execute(
        "INSERT INTO ticket_events (ticket_id, from_status, to_status, actor_role, actor_ref, note)"
        " VALUES (%s, %s, %s, %s, %s, %s)",
        (ticket_id, from_status, to_status, actor_role, actor_ref, note),
    )


# ---------------------------------------------------------------- lodging
@dataclass
class PricedReturn:
    order: dict
    total_paise: int
    lines: list[RefundLine]


def find_by_idempotency_key(conn: psycopg.Connection, phone: str, key: str) -> dict | None:
    row = conn.execute(
        "SELECT id FROM tickets WHERE customer_phone = %s AND idempotency_key = %s", (phone, key)
    ).fetchone()
    return load_ticket(conn, row["id"]) if row else None


def _lock_customer_order(conn: psycopg.Connection, order_id: int, phone: str, *, lock: bool) -> dict:
    order = conn.execute(
        "SELECT * FROM orders WHERE id = %s" + (" FOR UPDATE" if lock else ""), (order_id,)
    ).fetchone()
    if order is None or order["phone"] != phone:
        raise ApiError(404, "ORDER_NOT_FOUND", "Order not found")
    return order


def _price_locked_order(
    conn: psycopg.Connection, order: dict, body: CreateTicketIn, *, now: dt.datetime | None = None
) -> PricedReturn:
    now = now or utcnow()
    lines = {
        l["line_item_id"]: l
        for l in conn.execute(
            "SELECT * FROM order_lines WHERE order_id = %s AND active", (order["id"],)
        ).fetchall()
    }
    unknown = [i.line_item_id for i in body.items if i.line_item_id not in lines]
    if unknown:
        raise validation_error(f"items: line_item_id {unknown[0]} is not part of this order")

    reason = order_ineligible_reason(order["delivered_at"], now)
    if reason == "NOT_DELIVERED":
        raise ApiError(422, "NOT_DELIVERED", "This order has not been delivered yet")
    if reason == "OUTSIDE_RETURN_WINDOW":
        raise ApiError(422, "OUTSIDE_RETURN_WINDOW", "The 15-day return window for this order has closed")

    # Coalesce repeated line_item_ids (preserving first-seen order) so duplicate entries
    # in `items` can never spend the same returnable unit twice.
    qty_by_line: dict[int, int] = {}
    for item in body.items:
        qty_by_line[item.line_item_id] = qty_by_line.get(item.line_item_id, 0) + item.quantity

    used = units_in_open_tickets(conn, [order["id"]])
    requested = []
    for line_item_id, req_qty in qty_by_line.items():
        line = lines[line_item_id]
        returnable = returnable_quantity(line["quantity"], used.get((order["id"], line_item_id), 0))
        if req_qty > returnable:
            raise ApiError(
                422, "QUANTITY_EXCEEDS_RETURNABLE",
                f"Only {returnable} unit(s) of line {line_item_id} can still be returned",
            )
        requested.append(
            (
                OrderLineForRefund(
                    line_item_id=line["line_item_id"],
                    product_type=line["product_type"],
                    quantity=line["quantity"],
                    unit_price_paise=line["unit_price_paise"],
                    total_discount_paise=line["total_discount_paise"],
                ),
                req_qty,
            )
        )
    total, refund_lines = compute_refund(requested, order["province_code"])
    return PricedReturn(order=order, total_paise=total, lines=refund_lines)


def price_return(
    conn: psycopg.Connection, phone: str, body: CreateTicketIn, *, lock: bool, now: dt.datetime | None = None
) -> PricedReturn:
    """Validate a return request against the order and price it (contract section 5)."""
    order = _lock_customer_order(conn, body.order_id, phone, lock=lock)
    return _price_locked_order(conn, order, body, now=now)


def create_ticket(conn: psycopg.Connection, phone: str, key: str, body: CreateTicketIn) -> tuple[dict, bool]:
    """Lodge a return. Returns (ticket, created). Replays with the same key return the original."""
    existing = find_by_idempotency_key(conn, phone, key)
    if existing:
        return existing, False

    # Lock the order row FIRST, then re-check the idempotency key before checking
    # returnable quantities so two concurrent retries with the same key never fail
    # with QUANTITY_EXCEEDS_RETURNABLE after the winner consumes the last unit.
    order = _lock_customer_order(conn, body.order_id, phone, lock=True)
    existing = find_by_idempotency_key(conn, phone, key)
    if existing:
        return existing, False

    priced = _price_locked_order(conn, order, body)

    note = body.note.strip() if body.note and body.note.strip() else None
    ticket_id = conn.execute(
        """
        INSERT INTO tickets (order_id, customer_phone, type, reason, note, status,
                             refund_amount_paise, idempotency_key)
        VALUES (%s, %s, %s, %s, %s, 'LODGED', %s, %s) RETURNING id
        """,
        (priced.order["id"], phone, body.type, body.reason, note, priced.total_paise, key),
    ).fetchone()["id"]
    for position, line in enumerate(priced.lines):
        conn.execute(
            """
            INSERT INTO ticket_items (ticket_id, line_item_id, position, quantity, amount_paise, gst_rate,
                                      taxable_paise, cgst_paise, sgst_paise, igst_paise)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                ticket_id, line.line_item_id, position, line.quantity, line.amount_paise, line.gst_rate,
                line.taxable_paise, line.cgst_paise, line.sgst_paise, line.igst_paise,
            ),
        )
    add_event(conn, ticket_id, None, "LODGED", "CUSTOMER", phone, note)
    return load_ticket(conn, ticket_id), True

