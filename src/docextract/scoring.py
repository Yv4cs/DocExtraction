"""Score extracted data against ground truth. Pure Python: no API calls, $0.

Three levels, each answering a question a client asks:

  1. Field     "How often is the invoice total right?"           -> field accuracy
  2. Document  "How many documents come out 100% right?"         -> document accuracy
  3. Routing   "If I only check what the system flags, how many
                wrong documents slip into my books?"              -> catch rate, slip rate

Level 3 is the one that matters for accounting: a system that is 95% right
but flags every error is safe; one that is 98% right but silently lets the
other 2% through is not.
"""

import re
import unicodedata
from collections import Counter, defaultdict
from difflib import SequenceMatcher

MONEY_TOLERANCE = 0.01   # a cent: anything bigger is a different amount
TEXT_SIMILARITY = 0.9    # names/addresses: tolerate "SDN. BHD." vs "SDN BHD", not a different name
LINE_SIMILARITY = 0.6    # line descriptions only need to be close enough to pair lines up

# Codes and identifiers: one wrong character is a wrong answer (no fuzzy matching).
EXACT_FIELDS = {
    "document_type", "invoice_number", "vendor_tax_id", "country", "currency", "invoice_date_as_printed",
    "po_number", "claim_number", "policy_number", "type_of_loss", "sku", "unit",
}
# The amount used to pair predicted lines with expected lines.
LINE_KEY = {"invoice": "amount", "purchase_order": "amount", "insurance_estimate": "rcv"}

ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


# ------------------------------------------------------------ comparing values


def normalize_text(value) -> str:
    """'Sanyu Stationery  Shop, ' -> 'sanyu stationery shop'"""
    text = unicodedata.normalize("NFKC", str(value)).casefold()
    return " ".join(re.sub(r"[^\w]+", " ", text).split())


def similarity(a, b) -> float:
    return SequenceMatcher(None, normalize_text(a), normalize_text(b)).ratio()


def _compact(value) -> str:
    return re.sub(r"\s+", "", str(value)).upper()


def values_match(name: str, expected, predicted) -> bool:
    """One rule per kind of value. Choosing these rules IS choosing what 'correct' means."""
    if expected is None or predicted is None:
        return expected is None and predicted is None  # null is only right when the answer is null
    if isinstance(expected, bool) or isinstance(predicted, bool):
        # bool is a subclass of int in Python, so False == 0.0 is True. Require both to be bool.
        return type(expected) is type(predicted) and expected == predicted
    if isinstance(expected, (int, float)):
        try:
            return abs(float(predicted) - float(expected)) <= MONEY_TOLERANCE
        except (TypeError, ValueError):
            return False
    if name in EXACT_FIELDS or ISO_DATE.match(str(expected)):
        return _compact(expected) == _compact(predicted)
    return similarity(expected, predicted) >= TEXT_SIMILARITY


def outcome(expected, predicted, ok: bool) -> str:
    """Name the KIND of mistake: each kind has a different cause and a different fix."""
    if ok:
        return "correct"
    if predicted is None:
        return "missed"        # value is on the document, model returned null
    if expected is None:
        return "hallucinated"  # nothing on the document, model made a value up
    return "wrong"             # both have a value and they differ


# ---------------------------------------------------------------- line items


def match_lines(expected: list[dict], predicted: list[dict], key: str) -> list[tuple[dict, dict]]:
    """Pair each expected line with a predicted line: same amount, most similar description.

    Lines cannot be compared by position: one missed line would shift every
    line after it and make them all look wrong.
    """
    unused = list(range(len(predicted)))
    pairs = []
    for exp in expected:
        best, best_sim = None, LINE_SIMILARITY
        for j in unused:
            pred = predicted[j]
            if not values_match(key, exp.get(key), pred.get(key)):
                continue
            sim = similarity(exp.get("description") or "", pred.get("description") or "")
            if sim >= best_sim:
                best, best_sim = j, sim
        if best is not None:
            unused.remove(best)
            pairs.append((exp, predicted[best]))
    return pairs


