"""Offline tests for the invoice validator: no API calls, $0, runs in a second.

Each case is a situation seen in the real public samples (see EXPERIMENTS.md).
Run: uv run pytest -q
"""

from docextract.schemas import Invoice
from docextract.validation import check_invoice


def make_invoice(**overrides) -> Invoice:
    base = dict(
        document_type="invoice", vendor_name="Acme", vendor_address=None, vendor_tax_id=None,
        country="US", customer_name=None, invoice_number="1",
        invoice_date_as_printed="November 15, 2026", invoice_date="2026-11-15", due_date=None,
        currency="USD",
        line_items=[
            {"description": "A", "quantity": 2, "unit_price": 5.0, "amount": 10.0},
            {"description": "B", "quantity": 1, "unit_price": 20.0, "amount": 20.0},
        ],
        prices_include_tax=False, subtotal=30.0, discount=None, other_charges=None,
        tax_amount=3.0, total=33.0,
    )
    base.update(overrides)
    return Invoice(**base)


def line(amount, qty=1):
    return {"description": "x", "quantity": qty, "unit_price": amount / qty, "amount": amount}


# --------------------------------------------- correct documents: stay quiet


def test_clean_invoice_has_no_warnings():
    assert check_invoice(make_invoice()) == []


def test_discount_is_accepted():
    # CORD receipt: 194,000 - discount 19,400 = 174,600
    inv = make_invoice(line_items=[line(100_000), line(94_000)], subtotal=194_000, discount=19_400,
                       tax_amount=None, total=174_600, currency="IDR", country="ID")
    assert check_invoice(inv) == []


def test_tax_inclusive_line_prices_are_accepted():
    # Petron receipt: lines include GST (sum 4.90), subtotal excl. GST 4.62 + GST 0.28 = 4.90
    inv = make_invoice(line_items=[line(4.00), line(0.90)], prices_include_tax=True,
                       subtotal=4.62, tax_amount=0.28, total=4.90, country="MY")
    assert check_invoice(inv) == []


def test_tax_included_in_subtotal_is_accepted():
    # Fast-food receipt: tax 2.20 is "included" in the 38.90 already printed
    inv = make_invoice(line_items=[line(20.00), line(18.90)], prices_include_tax=True,
                       subtotal=38.90, tax_amount=2.20, total=38.90, country="MY")
    assert check_invoice(inv) == []


def test_line_total_including_country_gst_is_accepted():
    # SROIE hardware receipt: unit price 1.70 before 6% GST, line total 1.80 after GST
    items = [{"description": "PVC pipe", "quantity": 1, "unit_price": 1.70, "amount": 1.80},
             {"description": "Clip", "quantity": 1, "unit_price": 3.50, "amount": 3.71}]
    inv = make_invoice(line_items=items, prices_include_tax=True, subtotal=None,
                       tax_amount=0.29, total=5.51, country="MY")
    assert check_invoice(inv) == []


def test_line_discount_is_accepted():
    # "Apollo cake (Disc: 0.30)": 1 x 6.80 - 0.30 = 6.50
    items = [{"description": "Apollo cake", "quantity": 1, "unit_price": 6.80, "amount": 6.50, "discount": 0.30}]
    inv = make_invoice(line_items=items, subtotal=6.50, tax_amount=None, total=6.50, country="MY")
    assert check_invoice(inv) == []


def test_pre_tax_lines_without_subtotal_are_accepted():
    # Lines sum to 0.94, GST 0.06, total 1.00, no subtotal printed
    inv = make_invoice(line_items=[line(0.94)], subtotal=None, tax_amount=0.06, total=1.00, country="MY")
    assert check_invoice(inv) == []


# ------------------------------------------------ real errors: must be caught


def test_wrong_total_is_caught():
    # receipt_bad_total.png: 9.75 + 0.98 = 10.73, printed 11.73
    inv = make_invoice(line_items=[line(7.00, 2), line(2.75)], subtotal=9.75, tax_amount=0.98, total=11.73)
    assert any("total is 11.73" in w for w in check_invoice(inv))


def test_wrong_total_in_large_currency_is_caught():
    # Regression: a 0.1% relative tolerance let 10,000 VND slip through on a 15M VND invoice.
    inv = make_invoice(line_items=[line(10_000_000), line(3_636_364)], subtotal=13_636_364,
                       tax_amount=1_363_636, total=15_010_000, currency="VND", country="VN")
    assert any("total is 15010000" in w for w in check_invoice(inv))


def test_missed_line_is_caught():
    inv = make_invoice(line_items=[line(10.0)])  # the 20.0 line was not extracted
    assert any("Line items sum to 10.0" in w for w in check_invoice(inv))


# ------------------------------------------------------- day/month swaps


def test_us_date_swap_is_caught():
    # Haiku read '10/01/2014' on a US invoice as 10 January instead of October 1
    inv = make_invoice(country="US", invoice_date_as_printed="10/01/2014", invoice_date="2014-01-10")
    assert any("month 10 day 1" in w for w in check_invoice(inv))


def test_us_date_read_correctly_is_quiet():
    inv = make_invoice(country="US", invoice_date_as_printed="10/01/2014", invoice_date="2014-10-01")
    assert check_invoice(inv) == []


def test_day_first_country_date_swap_is_caught():
    inv = make_invoice(country="MY", invoice_date_as_printed="02/01/2019", invoice_date="2019-02-01")
    assert any("day-first in MY" in w for w in check_invoice(inv))


def test_ambiguous_date_with_unknown_country_is_flagged():
    inv = make_invoice(country=None, invoice_date_as_printed="03/04/2020", invoice_date="2020-04-03")
    assert any("country is unknown" in w for w in check_invoice(inv))


def test_unambiguous_dates_are_quiet():
    for printed, iso in [("15/01/2019", "2019-01-15"), ("15 Jan 2019", "2019-01-15"), ("2019-01-05", "2019-01-05")]:
        inv = make_invoice(country=None, invoice_date_as_printed=printed, invoice_date=iso)
        assert check_invoice(inv) == [], printed


def test_misread_line_is_still_caught_with_tax_rates():
    # 6% GST must not hide a misread digit: 1 x 1.70 printed as 8.10
    items = [{"description": "PVC pipe", "quantity": 1, "unit_price": 1.70, "amount": 8.10}]
    inv = make_invoice(line_items=items, subtotal=None, tax_amount=0.49, total=8.59, country="MY")
    assert any("PVC pipe" in w for w in check_invoice(inv))
