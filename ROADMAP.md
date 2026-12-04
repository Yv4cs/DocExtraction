# P1 roadmap: milestones, learning checklist and self-check questions

> `README.md` is for clients. This file is the build log and learning plan: what each milestone delivered, and the questions to answer before explaining the project to a client.

Invoice or receipt (PDF, image) → checked, structured JSON → ready for accounting software. Suspicious documents are flagged for a person to review.

**Planned time:** about 3 weeks at 15 to 20 hours a week (started 2026-12-01).
**Upwork job categories:** document processing, data extraction, OCR + LLM, AI integration.

## Business problem (for the case study)

Bookkeepers spend hours typing invoices and receipts by hand. This system:
1. Extracts the data from the document.
2. Checks the arithmetic (line totals, tax, total).
3. Sends only the documents with problems to a person.

Numbers to report in the portfolio: **field accuracy**, **share of documents needing manual review**, **cost per document**, **processing time per document**.

## Document types (schemas)

One pipeline; changing industry only means changing the schema. This is the main selling point.

| `--schema` | Industry | Business rules |
|---|---|---|
| `invoice` | Accounting | qty × unit price = line total · line sum = subtotal · subtotal + tax = total |
| `insurance_estimate` | Insurance | RCV − depreciation = ACV · RCV/ACV totals · ACV − deductible = net claim |
| `purchase_order` | E-commerce / supply chain | qty × unit price = line total · subtotal + shipping + tax = total |

**Adding a new type (about 1 hour of code, plus building its eval set):**
1. Add a Pydantic class to `schemas.py`, with a `description` on every field that is easy to confuse.
2. Write `check_<name>()` in `validation.py`, reusing `_check_line_math`, `_check_sum`, `_check_dates`.
3. Register it in `DOC_TYPES` in `doctypes.py`: name, label, industry rules, validator.
4. Build an eval set of at least 20 documents for it (M2, M3). **No eval, no portfolio claim.**

## Data commands

```bash
# 3 generated documents with known answers (data/samples/)
uv run --with reportlab --with pillow python scripts/make_smoke_samples.py
# Real documents from 4 public datasets with their original labels (data/raw/public/, not in git)
uv run python -I scripts/fetch_public_samples.py data/raw/public --per-source 5

# Eval set (M2): 183 labeled documents, $0, fully reproducible
uv run python -I scripts/build_eval_public.py data/eval        # 98 real: SROIE, CORD, katanaml
uv run python scripts/generate_synthetic.py data/eval --seed 7  # 85 generated: invoice, PO, estimate
uv run python scripts/make_manifest.py data/eval                # validate labels, write manifest.jsonl + DATASET.md
```

---

## Milestones

Each milestone says what was built, what it teaches, and when it counts as done. M1 was provided as starter code; M2–M3 were built together; M4–M7 were implemented by Claude at the owner's request, to be reviewed line by line afterwards (see the self-check questions).

### M1: Extract one document, several schemas ✅
- `schemas.py`: the data contract per document type, i.e. which fields the model returns.
- `doctypes.py`: registry joining schema, industry rules and validator. The pipeline does not change between industries.
- `extractor.py`: sends the PDF or image to Claude, gets validated data back, counts tokens and cost.
- `validation.py`: business rules that a JSON schema cannot express.
- `cli.py`: command line, `--schema`, API error handling.

**Self-check:**
- [ ] Why do *structured outputs* guarantee the right **format** but not the right **values**?
- [ ] Where is the `description` in `Field(...)` sent, and what does it do?
- [ ] Why does the prompt say "copy, do not calculate"? If the model computed the total itself, could `validation.py` still detect a wrong invoice?
- [ ] Why check `stop_reason` before using the result?
- [ ] `doctypes.py` separates *what changes per industry* from *what stays fixed*. Without it, what would the code look like when adding a 5th document type?
- [ ] Run it on 3 real invoices. Note which fields were wrong.

### M2: Data and ground truth ✅
Without ground truth there is no accuracy. Result: **183 documents**, 120 dev / 63 test.

