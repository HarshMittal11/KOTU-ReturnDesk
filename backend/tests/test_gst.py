"""Unit tests for KOTU's GST refund rules, integer-paise money conversion, phone normalisation and eligibility.

Compatible with both `pytest` and stdlib `python3 -m unittest`.
"""
from __future__ import annotations

import datetime as dt
import unittest

from app.eligibility import (
    FULLY_RETURNED,
    NOT_DELIVERED,
    OUTSIDE_RETURN_WINDOW,
    line_ineligible_reason,
    returnable_quantity,
)
from app.gst import (
    OrderLineForRefund,
    compute_refund,
    compute_refund_line,
    gst_rate,
    line_paid_paise,
    refund_amount_paise,
    round_half_up_div,
    split_tax,
)
from app.money import rupees_to_paise
from app.phone import normalize_phone


class TestGstRefundCalculation(unittest.TestCase):
    """Covers every rule in API_CONTRACT.md §5 (Refund and GST rules)."""

    def test_contract_worked_example_hr_shirt_5_percent(self) -> None:
        """Worked example from contract: ₹1,299 shirt to HR, 1 unit of 2 -> 129900, 5%, taxable 123714, CGST 3093, SGST 3093."""
        line = OrderLineForRefund(
            line_item_id=1111,
            product_type="SHIRT",
            quantity=2,
            unit_price_paise=129900,
            total_discount_paise=0,
        )
        res = compute_refund_line(line, units=1, province_code="HR")
        self.assertEqual(res.amount_paise, 129900)
        self.assertEqual(res.gst_rate, 5)
        self.assertEqual(res.taxable_paise, 123714)
        self.assertEqual(res.cgst_paise, 3093)
        self.assertEqual(res.sgst_paise, 3093)
        self.assertEqual(res.igst_paise, 0)
        self.assertEqual(res.taxable_paise + res.cgst_paise + res.sgst_paise + res.igst_paise, res.amount_paise)

    def test_interstate_dl_shirt_uses_igst_only(self) -> None:
        """Same ₹1,299 shirt shipped to DL (outside Haryana) -> IGST 6186, CGST 0, SGST 0."""
        line = OrderLineForRefund(
            line_item_id=1111,
            product_type="SHIRT",
            quantity=2,
            unit_price_paise=129900,
            total_discount_paise=0,
        )
        res = compute_refund_line(line, units=1, province_code="DL")
        self.assertEqual(res.amount_paise, 129900)
        self.assertEqual(res.gst_rate, 5)
        self.assertEqual(res.taxable_paise, 123714)
        self.assertEqual(res.cgst_paise, 0)
        self.assertEqual(res.sgst_paise, 0)
        self.assertEqual(res.igst_paise, 6186)

    def test_belt_always_18_percent_even_under_2500(self) -> None:
        """Rule 3: product_type == 'BELT' always attracts 18% GST, even for a ₹499 belt."""
        line = OrderLineForRefund(
            line_item_id=2222,
            product_type="BELT",
            quantity=1,
            unit_price_paise=49900,
            total_discount_paise=0,
        )
        res = compute_refund_line(line, units=1, province_code="HR")
        self.assertEqual(res.gst_rate, 18)
        # round(49900 * 100 / 118) = round(42288.13559...) = 42288; tax = 7612 -> CGST 3806, SGST 3806
        self.assertEqual(res.taxable_paise, 42288)
        self.assertEqual(res.cgst_paise, 3806)
        self.assertEqual(res.sgst_paise, 3806)
        self.assertEqual(res.igst_paise, 0)

    def test_threshold_exactly_2500_is_5_percent_and_2500_01_is_18_percent(self) -> None:
        """Rule 3 boundary: discounted unit price > ₹2,500 is 18%; == ₹2,500 is 5%."""
        self.assertEqual(gst_rate("BLAZER", line_paid=250000, quantity=1), 5)
        self.assertEqual(gst_rate("BLAZER", line_paid=250001, quantity=1), 18)
        # Multi-unit fractional paisa boundary: 2 units, line_paid = 500001 -> 250000.5 paise/unit > 250000 -> 18%
        self.assertEqual(gst_rate("BLAZER", line_paid=500000, quantity=2), 5)
        self.assertEqual(gst_rate("BLAZER", line_paid=500001, quantity=2), 18)

    def test_discount_brings_unit_price_down_to_2500_changes_rate_to_5_percent(self) -> None:
        """Rule 1 + Rule 3: ₹2,800 blazer with ₹300 discount -> discounted unit price ₹2,500.00 -> 5% GST."""
        line_at_2500 = OrderLineForRefund(
            line_item_id=301,
            product_type="BLAZER",
            quantity=1,
            unit_price_paise=280000,
            total_discount_paise=30000,
        )
        self.assertEqual(compute_refund_line(line_at_2500, 1, "DL").gst_rate, 5)

        line_above_2500 = OrderLineForRefund(
            line_item_id=302,
            product_type="BLAZER",
            quantity=1,
            unit_price_paise=280000,
            total_discount_paise=29900,  # paid ₹2,501.00
        )
        self.assertEqual(compute_refund_line(line_above_2500, 1, "DL").gst_rate, 18)

    def test_round_half_up_exact_halves_unlike_python_bankers_round(self) -> None:
        """Contract specifies half-up rounding: 0.5 -> 1, 2.5 -> 3 (Python's round(2.5) gives 2)."""
        self.assertEqual(round_half_up_div(1, 2), 1)
        self.assertEqual(round_half_up_div(5, 2), 3)
        self.assertEqual(round_half_up_div(4, 2), 2)
        self.assertEqual(round_half_up_div(1, 3), 0)
        self.assertEqual(round_half_up_div(2, 3), 1)

    def test_pro_rata_partial_return_with_line_discount_and_half_up_rounding(self) -> None:
        """Rule 1 & 2: 2 units @ ₹100.00 minus ₹0.01 discount = 19999 paise; 1 unit -> round(19999/2) = 10000."""
        paid = line_paid_paise(10000, 2, 1)
        self.assertEqual(paid, 19999)
        self.assertEqual(refund_amount_paise(paid, 1, 2), 10000)
        self.assertEqual(refund_amount_paise(paid, 2, 2), 19999)

        # 3 units @ ₹100.00 minus ₹1.00 discount = 29900 paise:
        # k=1 -> round(29900/3) = round(9966.666...) = 9967
        # k=2 -> round(59800/3) = round(19933.333...) = 19933
        paid3 = line_paid_paise(10000, 3, 100)
        self.assertEqual(refund_amount_paise(paid3, 1, 3), 9967)
        self.assertEqual(refund_amount_paise(paid3, 2, 3), 19933)

    def test_odd_tax_in_haryana_floors_cgst_and_gives_extra_paisa_to_sgst(self) -> None:
        """Rule 5: when tax is odd in HR, cgst = floor(tax/2), sgst = tax - cgst, conserving every paisa."""
        # amount = 1051 paise at 5%: taxable = round(105100/105) = round(1000.952...) = 1001, tax = 50 (even)
        # amount = 1070 paise at 5%: taxable = round(107000/105) = round(1019.0476...) = 1019, tax = 51 (odd!)
        split = split_tax(amount_paise=1070, rate=5, province_code="HR")
        self.assertEqual(split.taxable_paise, 1019)
        self.assertEqual(split.cgst_paise, 25)
        self.assertEqual(split.sgst_paise, 26)
        self.assertEqual(split.igst_paise, 0)
        self.assertEqual(split.taxable_paise + split.cgst_paise + split.sgst_paise, 1070)

    def test_paisa_conservation_across_rates_and_states(self) -> None:
        """For every paisa amount in a sweep, taxable + cgst + sgst + igst == amount."""
        for amount in (0, 1, 2, 99, 100, 105, 118, 9999, 129900, 250000, 250001, 314159):
            for rate in (5, 18):
                for state in ("HR", "DL", "MH"):
                    s = split_tax(amount, rate, state)
                    self.assertEqual(s.taxable_paise + s.cgst_paise + s.sgst_paise + s.igst_paise, amount)
                    if state == "HR":
                        self.assertEqual(s.igst_paise, 0)
                        self.assertIn(s.sgst_paise - s.cgst_paise, (0, 1))
                    else:
                        self.assertEqual(s.cgst_paise, 0)
                        self.assertEqual(s.sgst_paise, 0)

    def test_multi_line_refund_sums_mixed_5_and_18_percent_lines(self) -> None:
        """Rule 6: total refund is the sum of line amounts across mixed GST slabs."""
        shirt = OrderLineForRefund(11, "SHIRT", quantity=2, unit_price_paise=129900, total_discount_paise=0)
        belt = OrderLineForRefund(12, "BELT", quantity=1, unit_price_paise=49900, total_discount_paise=0)
        blazer = OrderLineForRefund(13, "BLAZER", quantity=1, unit_price_paise=329900, total_discount_paise=30000)

        total, lines = compute_refund([(shirt, 1), (belt, 1), (blazer, 1)], province_code="HR")
        self.assertEqual([l.gst_rate for l in lines], [5, 18, 18])
        self.assertEqual(total, 129900 + 49900 + 299900)
        self.assertEqual(sum(l.amount_paise for l in lines), total)

    def test_rejects_floats_and_invalid_discounts(self) -> None:
        """Floats and discounts exceeding line total must be rejected."""
        with self.assertRaises(TypeError):
            round_half_up_div(100.0, 2)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            line_paid_paise(10000, 1, 10001)


