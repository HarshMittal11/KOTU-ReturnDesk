"""Section 2: Shopify order webhook."""
from __future__ import annotations

import logging
from decimal import Decimal

from fastapi import APIRouter, Depends, Request

from ..config import settings
from ..db import transaction
from ..deps import parse_json_bytes, raw_body
from ..errors import ApiError
from ..security import verify_shopify_hmac
from ..services.orders import ingest_order
from ..services.shopify import InvalidPayload, parse_order

log = logging.getLogger("returndesk.webhooks")
router = APIRouter(tags=["webhooks"])


@router.post("/webhooks/shopify/orders")
def shopify_order_webhook(request: Request, body: bytes = Depends(raw_body)) -> dict:
    # 1. Authenticity first, against the exact raw bytes (re-serialising JSON would change them).
    if not verify_shopify_hmac(body, request.headers.get("x-shopify-hmac-sha256"), settings.shopify_webhook_secret):
        raise ApiError(401, "INVALID_SIGNATURE", "Missing or invalid X-Shopify-Hmac-Sha256 signature")

    # 2. Parse. Decimal for JSON numbers so a numeric price never becomes a float.
    try:
        data = parse_json_bytes(body, parse_float=Decimal)
        order = parse_order(data)
    except InvalidPayload as exc:
        raise ApiError(400, "INVALID_PAYLOAD", str(exc)) from None
    except (ValueError, RecursionError):
        raise ApiError(400, "INVALID_PAYLOAD", "Body is not valid JSON") from None

    webhook_id = (request.headers.get("x-shopify-webhook-id") or "").strip()[:255] or None
    with transaction() as conn:
        order_id, duplicate = ingest_order(conn, order, body.decode("utf-8"), webhook_id)
    log.info("Shopify order %s stored (webhook %s, duplicate=%s)", order_id, webhook_id, duplicate)
    return {"order_id": order_id, "duplicate": duplicate}

