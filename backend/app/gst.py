"""KOTU refund and GST rules (API_CONTRACT.md section 5). Pure functions, integer paise only.

1. line_paid = price x quantity - total_discount
2. refund for k units: amount = round(line_paid x k / quantity)
3. GST rate 18% if product_type == "BELT" or line_paid / quantity > Rs 2,500, else 5%
4. prices include GST: taxable = round(amount x 100 / (100 + rate)), tax = amount - taxable
5. ship-to HR (warehouse state): cgst = floor(tax / 2), sgst = tax - cgst, igst = 0;
   any other state: igst = tax, cgst = sgst = 0
6. refund total = sum of line amounts (shipping is never refunded)

"round" = round half up to the nearest paisa. Nothing here ever touches a float.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Iterable

HIGH_RATE = 18
LOW_RATE = 5
HIGH_RATE_PRODUCT_TYPES = frozenset({"BELT"})
HIGH_RATE_UNIT_THRESHOLD_PAISE = 2_500_00  # Rs 2,500.00
WAREHOUSE_STATE = "HR"  # Faridabad, Haryana


def _check_int(name: str, value: object, minimum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be an int, got {type(value).__name__}")
    if value < minimum:
        raise ValueError(f"{name} must be >= {minimum}, got {value}")
    return value


def round_half_up_div(numerator: int, denominator: int) -> int:
    """round(numerator / denominator), halves rounded up, using only integer maths.

    floor((2n + d) / 2d) == floor(n/d + 1/2) for n >= 0, d > 0.
    """
    _check_int("numerator", numerator, 0)
    _check_int("denominator", denominator, 1)
    return (2 * numerator + denominator) // (2 * denominator)


def line_paid_paise(unit_price_paise: int, quantity: int, total_discount_paise: int) -> int:
    """Rule 1: what the customer actually paid for the whole line (GST inclusive)."""
    _check_int("unit_price_paise", unit_price_paise, 0)
    _check_int("quantity", quantity, 1)
    _check_int("total_discount_paise", total_discount_paise, 0)
    paid = unit_price_paise * quantity - total_discount_paise
    if paid < 0:
        raise ValueError("total_discount exceeds the line total")
    return paid


def refund_amount_paise(line_paid: int, units: int, quantity: int) -> int:
    """Rule 2: pro-rata refund for `units` of a line of `quantity` units."""
    _check_int("line_paid", line_paid, 0)
    _check_int("quantity", quantity, 1)
    _check_int("units", units, 1)
    if units > quantity:
        raise ValueError("cannot refund more units than were bought")
    return round_half_up_div(line_paid * units, quantity)


def gst_rate(product_type: str | None, line_paid: int, quantity: int) -> int:
    """Rule 3. `line_paid / quantity > threshold` is evaluated exactly as
    `line_paid > threshold * quantity` so no division (and no rounding) is involved."""
    _check_int("line_paid", line_paid, 0)
    _check_int("quantity", quantity, 1)
    if (product_type or "").strip().upper() in HIGH_RATE_PRODUCT_TYPES:
        return HIGH_RATE
    if line_paid > HIGH_RATE_UNIT_THRESHOLD_PAISE * quantity:
        return HIGH_RATE
    return LOW_RATE


@dataclass(frozen=True)
class TaxSplit:
    taxable_paise: int
    cgst_paise: int
    sgst_paise: int
    igst_paise: int


def split_tax(amount_paise: int, rate: int, province_code: str | None) -> TaxSplit:
    """Rules 4 and 5: back out GST from a GST-inclusive amount and split it by state."""
    _check_int("amount_paise", amount_paise, 0)
    _check_int("rate", rate, 0)
    taxable = round_half_up_div(amount_paise * 100, 100 + rate)
    tax = amount_paise - taxable
    if (province_code or "").strip().upper() == WAREHOUSE_STATE:
        cgst = tax // 2
        return TaxSplit(taxable, cgst, tax - cgst, 0)
    return TaxSplit(taxable, 0, 0, tax)


@dataclass(frozen=True)
class OrderLineForRefund:
    line_item_id: int
    product_type: str | None
    quantity: int
    unit_price_paise: int
    total_discount_paise: int


@dataclass(frozen=True)
class RefundLine:
    line_item_id: int
    quantity: int
    amount_paise: int
    gst_rate: int
    taxable_paise: int
    cgst_paise: int
    sgst_paise: int
    igst_paise: int

    def to_dict(self) -> dict:
        return asdict(self)


def compute_refund_line(line: OrderLineForRefund, units: int, province_code: str | None) -> RefundLine:
    paid = line_paid_paise(line.unit_price_paise, line.quantity, line.total_discount_paise)
    amount = refund_amount_paise(paid, units, line.quantity)
    rate = gst_rate(line.product_type, paid, line.quantity)
    tax = split_tax(amount, rate, province_code)
    return RefundLine(
        line_item_id=line.line_item_id,
        quantity=units,
        amount_paise=amount,
        gst_rate=rate,
        taxable_paise=tax.taxable_paise,
        cgst_paise=tax.cgst_paise,
        sgst_paise=tax.sgst_paise,
        igst_paise=tax.igst_paise,
    )


def compute_refund(
    requested: Iterable[tuple[OrderLineForRefund, int]], province_code: str | None
) -> tuple[int, list[RefundLine]]:
    """Rule 6: one RefundLine per requested (line, units); the total is their sum."""
    lines = [compute_refund_line(line, units, province_code) for line, units in requested]
    return sum(l.amount_paise for l in lines), lines

