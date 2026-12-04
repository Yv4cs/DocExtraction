"""Business-rule checks that a JSON schema cannot express.

Structured outputs guarantee the *shape* of the data, not that the values are
right. These checks decide which documents a human must review, so they have
two jobs that pull against each other:

  1. Catch real errors (a misread digit, a missed line, a swapped date).
  2. Stay quiet on correct documents. Every false alarm costs reviewer time,
     and reviewers who see too many false alarms start ignoring all of them.

Real documents vary (discounts, tax-inclusive prices, rounding, local date
formats), so each rule accepts every legitimate way a document can add up and
only warns when NONE of them fit.
"""

import re
from collections.abc import Iterable
from datetime import date

from .schemas import Invoice, InsuranceEstimate, PurchaseOrder

# Rounding on printed documents means exact equality is too strict.
TOLERANCE = 0.02

# Countries that write numeric dates month-first (10/01/2014 = October 1).
# Most of the world writes day-first (10/01/2014 = 10 January).
MONTH_FIRST_COUNTRIES = {"US", "PH"}

# Standard sales-tax / VAT / GST rates by vendor country. Shops often print a
# pre-tax unit price next to a tax-inclusive line total (Malaysian receipts:
# 1.70 x 1.06 GST = 1.80). A line that matches qty x price x (1 + one of these
# rates) is correct, not misread. Rates the document itself implies are added
# at check time; this table covers receipts with mixed or unprinted tax.
TAX_RATES = {
    "MY": (0.06, 0.10), "SG": (0.07, 0.08, 0.09), "ID": (0.10, 0.11), "VN": (0.05, 0.08, 0.10),
    "GB": (0.05, 0.20), "DE": (0.07, 0.19), "FR": (0.055, 0.10, 0.20), "AU": (0.10,),
}


# ------------------------------------------------------------------ helpers


def _close(a: float, b: float) -> bool:
    # Rounding errors are a cent or so (one unit in currencies without decimals,
    # e.g. 1 VND), NOT a percentage of the amount. An earlier 0.1% relative
    # tolerance let a 10,000 VND error on a 15,000,000 VND invoice pass unnoticed.
    # The tiny relative term only absorbs floating-point noise on huge numbers.
    return abs(a - b) <= max(TOLERANCE, abs(b) * 1e-6)


def _matches_any(value: float, candidates: Iterable[float | None]) -> bool:
    return any(c is not None and _close(value, c) for c in candidates)


def _check_dates(doc, fields: Iterable[str]) -> list[str]:
    warnings = []
    for name in fields:
        value = getattr(doc, name)
        if value is None:
            continue
        try:
            date.fromisoformat(value)
        except ValueError:
            warnings.append(f"{name} '{value}' is not a valid YYYY-MM-DD date.")
    return warnings


def _tax_rates(country: str | None, tax: float | None, net: float | None) -> list[float]:
    """Tax rates a line may legitimately include: the country's standard rates,
    plus the rate this document implies (tax / pre-tax amount)."""
    rates = list(TAX_RATES.get((country or "").upper(), ()))
    if tax and net and net > tax:
        rates.append(tax / net)
    return rates


def _check_line_math(items, price_field: str = "unit_price", total_field: str = "amount",
                     tax_rates: Iterable[float] = ()) -> list[str]:
    """quantity x unit price (- line discount) must equal the line total, when all are printed.

    The line total may also include tax on top of a pre-tax unit price.
    """
    tax_rates = list(tax_rates)
    warnings = []
    for item in items:
        qty, price, total = item.quantity, getattr(item, price_field), getattr(item, total_field)
        if None in (qty, price, total):
            continue
        net = qty * price - (getattr(item, "discount", None) or 0)
        if not _matches_any(total, [net] + [net * (1 + r) for r in tax_rates]):
            warnings.append(f"Line '{item.description}': {qty} x {price} != {total}.")
    return warnings


def _check_sum(values: list[float | None], expected: float | None, label: str) -> list[str]:
    """Sum of line values must equal a printed total, when everything is printed."""
    if expected is None or not values or any(v is None for v in values):
        return []
    actual = round(sum(values), 2)
    if _close(actual, expected):
        return []
    return [f"Line {label} values sum to {actual}, but the printed total is {expected}."]


