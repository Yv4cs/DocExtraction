"""Run the extractor on the eval set, save every raw output, then score.

Money is spent ONLY for documents that have no saved output yet. Everything
else (re-scoring after changing the scorer, re-reading results) is free.

    uv run python scripts/run_eval.py --split dev                          # run + score (costs money)
    uv run python scripts/run_eval.py --split dev --limit 10               # small pilot first
    uv run python scripts/run_eval.py --split dev --score-only             # $0: re-score saved outputs
    uv run python scripts/run_eval.py --split dev --score-only --revalidate  # $0: re-run validation.py too
    uv run python scripts/run_eval.py --split dev --model claude-haiku-5-5 --run haiku_dev
    uv run python scripts/run_eval.py --split dev --self-correct           # 2nd pass on flagged docs only

--self-correct reads run <run> and writes run <run>_sc: unflagged documents are
copied as they are ($0); flagged ones get one correction call (see extractor.correct).

Results: data/outputs/eval/<run>/<schema>/<id>.json   raw model output per document
         data/outputs/eval/<run>/scores.jsonl          per-document scores (for error analysis)
         data/outputs/eval/<run>/report_<split>.md     the summary tables
"""

import argparse
import json
import sys
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import anthropic
from dotenv import load_dotenv

from docextract.doctypes import get_doc_type
from docextract.evalset import load_eval
from docextract.extractor import DEFAULT_MODEL, correct, extract
from docextract.scoring import render_report, score_document


def output_path(run_dir: Path, gt: dict) -> Path:
    return run_dir / gt["schema"] / f"{gt['id']}.json"


def revalidate(record: dict) -> dict:
    """Re-run the CURRENT validator on a saved output, so validator changes cost $0 to measure."""
    if record.get("data") is None:
        return record
    dt = get_doc_type(record["doc_type"])
    warnings = dt.validate(dt.model.model_validate(record["data"]))
    return {**record, "warnings": warnings, "needs_review": bool(warnings)}


def self_correct(docs: list[dict], src_dir: Path, dst_dir: Path, args) -> float:
    """Second pass: send the validator warnings back to the model, flagged documents only."""
    client = anthropic.Anthropic(max_retries=5)
    spent = 0.0
    lock = threading.Lock()

    def work(gt: dict):
        nonlocal spent
        dest = output_path(dst_dir, gt)
        src = output_path(src_dir, gt)
        if dest.exists() or not src.exists():
            return gt, None
        first = revalidate(json.loads(src.read_text(encoding="utf-8")))
        dest.parent.mkdir(parents=True, exist_ok=True)
        if not first["needs_review"] or first["data"] is None:
            dest.write_text(json.dumps(first, indent=2, ensure_ascii=False), encoding="utf-8")
            return gt, None
        with lock:
            if spent >= args.max_cost:
                return gt, "skipped: budget reached"
        try:
            r = correct(gt["path"], gt["schema"], first["data"], first["warnings"], client=client,
                        model=args.model, max_image_side=args.max_side)
        except (anthropic.APIError, ValueError) as e:
            return gt, f"{type(e).__name__}: {e}"
        with lock:
            spent += r.cost_usd
        m = first["meta"]
        record = {
            **first,
            "data": r.data.model_dump() if r.data else first["data"],
            "warnings": r.warnings if r.data else first["warnings"],
            "needs_review": r.needs_review if r.data else True,
            "first_pass_warnings": first["warnings"],
            "meta": {**m, "input_tokens": m["input_tokens"] + r.input_tokens,
                     "output_tokens": m["output_tokens"] + r.output_tokens,
                     "cost_usd": round(m["cost_usd"] + r.cost_usd, 5),
                     "latency_s": round(m["latency_s"] + r.latency_s, 2),
                     "correction_cost_usd": round(r.cost_usd, 5)},
        }
        dest.write_text(json.dumps(record, indent=2, ensure_ascii=False), encoding="utf-8")
        return gt, f"{'still flagged' if record['needs_review'] else 'FIXED'}  ${r.cost_usd:.4f}  total ${spent:.2f}"

    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        for future in as_completed([pool.submit(work, gt) for gt in docs]):
            gt, msg = future.result()
            if msg:
                print(f"{gt['id']}: {msg}", file=sys.stderr)
    return spent


