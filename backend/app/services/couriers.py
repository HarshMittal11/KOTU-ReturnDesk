"""Section 8: courier rate comparison (iThink + ShipDelight), in parallel, with timeouts."""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass

import httpx

from ..config import settings

log = logging.getLogger("returndesk.couriers")


@dataclass(frozen=True)
class Courier:
    name: str  # ITHINK | SHIPDELIGHT
    base_url: str


def configured_couriers() -> list[Courier]:
    return [
        Courier("ITHINK", settings.courier_ithink_url),
        Courier("SHIPDELIGHT", settings.courier_shipdelight_url),
    ]


def _valid_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


async def _quote(client: httpx.AsyncClient, courier: Courier, payload: dict, timeout: float) -> dict:
    """One courier's quote -> {"courier", "rate_paise", "eta_days"} or {"courier", "reason"}."""
    try:
        # Belt and braces: httpx's own timeout covers connect/read/write, and wait_for puts a
        # hard ceiling on the whole call (a server trickling bytes cannot hold us past it).
        resp = await asyncio.wait_for(client.post(f"{courier.base_url}/rates", json=payload), timeout=timeout)
    except (asyncio.TimeoutError, httpx.TimeoutException):
        log.warning("%s rates timed out after %.1fs", courier.name, timeout)
        return {"courier": courier.name, "reason": "TIMEOUT"}
    except Exception as exc:  # connection refused, DNS, protocol errors...
        log.warning("%s rates failed: %s", courier.name, exc)
        return {"courier": courier.name, "reason": "ERROR"}

    if resp.status_code != 200:
        log.warning("%s rates returned HTTP %s", courier.name, resp.status_code)
        return {"courier": courier.name, "reason": "ERROR"}
    try:
        data = resp.json()
        rate, eta = data["rate_paise"], data["eta_days"]
    except (ValueError, KeyError, TypeError):
        return {"courier": courier.name, "reason": "ERROR"}
    if not (_valid_int(rate) and _valid_int(eta)):
        return {"courier": courier.name, "reason": "ERROR"}
    return {"courier": courier.name, "rate_paise": rate, "eta_days": eta}


async def compare_rates(pickup_pincode: str, total_units: int) -> dict:
    payload = {
        "pickup_pincode": pickup_pincode,              # where the parent is (order shipping zip)
        "delivery_pincode": settings.warehouse_pincode,  # KOTU warehouse, Faridabad (121001)
        "weight_grams": 500 * total_units,
    }
    timeout = settings.courier_timeout_seconds
    async with httpx.AsyncClient(timeout=httpx.Timeout(timeout)) as client:
        # asyncio.gather runs both requests concurrently: total time ~ the slower one, capped at `timeout`.
        results = await asyncio.gather(*(_quote(client, c, payload, timeout) for c in configured_couriers()))

    rates = sorted(
        (r for r in results if "rate_paise" in r),
        key=lambda r: (r["rate_paise"], r["eta_days"], r["courier"]),
    )
    unavailable = sorted((r for r in results if "reason" in r), key=lambda r: r["courier"])
    return {"rates": rates, "unavailable": unavailable}

