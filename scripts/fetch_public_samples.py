"""Download a few real receipts/invoices (+ their original labels) from public datasets.

Uses the Hugging Face dataset viewer API, so no extra packages are needed.
Files land in data/raw/public/<source>/ (git-ignored). Labels are saved in each
dataset's ORIGINAL format; converting them to our schemas is Phase 2 work.

    uv run python -I scripts/fetch_public_samples.py data/raw/public --per-source 5
"""

import argparse
import json
import urllib.parse
import urllib.request
from pathlib import Path

API = "https://datasets-server.huggingface.co/rows"
HEADERS = {"User-Agent": "docextract-sample-fetcher"}

# name, dataset id, config, split, label field(s), license, what it is
SOURCES = [
    ("cord_indonesia_receipts", "naver-clova-ix/cord-v2", "default", "test", ["ground_truth"], "CC-BY-4.0",
     "Phone photos of Indonesian restaurant/shop receipts, with line items"),
    ("sroie_malaysia_receipts", "jsdnrs/ICDAR2019-SROIE", "default", "test", ["entities", "key"], "CC-BY-4.0",
     "Scanned Malaysian receipts; labels: company, date, address, total"),
    ("katanaml_invoices", "katanaml-org/invoices-donut-data-v1", "default", "test", ["ground_truth"], "MIT",
     "Invoice images with header, line items and summary labels"),
    ("voxel51_invoices", "Voxel51/high-quality-invoice-images-for-ocr", "default", "train", [], "ODbL",
     "Invoice images of varied layouts; no field labels"),
]


def get_json(url: str) -> dict:
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.load(resp)


def download(url: str, dest: Path) -> None:
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=60) as resp:
        dest.write_bytes(resp.read())


def fetch_source(out: Path, name, dataset, config, split, label_fields, license_, about, n) -> int:
    folder = out / name
    folder.mkdir(parents=True, exist_ok=True)
    query = urllib.parse.urlencode(
        {"dataset": dataset, "config": config, "split": split, "offset": 0, "length": n}
    )
    rows = get_json(f"{API}?{query}")["rows"]

    for item in rows:
        row, idx = item["row"], item["row_idx"]
        stem = f"{name}_{idx:03d}"
        download(row["image"]["src"], folder / f"{stem}.jpg")
        labels = {}
        for field in label_fields:
            value = row.get(field)
            # Some datasets store labels as a JSON string; decode it for readability.
            if isinstance(value, str) and value.startswith("{"):
                value = json.loads(value)
            labels[field] = value
        meta = {"source": dataset, "split": split, "row": idx, "license": license_, "labels": labels}
        (folder / f"{stem}.labels.json").write_text(
            json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8"
        )

    (folder / "SOURCE.md").write_text(
        f"# {name}\n\n- Dataset: https://huggingface.co/datasets/{dataset}\n"
        f"- License: {license_}\n- About: {about}\n",
        encoding="utf-8",
    )
    return len(rows)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("out", type=Path)
    parser.add_argument("--per-source", type=int, default=5)
    args = parser.parse_args()

    for src in SOURCES:
        try:
            count = fetch_source(args.out, *src, n=args.per_source)
            print(f"{src[0]:<26} {count} files  ({src[5]})")
        except Exception as e:  # one broken source should not stop the others
            print(f"{src[0]:<26} FAILED: {e}")


if __name__ == "__main__":
    main()