def run_documents(todo: list[dict], run_dir: Path, args) -> float:
    """Extract every document in `todo`, a few at a time, stopping at the budget."""
    client = anthropic.Anthropic(max_retries=5)  # retries rate limits / overloads with backoff
    client.models.retrieve(args.model)  # free call: fails fast on a bad key or model name
    spent = 0.0
    lock = threading.Lock()

    def work(gt: dict):
        nonlocal spent
        with lock:
            if spent >= args.max_cost:
                return gt, None, "skipped: budget reached"
        try:
            r = extract(gt["path"], doc_type=gt["schema"], client=client, model=args.model,
                        max_image_side=args.max_side)
        except (anthropic.APIError, ValueError) as e:
            return gt, None, f"{type(e).__name__}: {e}"  # not saved, so the next run retries it
        with lock:
            spent += r.cost_usd
        record = {
            "id": gt["id"], "file": gt["file"], "doc_type": r.doc_type,
            "data": r.data.model_dump() if r.data else None,
            "needs_review": r.needs_review, "warnings": r.warnings, "error": r.error,
            "meta": {"model": r.model, "max_side": args.max_side, "input_tokens": r.input_tokens,
                     "output_tokens": r.output_tokens, "cost_usd": round(r.cost_usd, 5),
                     "latency_s": round(r.latency_s, 2)},
        }
        dest = output_path(run_dir, gt)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(json.dumps(record, indent=2, ensure_ascii=False), encoding="utf-8")
        return gt, r, None

    # Threads, not processes: the work is waiting on the network, not on the CPU.
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = [pool.submit(work, gt) for gt in todo]
        for i, future in enumerate(as_completed(futures), start=1):
            gt, r, problem = future.result()
            if problem:
                print(f"[{i}/{len(todo)}] {gt['id']}: {problem}", file=sys.stderr)
            else:
                flag = "REVIEW" if r.needs_review else "ok"
                print(f"[{i}/{len(todo)}] {flag:<6} {gt['id']}  in={r.input_tokens} out={r.output_tokens} "
                      f"${r.cost_usd:.4f}  total ${spent:.2f}")
    return spent


def main() -> None:
    load_dotenv()
    parser = argparse.ArgumentParser()
    parser.add_argument("--eval-dir", type=Path, default=Path("data/eval"))
    parser.add_argument("--runs-dir", type=Path, default=Path("data/outputs/eval"))
    parser.add_argument("--run", help="Run name (default: model name, plus max side if set)")
    parser.add_argument("--split", choices=["dev", "test", "all"], default="dev")
    parser.add_argument("--schema", help="Only this document type")
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--max-side", type=int)
    parser.add_argument("--limit", type=int, help="Only the first N documents still to run (pilot)")
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--max-cost", type=float, default=10.0, help="Stop starting new documents at this spend (USD)")
    parser.add_argument("--score-only", action="store_true", help="Do not call the API; score saved outputs")
    parser.add_argument("--self-correct", action="store_true",
                        help="Correction pass on flagged outputs of --run; writes <run>_sc")
    parser.add_argument("--revalidate", action="store_true",
                        help="Re-run validation.py on saved outputs instead of using the saved warnings ($0)")
    args = parser.parse_args()

    run_name = args.run or (args.model + (f"_side{args.max_side}" if args.max_side else ""))
    run_dir = args.runs_dir / run_name
    docs = load_eval(args.eval_dir, schema=args.schema, split=None if args.split == "all" else args.split)
    todo = [gt for gt in docs if not output_path(run_dir, gt).exists()]

    if args.self_correct and not args.score_only:
        sc_dir = args.runs_dir / f"{run_name}_sc"
        spent = self_correct(docs, run_dir, sc_dir, args)
        print(f"\nSpent on corrections: ${spent:.2f}\n")
        run_dir, run_name, todo = sc_dir, f"{run_name}_sc", []
    elif args.self_correct:
        run_dir, run_name = args.runs_dir / f"{run_name}_sc", f"{run_name}_sc"

    if todo and not args.score_only:
        if args.limit:
            todo = todo[:args.limit]
        print(f"Running {len(todo)} documents with {args.model} (budget ${args.max_cost:.2f})")
        spent = run_documents(todo, run_dir, args)
        print(f"\nSpent this run: ${spent:.2f}\n")

    scores, not_run = [], 0
    for gt in docs:
        path = output_path(run_dir, gt)
        if not path.exists():
            not_run += 1
            continue
        record = json.loads(path.read_text(encoding="utf-8"))
        if args.revalidate:
            record = revalidate(record)
        scores.append(score_document(gt, record))
    if not scores:
        sys.exit("Nothing to score yet.")

    run_dir.mkdir(parents=True, exist_ok=True)
    with (run_dir / "scores.jsonl").open("w", encoding="utf-8") as f:
        for s in scores:
            f.write(json.dumps(s, ensure_ascii=False) + "\n")
    report = render_report(scores, f"Eval: {run_name} on {args.split}", not_run=not_run)
    (run_dir / f"report_{args.split}.md").write_text(report, encoding="utf-8")
    print(report)


if __name__ == "__main__":
    main()