def score_lines(gt: dict, predicted: list[dict]) -> dict:
    expected, key = gt["line_items"], LINE_KEY[gt["schema"]]
    pairs = match_lines(expected, predicted, key)
    detail_ok = detail_total = 0
    for exp, pred in pairs:  # matched lines: are quantity, unit price, etc. also right?
        for name, value in exp.items():
            if name in ("description", key):
                continue  # already used to match
            if value is None and not gt["fully_labeled"]:
                continue  # public label left it empty: unknown, not "null"
            detail_total += 1
            detail_ok += values_match(name, value, pred.get(name))
    return {"expected": len(expected), "predicted": len(predicted), "matched": len(pairs),
            "detail_correct": detail_ok, "detail_total": detail_total}


# ------------------------------------------------------------------ document


def score_document(gt: dict, output: dict) -> dict:
    """Compare one saved model output with its ground truth."""
    data = output.get("data") or {}  # a failed extraction scores as "everything missed"
    fields = []
    for name, expected in gt["fields"].items():  # ONLY labeled fields are scored
        predicted = data.get(name)
        ok = values_match(name, expected, predicted)
        fields.append({"field": name, "expected": expected, "predicted": predicted,
                       "outcome": outcome(expected, predicted, ok)})

    lines = None if gt["line_items"] is None else score_lines(gt, data.get("line_items") or [])
    lines_ok = lines is None or (
        lines["matched"] == lines["expected"] == lines["predicted"]
        and lines["detail_correct"] == lines["detail_total"]
    )
    all_correct = all(f["outcome"] == "correct" for f in fields) and lines_ok

    # Should a person look at this document? Yes if the extraction is wrong, OR if the
    # document itself is wrong (planted bad total): copying it perfectly is not enough.
    needs_human = not all_correct or gt["expect_warnings"] is True
    meta = output.get("meta", {})
    return {
        "id": gt["id"], "schema": gt["schema"], "source": gt["source"], "split": gt["split"], "tags": gt["tags"],
        "fields": fields, "lines": lines, "all_correct": all_correct,
        "needs_human": needs_human, "flagged": output["needs_review"],
        "warnings": output.get("warnings", []), "error": output.get("error"),
        "cost_usd": meta.get("cost_usd", 0.0), "latency_s": meta.get("latency_s", 0.0),
        "input_tokens": meta.get("input_tokens", 0), "output_tokens": meta.get("output_tokens", 0),
    }


# ------------------------------------------------------------------- summary


def routing(scores: list[dict]) -> dict:
    """The review-queue view: what happens if a human only checks flagged documents."""
    c = Counter()
    for s in scores:
        if s["needs_human"]:
            c["caught" if s["flagged"] else "slipped"] += 1   # slipped = wrong data reaches the books
        else:
            c["false_alarm" if s["flagged"] else "clean_pass"] += 1
    n = len(scores) or 1
    bad = c["caught"] + c["slipped"]
    passed = c["clean_pass"] + c["slipped"]
    return {
        **{k: c[k] for k in ("caught", "slipped", "false_alarm", "clean_pass")},
        "review_rate": (c["caught"] + c["false_alarm"]) / n,
        "catch_rate": c["caught"] / bad if bad else None,                  # of the bad docs, % flagged
        "auto_approved_correct": c["clean_pass"] / passed if passed else None,  # of unflagged docs, % right
    }


def field_table(scores: list[dict]) -> dict[tuple[str, str], Counter]:
    table: dict[tuple[str, str], Counter] = defaultdict(Counter)
    for s in scores:
        for f in s["fields"]:
            table[(s["schema"], f["field"])][f["outcome"]] += 1
    return table


