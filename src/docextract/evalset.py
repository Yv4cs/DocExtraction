"""Ground-truth format shared by every eval document, plus split and manifest helpers.

Layout:  data/eval/<schema>/<id>.<pdf|jpg|png>   the document
         data/eval/<schema>/<id>.gt.json         its ground truth
         data/eval/manifest.jsonl                one line per document
         data/eval/DATASET.md                    human-readable summary

Ground truth uses OUR schema's field names and value formats (ISO dates,
plain floats), whatever the original dataset used. Key rule:

  A field that is MISSING from "fields" is UNLABELED: we do not know the answer,
  so it must not be scored. A field present with value null is LABELED as
  "not on the document", and the model must return null to be correct.

Public datasets label only a few fields. Synthetic documents label everything.
"""

import hashlib
import json
from collections import Counter
from pathlib import Path

from .doctypes import get_doc_type

TEST_RATIO = 0.3


def split_for(doc_id: str, force_dev: bool = False) -> str:
    """Deterministic dev/test assignment from the id, so re-running never reshuffles.

    dev  = what you look at while improving prompts/schemas (Phase 4).
    test = held out; only scored to report final numbers. Documents we already
    studied while tuning (force_dev) must never be in test.
    """
    if force_dev:
        return "dev"
    bucket = int(hashlib.sha256(doc_id.encode()).hexdigest(), 16) % 100
    return "test" if bucket < TEST_RATIO * 100 else "dev"


def write_gt(
    folder: Path, *, doc_id: str, schema: str, file_name: str, source: str, license: str,
    fields: dict, line_items: list[dict] | None, expect_warnings: bool | None,
    tags: list[str], split: str, fully_labeled: bool = False,
) -> dict:
    gt = {
        "id": doc_id, "schema": schema, "file": file_name, "split": split,
        "source": source, "license": license,
        "fully_labeled": fully_labeled,    # True = every schema field is labeled (synthetic)
        "fields": fields,                  # only labeled fields
        "line_items": line_items,          # None = line items not labeled
        "expect_warnings": expect_warnings,  # None = unknown
        "tags": sorted(set(tags)),
    }
    problems = check_gt(gt)
    if problems:
        raise ValueError(f"{doc_id}: invalid ground truth: {problems}")
    (folder / f"{doc_id}.gt.json").write_text(json.dumps(gt, indent=2, ensure_ascii=False), encoding="utf-8")
    return gt


def check_gt(gt: dict) -> list[str]:
    """Ground truth can be wrong too. Catch field-name typos and impossible values early."""
    model = get_doc_type(gt["schema"]).model
    problems = [f"unknown field '{k}'" for k in gt["fields"] if k not in model.model_fields]
    if gt["fully_labeled"]:
        # Every field is labeled, so the whole record must be a valid instance of the schema.
        try:
            model(**gt["fields"], line_items=gt["line_items"])
        except Exception as e:  # pydantic.ValidationError
            problems.append(f"does not fit schema: {e}")
    return problems


def load_eval(eval_dir: Path, schema: str | None = None, split: str | None = None) -> list[dict]:
    docs = []
    for path in sorted(eval_dir.glob("*/*.gt.json")):
        gt = json.loads(path.read_text(encoding="utf-8"))
        if (schema is None or gt["schema"] == schema) and (split is None or gt["split"] == split):
            gt["path"] = str(path.parent / gt["file"])
            docs.append(gt)
    return docs


def write_manifest(eval_dir: Path) -> str:
    docs = load_eval(eval_dir)
    with (eval_dir / "manifest.jsonl").open("w", encoding="utf-8") as f:
        for d in docs:
            f.write(json.dumps({k: d[k] for k in ("id", "schema", "split", "source", "file", "tags")}) + "\n")

    lines = ["# Eval dataset", "", f"Total documents: **{len(docs)}**", ""]
    lines += ["| Schema | Source | License | dev | test | Labeled fields (example) |", "|---|---|---|---|---|---|"]
    groups: dict[tuple, list] = {}
    for d in docs:
        groups.setdefault((d["schema"], d["source"], d["license"]), []).append(d)
    for (schema, source, lic), items in sorted(groups.items()):
        splits = Counter(i["split"] for i in items)
        example = ", ".join(sorted(items[0]["fields"]))
        lines.append(f"| {schema} | {source} | {lic} | {splits['dev']} | {splits['test']} | {example} |")

    tag_counts = Counter(t for d in docs for t in d["tags"])
    lines += ["", "## Tags", "", "| Tag | Documents |", "|---|---|"]
    lines += [f"| {t} | {n} |" for t, n in sorted(tag_counts.items())]
    lines += ["", "Regenerate: `scripts/build_eval_public.py`, `scripts/generate_synthetic.py`, then this manifest."]
    text = "\n".join(lines) + "\n"
    (eval_dir / "DATASET.md").write_text(text, encoding="utf-8")
    return text
