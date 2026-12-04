"""Generate synthetic invoices, purchase orders and insurance estimates with PERFECT ground truth.

Core idea: build the answer first (a dict in our schema's format), then draw the
document from it. The label cannot disagree with the document, which is never
guaranteed for hand-labeled public data.

Every document is assigned one "case" so the set covers the hard situations
seen in real data (discounts, tax-inclusive prices, ambiguous dates, European
number formats, multi-page tables, planted arithmetic errors, scans, photos).

    uv run python scripts/generate_synthetic.py data/eval --seed 7
"""

import argparse
import io
import random
from datetime import date, timedelta
from pathlib import Path

import pypdfium2 as pdfium
from faker import Faker
from PIL import Image, ImageEnhance, ImageFilter
from reportlab.lib.pagesizes import A4
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

from docextract.evalset import write_gt

# ---------------------------------------------------------------- locales

LOCALES = {
    #     faker      currency  tax   tax label  date style  number style  decimals  price multiplier
    "US": ("en_US", "USD", 0.0825, "Sales Tax", "mdy", "us", 2, 1),
    "GB": ("en_GB", "GBP", 0.20, "VAT", "dmy", "us", 2, 0.8),
    "DE": ("de_DE", "EUR", 0.19, "MwSt.", "dmy_dot", "eu", 2, 0.9),
    "FR": ("fr_FR", "EUR", 0.20, "TVA", "dmy", "fr", 2, 0.9),
    "VN": ("vi_VN", "VND", 0.10, "VAT", "dmy", "vn", 0, 25000),
}
TAX_ID_PREFIX = {"US": "EIN ", "GB": "VAT No: ", "DE": "USt-IdNr.: ", "FR": "TVA: ", "VN": "MST: "}

CATALOG = [  # description, base USD price, sku
    ("Printer paper A4 (5 reams)", 24.0, "PAP-A4-5R"), ("Toner cartridge black", 89.0, "TON-BLK-26A"),
    ("Ballpoint pens (pack of 50)", 12.5, "PEN-BP-50"), ("Stapler heavy duty", 18.9, "STA-HD-01"),
    ("Desk organizer", 15.0, "ORG-DSK-02"), ("USB-C hub 7-in-1", 39.0, "HUB-USBC-7"),
    ("Wireless mouse", 22.0, "MOU-WL-04"), ("Monitor 27 inch", 249.0, "MON-27-QHD"),
    ("Office chair ergonomic", 189.0, "CHR-ERG-10"), ("Whiteboard markers (12)", 9.5, "MRK-WB-12"),
    ("Accounting software (1 year)", 420.0, "SW-ACC-1Y"), ("IT support (hour)", 75.0, "SVC-IT-HR"),
    ("Bookkeeping service (month)", 350.0, "SVC-BK-MO"), ("Cloud storage 2TB (year)", 99.0, "SW-CLD-2TB"),
    ("Shipping boxes (pack of 20)", 28.0, "BOX-SHP-20"), ("Label printer", 129.0, "PRN-LBL-01"),
    ("Coffee beans 1kg", 21.0, "COF-BN-1KG"), ("Cleaning service (visit)", 120.0, "SVC-CLN-V"),
    ("Laptop stand", 35.0, "STD-LAP-01"), ("Notebook A5 (pack of 10)", 16.0, "NTB-A5-10"),
]

REPAIRS = [  # description, unit, base unit price
    ('Remove & replace drywall 1/2"', "SF", 2.35), ("Paint walls - 2 coats", "SF", 1.10),
    ('Baseboard - 3 1/4"', "LF", 3.40), ("Carpet - remove & replace", "SF", 4.25),
    ("Laminated roofing shingles", "SQ", 285.0), ("Water extraction from carpet", "SF", 0.65),
    ("Dehumidifier (per 24 hours)", "EA", 70.0), ("Air mover (per 24 hours)", "EA", 30.0),
    ("Kitchen cabinetry - lower", "LF", 225.0), ("General clean-up labor", "HR", 55.0),
    ("Insulation - blown-in", "SF", 1.45), ("Vinyl plank flooring", "SF", 5.80),
]
AREAS = ["Kitchen", "Living Room", "Master Bedroom", "Bathroom", "Roof", "Hallway", "Basement"]

# ------------------------------------------------------------- formatting


