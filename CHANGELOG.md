# Changelog

What changed, and why. Numbers come from [`EXPERIMENTS.md`](EXPERIMENTS.md).

## 0.4.0 — 2026-12-04 · Free public demo (Render)

Live at https://docextract-demo.onrender.com.

**Added**
- `render.yaml` Blueprint: one free Render web service, built from the same Dockerfile.
- `docextract-serve`: runs the API (127.0.0.1 only) and the review UI (public, `$PORT`) in one container; if either process stops, the container exits so the host restarts it.
- `bootstrap.py`: at start-up, creates the admin and a shared demo account from env vars and loads the three sample documents with saved results ($0). Needed because the free plan wipes the disk on restart. Every step is off unless its variables are set; the demo account cannot be an admin.
- Login page shows the demo account and a warning not to upload confidential documents (public demo only).
- 4 tests (`tests/test_bootstrap.py`); 50 tests in total.

**Fixed**
- The review UI imports `httpx`, which was only a development dependency: the UI container could crash at start. It is now a runtime dependency. Found by running the image in single-container mode.

**Changed**
- The Dockerfile copies `data/samples` into the image and no longer declares `VOLUME` (Compose still mounts the volume at `/data`).
- Saved sample results were filled with `null` for the fields added in schema v2, instead of paying to re-run them.

## 0.3.0 — 2026-12-04 · Login, roles, packaging for clients

**Added**
- User accounts with roles `viewer`, `reviewer`, `admin`; login returns an 8-hour JWT (`POST /auth/login`).
- Passwords hashed with Argon2id (pwdlib), minimum 12 characters; account locks for 15 minutes after 5 wrong passwords; same response for unknown email and wrong password.
- API keys for integrations (`/api-keys`): own role each, shown once, stored as SHA-256, revocable.
- Admin endpoints for users and keys; append-only audit log (`/audit`); `uploaded_by` and `reviewed_by` on every document.
- `docextract-admin` command: create the first admin, unlock, reset password, disable, enable.
- Daily API spending cap (`DOCEXTRACT_DAILY_BUDGET_USD`), uploads refused with 429 once reached.
- CSV export neutralises spreadsheet formulas (CSV injection).
- Review UI: login screen, change password, user and API key management, audit log page; viewers cannot upload or approve.
- HTTPS through Caddy (`docker compose --profile https`), automatic certificates, HSTS and security headers; API and UI ports bound to `127.0.0.1`.
- 10 authentication tests; 46 tests in total.

**Changed**
- The single shared `DOCEXTRACT_API_KEY` setting was removed; API keys are now created per integration by an admin.
- `DOCEXTRACT_JWT_SECRET` is required in production and must be at least 32 characters.

## 0.2.0 — 2026-12-04 · Measured improvements, API, review UI, Docker

**Added**
- Self-correction: flagged documents are re-read once with the validator warnings (`DOCEXTRACT_SELF_CORRECT`).
- Automatic document type: Haiku classifier on an 800 px image, 183/183 correct.
- FastAPI service: upload returns a job id (202), background processing, SHA-256 de-duplication, status, review, CSV export.
- SQLite storage; model output and human correction stored separately.
- Message Batches API script for folders (50% cheaper).
- `request_id`, token and cost logged for every Claude call; 180 s timeout; retries with backoff.
- Streamlit review UI: queue, original next to extracted data, edit and approve.
- Dockerfile and docker-compose.
- Eval tooling: `--revalidate` (re-run rules on saved outputs for $0), `--self-correct`, `scripts/eval_classifier.py`.
- English README with diagrams, results, design decisions, cost and limitations.

**Changed**
- Validator v3: accepts tax-inclusive line totals (country tax table + rate implied by the document), line discounts, and pre-tax lines without a printed subtotal. False alarms on dev 12 → 6, with the same errors caught.
- Schema: line-item `discount`; clearer `vendor_name` (legal entity) and `vendor_address` (branch lines) descriptions.

**Decided**
- Opus 5.5 for extraction (Haiku auto-approved 4× more wrong documents), Haiku for classification.
- Test set run once with the final configuration: 95.2% fully correct, $0.040 per document.

## 0.1.0 — 2026-12-03 · Extraction, eval set, baseline

- Extraction for three document types (invoice, insurance estimate, purchase order) with structured outputs and business-rule validation.
- Eval set of 183 labeled documents (98 public, 85 generated), dev / test split.
- Scorer (fields, line items matched by content, review routing) with its own tests.
- Baseline on dev: 98.2% fully correct, 19.8% sent to review, $0.0325 per document.
