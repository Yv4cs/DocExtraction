"""Check every ground-truth file, then write manifest.jsonl and DATASET.md.

Run after build_eval_public.py and generate_synthetic.py:

    uv run python scripts/make_manifest.py data/eval
"""

import argparse
import sys
from pathlib import Path

from docextract.evalset import check_gt, load_eval, write_manifest


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("eval_dir", type=Path)
    args = parser.parse_args()

    problems = []
    for gt in load_eval(args.eval_dir):
        if not Path(gt["path"]).exists():
            problems.append(f"{gt['id']}: document file {gt['file']} is missing")
        problems += [f"{gt['id']}: {p}" for p in check_gt(gt)]
    if problems:
        print("\n".join(problems), file=sys.stderr)
        sys.exit(1)

    print(write_manifest(args.eval_dir))


if __name__ == "__main__":
    main()