def money(x: float, style: str, decimals: int) -> str:
    s = f"{x:,.{decimals}f}"  # US style: 1,234.50
    if style == "eu":
        return s.replace(",", "X").replace(".", ",").replace("X", ".")  # 1.234,50
    if style == "fr":
        return s.replace(",", " ").replace(".", ",")  # 1 234,50
    if style == "vn":
        return s.replace(",", ".")  # 1.234.000
    return s


def fmt_date(d: date, style: str) -> str:
    return {
        "mdy": d.strftime("%m/%d/%Y"), "dmy": d.strftime("%d/%m/%Y"), "dmy_dot": d.strftime("%d.%m.%Y"),
        "long": d.strftime("%B %d, %Y").replace(" 0", " "), "short": d.strftime("%d %b %Y"),
    }[style]


def rand_date(rng: random.Random, ambiguous: bool = False) -> date:
    if ambiguous:  # both day and month <= 12 and different, e.g. 03/07/2026
        month = rng.randint(1, 12)
        day = rng.choice([d for d in range(1, 13) if d != month])
        return date(rng.choice([2025, 2026]), month, day)
    while True:
        d = date(2025, 1, 1) + timedelta(days=rng.randint(0, 690))
        if d.day > 12:  # unambiguous unless the case asks otherwise
            return d


def one_line(text: str) -> str:
    return ", ".join(part.strip() for part in text.splitlines() if part.strip())


def unit_price(base: float, country: str, rng: random.Random, low: float, high: float) -> float:
    *_, dec, mult = LOCALES[country]
    price = base * mult * rng.uniform(low, high)
    # Real VND prices are round thousands (284.000 d), not 284.304 d.
    return float(round(price, -3)) if country == "VN" else round(price, dec)


def two_companies(fake: Faker) -> tuple[str, str]:
    """Seller and buyer must differ (vi_VN has few company patterns, so retry)."""
    first = fake.company()
    for _ in range(50):
        second = fake.company()
        if second != first:
            return first, second
    return first, f"{second} 2"


# ------------------------------------------------------------- rendering

FONT, BOLD = "Helvetica", "Helvetica-Bold"  # built-in, but no Vietnamese diacritics
ARIAL, ARIAL_BOLD = Path("C:/Windows/Fonts/arial.ttf"), Path("C:/Windows/Fonts/arialbd.ttf")
if ARIAL.exists() and ARIAL_BOLD.exists():
    pdfmetrics.registerFont(TTFont("Arial", str(ARIAL)))
    pdfmetrics.registerFont(TTFont("Arial-Bold", str(ARIAL_BOLD)))
    FONT, BOLD = "Arial", "Arial-Bold"

ROWS_PER_PAGE = 22


def render_pdf(path: Path, title: str, left: list[str], right: list[str], meta: list[str],
               columns: list[tuple[str, float, str]], rows: list[list[str]],
               totals: list[tuple[str, str]], notes: list[str] = ()) -> int:
    """Draw a business document; tables longer than ROWS_PER_PAGE continue on new pages."""
    c = canvas.Canvas(str(path), pagesize=A4)
    width, height = A4
    pages = [rows[i:i + ROWS_PER_PAGE] for i in range(0, len(rows), ROWS_PER_PAGE)] or [[]]
    xs, x = [], 40
    for _, w, _ in columns:
        xs.append(x)
        x += w

    for page_no, page_rows in enumerate(pages, start=1):
        y = height - 50
        if page_no == 1:
            c.setFont(BOLD, 18)
            c.drawString(40, y, title)
            y -= 28
            c.setFont(BOLD, 10)
            c.drawString(40, y, left[0])
            c.drawString(320, y, right[0])
            c.setFont(FONT, 9)
            for i in range(1, max(len(left), len(right))):
                y -= 13
                if i < len(left):
                    c.drawString(40, y, left[i])
                if i < len(right):
                    c.drawString(320, y, right[i])
            y -= 22
            for line in meta:
                c.drawString(40, y, line)
                y -= 13
            y -= 10
        else:
            c.setFont(FONT, 9)
            c.drawString(40, y, f"{title} (continued)")
            y -= 24

        c.setFont(BOLD, 9)
        for (head, w, align), cx in zip(columns, xs):
            c.drawRightString(cx + w - 6, y, head) if align == "r" else c.drawString(cx, y, head)
        y -= 4
        c.line(40, y, x, y)
        c.setFont(FONT, 9)
        for row in page_rows:
            y -= 15
            for (head, w, align), cx, cell in zip(columns, xs, row):
                c.drawRightString(cx + w - 6, y, cell) if align == "r" else c.drawString(cx, y, cell)

        if page_no == len(pages):
            y -= 10
            c.line(300, y, x, y)
            for label, value in totals:
                y -= 16
                is_total = label.upper().startswith(("TOTAL", "NET CLAIM"))
                c.setFont(BOLD if is_total else FONT, 10 if is_total else 9)
                c.drawRightString(x - 90, y, label)
                c.drawRightString(x - 6, y, value)
            c.setFont(FONT, 8)
            for note in notes:
                y -= 14
                c.drawString(40, y, note)
        c.setFont(FONT, 8)
        c.drawRightString(width - 40, 30, f"Page {page_no} of {len(pages)}")
        c.showPage()
    c.save()
    return len(pages)


