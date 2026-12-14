"""Sections 7-9: staff endpoints (list tickets, transition state, compare couriers, issue refund)."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request

from ..db import transaction
from ..deps import Principal, idempotency_key, json_body, parse_id, require_admin, require_staff, validate
from ..errors import ticket_not_found, validation_error
from ..schemas import TICKET_STATUSES, TransitionIn
from ..services.couriers import compare_rates
from ..services.staff import list_staff_tickets, prepare_courier_quote, refund_ticket, transition_ticket

router = APIRouter(prefix="/staff", tags=["staff"])

MAX_PAGE_SIZE = 100


def _parse_positive_int(raw: str | None, default: int, field_name: str) -> int:
    if raw is None or raw == "":
        return default
    text = raw.strip()
    if not text.isascii() or not text.isdigit():
        raise validation_error(f"{field_name}: must be a positive integer")
    val = int(text)
    if val < 1:
        raise validation_error(f"{field_name}: must be >= 1")
    return val


@router.get("/tickets")
def staff_list_tickets(request: Request, _: Principal = Depends(require_staff)) -> dict:
    qp = request.query_params
    raw_status = qp.get("status")
    status = raw_status.strip() if raw_status else None
    if status and status not in TICKET_STATUSES:
        raise validation_error(f"status: unknown status {status!r}")

    raw_q = qp.get("q")
    q = raw_q if (raw_q is not None and raw_q != "") else None

    page = _parse_positive_int(qp.get("page"), 1, "page")
    page_size = min(_parse_positive_int(qp.get("page_size"), 20, "page_size"), MAX_PAGE_SIZE)

    with transaction() as conn:
        return list_staff_tickets(conn, status=status, q=q, page=page, page_size=page_size)


@router.post("/tickets/{ticket_id}/transition")
def staff_transition_ticket(
    ticket_id: str,
    principal: Principal = Depends(require_staff),
    body: Any = Depends(json_body),
) -> dict:
    tid = parse_id(ticket_id, ticket_not_found())
    req = validate(TransitionIn, body)
    with transaction() as conn:
        return transition_ticket(
            conn,
            tid,
            to_status=req.to,
            note=req.note,
            actor_role=principal.role,
            actor_ref=principal.subject,
        )


@router.get("/tickets/{ticket_id}/courier-rates")
async def staff_courier_rates(ticket_id: str, _: Principal = Depends(require_staff)) -> dict:
    tid = parse_id(ticket_id, ticket_not_found())
    with transaction() as conn:
        pickup_pincode, total_units = prepare_courier_quote(conn, tid)
    return await compare_rates(pickup_pincode=pickup_pincode, total_units=total_units)


@router.post("/tickets/{ticket_id}/refund")
def staff_refund_ticket(
    ticket_id: str,
    principal: Principal = Depends(require_admin),
    key: str = Depends(idempotency_key),
) -> dict:
    tid = parse_id(ticket_id, ticket_not_found())
    return refund_ticket(tid, key=key, actor_role=principal.role, actor_ref=principal.subject)