| Source | Count | Labels available | Used for |
|---|---|---|---|
| **SROIE** (CC-BY-4.0) | 39 scanned receipts, Malaysia | name, address, date, total | Real, low-quality scans |
| **CORD** (CC-BY-4.0) | 34 receipt photos, Indonesia | total, subtotal, tax, discount, line items | Phone photos, line items |
| **katanaml** (MIT) | 25 invoices | invoice no., date (MM/DD), tax id, total, line items | Invoices with net and gross columns |
| **Generated** | 45 invoices, 20 POs, 20 estimates | **every field** | Exact answers; hard cases on purpose |

**Files:**
- `src/docextract/evalset.py`: label format (`.gt.json`), dev/test split, label checks, manifest.
- `scripts/build_eval_public.py`: downloads and maps original labels to our field names. A label that cannot be mapped with certainty is **left out**, never guessed.
- `scripts/generate_synthetic.py`: generates the answer first, then draws the document from it. 5 countries (US, GB, DE, FR, VN), 17 hard cases (discounts, tax-inclusive prices, ambiguous dates, European number format, multi-page, deliberately wrong totals...), 3 renderings (PDF, scan, phone photo).
- `scripts/make_manifest.py`: checks every label against its schema, writes `data/eval/DATASET.md`.

**Labeling rules (the scorer depends on them):**
- A field **missing** from `fields` = not labeled, **not scored**. A field set to `null` = not printed on the document; the model must return `null`.
- Labels hold the value **as printed**, even when the paper is wrong (a deliberately wrong total keeps the wrong number). Detecting the error is the validator's job, recorded in `expect_warnings`.
- Documents looked at while tuning the validator (first 5 per source) are forced into dev, never test.
- Generated documents are split by stratum, so every hard case appears in both dev and test.

**Finding during M2:** running the validator on generated labels, one VND invoice with a deliberately wrong total passed. Cause: a 0.1% relative tolerance (15,000 VND on a 15 million invoice). Changed to an absolute tolerance of 0.02 and added a regression test. This is the value of generated data: it found a bug that 18 real documents did not show.

**Self-check:**
- [ ] Open 3 `.gt.json` files (1 SROIE, 1 CORD, 1 generated) next to their images. Why does CORD have no `country` or `currency`?
- [ ] Open `data/eval/invoice/cord_test_0000.jpg`. The receipt prints a 60,000 discount but the total is still 60,000. What should the label say? What will the validator report? Is it the model's error or the paper's?
- [ ] Run with `--seed 8` into another folder. Are the documents the same? Why does a fixed seed matter for evaluation?

### M3: Eval harness ✅
- `src/docextract/scoring.py`: compares field by field (money: within 1 cent; ids and dates: exact; names and addresses: 90% similar), matches line items by content, then scores 3 levels: field, document, review routing.
- `scripts/run_eval.py`: 4 parallel workers, saves every raw output (re-runs are free), stops at `--max-cost`. `--score-only` re-scores for $0.
- `tests/test_scoring.py`: 13 tests for the scorer itself. A wrong scorer makes every number wrong.

**Baseline (Opus 5.5, dev, 111 documents):** 98.2% fully correct · validator caught 83.3% of wrong documents (2 slipped) · 97.8% of auto-approved documents correct · 19.8% sent to review · $0.0325 per document · 7.5 s. Details: `EXPERIMENTS.md`.

**Self-check:**
- [ ] Read `scoring.py` in this order: `values_match` → `outcome` → `match_lines` → `score_document` → `routing`.
- [ ] Why does "wrong documents that slip through" matter more to accounting than "average accuracy"?
- [ ] Why match line items by content, not position? (Hint: `test_one_missed_line_does_not_break_the_others`)
- [ ] The first scoring gave 92.8%, after fixing labels 98.2%. The model did not change, so what did? When is fixing a label legitimate, and when is it cheating?
- [ ] Why was the test set not run at this point?

