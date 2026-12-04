"""Run extraction on every document in a folder tree and save one JSON per file.

Cost controls:
- Files whose output already exists are skipped (never pay twice); --force re-runs.
- Byte-identical files (same SHA-256) are sent once; copies reuse the result.

    uv run python scripts/run_folder.py data/raw/public data/outputs/public
    uv run python scripts/run_folder.py data/raw/public data/outputs/exp_haiku --model claude-haiku-5-5
    uv run python scripts/run_folder.py data/raw/public data/outputs/exp_1568 --max-side 1568
"""

import argparse
import hashlib
import json
import sys
from pathlib import Path

from dotenv import load_dotenv

from docextract.extractor import extract

SUFFIXES = {".pdf", ".png", ".jpg", ".jpeg", ".webp", ".gif"}


def main() -> None:
    load_dotenv()
    parser = argparse.ArgumentParser()
    parser.add_argument("src", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--schema", default="invoice")
    parser.add_argument("--model", help="Override DOCEXTRACT_MODEL for this run")
    parser.add_argument("--max-side", type=int, help="Downscale images so the longest side is at most this")
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()

    files = sorted(p for p in args.src.rglob("*") if p.suffix.lower() in SUFFIXES)
    seen: dict[str, Path] = {}  # sha256 -> output file of the first copy
    total_cost = 0.0

    for path in files:
        dest = args.out / path.relative_to(args.src).with_suffix(".json")
        digest = hashlib.sha256(path.read_bytes()).hexdigest()

        if digest in seen:
            first = json.loads(seen[digest].read_text(encoding="utf-8"))
            first.update(file=str(path), duplicate_of=first["file"])
            first["meta"] = {**first["meta"], "cost_usd": 0.0, "input_tokens": 0, "output_tokens": 0}
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(json.dumps(first, indent=2, ensure_ascii=False), encoding="utf-8")
            print(f"dup    {path.name}  (same file as {Path(first['duplicate_of']).name}, $0)")
            continue
        if dest.exists() and not args.force:
            seen[digest] = dest
            print(f"skip   {path.name}")
            continue

        try:
            r = extract(path, doc_type=args.schema, model=args.model, max_image_side=args.max_side)
        except Exception as e:  # keep going; one bad file should not stop the batch
            print(f"ERROR  {path.name}: {e}", file=sys.stderr)
            continue

        total_cost += r.cost_usd
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(json.dumps({
            "file": str(path),
            "sha256": digest,
            "doc_type": r.doc_type,
            "data": r.data.model_dump() if r.data else None,
            "needs_review": r.needs_review,
            "warnings": r.warnings,
            "error": r.error,
            "meta": {"model": r.model, "max_side": args.max_side,
                     "input_tokens": r.input_tokens, "output_tokens": r.output_tokens,
                     "cost_usd": round(r.cost_usd, 5), "latency_s": round(r.latency_s, 2)},
        }, indent=2, ensure_ascii=False), encoding="utf-8")
        seen[digest] = dest
        flag = "REVIEW" if r.needs_review else "ok"
        print(f"{flag:<6} {path.name}  in={r.input_tokens} out={r.output_tokens} ${r.cost_usd:.4f}")

    print(f"\nSpent this run: ${total_cost:.4f}")


if __name__ == "__main__":
    main()
