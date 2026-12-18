# Experiment log

Every experiment records: date, what changed, which data, result, decision.
Re-create a comparison table: `uv run python scripts/compare_runs.py <output folder>...`
Re-score saved outputs for $0: `uv run python scripts/run_eval.py --split dev --score-only [--revalidate]`

## 2026-12-03: Model and image size (18 public documents, duplicates removed)

Only invoice header fields that the datasets label were scored (no line items yet). Small sample: not enough for firm conclusions.

| Run | Fields correct | Needs review | Avg input tokens | Avg output tokens | $ / doc |
|---|---|---|---|---|---|
| Opus 5.5, original image | 45/45 | 7/18 | 4,782 | 539 | 0.0299 |
| Haiku 5.5, original image | 44/45 | 3/18 | 4,782 | 897 | 0.0009 |

The 8 large invoices only:

| Run | Fields correct | Needs review | Avg input tokens | $ / doc |
|---|---|---|---|---|
| Opus, original image | 25/25 | 4/8 | 6,773 | 0.0386 |
| Opus, longest side ≤ 1568 px | 25/25 | 5/8 | 4,257 | 0.0278 |
| Opus, longest side ≤ 1200 px | 25/25 | 3/8 | 3,350 | **0.0249 (−35%)** |
| Haiku, original image | 24/25 | 0/8 | 6,773 | 0.0011 |

**Observations:**
- Every call carries about 2,000 fixed tokens (system prompt and schema). The image costs roughly pixels / 750 tokens, up to about 4,750 tokens.
- Downscaling to 1200 px lost no header field on these 8 invoices. **Line items and small print not checked yet.**
- Haiku swapped day and month: `10/01/2014` (US format) read as `2014-01-10`. The validator could not catch it, because it is still a valid date.
- The number of flagged documents changed between runs on the same documents (4, 5, then 3 of 8). Cause: the line `amount` field was ambiguous between pre-tax and tax-inclusive.

**Interim decision:** wait for a larger eval set that scores line items before choosing the default model and `max_side`.

## 2026-12-03: Schema and validator v2 (same 18 documents)

**Changes:**
- Line `amount` defined as the pre-tax (net) amount.
- New fields: `discount`, `other_charges`, `prices_include_tax`, `country`, `invoice_date_as_printed`.
- The validator accepts every legitimate way a document adds up (discounts, tax-inclusive prices), and checks day/month order against the vendor's country.
- 11 offline tests added (`tests/test_validation.py`).

| Run | Fields correct | Needs review | Avg input tokens | $ / doc |
|---|---|---|---|---|
| Opus v1 | 45/45 | 7/18 | 4,782 | 0.0299 |
| **Opus v2** | 45/45 | **1/18** | 5,556 | 0.0324 |
| Haiku v1 | 44/45 | 3/18 | 4,782 | 0.0009 |
| **Haiku v2** | 45/45 | 2/18 | 5,556 | 0.0010 |

**Observations:**
- False alarms on Opus dropped from 7 to 1 with the same accuracy.
- The remaining flag (`cord_000`, a CGV cinema ticket) is **legitimate**: subtotal 60,000, discount 60,000, yet total 60,000. The dataset's own label says the same. The document is genuinely confusing and needs a person.
- **The date check caught a real error the comparison table could not see:** Haiku v2 read `04/09/2014` (US invoice) as `2014-09-04`; Opus read it correctly as `2014-04-09`. The voxel51 set has no labels, so only the validator could find this.
- **Cost:** the longer schema adds about 770 input tokens per call, about +8% cost. A more detailed schema buys quality with tokens.

## 2026-12-03: Phase 3 baseline (Opus 5.5, original images, dev set)

Command: `uv run python scripts/run_eval.py --split dev`. Report: `data/outputs/eval/claude-opus-5-5/report_dev.md`.
111 of 120 dev documents ran; 9 (mostly POs) did not because the API account ran out of credit.

| Metric | First scoring | After fixing labels |
|---|---|---|
| Fully correct documents | 92.8% | **98.2%** |
| Wrong documents caught by the validator | 55.6% (8 slipped) | **83.3% (2 slipped)** |
| Auto-approved documents that are correct | 91.0% | **97.8%** |
| Sent to human review | 19.8% | 19.8% |
| False alarms | 12 | 12 |
| Cost | $0.0325 / doc | |
| Latency | 7.5 s average | |

**Biggest lesson: 6 of the 8 "slipped" cases were label errors, not model errors.**
- `katanaml_test_0013`: the original label has an extra digit (1,579,929.37). The image prints $157,929.37 and the model read it correctly. Fixed in `LABEL_FIXES`, with the reason.
- 5 CORD receipts: the converter dropped toppings (CORD nests toppings under the main item), while the model listed them as separate lines, exactly as the schema asks. Converter fixed.
- Rule: a label is changed only **after looking at the image**, never because the model answered differently.

**2 real model errors, for Phase 4:**
- `sroie_test_0024`: returned the brand "TONY ROMA'S ... (GRAND COMPANIONS SDN BHD)" instead of the legal entity. Accounting needs the legal entity. Fix: `vendor_name` description.
- `sroie_test_0033`: address missing the branch line "1572-TMN BKT PANDAN".

**12 false alarms, grouped by cause (Phase 4):**
1. 7 SROIE receipts: unit price before 6% GST, line total after GST (1.70 × 1.06 = 1.80). The rule `qty × price = line total` is too strict.
2. 2 receipts with a discount printed on the line ("Disc: 0.30").
3. 1 receipt with cash rounding (0.94 to 1.00).
4. 3 CORD receipts with unusual promotions. `cord_test_0000` is a correct flag: the paper contradicts itself.

