"""Sections 7-9: staff ticket listing, state machine transitions, courier quote prep, and Razorpay refunds."""
from __future__ import annotations

import datetime as dt
import json
import logging
import time

import psycopg

from ..config import settings
from ..db import transaction
from ..errors import ApiError, forbidden, ticket_not_found
from ..timeutil import utcnow
from .razorpay import RazorpayError, create_refund
from .tickets import add_event, load_ticket, serialize_tickets

log = logging.getLogger("returndesk.staff")

# (from_status, to_status) -> (allowed_roles, note_required)
_TRANSITIONS: dict[tuple[str, str], tuple[frozenset[str], bool]] = {
    ("LODGED", "WAREHOUSE_PENDING"): (frozenset({"SUPPORT", "ADMIN"}), False),
    ("LODGED", "REJECTED"): (frozenset({"SUPPORT", "ADMIN"}), True),
    ("WAREHOUSE_PENDING", "TO_BE_REFUNDED"): (frozenset({"WAREHOUSE", "ADMIN"}), False),
}


def list_staff_tickets(
    conn: psycopg.Connection,
    *,
    status: str | None,
    q: str | None,
    page: int,
    page_size: int,
) -> dict:
    """Paginated staff ticket list, newest first, with literal substring search on order name or phone."""
    clauses: list[str] = []
    params: list[object] = []

    if status:
        clauses.append("t.status = %s")
        params.append(status)

    if q and "\x00" in q:
        return {"items": [], "page": page, "page_size": page_size, "total": 0}

    if q:
        # strpos() performs an exact literal substring check: %, _, \ and ' have no wildcard or escape meaning.
        clauses.append("(strpos(lower(o.name), lower(%s)) > 0 OR strpos(lower(o.phone), lower(%s)) > 0)")
        params.extend([q, q])

    where_sql = (" WHERE " + " AND ".join(clauses)) if clauses else ""

    total = int(
        conn.execute(
            "SELECT COUNT(*) AS cnt FROM tickets t JOIN orders o ON o.id = t.order_id" + where_sql,
            params,
        ).fetchone()["cnt"]
    )

    offset = (page - 1) * page_size
    if total == 0 or offset >= total:
        return {"items": [], "page": page, "page_size": page_size, "total": total}
    rows = conn.execute(
        """
        SELECT t.id, t.order_id, t.type, t.reason, t.note, t.status, t.refund_amount_paise,
               t.refund_id, t.created_at, t.updated_at, o.name AS order_name, o.phone AS customer_phone_now
        FROM tickets t JOIN orders o ON o.id = t.order_id
        """
        + where_sql
        + " ORDER BY t.created_at DESC, t.id DESC LIMIT %s OFFSET %s",
        [*params, page_size, offset],
    ).fetchall()

    tickets = serialize_tickets(conn, rows)
    phone_by_id = {r["id"]: r["customer_phone_now"] for r in rows}
    for t in tickets:
        t["customer_phone"] = phone_by_id.get(t["id"])

    return {
        "items": tickets,
        "page": page,
        "page_size": page_size,
        "total": total,
    }


def transition_ticket(
    conn: psycopg.Connection,
    ticket_id: int,
    *,
    to_status: str,
    note: str | None,
    actor_role: str,
    actor_ref: str,
) -> dict:
    """Enforce the role-gated ticket state machine under a row-level lock."""
    row = conn.execute("SELECT id, status FROM tickets WHERE id = %s FOR UPDATE", (ticket_id,)).fetchone()
    if row is None:
        raise ticket_not_found()

    from_status = row["status"]
    rule = _TRANSITIONS.get((from_status, to_status))
    if rule is None:
        raise ApiError(409, "INVALID_TRANSITION", f"Cannot transition ticket from {from_status} to {to_status}")

    allowed_roles, note_required = rule
    if actor_role not in allowed_roles:
        raise forbidden(f"Role {actor_role} cannot transition a ticket from {from_status} to {to_status}")

    clean_note = note.strip() if isinstance(note, str) and note.strip() else None
    if note_required and not clean_note:
        raise ApiError(422, "NOTE_REQUIRED", "A note is required when rejecting a return")

    updated = conn.execute(
        "UPDATE tickets SET status = %s, updated_at = now() WHERE id = %s AND status = %s RETURNING id",
        (to_status, ticket_id, from_status),
    ).fetchone()
    if updated is None:  # pragma: no cover - row lock already serialises transitions
        raise ApiError(409, "INVALID_TRANSITION", "Ticket state changed concurrently")

    add_event(conn, ticket_id, from_status, to_status, actor_role, actor_ref, clean_note)
    return load_ticket(conn, ticket_id)


def prepare_courier_quote(conn: psycopg.Connection, ticket_id: int) -> tuple[str, int]:
    """Verify ticket exists and is WAREHOUSE_PENDING; return (pickup_pincode, total_units)."""
    row = conn.execute(
        "SELECT t.id, t.status, o.zip FROM tickets t JOIN orders o ON o.id = t.order_id WHERE t.id = %s",
        (ticket_id,),
    ).fetchone()
    if row is None:
        raise ticket_not_found()
    if row["status"] != "WAREHOUSE_PENDING":
        raise ApiError(
            409,
            "INVALID_STATE",
            f"Courier rates require status WAREHOUSE_PENDING (ticket is {row['status']})",
        )
    units_row = conn.execute(
        "SELECT COALESCE(SUM(quantity), 0) AS total_units FROM ticket_items WHERE ticket_id = %s",
        (ticket_id,),
    ).fetchone()
    return row["zip"], int(units_row["total_units"])


