"""Sections 4-6, customer side: my orders, lodge a return, read a ticket.

GET /api/tickets/{id} is shared: customers see only their own tickets, staff see all.
Extras beyond the contract (documented in the README): POST /api/tickets/preview and
GET /api/me/tickets, used by the parent portal.
"""
from __future__ import annotations

from typing import Any

import psycopg
from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse

from ..db import transaction
from ..deps import Principal, get_principal, idempotency_key, json_body, parse_id, require_customer, validate
from ..errors import ticket_not_found
from ..schemas import CreateTicketIn
from ..services.orders import list_customer_orders
from ..services.tickets import (
    create_ticket,
    find_by_idempotency_key,
    list_customer_tickets,
    load_ticket,
    price_return,
)
from ..timeutil import utcnow

router = APIRouter(tags=["customer"])


@router.get("/me/orders")
def my_orders(principal: Principal = Depends(require_customer)) -> dict:
    with transaction() as conn:
        return {"orders": list_customer_orders(conn, principal.phone, utcnow())}


@router.get("/me/tickets")
def my_tickets(principal: Principal = Depends(require_customer)) -> dict:
    with transaction() as conn:
        return {"tickets": list_customer_tickets(conn, principal.phone)}


@router.post("/tickets/preview")
def preview_return(principal: Principal = Depends(require_customer), body: Any = Depends(json_body)) -> dict:
    """Same validation and maths as lodging, but nothing is stored (the portal's review screen)."""
    req = validate(CreateTicketIn, body)
    with transaction() as conn:
        priced = price_return(conn, principal.phone, req, lock=False)
    return {
        "order_id": req.order_id,
        "refund": {"amount_paise": priced.total_paise, "lines": [l.to_dict() for l in priced.lines]},
    }


@router.post("/tickets", status_code=201)
def lodge_return(
    principal: Principal = Depends(require_customer),
    key: str = Depends(idempotency_key),
    body: Any = Depends(json_body),
) -> JSONResponse:
    req = validate(CreateTicketIn, body)
    try:
        with transaction() as conn:
            ticket, created = create_ticket(conn, principal.phone, key, req)
    except psycopg.errors.UniqueViolation:
        # Lost a race with a concurrent request carrying the same Idempotency-Key:
        # that request's ticket is the answer.
        with transaction() as conn:
            ticket, created = find_by_idempotency_key(conn, principal.phone, key), False
        if ticket is None:  # pragma: no cover - would mean a different constraint fired
            raise
    return JSONResponse(ticket, status_code=201 if created else 200)


@router.get("/tickets/{ticket_id}")
def read_ticket(ticket_id: str, principal: Principal = Depends(get_principal)) -> dict:
    tid = parse_id(ticket_id, ticket_not_found())
    with transaction() as conn:
        # A customer asking for someone else's ticket gets the same 404 as for a missing one.
        ticket = load_ticket(conn, tid, customer_phone=principal.phone if principal.is_customer else None)
    if ticket is None:
        raise ticket_not_found()
    return ticket