def line_totals(scores: list[dict]) -> dict[str, Counter]:
    totals: dict[str, Counter] = defaultdict(Counter)
    for s in scores:
        if s["lines"]:
            totals[s["schema"]].update(s["lines"])
            totals[s["schema"]]["documents"] += 1
    return totals


def group_accuracy(scores: list[dict], prefixes=("source:", "render:", "case:", "country:")) -> dict[str, tuple]:
    groups: dict[str, list[bool]] = defaultdict(list)
    for s in scores:
        for tag in s["tags"]:
            if tag.startswith(prefixes):
                groups[tag].append(s["all_correct"])
    return {tag: (sum(v), len(v)) for tag, v in sorted(groups.items())}


def _pct(x) -> str:
    return "n/a" if x is None else f"{x:.1%}"


def render_report(scores: list[dict], title: str, not_run: int = 0) -> str:
    n = len(scores)
    r = routing(scores)
    cost = sum(s["cost_usd"] for s in scores)
    out = [f"# {title}", ""]
    out += [f"Documents scored: **{n}**" + (f" (not run yet: {not_run})" if not_run else ""), "",
            "Public documents are scored only on their labeled fields; errors in unlabeled fields are invisible here.", ""]

    out += ["## Business view: review queue", "",
            "| Metric | Value |", "|---|---|",
            f"| Fully correct documents | {_pct(sum(s['all_correct'] for s in scores) / n if n else None)} |",
            f"| Sent to human review | {_pct(r['review_rate'])} |",
            f"| Bad documents caught by the validator | {_pct(r['catch_rate'])} ({r['caught']} caught, **{r['slipped']} slipped**) |",
            f"| Auto-approved documents that are correct | {_pct(r['auto_approved_correct'])} |",
            f"| False alarms (correct but flagged) | {r['false_alarm']} |",
            f"| Cost | ${cost:.2f} total, ${cost / n if n else 0:.4f} per document |",
            f"| Latency | {sum(s['latency_s'] for s in scores) / n if n else 0:.1f} s average |", ""]

    out += ["## Field accuracy", "", "| Schema | Field | Labeled | Accuracy | Wrong | Missed | Hallucinated |",
            "|---|---|---|---|---|---|---|"]
    for (schema, name), c in sorted(field_table(scores).items()):
        total = sum(c.values())
        out.append(f"| {schema} | {name} | {total} | {_pct(c['correct'] / total)} | {c['wrong']} | "
                   f"{c['missed']} | {c['hallucinated']} |")

    out += ["", "## Line items", "", "| Schema | Documents | Recall | Precision | Detail accuracy |",
            "|---|---|---|---|---|"]
    for schema, t in sorted(line_totals(scores).items()):
        recall = t["matched"] / t["expected"] if t["expected"] else None
        precision = t["matched"] / t["predicted"] if t["predicted"] else None
        detail = t["detail_correct"] / t["detail_total"] if t["detail_total"] else None
        out.append(f"| {schema} | {t['documents']} | {_pct(recall)} | {_pct(precision)} | {_pct(detail)} |")
    out += ["", "Recall = expected lines found. Precision = extracted lines that really exist. "
            "Detail = quantity/price/etc. correct on matched lines.", ""]

    out += ["## Fully correct documents by group", "", "| Group | Correct | Documents | Rate |", "|---|---|---|---|"]
    out += [f"| {tag} | {ok} | {total} | {_pct(ok / total)} |" for tag, (ok, total) in group_accuracy(scores).items()]

    slipped = [s for s in scores if s["needs_human"] and not s["flagged"]]
    if slipped:
        out += ["", "## Slipped through (wrong, but not flagged): fix these first", ""]
        for s in slipped:
            bad = [f"{f['field']}: expected {f['expected']!r}, got {f['predicted']!r}"
                   for f in s["fields"] if f["outcome"] != "correct"]
            if s["lines"] and not bad:
                bad = [f"lines {s['lines']}"]
            out.append(f"- `{s['id']}`: " + "; ".join(bad))
    return "\n".join(out) + "\n"