def _release_claim(ticket_id: int, key: str) -> None:
    with transaction() as conn:
        conn.execute(
            "UPDATE tickets SET refund_claim_key = NULL, refund_claimed_at = NULL"
            " WHERE id = %s AND refund_claim_key = %s",
            (ticket_id, key),
        )


def _claim_or_replay(ticket_id: int, key: str, stale_after: dt.timedelta) -> tuple[str, dict | None]:
    with transaction() as conn:
        row = conn.execute(
            """
            SELECT t.id, t.status, t.refund_amount_paise, t.refund_id,
                   t.refund_claim_key, t.refund_claimed_at, o.razorpay_payment_id
            FROM tickets t JOIN orders o ON o.id = t.order_id
            WHERE t.id = %s FOR UPDATE
            """,
            (ticket_id,),
        ).fetchone()
        if row is None:
            raise ticket_not_found()

        # 1. Exact idempotency replay: if this key already succeeded, return the stored response.
        saved = conn.execute(
            "SELECT response_body FROM refund_requests WHERE ticket_id = %s AND idempotency_key = %s",
            (ticket_id, key),
        ).fetchone()
        if saved is not None:
            body = saved["response_body"]
            return "replay", (json.loads(body) if isinstance(body, str) else body)

        # 2. Must be TO_BE_REFUNDED for any new refund attempt.
        if row["status"] != "TO_BE_REFUNDED":
            raise ApiError(
                409, "INVALID_STATE", f"Refund requires status TO_BE_REFUNDED (ticket is {row['status']})"
            )

        # 3. Serialise concurrent payouts without holding a DB lock across the Razorpay HTTP call.
        now = utcnow()
        claim_key = row["refund_claim_key"]
        claimed_at = row["refund_claimed_at"]
        claim_active = claim_key is not None and (claimed_at is None or (now - claimed_at) < stale_after)
        if claim_active:
            if claim_key != key:
                raise ApiError(409, "INVALID_STATE", "Another refund request is already in progress for this ticket")
            return "wait", None

        conn.execute(
            "UPDATE tickets SET refund_claim_key = %s, refund_claimed_at = %s WHERE id = %s",
            (key, now, ticket_id),
        )
        return "claimed", {
            "payment_id": row["razorpay_payment_id"],
            "amount_paise": int(row["refund_amount_paise"]),
        }


def refund_ticket(ticket_id: int, *, key: str, actor_role: str, actor_ref: str) -> dict:
    """Issue a Razorpay refund at most once, even under concurrent clicks or retries."""
    stale_after = dt.timedelta(seconds=max(settings.razorpay_timeout_seconds * 3, 30.0))
    deadline = time.monotonic() + settings.razorpay_timeout_seconds + 2.0

    while True:
        action, payload = _claim_or_replay(ticket_id, key, stale_after)
        if action == "replay":
            return payload  # type: ignore[return-value]
        if action == "claimed":
            info = payload or {}
            break
        if time.monotonic() >= deadline:
            raise ApiError(502, "REFUND_FAILED", "Timed out waiting for in-flight refund request")
        time.sleep(0.05)

    payment_id = info.get("payment_id")
    amount_paise = int(info["amount_paise"])
    if not payment_id:
        _release_claim(ticket_id, key)
        raise ApiError(502, "REFUND_FAILED", "Order has no Razorpay payment id")

    try:
        rp_refund = create_refund(payment_id=payment_id, amount_paise=amount_paise, ticket_id=ticket_id)
    except RazorpayError as exc:
        _release_claim(ticket_id, key)
        log.warning("Razorpay refund failed for ticket %s: %s", ticket_id, exc)
        raise ApiError(502, "REFUND_FAILED", "Razorpay refund failed; ticket remains TO_BE_REFUNDED") from None
    except Exception:
        _release_claim(ticket_id, key)
        raise

    refund_id = rp_refund["id"]
    with transaction() as conn:
        conn.execute(
            """
            UPDATE tickets
            SET status = 'CLOSED', refund_id = %s, refund_claim_key = NULL,
                refund_claimed_at = NULL, updated_at = now()
            WHERE id = %s
            """,
            (refund_id, ticket_id),
        )
        add_event(conn, ticket_id, "TO_BE_REFUNDED", "CLOSED", actor_role, actor_ref, f"Refunded ({refund_id})")
        ticket = load_ticket(conn, ticket_id)
        conn.execute(
            """
            INSERT INTO refund_requests (ticket_id, idempotency_key, response_status, response_body)
            VALUES (%s, %s, 200, %s::jsonb)
            ON CONFLICT (ticket_id, idempotency_key) DO NOTHING
            """,
            (ticket_id, key, json.dumps(ticket)),
        )
    return ticket
