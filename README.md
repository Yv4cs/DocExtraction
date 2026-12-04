# Document AI: invoices, insurance estimates and purchase orders → checked, structured data

Upload a PDF or a photo of a business document. Get back clean, structured data that has been **checked by business rules** and is ready for your accounting system or spreadsheet. Only the documents that look wrong go to a person.

**Live demo:** https://docextract-demo.onrender.com · log in as `demo@example.com` / `try-the-demo-2026` (free hosting: the first visit after a quiet period takes about a minute to wake up).

| On 63 held-out test documents | Result |
|---|---|
| Documents extracted fully correct | **95.2%** |
| Wrong documents caught and sent to a person | **8 of 11 (73%)** |
| Sent to human review | 14.3% |
| Cost per document | **$0.040** |
| Time per document | 7.5 s |
| Document type detected automatically | 183 / 183 (100%) |

<sub>Measured on a test set that was run only once, after every design choice was fixed on a separate dev set. Details in [How accuracy is measured](#how-accuracy-is-measured).</sub>

---

## Contents

- [What it does (in plain words)](#what-it-does-in-plain-words)
- [How it works](#how-it-works)
- [Data flow and data model](#data-flow-and-data-model)
- [Supported documents](#supported-documents)
- [How accuracy is measured](#how-accuracy-is-measured)
- [Design decisions](#design-decisions)
- [Security and access](#security-and-access)
- [Install at a client](#install-at-a-client)
- [Run it](#run-it)
- [API](#api)
- [Cost](#cost)
- [Known limitations](#known-limitations)
- [Project layout](#project-layout)

---

## What it does (in plain words)

Bookkeepers spend hours typing invoices and receipts into accounting software. This system does the typing, then checks its own work the way an accountant would:

- Do the line items add up to the subtotal?
- Does subtotal − discount + tax equal the total?
- Is "04/09/2014" the 9th of April (US) or the 4th of September (UK)?

If every check passes, the data goes straight through. If something does not add up, the document goes to a **review screen** where a person sees the original next to the extracted data, fixes what is wrong and approves it.

```mermaid
flowchart LR
    A["📄 Invoice<br/>PDF or photo"] --> B["🤖 AI reads it"]
    B --> C{"✔️ Does the math<br/>add up?"}
    C -- "Yes (≈86%)" --> D["✅ Approved automatically"]
    C -- "No (≈14%)" --> E["👤 Person checks<br/>and fixes"]
    E --> D
    D --> F["📊 Spreadsheet /<br/>accounting system"]
```

The same pipeline handles three industries today: **accounting** (invoices, receipts), **insurance** (property repair estimates) and **e-commerce** (purchase orders). A new document type is a schema plus its business rules, with no change to the pipeline.

---

## How it works

```mermaid
flowchart TB
    subgraph Clients
        UI["Review UI<br/>(Streamlit)"]
        EXT["Your app / n8n / Zapier"]
        BATCH["Batch script<br/>(archives, month-end)"]
    end

    subgraph Service["docextract service"]
        API["FastAPI<br/>POST /documents → 202 + job id"]
        W["Background worker"]
        DB[("SQLite<br/>documents table")]
        FS[("Uploaded files")]
    end

    subgraph Pipeline["Extraction pipeline (per document)"]
        C1["1. Classify<br/>Claude Haiku, 800 px image"]
        C2["2. Extract<br/>Claude Opus, structured output"]
        C3["3. Validate<br/>business rules in code"]
        C4["4. Self-correct<br/>only if flagged"]
    end

    UI -->|"HTTPS + login token"| API
    EXT -->|"HTTPS + API key"| API
    API --> FS
    API --> DB
    API --> W
    W --> C1 --> C2 --> C3
    C3 -- warnings --> C4 --> C3b["Validate again"]
    C3 -- clean --> DB
    C3b --> DB
    BATCH -->|Message Batches API, −50%| C2
```

**Step by step**

1. **Upload.** The API stores the file, computes its SHA-256 and returns a job id at once (HTTP 202). The same file uploaded twice returns the first job, so a client retry never pays twice.
2. **Classify** (if the caller did not give a type). A small, cheap model looks at a reduced image and picks `invoice`, `insurance_estimate` or `purchase_order`.
3. **Extract.** Claude reads the PDF or image and must answer in the exact JSON schema of that document type (structured outputs). This guarantees the *shape* of the data, not that the values are right.
4. **Validate.** Plain Python rules check the values: line math, totals, tax, discounts, date order by country. These rules are code, not AI, so they are predictable and testable.
5. **Self-correct.** If a rule fails, the model gets one chance to re-read the document with the list of problems. It is told to keep printed values when the paper itself is wrong, so it cannot "fix" the numbers to make them add up.
6. **Route.** No warnings → `auto_approved`. Warnings left → `needs_review` for a person.

---

## Data flow and data model

### One document, end to end

```mermaid
sequenceDiagram
    autonumber
    participant U as Client / Review UI
    participant A as API
    participant S as SQLite + files
    participant H as Claude Haiku
    participant O as Claude Opus
    participant V as Validator (code)

    U->>A: POST /documents (file, optional doc_type)
    A->>S: save file, insert row (status = queued)
    A-->>U: 202 {id, status: queued}
    A->>H: classify (only if doc_type missing)
    H-->>A: "invoice"
    A->>O: extract with Invoice JSON schema
    O-->>A: JSON + token usage + request_id
    A->>V: check math, tax, dates
    alt warnings
        A->>O: re-read with the warnings (self-correct)
        O-->>A: corrected JSON
        A->>V: check again
    end
    A->>S: save data, warnings, cost, request_id<br/>status = auto_approved or needs_review
    U->>A: GET /documents/{id}
    A-->>U: status + data + warnings
    U->>A: POST /documents/{id}/review (corrected data)
    A->>S: keep the model's answer AND the correction, status = approved
```

### Document status

```mermaid
stateDiagram-v2
    [*] --> queued: upload
    queued --> processing
    processing --> auto_approved: all checks pass
    processing --> needs_review: a check failed
    processing --> failed: unreadable / unsupported / API error
    needs_review --> approved: person fixes and approves
    auto_approved --> approved: person edits anyway
    approved --> [*]
```

### What is stored (`documents` table)

| Column | Meaning |
|---|---|
| `id`, `filename`, `sha256` | Job id, original name, fingerprint for duplicate uploads |
| `doc_type` | `invoice`, `insurance_estimate` or `purchase_order` |
| `status` | See the diagram above |
| `data` | The model's JSON, never edited |
| `reviewed_data` | The person's corrected JSON (kept separately, so corrections can become new test cases) |
| `warnings` | Which business rules failed, in plain English |
| `model`, `request_id`, `cost_usd` | Which model ran, the Anthropic request id for tracing, and what it cost |

### Example output (invoice)

```json
{
  "status": "auto_approved",
  "doc_type": "invoice",
  "data": {
    "vendor_name": "CROSS CHANNEL NETWORK SDN. BHD.",
    "country": "MY",
    "invoice_number": "BTG-052332",
    "invoice_date_as_printed": "29/01/2018",
    "invoice_date": "2018-01-29",
    "currency": "MYR",
    "line_items": [
      {"description": "SCHNEIDER E15R 13A SWITCH SOCKET OUTLET", "quantity": 1, "unit_price": 6.0, "amount": 6.36, "discount": null}
    ],
    "subtotal": 6.36, "tax_amount": 0.36, "total": 6.35
  },
  "warnings": [],
  "cost_usd": 0.0306,
  "request_id": "req_011Chf..."
}
```

---

## Supported documents

| Type | Industry | Business rules checked |
|---|---|---|
| `invoice` | Accounting (invoices, receipts) | qty × price (− line discount, + tax) = line total · lines add up to subtotal or total · subtotal − discount + other charges + tax = total · date order matches the vendor's country |
| `insurance_estimate` | Insurance claims | RCV − depreciation = ACV per line · line sums = totals · ACV − deductible = net claim |
| `purchase_order` | E-commerce, supply chain | qty × price = line total · lines = subtotal · subtotal + shipping + tax = total |

**Adding a new type** (about an hour of code, plus a day for its test set):
1. A Pydantic schema in `schemas.py`, with a `description` on every field that is easy to confuse.
2. A `check_<type>()` function in `validation.py`, reusing the shared helpers.
3. One entry in `DOC_TYPES` (`doctypes.py`). The API, UI, classifier and eval pick it up automatically.
4. At least 20 labeled documents in the eval set before it is used for real work.

---

## How accuracy is measured

```mermaid
flowchart LR
    subgraph Data["183 labeled documents"]
        P["98 real public receipts & invoices<br/>SROIE · CORD · katanaml"]
        G["85 generated documents<br/>5 countries, 17 hard cases,<br/>PDF / scan / phone photo"]
    end
    Data --> SPLIT{"Stratified split"}
    SPLIT --> DEV["Dev set (120)<br/>used to tune prompts,<br/>rules and model choice"]
    SPLIT --> TEST["Test set (63)<br/>run ONCE at the end"]
    DEV --> SCORE["Scorer<br/>field by field,<br/>line items matched by content"]
    TEST --> SCORE
    SCORE --> REP["Report: accuracy · caught vs slipped ·<br/>review rate · cost · latency"]
```

- **Ground truth.** Public datasets keep their original labels (a few label errors were fixed only after looking at the image, each one documented). Generated documents are drawn *from* their answer, so the answer is exact by construction.
- **Scoring.** Money: within 1 cent. Ids and dates: exact. Names and addresses: 90% similar. Line items are matched by content, not position, so one missed line does not mark every line after it wrong. The scorer has its own unit tests.
- **The number that matters for accounting** is not average accuracy but **how many wrong documents are approved without a person seeing them**. The report leads with that.
- **Dev vs test.** Every change was measured on the dev set. The test set was run once, at the end, so the headline numbers are not tuned to it.

### Results

**Dev set (120 documents), choosing the model and the self-correct step**

| Setup | Fully correct | Wrong but auto-approved | Sent to review | $ / doc | Latency |
|---|---|---|---|---|---|
| Claude Haiku 5.5 | 85.8% | 8 | 17.5% | 0.0011 | 5.3 s |
| Claude Opus 5.5 | 98.3% | 2 | 15.0% | 0.0332 | 7.6 s |
| **Claude Opus 5.5 + self-correct** (chosen) | **98.3%** | **2** | **13.3%** | 0.0392 | 8.7 s |

Haiku is 30× cheaper but lets 4× more wrong documents through. One wrong invoice in the books costs far more than 3 cents, so Opus is the default; Haiku is used only for classification, where it scored 100%.

**Test set (63 documents, run once)**

| Setup | Fully correct | Wrong but auto-approved | Sent to review | False alarms | $ / doc | Latency |
|---|---|---|---|---|---|---|
| Claude Opus 5.5 | 95.2% | 3 | 15.9% | 2 | 0.0346 | 6.4 s |
| **Claude Opus 5.5 + self-correct** | **95.2%** (60 / 63) | **3** | **14.3%** | **1** | **0.0404** | 7.5 s |

The 3 documents that slipped through, reported as they are (the test set is not tuned after the fact):
- `cord_test_0009`: subtotal not returned (null instead of 36,000).
- `cord_test_0017`: discount returned as null where the label says 0. Arguably the same meaning, but scored as wrong.
- `sroie_test_0037`: vendor name shortened ("RESTAURANT JIAWEI" instead of "RESTAURANT JIAWEI JIAWEI HOUSE").

The test score is lower than the dev score (95.2% vs 98.3%), which is expected: dev numbers are always a little optimistic because choices were made while looking at them. That is the reason a separate test set exists.

**Improvements on the dev set, before and after**

| Change | Effect |
|---|---|
| Validator accepts tax-inclusive line totals, line discounts, pre-tax lines without a printed subtotal | False alarms 12 → 6, with the same number of real errors caught |
| Self-correct on flagged documents | False alarms 6 → 4, review rate 15.0% → 13.3%, +18% cost |
| Images downscaled to 1200 px (tested on 8 large invoices) | −35% cost, no header field lost (not the default yet: line items not yet verified) |

Full experiment log: [`EXPERIMENTS.md`](EXPERIMENTS.md).

---

## Design decisions

| Decision | Why |
|---|---|
| **Structured outputs + code validation**, not "ask the AI if it is right" | The schema guarantees the format. Arithmetic is checked by code, which is exact, testable and never changes its mind. |
| **Copy values as printed, never calculate** | If the model "fixed" a total, the validator could no longer detect a wrong invoice. |
| **Validator accepts every legitimate way to add up** (tax-inclusive prices, discounts, rounding) | Every false alarm costs reviewer time, and reviewers who see too many stop reading them. |
| **Date order checked against the vendor's country** | A swapped day/month is still a valid date, so no other check can see it. |
| **Upload returns a job id (202), work runs in the background** | Extraction takes 5–30 s; long HTTP requests break behind proxies and automation tools. |
| **SHA-256 deduplication** | Retries and double clicks do not create duplicate records or duplicate API bills. |
| **The model's answer and the person's correction are stored separately** | Corrections become new test cases, so the system is measured on its real mistakes. |
| **Cheap model to classify, strong model to extract** | Classification is easy (100% with the cheapest model); extraction errors are expensive. |
| **Batch API for backlogs** | 50% cheaper when nobody is waiting for the result. |

---

## Security and access

This is an **internal system**: it is installed on the client's own server, and an administrator decides who gets in. There is no public sign-up.

```mermaid
flowchart LR
    subgraph People
        R["Reviewer / viewer<br/>(browser)"]
        AD["Admin<br/>(browser)"]
    end
    subgraph Machines
        N["n8n / Zapier /<br/>accounting system"]
    end
    R & AD -->|"HTTPS · email + password"| UI["Review UI"]
    UI -->|"Bearer token<br/>(8 h session)"| API["API<br/>checks every request"]
    N -->|"HTTPS · X-API-Key"| API
    API --> DB[("users · api_keys ·<br/>audit_log · documents")]
```

| Role | Can do |
|---|---|
| **viewer** | Read documents, download exports |
| **reviewer** | Everything a viewer can, plus upload, correct and approve documents |
| **admin** | Everything, plus manage users and API keys, and read the audit log |

| Protection | How |
|---|---|
| Passwords | Hashed with **Argon2id** (the hash recommended in the FastAPI docs), at least 12 characters. Never stored or logged in clear. |
| Sessions | Signed **JWT**, valid for 8 hours. The role and "active" flag are re-checked on every request, so disabling a user takes effect at once. |
| Brute force | 5 wrong passwords lock the account for 15 minutes. "Unknown email" and "wrong password" give the same answer, so nobody can discover which emails exist. |
| Machine access | **API keys** per integration, each with its own role. Shown once, stored only as a hash, revocable at any time. |
| Audit trail | Logins, failed logins, uploads, approvals, exports and user changes are recorded with who and when. Each document stores who uploaded and who approved it. |
| Cost control | A **daily spending cap** on the Claude API: a leaked key or a runaway script cannot run up the bill. |
| Excel safety | CSV exports neutralise formulas (`=`, `+`, `-`, `@`), so a malicious invoice cannot run code in the accountant's Excel. |
| Transport | **HTTPS** through Caddy with automatic certificates, HSTS and security headers. The API and UI ports listen only on the server itself. |

**Single sign-on** (Microsoft 365 / Google Workspace) is not included yet. It can be added as an OpenID Connect login on the API when a client needs it.

---

## Install at a client

What the client needs: a Linux server (2 GB RAM is enough) with Docker, a domain name, and an Anthropic API key in their own name, so the client owns the account and the bill.

```bash
# 1. Copy the project to the server, then configure it
cp .env.example .env
#    ANTHROPIC_API_KEY      the client's Claude API key
#    DOCEXTRACT_JWT_SECRET  python -c "import secrets; print(secrets.token_urlsafe(48))"
#    DOMAIN                 e.g. docs.client.com  (DNS: docs.client.com and api.docs.client.com -> server)

# 2. Start, with HTTPS
docker compose --profile https up -d --build

# 3. Create the first admin (asks for a password)
docker compose exec api docextract-admin create-user it@client.com --role admin
```

Then the admin logs in at `https://DOMAIN`, adds the team under **Users & API keys**, and creates an API key for each integration. API docs are at `https://api.DOMAIN/docs`.

| Admin task | Command |
|---|---|
| Unlock an account | `docker compose exec api docextract-admin unlock name@client.com` |
| Reset a password | `docker compose exec api docextract-admin reset-password name@client.com` |
| List users | `docker compose exec api docextract-admin list-users` |
| Back up | Copy the `docdata` Docker volume (files and the SQLite database) |

---

## Run it

**With Docker on your own machine** (UI at http://localhost:8501, API at http://localhost:8000/docs):

```bash
cp .env.example .env          # set ANTHROPIC_API_KEY and DOCEXTRACT_JWT_SECRET
docker compose up -d --build
docker compose exec api docextract-admin create-user you@example.com --role admin
```

**Public demo on Render's free plan** (one container: review UI public, API internal):

1. Push this repository to GitHub, then in [Render](https://render.com): **New → Blueprint →** pick the repository. Render reads [`render.yaml`](render.yaml).
2. Fill the three secret values it asks for: `ANTHROPIC_API_KEY`, `DOCEXTRACT_ADMIN_EMAIL`, `DOCEXTRACT_ADMIN_PASSWORD` (12+ characters). **Apply.**
3. After the build (5–10 minutes) the UI is at `https://<service-name>.onrender.com`. The login page shows the shared demo account; three sample documents are already processed ($0).

Free-plan trade-offs: the service sleeps after 15 minutes without visitors (the next visit waits about a minute), and **every restart wipes the data**, so accounts and samples are recreated from settings at start-up ([`bootstrap.py`](src/docextract/bootstrap.py)). Uploads stop for the day at `DOCEXTRACT_DAILY_BUDGET_USD` (0.25 in `render.yaml`, about 6 documents). This is a demo setup; a client install uses Docker Compose with a persistent volume.

**Without Docker** (Python 3.11+, [uv](https://docs.astral.sh/uv/)):

```bash
uv sync
cp .env.example .env
uv run docextract-admin create-user you@example.com --role admin
uv run uvicorn docextract.api:app --reload          # API: http://localhost:8000/docs
uv run streamlit run src/docextract/ui.py           # review UI: http://localhost:8501
```

**Command line, one file** (no login needed: it runs on your machine with your API key):

```bash
uv run docextract invoice.pdf                       # prints JSON, warnings and cost
uv run docextract estimate.pdf --schema insurance_estimate
```

**A whole folder at half price (Message Batches API):**

```bash
uv run python scripts/run_batch.py submit path/to/folder --doc-type invoice
uv run python scripts/run_batch.py fetch msgbatch_...
```

**Tests and evaluation:**

```bash
uv run pytest -q                                                    # offline, $0 (validator, scorer, API, auth)
uv run python scripts/run_eval.py --split dev                       # runs only documents without a saved output
uv run python scripts/run_eval.py --split dev --score-only --revalidate   # $0: re-score after changing rules
uv run python scripts/run_eval.py --split dev --self-correct        # second pass on flagged documents
uv run python scripts/eval_classifier.py                            # document-type accuracy
```

### Configuration (`.env`)

| Variable | Default | Meaning |
|---|---|---|
| `ANTHROPIC_API_KEY` | (required) | Claude API key |
| `DOCEXTRACT_JWT_SECRET` | (required in production) | Signs login sessions, 32+ characters. If missing, a random one is used and everyone is logged out on restart. |
| `DOCEXTRACT_DAILY_BUDGET_USD` | `5` | Uploads are refused once this much was spent today (UTC). `0` = no limit. |
| `DOCEXTRACT_MODEL` | `claude-opus-5-5` | Extraction model |
| `DOCEXTRACT_SELF_CORRECT` | `1` | Re-read flagged documents once |
| `DOMAIN` | `localhost` | Public domain for HTTPS (`--profile https`) |
| `DOCEXTRACT_DATA_DIR` | `data/app` (`/data` in Docker) | Where files and the database are stored |
| `DOCEXTRACT_ADMIN_EMAIL`, `DOCEXTRACT_ADMIN_PASSWORD` | (not set) | Create this admin at start-up if missing. For hosts without a shell; never resets an existing password. |
| `DOCEXTRACT_DEMO_EMAIL`, `DOCEXTRACT_DEMO_PASSWORD`, `DOCEXTRACT_DEMO_ROLE` | (not set), `reviewer` | Shared demo account, **shown on the login page**. Public demo only. Cannot be admin. |
| `DOCEXTRACT_SEED_SAMPLES` | `0` | `1` = load the sample documents with saved results into an empty database |

---

## API

Interactive docs at `/docs`. Everything except `/health` and `/auth/login` needs either `Authorization: Bearer <token>` (people) or `X-API-Key: <key>` (machines).

| Method | Path | Role | What it does |
|---|---|---|---|
| `POST` | `/auth/login` | (none) | Email + password → bearer token (8 h) |
| `GET` | `/auth/me` | viewer | Who am I |
| `POST` | `/auth/password` | viewer | Change my password |
| `POST` | `/documents` | reviewer | Upload a file (`file`, optional `doc_type`). Returns `202 {id, status, duplicate}`. |
| `GET` | `/documents/{id}` | viewer | Status, extracted data, warnings, cost, request id, who uploaded / approved |
| `GET` | `/documents?status=needs_review` | viewer | The review queue |
| `GET` | `/documents/{id}/file` | viewer | The original file |
| `POST` | `/documents/{id}/review` | reviewer | Save corrected data and approve. Re-validated before saving. |
| `GET` | `/export.csv?doc_type=invoice` | viewer | Approved documents as CSV, one row each |
| `GET` `POST` `PATCH` | `/users`, `/users/{id}` | admin | List, add, change role, disable, reset password |
| `GET` `POST` `DELETE` | `/api-keys`, `/api-keys/{id}` | admin | List, create (key shown once), revoke |
| `GET` | `/audit` | admin | Audit log |
| `GET` | `/health` | (none) | Liveness check |

```bash
# A machine (n8n) with an API key created by an admin
curl -H "X-API-Key: dex_..." -F file=@invoice.pdf https://api.docs.client.com/documents
# {"id": "999d7547fa42", "status": "queued", "duplicate": false}
curl -H "X-API-Key: dex_..." https://api.docs.client.com/documents/999d7547fa42
```

---

## Cost

| Item | Per document |
|---|---|
| Classification (Haiku, small image) | ≈ $0.0002 |
| Extraction (Opus) | ≈ $0.033 |
| Self-correction (only the ~15% flagged) | ≈ $0.006 on average |
| **Total, real-time** | **≈ $0.04** |
| Same through the Batch API | ≈ $0.02 |

About **$40 per 1,000 documents** in real time. Large phone photos cost more than small receipts, because image tokens grow with pixels. Each call logs its real token count and cost.

---

## Known limitations

- **Fields without labels are not scored.** Public datasets label only some fields (for example, SROIE has no line items), so errors in unlabeled fields are invisible to the numbers above.
- **About 1 in 20 auto-approved documents still has an error** (3 of 63 on the test set, 2 of 120 on dev), typically a shortened company name or a missing optional field. Arithmetic rules cannot catch a misread *name*; spot-checking a sample of auto-approved documents is recommended.
- **Self-correction cannot fix errors the rules do not see.** It only helps flagged documents.
- **English and Latin-script documents only** were tested. Vietnamese, Malay and Indonesian documents were included; Chinese, Japanese and Arabic were not.
- **Single server.** SQLite and in-process background tasks fit one server and a few thousand documents a day. The next step is Postgres and a job queue.
- **No single sign-on yet** (Microsoft 365 / Google). Users have email + password accounts managed by an admin.
- **Sensitive data** is sent to the Anthropic API for processing. Files are stored on the server's volume; there is no automatic deletion yet.

---

## Project layout

```
src/docextract/
  schemas.py      data contract per document type (what the model must return)
  doctypes.py     registry: schema + industry rules + validator per type
  extractor.py    calls Claude: extract, self-correct, classify; tokens, cost, request id
  validation.py   business rules that a JSON schema cannot express
  api.py          FastAPI service: login, upload, status, review, users, API keys, audit, CSV export
  auth.py         passwords (Argon2id), sessions (JWT), API keys, roles, account lockout
  admin.py        docextract-admin command: first admin, unlock, reset password
  bootstrap.py    start-up accounts and sample documents from env vars (hosted demo)
  serve.py        docextract-serve: API + UI in one container (Render free plan)
  store.py        SQLite storage: documents, users, api_keys, audit_log
  ui.py           Streamlit review screen: login, review queue, admin pages
  scoring.py      eval scorer: fields, line items, review routing
  evalset.py      loads the labeled eval set
  cli.py          command line for one file
scripts/
  run_eval.py           run + score the eval set (saves raw outputs; re-scoring is free)
  eval_classifier.py    document-type accuracy
  run_batch.py          Message Batches API for folders
  generate_synthetic.py builds labeled synthetic documents
  build_eval_public.py  converts public datasets to the eval format
tests/                  validator, scorer, API and auth tests (offline, no API calls)
EXPERIMENTS.md          every experiment: change, data, result, decision
ROADMAP.md              milestones, learning checklist, self-check questions
ARCHITECTURE.md         one document traced through the code, step by step
CHANGELOG.md            what changed, version by version
render.yaml             public demo on Render's free plan (Blueprint)
docker-compose.yml      client install: API, UI, optional Caddy for HTTPS
```

Built with Python, Claude (Anthropic API), Pydantic, FastAPI, SQLite, Streamlit, Docker and Caddy.