def to_degraded_image(pdf_path: Path, out_path: Path, rng: random.Random, style: str) -> None:
    """Rasterize page 1 and make it look scanned or photographed."""
    page = pdfium.PdfDocument(str(pdf_path))[0]
    img = page.render(scale=2).to_pil()
    if style == "scan":
        img = img.convert("L").rotate(rng.uniform(-1.5, 1.5), expand=True, fillcolor=255,
                                      resample=Image.BICUBIC)
        img = img.filter(ImageFilter.GaussianBlur(rng.uniform(0.3, 0.8)))
        img = ImageEnhance.Contrast(img).enhance(rng.uniform(0.8, 0.95))
    else:  # phone photo: tilted page on a dark table, softer focus, smaller
        img = img.convert("RGB").rotate(rng.uniform(-4, 4), expand=True, fillcolor=(250, 250, 248),
                                        resample=Image.BICUBIC)
        margin = int(img.width * 0.06)
        shade = rng.randint(40, 90)
        bg = Image.new("RGB", (img.width + 2 * margin, img.height + 2 * margin), (shade, shade - 5, shade - 10))
        bg.paste(img, (margin, margin))
        img = ImageEnhance.Brightness(bg).enhance(rng.uniform(0.8, 1.0))
        img = img.filter(ImageFilter.GaussianBlur(rng.uniform(0.6, 1.2)))
        img.thumbnail((1400, 1400))
    img.save(out_path, format="JPEG", quality=rng.randint(55, 80))


def finish(folder: Path, doc_id: str, rng: random.Random, draw, force_pdf: bool) -> tuple[str, str]:
    """Render as PDF, or as a degraded scan/photo JPG (single-page documents only)."""
    pdf_path = folder / f"{doc_id}.pdf"
    pages = draw(pdf_path)
    render = "pdf" if force_pdf or pages > 1 else rng.choices(["pdf", "scan", "photo"], [55, 25, 20])[0]
    if render == "pdf":
        return pdf_path.name, render
    img_path = folder / f"{doc_id}.jpg"
    to_degraded_image(pdf_path, img_path, rng, render)
    pdf_path.unlink()
    return img_path.name, render


# --------------------------------------------------------------- invoices

INVOICE_CASES = ["plain", "discount", "tax_inclusive", "other_charges", "no_tax",
                 "wrong_total", "ambiguous_date", "month_name_date", "multipage"]


