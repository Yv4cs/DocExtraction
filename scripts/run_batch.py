"""Extract a whole folder with the Message Batches API: 50% cheaper, results within 24 h.

Use it for backlogs (month-end, a client's archive), not for a user waiting on a screen.

    uv run python scripts/run_batch.py submit data/samples --doc-type invoice   -> prints a batch id
    uv run python scripts/run_batch.py fetch msgbatch_...                       -> waits, then saves results

Results: data/outputs/batch/<batch id>/<file stem>.json, same format as the CLI.
"""

import argparse
import json
import sys
import time
from pathlib import Path

import anthropic
from anthropic.lib._parse._transform import to_json_output_format
from dotenv import load_dotenv

from docextract.doctypes import get_doc_type
from docextract.extractor import DEFAULT_MODEL, PRICES, _document_turn, build_system_prompt

OUT_DIR = Path("data/outputs/batch")
SUFFIXES = {".pdf", ".png", ".jpg", ".jpeg", ".gif", ".webp"}
BATCH_DISCOUNT = 0.5


def submit(folder: Path, doc_type: str, model: str, client: anthropic.Anthropic) -> None:
    dt = get_doc_type(doc_type)
    files = sorted(p for p in folder.iterdir() if p.suffix.lower() in SUFFIXES)
    if not files:
        sys.exit(f"No PDF or image files in {folder}")
    # custom_id links each result back to its file; it allows only [a-zA-Z0-9_-], max 64 chars.
    index = {f"doc-{i:05d}": str(p) for i, p in enumerate(files)}
    requests = [
        {
            "custom_id": cid,
            "params": {
                "model": model,
                "max_tokens": 16000,
                "system": build_system_prompt(dt),
                "messages": [_document_turn(Path(path), dt, None)],
                "output_config": {"format": to_json_output_format(dt.model)},  # same structured output as extract()
            },
        }
        for cid, path in index.items()
    ]
    batch = client.messages.batches.create(requests=requests)
    dest = OUT_DIR / batch.id
    dest.mkdir(parents=True, exist_ok=True)
    (dest / "index.json").write_text(json.dumps({"doc_type": doc_type, "files": index}, indent=2), encoding="utf-8")
    print(f"Submitted {len(files)} documents: {batch.id}\nFetch with: uv run python scripts/run_batch.py fetch {batch.id}")


def fetch(batch_id: str, client: anthropic.Anthropic, poll_s: int = 60) -> None:
    dest = OUT_DIR / batch_id
    meta = json.loads((dest / "index.json").read_text(encoding="utf-8"))
    dt = get_doc_type(meta["doc_type"])
    while (batch := client.messages.batches.retrieve(batch_id)).processing_status != "ended":
        print(f"{batch.processing_status}: {batch.request_counts}", flush=True)
        time.sleep(poll_s)

    total, flagged = 0.0, 0
    for item in client.messages.batches.results(batch_id):
        path = Path(meta["files"][item.custom_id])
        record = {"file": str(path), "doc_type": dt.name, "data": None, "warnings": [], "error": None}
        if item.result.type != "succeeded":
            record["error"] = f"batch result: {item.result.type}"  # errored / expired / canceled: resubmit these
        else:
            msg = item.result.message
            price_in, price_out = PRICES.get(msg.model, (0.0, 0.0))
            cost = (msg.usage.input_tokens * price_in + msg.usage.output_tokens * price_out) / 1e6 * BATCH_DISCOUNT
            total += cost
            record["meta"] = {"model": msg.model, "cost_usd": round(cost, 5), "stop_reason": msg.stop_reason}
            if msg.stop_reason != "end_turn":
                record["error"] = f"stop_reason={msg.stop_reason}"
            else:
                data = dt.model.model_validate_json(next(b.text for b in msg.content if b.type == "text"))
                record["data"] = data.model_dump()
                record["warnings"] = dt.validate(data)
        record["needs_review"] = record["data"] is None or bool(record["warnings"])
        flagged += record["needs_review"]
        (dest / f"{path.stem}.json").write_text(json.dumps(record, indent=2, ensure_ascii=False), encoding="utf-8")
    n = len(meta["files"])
    print(f"Saved {n} results to {dest}: {flagged} need review, ${total:.4f} total (batch price)")


def main() -> None:
    load_dotenv()
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("submit")
    s.add_argument("folder", type=Path)
    s.add_argument("--doc-type", default="invoice")
    s.add_argument("--model", default=DEFAULT_MODEL)
    f = sub.add_parser("fetch")
    f.add_argument("batch_id")
    args = parser.parse_args()
    client = anthropic.Anthropic()
    if args.cmd == "submit":
        submit(args.folder, args.doc_type, args.model, client)
    else:
        fetch(args.batch_id, client)


if __name__ == "__main__":
    main()
