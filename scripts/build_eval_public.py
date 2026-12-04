"""Build the public part of the eval set: real receipts/invoices + labels converted to our schema.

Sources (Hugging Face dataset viewer API, no extra packages):
  SROIE    scanned Malaysian receipts   labels: company, date, address, total
  CORD     Indonesian receipt photos    labels: totals, discount, tax, line items
  katanaml invoice images               labels: number, date, tax ID, totals, line items

Conversion rule: only label a field when the original label can be converted
WITHOUT guessing. An unparseable value is dropped (field stays unlabeled), never
approximated: a wrong answer key is worse than a missing one.

    uv run python -I scripts/build_eval_public.py data/eval
"""

import argparse
import hashlib
import json
import re
import sys
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

from docextract.evalset import split_for, write_gt

API = "https://datasets-server.huggingface.co/rows"
HEADERS = {"User-Agent": "docextract-eval-builder"}
ALREADY_STUDIED = 5  # rows 0-4 of each source were used while tuning the validator -> dev only


# ------------------------------------------------------------ download


def get_json(url: str) -> dict:
    with urllib.request.urlopen(urllib.request.Request(url, headers=HEADERS), timeout=60) as r:
        return json.load(r)


def fetch_rows(dataset: str, split: str, count: int) -> list[dict]:
    rows = []
    while len(rows) < count:
        q = urllib.parse.urlencode({"dataset": dataset, "config": "default", "split": split,
                                    "offset": len(rows), "length": min(100, count - len(rows))})
        page = get_json(f"{API}?{q}")["rows"]
        if not page:
            break
        rows += page
    return rows


def download(url: str) -> bytes:
    with urllib.request.urlopen(urllib.request.Request(url, headers=HEADERS), timeout=60) as r:
        return r.read()


# ------------------------------------------------------- value parsing