def _check_date_order(printed: str | None, iso: str | None, country: str | None) -> list[str]:
    """Catch day/month swaps, which no arithmetic check can see.

    '10/01/2014' is October 1 in the US but 10 January almost everywhere else.
    Both readings are valid dates, so a swapped date passes every other check
    and silently lands in the books. We re-read the printed date using the
    vendor country's convention and compare it with the model's ISO date.
    """
    if not printed or not iso:
        return []
    m = re.search(r"\b(\d{1,4})[./-](\d{1,2})[./-](\d{2,4})\b", printed)
    if not m:
        return []  # written with a month name ('15 Jan 2019'): never ambiguous
    a, b, year = m.groups()
    if len(a) == 4:
        return []  # year first (2014-10-01): never ambiguous
    a, b = int(a), int(b)
    if a > 12 or b > 12 or a == b:
        return []  # only one reading is possible

    if country is None:
        return [f"Date '{printed}' could be day-first or month-first and the country is unknown."]
    month, day = (a, b) if country.upper() in MONTH_FIRST_COUNTRIES else (b, a)
    try:
        extracted = date.fromisoformat(iso)
    except ValueError:
        return []  # _check_dates already reports invalid ISO dates
    if (extracted.month, extracted.day) != (month, day):
        convention = "month-first" if country.upper() in MONTH_FIRST_COUNTRIES else "day-first"
        return [
            f"Date printed as '{printed}' is {convention} in {country.upper()}, "
            f"so it should be month {month} day {day}, but extracted {iso}."
        ]
    return []


# --------------------------------------------------------------- validators


def check_invoice(inv: Invoice) -> list[str]:
    tax = inv.tax_amount or 0
    net = inv.subtotal if inv.subtotal is not None else (inv.total - tax if inv.total is not None else None)
    warnings = _check_line_math(inv.line_items, tax_rates=_tax_rates(inv.country, inv.tax_amount, net))

    # Rule: line items must add up to SOME printed total.
    # Shops differ: line prices may be before tax (sum = subtotal) or already
    # include tax (sum = total, or subtotal + tax). If the sum matches none of
    # them, a line was probably missed or misread.
    amounts = [i.amount for i in inv.line_items]
    if amounts and all(a is not None for a in amounts):
        line_sum = round(sum(amounts), 2)
        candidates = [inv.subtotal, inv.total]
        if inv.subtotal is not None:
            candidates.append(inv.subtotal + tax)
        if inv.total is not None and tax:
            candidates.append(inv.total - tax)  # pre-tax lines, no subtotal printed
        if not _matches_any(line_sum, candidates) and any(c is not None for c in candidates):
            warnings.append(
                f"Line items sum to {line_sum}, which matches neither the subtotal "
                f"({inv.subtotal}) nor the total ({inv.total})."
            )

    # Rule: subtotal - discount + other charges (+ tax) must equal total.
    # Tax is added on top unless the document says prices already include it.
    if inv.subtotal is not None and inv.total is not None:
        base = inv.subtotal - (inv.discount or 0) + (inv.other_charges or 0)
        candidates = [base + tax]
        if inv.prices_include_tax is not False:
            candidates.append(base)  # tax shown as "included", not added
        if not _matches_any(inv.total, candidates):
            warnings.append(
                f"Subtotal {inv.subtotal} - discount {inv.discount or 0} + other {inv.other_charges or 0}"
                f" + tax {tax} = {round(base + tax, 2)}, but total is {inv.total}."
            )

    warnings += _check_dates(inv, ["invoice_date", "due_date"])
    warnings += _check_date_order(inv.invoice_date_as_printed, inv.invoice_date, inv.country)
    if inv.total is None:
        warnings.append("No total found.")
    return warnings


def check_insurance_estimate(est: InsuranceEstimate) -> list[str]:
    items = est.line_items
    warnings = _check_line_math(items, total_field="rcv")

    for item in items:
        if None not in (item.rcv, item.depreciation, item.acv):
            if not _close(item.rcv - item.depreciation, item.acv):
                warnings.append(
                    f"Line '{item.description}': RCV {item.rcv} - depreciation {item.depreciation} != ACV {item.acv}."
                )

    warnings += _check_sum([i.rcv for i in items], est.total_rcv, "RCV")
    warnings += _check_sum([i.acv for i in items], est.total_acv, "ACV")

    if None not in (est.total_acv, est.deductible, est.net_claim):
        if not _close(est.total_acv - est.deductible, est.net_claim):
            warnings.append(
                f"ACV {est.total_acv} - deductible {est.deductible} != net claim {est.net_claim} "
                "(may be fine if prior payments or non-recoverable items apply; needs review)."
            )

    warnings += _check_dates(est, ["date_of_loss"])
    if est.claim_number is None and est.policy_number is None:
        warnings.append("No claim number or policy number found.")
    return warnings


def check_purchase_order(po: PurchaseOrder) -> list[str]:
    warnings = _check_line_math(po.line_items)
    warnings += _check_sum([i.amount for i in po.line_items], po.subtotal, "amount")

    if po.subtotal is not None and po.total is not None:
        expected = po.subtotal + (po.shipping or 0) + (po.tax_amount or 0)
        if not _close(expected, po.total):
            warnings.append(
                f"Subtotal + shipping + tax = {round(expected, 2)}, but total is {po.total}."
            )

    warnings += _check_dates(po, ["order_date", "delivery_date"])
    if po.po_number is None:
        warnings.append("No PO number found.")
    return warnings