def make_invoice(folder: Path, doc_id: str, case: str, country: str, rng: random.Random, split: str) -> None:
    fk, currency, rate, tax_label, date_style, num, dec, mult = LOCALES[country]
    fake = Faker(fk)
    fake.seed_instance(rng.randint(0, 10**9))
    m = lambda x: money(x, num, dec)

    n_lines = rng.randint(28, 40) if case == "multipage" else rng.randint(2, 6)
    items = []
    for desc, base, _ in rng.sample(CATALOG, min(n_lines, len(CATALOG))) + \
            [rng.choice(CATALOG) for _ in range(max(0, n_lines - len(CATALOG)))]:
        qty = rng.randint(1, 10)
        unit = unit_price(base, country, rng, 0.9, 1.1)
        items.append({"description": desc, "quantity": float(qty), "unit_price": unit,
                      "amount": round(qty * unit, dec)})

    subtotal = round(sum(i["amount"] for i in items), dec)
    discount = round(subtotal * rng.choice([0.05, 0.1, 0.15]), dec) if case == "discount" else None
    other = round(rng.choice([15, 25, 40]) * mult, dec) if case == "other_charges" else None
    taxable = round(subtotal - (discount or 0) + (other or 0), dec)
    prices_include_tax = case == "tax_inclusive"
    if case == "tax_inclusive":
        tax = round(taxable - taxable / (1 + rate), dec)
        total = taxable
    elif case == "no_tax":
        tax, total = 0.0, taxable
    else:
        tax = round(taxable * rate, dec)
        total = round(taxable + tax, dec)
    printed_total = round(total + (10 if dec else 10000), dec) if case == "wrong_total" else total

    issue = rand_date(rng, ambiguous=case == "ambiguous_date")
    due = issue + timedelta(days=30)
    style = "long" if case == "month_name_date" else date_style
    if case == "ambiguous_date" and country == "DE":
        style = "dmy_dot"
    vendor, customer = two_companies(fake)
    address = one_line(fake.address())
    tax_id = {"US": f"{rng.randint(10, 99)}-{rng.randint(1000000, 9999999)}",
              "GB": f"GB{rng.randint(100000000, 999999999)}", "DE": f"DE{rng.randint(100000000, 999999999)}",
              "FR": f"FR{rng.randint(10, 99)}{rng.randint(100000000, 999999999)}",
              "VN": f"0{rng.randint(100000000, 999999999)}"}[country]
    number = rng.choice([f"INV-{issue.year}-{rng.randint(1, 9999):04d}", f"{issue.year}/{rng.randint(100, 999)}",
                         f"F-{rng.randint(10000, 99999)}"])

    ex = "incl. " if prices_include_tax else ""
    totals = [(f"Subtotal ({ex}{tax_label})" if prices_include_tax else "Subtotal", m(subtotal))]
    if discount:
        totals.append(("Discount", f"-{m(discount)}"))
    if other:
        totals.append(("Shipping & handling", m(other)))
    if case == "no_tax":
        totals.append((f"{tax_label} exempt", m(0)))
    elif prices_include_tax:
        totals.append((f"incl. {tax_label} {rate:.0%}", m(tax)))
    else:
        totals.append((f"{tax_label} {rate * 100:g}%", m(tax)))
    totals.append((f"TOTAL ({currency})", m(printed_total)))

    def draw(path):
        return render_pdf(
            path, "INVOICE", [vendor, *address.split(", "), f"{TAX_ID_PREFIX[country]}{tax_id}"],
            ["Bill to:", customer],
            [f"Invoice No: {number}", f"Invoice Date: {fmt_date(issue, style)}",
             f"Due Date: {fmt_date(due, style)}", f"Currency: {currency}"],
            [("Description", 250, "l"), ("Qty", 50, "r"), ("Unit Price", 100, "r"), ("Amount", 115, "r")],
            [[i["description"], str(int(i["quantity"])), m(i["unit_price"]), m(i["amount"])] for i in items],
            totals, ["Thank you for your business."])

    file_name, render = finish(folder, doc_id, rng, draw, force_pdf=False)
    fields = {
        "document_type": "invoice", "vendor_name": vendor, "vendor_address": address,
        "vendor_tax_id": tax_id, "country": country, "customer_name": customer, "invoice_number": number,
        "invoice_date_as_printed": fmt_date(issue, style), "invoice_date": issue.isoformat(),
        "due_date": due.isoformat(), "currency": currency, "prices_include_tax": prices_include_tax,
        "subtotal": subtotal, "discount": discount, "other_charges": other,
        "tax_amount": tax, "total": printed_total,  # the PRINTED total, even when it is wrong
    }
    write_gt(folder, doc_id=doc_id, schema="invoice", file_name=file_name, source="synthetic",
             license="generated", fields=fields, line_items=items,
             expect_warnings=case == "wrong_total", fully_labeled=True,
             tags=["synthetic", "invoice", f"case:{case}", f"country:{country}", f"render:{render}"],
             split=split)


# --------------------------------------------------------- purchase orders

PO_CASES = ["plain", "shipping", "wrong_total", "multipage"]