### M4: Data-driven improvement ✅
Every change is measured on the eval set. No gut feeling.
- [x] Read the worst cases and group them by cause (misread digit, date format, missing line...).
- [x] Change prompts or schema `description`s, re-run, record before and after.
- [x] **Self-correction:** when `validation.py` flags a document, send the warnings back so the model re-reads it. Measure the gain and the extra cost.
- [x] Compare models on the same eval set (quality, cost, latency) and choose from the numbers.

**Self-check (read `validation.py`, `extractor.correct`, `EXPERIMENTS.md`):**
- [ ] Why does adding country tax rates to the line check not hide misread digits? (See `test_misread_line_is_still_caught_with_tax_rates`)
- [ ] Self-correction fixed only 2 of 18 flagged documents. Why are the other 16 flags **correct**, and why must the model not "fix the numbers to make them add up"?
- [ ] Haiku is 30× cheaper. Why choose Opus? In money: what does one wrong document in the books cost compared with $0.03?
- [ ] Why is the test set run only once, after every decision was made on dev?

### M5: API and batch processing ✅
- [x] FastAPI: `POST /documents` returns a job id, `GET /documents/{id}` returns status and result.
- [x] SQLite storage (Postgres in P2).
- [x] Batch processing with the **Message Batches API** (50% cheaper, for work nobody is waiting on).
- [x] Retries, timeouts, `request_id` logged for every call.
- [x] **Automatic document type:** a classification step before extraction, so users do not choose `--schema`. Its accuracy is measured separately.

**Self-check (read `api.py`, `store.py`, `scripts/run_batch.py`):**
- [ ] Why does `POST /documents` return 202 and a job id at once instead of waiting for the result?
- [ ] What happens when the same file is uploaded twice? Which line prevents paying twice?
- [ ] Why does `process()` catch every exception? Without it, which status would a document get stuck in?
- [ ] The Batch API is 50% cheaper. What do you give up? When should you not use it?
- [ ] Why does the classifier use Haiku with an 800 px image, while extraction uses Opus with the full image?

### M5b: Login, roles, packaging for clients ✅
Files: `auth.py`, `admin.py`, `store.py` (tables users, api_keys, audit_log), `Caddyfile`, `docker-compose.yml`, `tests/test_api.py`.

**Self-check:**
- [ ] Passwords use Argon2id but API keys only SHA-256. Why is that still safe?
- [ ] A JWT is already signed, so why is the user re-read from the database on every request? (See `test_disabled_user_loses_access_immediately`)
- [ ] Why must "no such email" and "wrong password" return the same message and take the same time? (`_DUMMY_HASH`)
- [ ] What is CSV injection? Why is a system that reads invoices especially exposed to it?
- [ ] Why do ports 8000 and 8501 listen only on `127.0.0.1`, with the internet going through Caddy?
- [ ] Why should the client own the Anthropic API key instead of using yours?
- [ ] Which risks does the daily spending cap protect the client from?

### M6: Review UI ✅
- [x] Streamlit: `needs_review` queue, original document next to the extracted data, edit and approve.
- [x] CSV export. This is where P4 (n8n) will connect.

### M7: Production and portfolio 🟡
- [x] Docker image and docker-compose, built and tested locally, including HTTPS through Caddy.
- [ ] Deploy a public demo (free tier: Render) with a URL. Code ready (`render.yaml`, `docextract-serve`, start-up accounts and samples); waiting for the Render account and the first deploy.
- [ ] Why does the free demo recreate accounts and samples at every start, and why must the demo account never be an admin?
- [x] English README: problem, architecture, **eval results table**, cost per document, known limitations.
- [ ] 2-minute Loom video: upload an invoice → result → a flagged case → reviewer fixes it.
- [ ] Case study, in this form: *"Extracts invoices at X% field accuracy, $Y per document, flags Z% for human review. Same pipeline handles insurance estimates and purchase orders; a new document type takes about a day including its eval set."*

## Definition of done for P1
- [x] Real eval numbers on 100+ documents (183; test set 95.2% fully correct).
- [ ] Deployed; other people can try it at a URL.
- [ ] The owner can explain every line of code and every design decision in a client interview.