**Strengths:** every generated hard case (ambiguous dates, European numbers, tax-inclusive prices, multi-page, scans, photos) was 100% correct. The hard part is real receipts.

## 2026-12-04: Phase 4, validator v3 (dev set, $0)

Measured with `run_eval.py --score-only --revalidate`: the new validator re-runs on saved model outputs, no API calls.

**Changes:**
- Line check accepts `qty × price × (1 + tax rate)`. Rates come from a per-country table (`TAX_RATES`) plus the rate implied by the document itself.
- Pre-tax lines are accepted when no subtotal is printed (line sum + tax = total).
- New line-item field `discount`. Clearer `description` for `vendor_name` (prefer the legal entity) and `vendor_address` (include branch lines).
- 4 new tests, including one that proves tax rates do not hide a misread digit.

| | Before | After |
|---|---|---|
| False alarms | 12 | **6** |
| Wrong documents caught | 10 (2 slipped) | 10 (2 slipped) |
| Sent to review | 19.8% | 14.4% |

Note: the 1.06 receipt "cash rounding" case (0.94 → 1.00) turned out to be 6% GST on a receipt without a printed subtotal, fixed by the pre-tax rule above.

## 2026-12-04: Opus vs Haiku on the full dev set (120 documents)

| Model | Fully correct | Slipped through | Needs review | False alarms | $ / doc | Latency |
|---|---|---|---|---|---|---|
| **Opus 5.5** | **98.3%** | **2** | 15.0% | 6 | 0.0332 | 7.6 s |
| Haiku 5.5 | 85.8% | 8 | 17.5% | 6 | 0.0011 | 5.3 s |

**Decision:** Opus. Haiku is 30× cheaper but auto-approved 8 wrong documents against Opus's 2. One wrong document in the books costs far more than $0.03 (someone has to find it at month-end reconciliation). Sonnet was not tested, to stay within budget (~$2 for the dev set).

Note: the last 9 dev documents (mostly POs) ran with the new schema (line-item `discount`); the other 111 ran with the previous one.

## 2026-12-04: Self-correction, flagged documents only

A flagged document is sent back to the model with its first answer and the list of warnings. The prompt says explicitly: if the paper itself is wrong, keep the printed values. `run_eval.py --self-correct`.

| | Opus | Opus + self-correct | Haiku | Haiku + self-correct |
|---|---|---|---|---|
| Fully correct | 98.3% | 98.3% | 85.8% | 85.8% |
| Needs review | 15.0% | **13.3%** | 17.5% | 16.7% |
| False alarms | 6 | **4** | 6 | 5 |
| $ / doc | 0.0332 | 0.0392 (+18%) | 0.0011 | 0.0013 |

**Observations:**
- Opus fixed 2 of 18 (`sroie_test_0016`, `sroie_test_0027`: it read the line discounts). The other 16 flags are **correct**, mostly generated documents with deliberately wrong totals. The model did not fudge numbers to make them add up, so accuracy did not drop. That is the most important thing to check in a self-correction step.
- Self-correction cannot help errors that were not flagged. That is the limit of the approach.
- **Decision:** on by default (`DOCEXTRACT_SELF_CORRECT=1`). Per 100 documents it costs about $0.60 more and saves about 2 manual reviews; a manual review takes an accountant 1 to 2 minutes, worth more than $0.30.

## 2026-12-04: Document-type classifier (Haiku, 800 px image)

`scripts/eval_classifier.py` on all 183 documents (dev + test): **183/183 correct (100%)**, $0.029 total (about $0.00016 per document). The three types differ clearly in layout, so the cheapest model is enough.

## 2026-12-04: Test set (63 documents), run ONCE with the final configuration

Configuration: Opus 5.5, validator v3, schema v3, self-correction on. Cost: $2.18 first pass, $0.36 self-correction.

| | Opus | Opus + self-correct |
|---|---|---|
| Fully correct | 95.2% | **95.2%** |
| Slipped through | 3 | 3 |
| Needs review | 15.9% | **14.3%** |
| False alarms | 2 | 1 |
| $ / doc | 0.0346 | 0.0404 |

**The 3 that slipped** (no label changes and no system changes after seeing the test set):
- `cord_test_0009`: subtotal not returned (null instead of 36,000).
- `cord_test_0017`: discount returned as null; the label says 0. Same meaning, still scored as wrong. The null-vs-0 convention should be settled in a later version, and validated on dev, never on test.
- `sroie_test_0037`: store name shortened.

**Test lower than dev (95.2% vs 98.3%)** is expected: every choice was made while looking at dev. The test number is the one reported.

**Total API spend for Phases 4–5:** about $3.85.

## 2026-12-04: End-to-end checks (no new accuracy numbers)

- API with a real receipt (`sroie_test_0006`): classified as invoice, extracted, auto-approved, $0.0306, `request_id` logged.
- Review UI driven headlessly (Streamlit AppTest): login, approve, admin pages, audit log, viewer restrictions.
- Docker image built; `docker compose up` serves API and UI; `--profile https` served both over HTTPS on localhost with HSTS and HTTP→HTTPS redirect.
- 46 offline tests pass (validator, scorer, API, authentication).

## 2026-12-04: Single-container demo image (Render free plan), $0

- Image run as Render will run it (`docextract-serve`, `PORT=10000`, fake API key): UI health `ok`, demo login through the real UI (Streamlit AppTest inside the container), 3 sample documents listed, `receipt_bad_total` flagged by the current validator.
- Memory: 160–190 MB for API + UI (free plan limit: 512 MB). Stop on SIGTERM: 0.5 s, exit code 0.
- **Bug found:** `ui.py` imports `httpx`, which only the dev environment had; the Anthropic SDK now uses `httpx2`. Unit tests could not catch it because they run with dev dependencies. Lesson: test the built image, not just the code.