class TestMoneyAndPhoneAndEligibility(unittest.TestCase):
    def test_rupees_to_paise_exact_without_float_drift(self) -> None:
        # Note: float("1299.10") * 100 == 129909.99999999999 in IEEE-754!
        self.assertEqual(rupees_to_paise("1299.10"), 129910)
        self.assertEqual(rupees_to_paise("19.99"), 1999)
        self.assertEqual(rupees_to_paise("0.00"), 0)
        self.assertEqual(rupees_to_paise("2500"), 250000)
        self.assertEqual(rupees_to_paise("2500.5"), 250050)
        for bad in (12.99, True, "-1.00", "12.345", "abc", ""):
            with self.assertRaises(ValueError):
                rupees_to_paise(bad)

    def test_phone_normalisation_variants(self) -> None:
        expected = "+919876543210"
        for raw in (
            "9876543210",
            "+919876543210",
            "+91 98765 43210",
            "919876543210",
            "09876543210",
            "98765-43210",
            "(+91) 98765-43210",
            "0091 9876543210",
        ):
            self.assertEqual(normalize_phone(raw), expected, msg=f"failed for {raw!r}")

        for invalid in ("5876543210", "12345", "+1 9876543210", "98765+43210", "98765abc10", None, True):
            self.assertIsNone(normalize_phone(invalid), msg=f"should reject {invalid!r}")

    def test_return_window_and_eligibility_boundaries(self) -> None:
        now = dt.datetime(2026, 12, 20, 10, 0, 0, tzinfo=dt.timezone.utc)
        self.assertEqual(line_ineligible_reason(None, now, returnable=1), NOT_DELIVERED)
        # Exactly 15 * 24h is still inside the window
        exact_15d = now - dt.timedelta(days=15)
        self.assertIsNone(line_ineligible_reason(exact_15d, now, returnable=1))
        # 1 second past 15 * 24h is outside
        past_15d = exact_15d - dt.timedelta(seconds=1)
        self.assertEqual(line_ineligible_reason(past_15d, now, returnable=1), OUTSIDE_RETURN_WINDOW)
        # Inside window but 0 returnable units
        self.assertEqual(line_ineligible_reason(exact_15d, now, returnable=returnable_quantity(2, 2)), FULLY_RETURNED)


if __name__ == "__main__":
    unittest.main()

