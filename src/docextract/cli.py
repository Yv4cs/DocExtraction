"""Command line entry point.

    docextract <file> [--schema invoice|insurance_estimate|purchase_order] [--out result.json]
    docextract --list-schemas
"""

import argparse
import json
import sys
from pathlib import Path

import anthropic
from dotenv import load_dotenv

from .doctypes import DOC_TYPES
from .extractor import extract


def main() -> None:
    load_dotenv()

    parser = argparse.ArgumentParser(description="Extract structured data from a business document.")
    parser.add_argument("file", type=Path, nargs="?", help="PDF or image file")
    parser.add_argument(
        "--schema",
        choices=list(DOC_TYPES),
        default="invoice",
        help="Document type to extract (default: invoice)",
    )
    parser.add_argument("--out", type=Path, help="Write the JSON result to this file")
    parser.add_argument("--model", help="Override DOCEXTRACT_MODEL, e.g. claude-haiku-5-5")
    parser.add_argument("--max-side", type=int, help="Downscale images so the longest side is at most this")
    parser.add_argument("--list-schemas", action="store_true", help="Show supported document types and exit")
    args = parser.parse_args()

    if args.list_schemas:
        for dt in DOC_TYPES.values():
            fields = ", ".join(dt.model.model_fields)
            print(f"{dt.name:<20} {dt.label}\n{'':<20} fields: {fields}\n")
        return

    if args.file is None:
        parser.error("a file is required (or use --list-schemas)")
    if not args.file.exists():
        sys.exit(f"File not found: {args.file}")

    try:
        result = extract(args.file, doc_type=args.schema, model=args.model, max_image_side=args.max_side)
    except ValueError as e:
        sys.exit(str(e))
    except anthropic.AuthenticationError:
        sys.exit("Invalid or missing API key. Set ANTHROPIC_API_KEY in .env.")
    except anthropic.RateLimitError:
        sys.exit("Rate limited. Wait a moment and retry.")
    except anthropic.APIStatusError as e:
        sys.exit(f"API error {e.status_code}: {e.message}")
    except anthropic.APIConnectionError:
        sys.exit("Network error. Check your internet connection.")

    output = {
        "file": str(args.file),
        "doc_type": result.doc_type,
        "data": result.data.model_dump() if result.data else None,
        "needs_review": result.needs_review,
        "warnings": result.warnings,
        "error": result.error,
        "meta": {
            "model": result.model,
            "input_tokens": result.input_tokens,
            "output_tokens": result.output_tokens,
            "cost_usd": round(result.cost_usd, 5),
            "latency_s": round(result.latency_s, 2),
        },
    }
    text = json.dumps(output, indent=2, ensure_ascii=False)

    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text, encoding="utf-8")
        print(f"Saved to {args.out}")
    else:
        print(text)


if __name__ == "__main__":
    main()