def make_purchase_order(folder: Path, doc_id: str, case: str, country: str, rng: random.Random, split: str) -> None:
    fk, currency, rate, tax_label, date_style, num, dec, mult = LOCALES[country]
    fake = Faker(fk)
    fake.seed_instance(rng.randint(0, 10**9))
    m = lambda x: money(x, num, dec)

    n_lines = rng.randint(26, 34) if case == "multipage" else rng.randint(2, 7)
    picks = [rng.choice(CATALOG) for _ in range(n_lines)]
    items = []
    for desc, base, sku in picks:
        qty = rng.randint(1, 50)
        unit = unit_price(base, country, rng, 0.85, 1.0)
        items.append({"sku": sku, "description": desc, "quantity": float(qty), "unit_price": unit,
                      "amount": round(qty * unit, dec)})
    subtotal = round(sum(i["amount"] for i in items), dec)
    shipping = round(rng.choice([20, 35, 60]) * mult, dec) if case in ("shipping", "multipage") else None
    tax = round((subtotal + (shipping or 0)) * rate, dec)
    total = round(subtotal + (shipping or 0) + tax, dec)
    printed_total = round(total + (25 if dec else 25000), dec) if case == "wrong_total" else total

    order = rand_date(rng)  # day > 12: unambiguous (PO schema has no as-printed date field)
    delivery = order + timedelta(days=rng.choice([7, 10, 14, 21]))
    buyer, supplier = two_companies(fake)
    ship_to = one_line(fake.address())
    po_number = f"PO-{rng.randint(10000, 99999)}"
    terms = rng.choice(["Net 30", "Net 15", "Due on receipt", "Net 45"])

    totals = [("Subtotal", m(subtotal))]
    if shipping:
        totals.append(("Shipping", m(shipping)))
    totals += [(f"{tax_label} {rate * 100:g}%", m(tax)), (f"TOTAL ({currency})", m(printed_total))]

    def draw(path):
        return render_pdf(
            path, "PURCHASE ORDER", [buyer, "Buyer"], ["Supplier:", supplier],
            [f"PO Number: {po_number}", f"Order Date: {fmt_date(order, date_style)}",
             f"Requested Delivery: {fmt_date(delivery, date_style)}", f"Payment Terms: {terms}",
             f"Ship To: {ship_to}", f"Currency: {currency}"],
            [("SKU", 85, "l"), ("Description", 190, "l"), ("Qty", 45, "r"), ("Unit Price", 90, "r"),
             ("Amount", 105, "r")],
            [[i["sku"], i["description"], str(int(i["quantity"])), m(i["unit_price"]), m(i["amount"])]
             for i in items],
            totals)

    file_name, render = finish(folder, doc_id, rng, draw, force_pdf=False)
    fields = {"po_number": po_number, "buyer_name": buyer, "supplier_name": supplier,
              "order_date": order.isoformat(), "delivery_date": delivery.isoformat(), "ship_to_address": ship_to,
              "payment_terms": terms, "currency": currency, "subtotal": subtotal, "shipping": shipping,
              "tax_amount": tax, "total": printed_total}
    write_gt(folder, doc_id=doc_id, schema="purchase_order", file_name=file_name, source="synthetic",
             license="generated", fields=fields, line_items=items,
             expect_warnings=case == "wrong_total", fully_labeled=True,
             tags=["synthetic", "purchase_order", f"case:{case}", f"country:{country}", f"render:{render}"],
             split=split)


# ------------------------------------------------------- insurance estimates

ESTIMATE_CASES = ["plain", "multipage", "wrong_acv_line", "prior_payment"]
LOSS_TYPES = ["water", "fire", "wind", "hail", "theft", "other"]


