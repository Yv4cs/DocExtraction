"""Create a few sample documents (with known correct values) for a first smoke test.

This is NOT the Phase 2 dataset generator: it makes 3 hand-written documents so
you can check the pipeline end to end. Run with:

    uv run --with reportlab --with pillow python scripts/make_smoke_samples.py
"""

import json
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

OUT = Path(__file__).resolve().parent.parent / "data" / "samples"


def save_expected(name: str, expected: dict) -> None:
    (OUT / f"{name}.expected.json").write_text(json.dumps(expected, indent=2), encoding="utf-8")


def table_pdf(path: Path, header: list[str], meta: list[str], cols: list[str], rows: list[list[str]], totals: list[str]):
    c = canvas.Canvas(str(path), pagesize=A4)
    y = 800
    c.setFont("Helvetica-Bold", 16)
    for line in header:
        c.drawString(50, y, line)
        y -= 22
        c.setFont("Helvetica", 10)
    y -= 10
    for line in meta:
        c.drawString(50, y, line)
        y -= 15
    y -= 15
    xs = [50, 140, 360, 420, 490]
    c.setFont("Helvetica-Bold", 10)
    for x, col in zip(xs[-len(cols):] if len(cols) < 5 else xs, cols):
        c.drawString(x, y, col)
    c.setFont("Helvetica", 10)
    for row in rows:
        y -= 16
        for x, cell in zip(xs[-len(row):] if len(row) < 5 else xs, row):
            c.drawString(x, y, cell)
    y -= 30
    for line in totals:
        c.drawRightString(540, y, line)
        y -= 16
    c.save()


def make_invoice() -> None:
    table_pdf(
        OUT / "invoice_ok.pdf",
        header=["INVOICE", "Acme Office Supplies Ltd"],
        meta=[
            "120 Market Street, Austin, TX 78701  |  Tax ID: 74-2938471",
            "Invoice No: INV-2026-0142",
            "Invoice Date: November 15, 2026     Due Date: December 15, 2026",
            "Bill To: Lotus Accounting Services",
        ],
        cols=["Description", "", "Qty", "Unit Price", "Amount"],
        rows=[
            ["Printer paper A4 (box)", "", "10", "$4.50", "$45.00"],
            ["Toner cartridge HP 26A", "", "2", "$89.00", "$178.00"],
            ["Desk organizer", "", "3", "$12.50", "$37.50"],
        ],
        totals=["Subtotal: $260.50", "Sales Tax (10%): $26.05", "TOTAL DUE (USD): $286.55"],
    )
    save_expected("invoice_ok", {
        "schema": "invoice", "expect_warnings": False,
        "vendor_name": "Acme Office Supplies Ltd", "invoice_number": "INV-2026-0142",
        "invoice_date": "2026-11-15", "due_date": "2026-12-15", "currency": "USD",
        "subtotal": 260.50, "tax_amount": 26.05, "total": 286.55, "line_items": 3,
    })


def make_receipt() -> None:
    img = Image.new("RGB", (480, 620), "white")
    d = ImageDraw.Draw(img)
    try:
        font = ImageFont.truetype("C:/Windows/Fonts/consola.ttf", 20)
        bold = ImageFont.truetype("C:/Windows/Fonts/consolab.ttf", 24)
    except OSError:
        font = bold = ImageFont.load_default(size=20)
    lines = [
        (bold, "SAIGON COFFEE HOUSE"),
        (font, "45 Le Loi, District 1, HCMC"),
        (font, "Receipt #: R-88213"),
        (font, "Date: 28/11/2026  09:42"),
        (font, "-" * 32),
        (font, "2 x Latte        3.50    7.00"),
        (font, "1 x Croissant    2.75    2.75"),
        (font, "-" * 32),
        (font, "Subtotal                 9.75"),
        (font, "VAT 10%                  0.98"),
        (bold, "TOTAL USD               11.73"),  # deliberately wrong: should be 10.73
        (font, ""),
        (font, "Paid by card. Thank you!"),
    ]
    y = 30
    for f, text in lines:
        d.text((30, y), text, fill="black", font=f)
        y += 40
    img.save(OUT / "receipt_bad_total.png")
    save_expected("receipt_bad_total", {
        "schema": "invoice", "expect_warnings": True,
        "why": "Printed total 11.73 but subtotal 9.75 + VAT 0.98 = 10.73 (vendor error planted on purpose).",
        "vendor_name": "Saigon Coffee House", "invoice_number": "R-88213",
        "invoice_date": "2026-11-28", "subtotal": 9.75, "tax_amount": 0.98, "total": 11.73, "line_items": 2,
    })


def make_purchase_order() -> None:
    table_pdf(
        OUT / "purchase_order.pdf",
        header=["PURCHASE ORDER", "Lotus Accounting Services"],
        meta=[
            "PO Number: PO-77812          Order Date: 2026-11-20",
            "Supplier: Acme Office Supplies Ltd",
            "Ship To: 9 Riverside Ave, Austin, TX 78702",
            "Requested Delivery: 2026-12-01     Payment Terms: Net 30",
        ],
        cols=["SKU", "Description", "Qty", "Unit Price", "Amount"],
        rows=[
            ["PAP-A4-500", "Printer paper A4 (box)", "20", "4.50", "90.00"],
            ["TON-HP26A", "Toner cartridge HP 26A", "4", "89.00", "356.00"],
        ],
        totals=["Subtotal: 446.00", "Shipping: 15.00", "Tax: 44.60", "TOTAL (USD): 505.60"],
    )
    save_expected("purchase_order", {
        "schema": "purchase_order", "expect_warnings": False,
        "po_number": "PO-77812", "buyer_name": "Lotus Accounting Services",
        "supplier_name": "Acme Office Supplies Ltd", "order_date": "2026-11-20",
        "delivery_date": "2026-12-01", "subtotal": 446.00, "shipping": 15.00,
        "tax_amount": 44.60, "total": 505.60, "line_items": 2,
    })


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    make_invoice()
    make_receipt()
    make_purchase_order()
    print(f"Created samples in {OUT}")