def parse_date(text: str, formats: list[str]) -> str | None:
    text = (text or "").strip()
    for fmt in formats:
        try:
            return datetime.strptime(text, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def parse_dot_comma_decimal(text: str) -> float | None:
    """'1,234.50' / '193.00' / 'RM 12.90' -> float. Decimal point is '.'."""
    s = re.sub(r"[^\d.,-]", "", text or "")
    if not re.fullmatch(r"-?\d{1,3}(,\d{3})*(\.\d+)?|-?\d+(\.\d+)?", s):
        return None
    return float(s.replace(",", ""))


def parse_comma_decimal(text: str) -> float | None:
    """'$ 1 394,67' / '889,20' -> float. Decimal comma, space/dot thousands."""
    s = re.sub(r"[^\d.,-]", "", (text or "").replace(" ", ""))
    if not re.fullmatch(r"-?\d{1,3}(\.\d{3})*(,\d+)?|-?\d+(,\d+)?", s):
        return None
    return float(s.replace(".", "").replace(",", "."))


def parse_idr(text: str) -> float | None:
    """Rupiah has no decimals: '60.000', '28,000', '91000', '-19,400' -> float.

    Anything else (e.g. '4.5') is ambiguous, so it stays unlabeled.
    """
    s = re.sub(r"[^\d.,-]", "", text or "")
    if re.fullmatch(r"-?\d{1,3}([.,]\d{3})+|-?\d+", s):
        return float(re.sub(r"[.,]", "", s))
    return None


def leading_number(text: str) -> float | None:
    m = re.match(r"\s*x?\s*(\d+(?:[.,]\d+)?)", text or "")
    return float(m.group(1).replace(",", ".")) if m else None


def set_if(fields: dict, key: str, value) -> None:
    if value is not None:
        fields[key] = value


# ---------------------------------------------------------- converters


def convert_sroie(row: dict) -> tuple[dict, list | None, list[str]]:
    e = row["entities"]
    fields: dict = {}
    set_if(fields, "vendor_name", (e.get("company") or "").strip() or None)
    set_if(fields, "vendor_address", (e.get("address") or "").strip() or None)
    set_if(fields, "invoice_date", parse_date(e.get("date"), [
        "%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y", "%d/%m/%y", "%d-%m-%y", "%Y-%m-%d",
        "%d %b %Y", "%d-%b-%Y", "%d %B %Y", "%b %d, %Y"]))
    set_if(fields, "total", parse_dot_comma_decimal(e.get("total")))
    fields["country"] = "MY"
    return fields, None, ["receipt", "scan", "country:MY"]


def convert_cord(row: dict) -> tuple[dict, list | None, list[str]]:
    gt = json.loads(row["ground_truth"])["gt_parse"]
    # No country/currency labels: CORD receipts rarely print them (addresses are blurred),
    # and the prompt tells the model not to guess. The answer key must follow the same rules.
    fields: dict = {}
    tags = ["receipt", "photo", "country:ID"]
    sub, tot = gt.get("sub_total") or {}, gt.get("total") or {}
    if isinstance(sub, list):  # rare multi-block receipts: too ambiguous to label
        sub = {}
    if isinstance(tot, list):
        tot = {}
    set_if(fields, "total", parse_idr(tot.get("total_price")))
    set_if(fields, "subtotal", parse_idr(sub.get("subtotal_price")))
    set_if(fields, "tax_amount", parse_idr(sub.get("tax_price")))
    discount = parse_idr(sub.get("discount_price"))
    if discount is not None:
        fields["discount"] = abs(discount)
        tags.append("has_discount")

    menu = gt.get("menu") or []
    items, has_sub = cord_lines(menu if isinstance(menu, list) else [menu])
    if has_sub:
        tags.append("has_sub_items")
    return fields, items, tags


def cord_lines(menu: list[dict]) -> tuple[list[dict] | None, bool]:
    """Menu lines, with toppings/add-ons ("sub") as their own lines.

    Our schema says "include every line item, in the order printed", and the
    model reads an add-on printed on its own row as a line. CORD nests it under
    the main item instead, so we flatten it to match. (First eval run: 5 receipts
    were "wrong" only because this converter had dropped the add-ons.)
    """
    items, has_sub = [], False
    for m in menu:
        subs = m.get("sub") or []
        subs = subs if isinstance(subs, list) else [subs]
        has_sub = has_sub or bool(subs)
        for line in [m, *subs]:
            amount = parse_idr(line.get("price"))
            if not line.get("nm") or amount is None:
                return None, has_sub  # a line without a readable price: the list cannot be labeled reliably
            items.append({"description": line["nm"], "quantity": leading_number(line.get("cnt")),
                          "unit_price": parse_idr(line.get("unitprice")), "amount": amount})
    return items, has_sub


def convert_katanaml(row: dict) -> tuple[dict, list | None, list[str]]:
    gt = json.loads(row["ground_truth"])["gt_parse"]
    h, s = gt.get("header", {}), gt.get("summary", {})
    fields: dict = {"document_type": "invoice"}
    set_if(fields, "invoice_number", (h.get("invoice_no") or "").strip() or None)
    set_if(fields, "invoice_date", parse_date(h.get("invoice_date"), ["%m/%d/%Y"]))
    set_if(fields, "vendor_tax_id", (h.get("seller_tax_id") or "").strip() or None)
    set_if(fields, "subtotal", parse_comma_decimal(s.get("total_net_worth")))
    set_if(fields, "tax_amount", parse_comma_decimal(s.get("total_vat")))
    set_if(fields, "total", parse_comma_decimal(s.get("total_gross_worth")))
    # 'seller' mixes name and address in one string: cannot split without guessing -> unlabeled.

    items = []
    for it in gt.get("items", []):
        amount = parse_comma_decimal(it.get("item_net_worth"))  # our schema: net amount
        if amount is None:
            items = None
            break
        items.append({"description": it.get("item_desc", ""), "quantity": parse_comma_decimal(it.get("item_qty")),
                      "unit_price": parse_comma_decimal(it.get("item_net_price")), "amount": amount})
    return fields, items, ["invoice", "rendered", "net_and_gross_columns"]


# Public labels contain mistakes. Fix one ONLY after checking the image itself,
# never just because the model disagreed, and record what was seen.
LABEL_FIXES = {
    "katanaml_test_0013": ({"total": 157929.37},
                           "label 1579929.37 has an extra digit; image prints Gross worth $ 157 929,37 "
                           "(= net 143 572,15 + VAT 14 357,22). Checked 2026-12-03."),
}

SOURCES = [
    # prefix, dataset, split, how many, converter, license
    ("sroie", "jsdnrs/ICDAR2019-SROIE", "test", 40, convert_sroie, "CC-BY-4.0"),
    ("cord", "naver-clova-ix/cord-v2", "test", 35, convert_cord, "CC-BY-4.0"),
    ("katanaml", "katanaml-org/invoices-donut-data-v1", "test", 25, convert_katanaml, "MIT"),
]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("eval_dir", type=Path)
    args = parser.parse_args()
    folder = args.eval_dir / "invoice"
    folder.mkdir(parents=True, exist_ok=True)

    seen_hashes: set[str] = set()
    for prefix, dataset, split, count, convert, lic in SOURCES:
        made = dupes = skipped = 0
        for item in fetch_rows(dataset, split, count):
            row, idx = item["row"], item["row_idx"]
            doc_id = f"{prefix}_{split}_{idx:04d}"
            image = download(row["image"]["src"])
            digest = hashlib.sha256(image).hexdigest()
            if digest in seen_hashes:
                dupes += 1
                continue
            seen_hashes.add(digest)
            try:
                fields, items, tags = convert(row)
            except (KeyError, ValueError, TypeError) as e:
                print(f"  skip {doc_id}: cannot convert labels ({e})", file=sys.stderr)
                skipped += 1
                continue
            if doc_id in LABEL_FIXES:
                fix, reason = LABEL_FIXES[doc_id]
                fields.update(fix)
                tags.append("label_fixed")
                print(f"  fixed label {doc_id}: {reason}")
            (folder / f"{doc_id}.jpg").write_bytes(image)
            write_gt(folder, doc_id=doc_id, schema="invoice", file_name=f"{doc_id}.jpg",
                     source=dataset, license=lic, fields=fields, line_items=items,
                     expect_warnings=None, tags=tags + [f"source:{prefix}"],
                     split=split_for(doc_id, force_dev=idx < ALREADY_STUDIED))
            made += 1
        print(f"{prefix:<9} {made} documents  ({dupes} duplicates, {skipped} unconvertible)")


if __name__ == "__main__":
    main()