def make_estimate(folder: Path, doc_id: str, case: str, rng: random.Random, split: str) -> None:
    fake = Faker("en_US")
    fake.seed_instance(rng.randint(0, 10**9))
    m = lambda x: money(x, "us", 2)

    n_lines = rng.randint(26, 36) if case == "multipage" else rng.randint(4, 12)
    areas = rng.sample(AREAS, rng.randint(1, 4))
    items = []
    for k in range(n_lines):
        desc, unit, base = rng.choice(REPAIRS)
        qty = float(rng.randint(1, 8)) if unit in ("EA", "HR", "SQ") else float(rng.randint(20, 480))
        price = round(base * rng.uniform(0.9, 1.15), 2)
        rcv = round(qty * price, 2)
        dep = round(rcv * rng.choice([0, 0.1, 0.2, 0.3]), 2)
        items.append({"area": areas[k * len(areas) // n_lines], "description": desc, "quantity": qty,
                      "unit": unit, "unit_price": price, "rcv": rcv, "depreciation": dep,
                      "acv": round(rcv - dep, 2)})
    if case == "wrong_acv_line":
        bad = rng.randrange(len(items))
        items[bad]["acv"] = round(items[bad]["acv"] + 50, 2)  # printed wrong; label keeps the printed value

    total_rcv = round(sum(i["rcv"] for i in items), 2)
    total_dep = round(sum(i["depreciation"] for i in items), 2)
    total_acv = round(sum(i["acv"] for i in items), 2)
    deductible = float(rng.choice([500, 1000, 2500]))
    prior = float(rng.choice([1000, 2000, 3500])) if case == "prior_payment" else 0.0
    net = round(total_acv - deductible - prior, 2)

    loss = rng.choice(LOSS_TYPES)
    loss_date = rand_date(rng)
    insured = fake.name()
    prop = one_line(fake.address())
    estimator = f"{fake.last_name()} Restoration LLC"
    claim, policy = f"CLM-{rng.randint(1000000, 9999999)}", f"HO-{rng.randint(10000000, 99999999)}"

    totals = [("Total RCV", m(total_rcv)), ("Less Depreciation", f"-{m(total_dep)}"),
              ("Total ACV", m(total_acv)), ("Less Deductible", f"-{m(deductible)}")]
    if prior:
        totals.append(("Less Prior Payments", f"-{m(prior)}"))
    totals.append(("NET CLAIM", m(net)))

    def draw(path):
        return render_pdf(
            path, "PROPERTY DAMAGE ESTIMATE", [estimator, "Estimator"], ["Insured:", insured],
            [f"Claim Number: {claim}", f"Policy Number: {policy}", f"Property: {prop}",
             f"Date of Loss: {fmt_date(loss_date, 'mdy')}", f"Type of Loss: {loss.title()}"],
            [("Area", 70, "l"), ("Description", 165, "l"), ("Qty", 40, "r"), ("Unit", 32, "l"),
             ("Price", 55, "r"), ("RCV", 65, "r"), ("Depr.", 55, "r"), ("ACV", 60, "r")],
            [[i["area"], i["description"], f"{i['quantity']:g}", i["unit"], m(i["unit_price"]), m(i["rcv"]),
              m(i["depreciation"]), m(i["acv"])] for i in items],
            totals)

    file_name, render = finish(folder, doc_id, rng, draw, force_pdf=False)
    fields = {"claim_number": claim, "policy_number": policy, "insured_name": insured, "property_address": prop,
              "date_of_loss": loss_date.isoformat(), "type_of_loss": loss, "estimator": estimator,
              "total_rcv": total_rcv, "total_depreciation": total_dep, "total_acv": total_acv,
              "deductible": deductible, "net_claim": net}
    write_gt(folder, doc_id=doc_id, schema="insurance_estimate", file_name=file_name, source="synthetic",
             license="generated", fields=fields, line_items=items,
             # A prior payment makes ACV - deductible != net claim, which the validator flags for review.
             expect_warnings=case in ("wrong_acv_line", "prior_payment"), fully_labeled=True,
             tags=["synthetic", "insurance_estimate", f"case:{case}", "country:US", f"render:{render}"],
             split=split)


# ------------------------------------------------------------------- main


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("eval_dir", type=Path)
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--invoices", type=int, default=45)
    parser.add_argument("--purchase-orders", type=int, default=20)
    parser.add_argument("--estimates", type=int, default=20)
    args = parser.parse_args()
    # Same seed -> identical dataset every time. (Never use hash() for this: Python
    # randomizes string hashes per process, so results would change between runs.)
    rng = random.Random(args.seed)
    countries = list(LOCALES)

    # Cases cycle so each is covered evenly; 9 invoice cases x 5 countries are
    # coprime, so the case/country combinations also vary.
    jobs = [
        ("invoice", args.invoices, INVOICE_CASES,
         lambda f, i, case, n, s: make_invoice(f, i, case, countries[n % len(countries)], rng, s)),
        ("purchase_order", args.purchase_orders, PO_CASES,
         lambda f, i, case, n, s: make_purchase_order(f, i, case, countries[n % len(countries)], rng, s)),
        ("insurance_estimate", args.estimates, ESTIMATE_CASES,
         lambda f, i, case, n, s: make_estimate(f, i, case, rng, s)),
    ]
    for schema, count, cases, make in jobs:
        folder = args.eval_dir / schema
        folder.mkdir(parents=True, exist_ok=True)
        for n in range(count):
            # Stratified split: case k appears at n = k, k+len(cases), k+2*len(cases)...
            # Rounds 1 and 4 of every case go to test, so EVERY hard case is in both
            # dev and test (a random split could leave a rare case out of test).
            rnd = n // len(cases)
            split = "test" if rnd % 3 == 1 else "dev"
            make(folder, f"syn_{schema}_{n:04d}", cases[n % len(cases)], n, split)
        print(f"{schema:<20} {count} synthetic documents")


if __name__ == "__main__":
    main()
