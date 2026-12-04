# How a document flows through the system (detailed, for code review)

> The README has the diagrams for clients. This file follows one document through the code, step by step, and says which steps cost money.

```
1. INPUT
│  Invoices, receipts, insurance estimates, purchase orders: PDF, JPG, PNG, WEBP
│  Sources: review UI upload · API (n8n, accounting system) · CLI · batch folder
▼
2. ENTRY POINTS
│  api.py  POST /documents        → login token or API key (auth.py), role ≥ reviewer
│     ├─ SHA-256 of the bytes → same file seen before? → return the first job ($0)
│     ├─ daily budget reached? → 429
│     └─ save file, insert row (status = queued), return 202 + job id; work continues in the background
│  cli.py                         → one file, prints JSON (no login: local use)
│  (start-up) bootstrap.py        → accounts + sample documents from env vars (public demo only)
│  scripts/run_batch.py           → whole folder via the Message Batches API (−50%)
▼
3. CLASSIFY  (extractor.classify, only if no doc_type was given)
│  Claude Haiku, image reduced to 800 px → invoice | insurance_estimate | purchase_order | null
▼
4. PREPARE THE REQUEST  (extractor.py)
│  doctypes.get_doc_type(name) → DocType { model (Pydantic), label, instructions, validate }
│  _file_block():  PDF → "document" block (base64) · image → optional downscale → "image" block
│  build_system_prompt(): BASE_RULES + industry rules
│  output_format = the Pydantic model → JSON schema that constrains the answer
▼  HTTPS POST /v1/messages   (timeout 180 s, 3 retries with backoff)
5. ANTHROPIC API (Claude Opus)
│  ~2,000 fixed input tokens (prompt + schema) + image (~pixels / 750)
│  Returns: JSON in the schema, stop_reason, token usage, model, request_id
▼
6. CHECK THE RESULT
│  stop_reason refusal / max_tokens → error, document marked failed
│  SDK parses JSON → Pydantic object                        (right FORMAT)
│  dt.validate(data) in validation.py → warnings            (do the VALUES make sense?)
│  cost = tokens × PRICES · log line with request_id
▼
7. SELF-CORRECT  (extractor.correct, only when there are warnings)
│  Second call: document + first answer + warnings; "keep printed values if the paper is wrong"
│  Validate again
▼
8. STORE AND ROUTE  (store.py, SQLite)
│  no warnings → auto_approved            warnings → needs_review
│  documents row: data, warnings, model, request_id, cost_usd, uploaded_by
▼
9. HUMAN REVIEW  (ui.py → api.py POST /documents/{id}/review)
│  Original next to extracted data · edit · approve → reviewed_data, reviewed_by, status = approved
│  The model's answer is never overwritten: corrections can become new eval cases
▼
10. OUTPUT
    GET /export.csv (formula-safe) → spreadsheet / accounting import · GET /documents/{id} → JSON
    Every action is written to audit_log
```

| Step | Files | Calls the paid API? |
|---|---|---|
| 2 | `api.py`, `auth.py`, `store.py`, `cli.py`, `scripts/run_batch.py` | No |
| 3 | `extractor.classify` | **Yes**, Haiku, ≈ $0.0002 |
| 4 | `extractor.py`, `doctypes.py`, `schemas.py` | No |
| 5 | Anthropic API | **Yes**, Opus, ≈ $0.033 |
| 6 | `extractor.py`, `validation.py` | No |
| 7 | `extractor.correct` | **Yes**, only for flagged documents |
| 8–10 | `store.py`, `ui.py`, `api.py` | No |
| Eval set | `evalset.py`, `scripts/build_eval_public.py`, `scripts/generate_synthetic.py`, `scripts/make_manifest.py` | No |
| Measuring | `scoring.py` (free), `scripts/run_eval.py` (pays only for documents without a saved output), `scripts/eval_classifier.py` | First run only |
