"""Measure the document-type classifier on the whole eval set (dev + test).

The type is known for every eval document, so accuracy is exact. Results are
saved, so a re-run only pays for documents not classified yet.

    uv run python scripts/eval_classifier.py            # ~$0.0005 per document with Haiku
"""

import json
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import anthropic
from dotenv import load_dotenv

from docextract.evalset import load_eval
from docextract.extractor import CLASSIFIER_MODEL, classify

OUT = Path("data/outputs/eval/classifier.jsonl")


def main() -> None:
    load_dotenv()
    done = {}
    if OUT.exists():
        done = {r["id"]: r for r in map(json.loads, OUT.read_text(encoding="utf-8").splitlines())}
    docs = [gt for gt in load_eval(Path("data/eval")) if gt["id"] not in done]
    client = anthropic.Anthropic(max_retries=5)

    def work(gt):
        predicted, cost = classify(gt["path"], client=client)
        return {"id": gt["id"], "expected": gt["schema"], "predicted": predicted, "cost_usd": cost}

    OUT.parent.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(max_workers=4) as pool, OUT.open("a", encoding="utf-8") as f:
        for r in pool.map(work, docs):
            done[r["id"]] = r
            f.write(json.dumps(r) + "\n")

    rows = list(done.values())
    right = sum(r["expected"] == r["predicted"] for r in rows)
    print(f"Classifier ({CLASSIFIER_MODEL}): {right}/{len(rows)} = {right / len(rows):.1%}, "
          f"${sum(r['cost_usd'] for r in rows):.3f} total")
    print("Confusions:", Counter((r["expected"], r["predicted"]) for r in rows if r["expected"] != r["predicted"]))


if __name__ == "__main__":
    main()
