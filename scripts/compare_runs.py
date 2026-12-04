"""Quick side-by-side comparison of extraction runs on the public samples.

This is NOT the Phase 3 eval: it only checks the header fields the public
datasets label (no line items), with simple normalization. Use it to compare
cost/quality trade-offs (model, image size) on the same documents.

    uv run python scripts/compare_runs.py data/outputs/public data/outputs/exp_haiku ...
"""

import json
import re
import sys
from datetime import datetime
from pathlib import Path


def num(text: str, decimal_comma: bool = False, no_decimals: bool = False) -> float | None:
    s = re.sub(r"[^\d.,-]", "", text or "")
    if not s:
        return None
    if no_decimals:  # IDR amounts: '.' and ',' are both thousands separators
        return float(s.replace(".", "").replace(",", ""))
    if decimal_comma:
        s = s.replace(".", "").replace(",", ".")
    else:
        s = s.replace(",", "")
    return float(s)


def iso(text: str, fmt: str) -> str | None:
    try:
        return datetime.strptime(text.strip()[:10], fmt).date().isoformat()
    except ValueError:
        return None


def expected_fields(labels: dict) -> dict:
    """Map each dataset's own label format onto our schema's field names."""
    if "entities" in labels:  # SROIE
        e = labels["entities"]
        return {"vendor_name": e["company"], "invoice_date": iso(e["date"], "%d/%m/%Y"), "total": num(e["total"])}
    gt = (labels.get("ground_truth") or {}).get("gt_parse")
    if not gt:
        return {}  # unlabeled (voxel51)
    if "header" in gt:  # katanaml
        h, s = gt["header"], gt["summary"]
        return {
            "invoice_number": h["invoice_no"],
            "invoice_date": iso(h["invoice_date"], "%m/%d/%Y"),
            "subtotal": num(s["total_net_worth"], decimal_comma=True),
            "tax_amount": num(s["total_vat"], decimal_comma=True),
            "total": num(s["total_gross_worth"], decimal_comma=True),
        }
    return {"total": num(gt["total"]["total_price"], no_decimals=True)}  # CORD


def same(expected, actual) -> bool:
    if isinstance(expected, float):
        return actual is not None and abs(float(actual) - expected) < 0.011
    return str(actual or "").strip().lower() == str(expected).strip().lower()


def load_run(folder: Path) -> dict[str, dict]:
    return {p.stem: json.loads(p.read_text(encoding="utf-8")) for p in folder.rglob("*.json")}


def main() -> None:
    runs = {Path(a).name: load_run(Path(a)) for a in sys.argv[1:]}
    # Compare only documents present in every run, minus known duplicates.
    common = set.intersection(*(set(r) for r in runs.values()))
    dups = {k for r in runs.values() for k, o in r.items() if o.get("duplicate_of")}
    docs = sorted(common - dups)

    print(f"{len(docs)} unique documents\n")
    header = f"{'run':<20}{'fields ok':>12}{'review':>9}{'avg in':>9}{'avg out':>9}{'$/doc':>9}{'avg s':>8}"
    print(header + "\n" + "-" * len(header))
    misses = {}
    for name, run in runs.items():
        ok = total = review = tin = tout = 0
        cost = secs = 0.0
        for doc in docs:
            o = run[doc]
            labels = json.loads(Path(o["file"]).with_suffix(".labels.json").read_text(encoding="utf-8"))["labels"]
            data = o["data"] or {}
            for fld, exp in expected_fields(labels).items():
                total += 1
                if same(exp, data.get(fld)):
                    ok += 1
                else:
                    misses.setdefault(name, []).append(f"{doc}.{fld}: expected {exp!r}, got {data.get(fld)!r}")
            review += o["needs_review"]
            m = o["meta"]
            tin += m["input_tokens"]; tout += m["output_tokens"]; cost += m["cost_usd"]; secs += m["latency_s"]
        n = len(docs)
        print(f"{name:<20}{f'{ok}/{total}':>12}{f'{review}/{n}':>9}{tin // n:>9}{tout // n:>9}{cost / n:>9.4f}{secs / n:>8.1f}")

    for name, items in misses.items():
        print(f"\nMisses in {name}:")
        for line in items:
            print("  ", line)


if __name__ == "__main__":
    main()
