"""Razorpay refund client (section 9)."""
from __future__ import annotations

import logging
from urllib.parse import quote

import httpx

from ..config import settings

log = logging.getLogger("returndesk.razorpay")


class RazorpayError(Exception):
    """The refund was not created (HTTP error, bad response, network failure)."""


def create_refund(payment_id: str, amount_paise: int, ticket_id: int) -> dict:
    """POST {RAZORPAY_API_URL}/payments/{payment_id}/refund -> Razorpay refund entity.

    notes.ticket_id ties every refund to its ticket, which is what you reconcile on if a
    response is ever lost (see the write-up: known gaps).
    """
    url = f"{settings.razorpay_api_url}/payments/{quote(payment_id, safe='')}/refund"
    auth = (settings.razorpay_key_id, settings.razorpay_key_secret) if settings.razorpay_key_id else None
    body = {"amount": amount_paise, "notes": {"ticket_id": ticket_id}}
    try:
        resp = httpx.post(url, json=body, auth=auth, timeout=settings.razorpay_timeout_seconds)
    except httpx.HTTPError as exc:
        raise RazorpayError(f"network error: {exc}") from exc

    if resp.status_code >= 300:
        raise RazorpayError(f"HTTP {resp.status_code}: {resp.text[:300]}")
    try:
        data = resp.json()
    except ValueError as exc:
        raise RazorpayError("response is not JSON") from exc
    if not isinstance(data, dict) or not isinstance(data.get("id"), str) or not data["id"]:
        raise RazorpayError("response has no refund id")
    if data.get("status") == "failed":
        raise RazorpayError("refund status is failed")
    return data

