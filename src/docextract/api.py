"""HTTP API: upload a document, get structured data back.

    uv run uvicorn docextract.api:app --reload          # interactive docs: http://localhost:8000/docs

People log in (POST /auth/login -> token); machines use an API key (X-API-Key). See auth.py.

Why a job id instead of waiting for the result: an extraction takes 5 to 30 s.
Holding the HTTP request open that long breaks behind proxies and n8n/Zapier
timeouts, so the upload returns at once and the client polls (or P4 adds a webhook).
"""

import csv
import hashlib
import io
import logging
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Literal

import anthropic
from dotenv import load_dotenv
from fastapi import BackgroundTasks, Depends, FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.security import OAuth2PasswordRequestForm
from pydantic import BaseModel, ValidationError

from . import auth, bootstrap
from .auth import Principal
from .doctypes import DOC_TYPES, get_doc_type
from .extractor import IMAGE_TYPES, classify, correct, extract
from .store import Store

load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("docextract.api")

DATA_DIR = Path(os.getenv("DOCEXTRACT_DATA_DIR", "data/app"))
SELF_CORRECT = os.getenv("DOCEXTRACT_SELF_CORRECT", "1") == "1"
# Hard stop on API spend per UTC day. Protects the client's Anthropic bill from a runaway
# script or a leaked key. 0 = no limit.
DAILY_BUDGET_USD = float(os.getenv("DOCEXTRACT_DAILY_BUDGET_USD", "5"))
MAX_UPLOAD_MB = 20
ALLOWED_TYPES = {"application/pdf", *IMAGE_TYPES}

store = Store(DATA_DIR / "documents.db")
bootstrap.run(store, DATA_DIR)  # accounts and samples from env vars (hosted demo); no-op otherwise
client = anthropic.Anthropic(timeout=180, max_retries=3)  # retries 429/5xx with exponential backoff
app = FastAPI(title="docextract", version="0.4.0",
              description="Invoices, insurance estimates and purchase orders -> validated JSON.")

get_principal = auth.get_principal_factory(lambda: store)
require = auth.require_factory(get_principal)
Viewer = Annotated[Principal, Depends(require("viewer"))]
Reviewer = Annotated[Principal, Depends(require("reviewer"))]
Admin = Annotated[Principal, Depends(require("admin"))]


# ------------------------------------------------------------------ worker


def process(doc_id: str) -> None:
    """Classify (if needed), extract, validate, optionally self-correct. Runs after the upload returns."""
    doc = store.get(doc_id)
    store.update(doc_id, status="processing")
    cost = 0.0
    try:
        doc_type = doc["doc_type"]
        if not doc_type:
            doc_type, cost = classify(doc["file_path"], client=client)
            if doc_type is None:
                store.update(doc_id, status="failed", cost_usd=cost,
                             error="Not a supported document type: " + ", ".join(DOC_TYPES))
                return
        r = extract(doc["file_path"], doc_type=doc_type, client=client)
        cost += r.cost_usd
        if r.data is not None and r.warnings and SELF_CORRECT:
            fixed = correct(doc["file_path"], doc_type, r.data.model_dump(), r.warnings, client=client)
            cost += fixed.cost_usd
            if fixed.data is not None:
                r.data, r.warnings, r.request_id = fixed.data, fixed.warnings, fixed.request_id
        if r.data is None:
            store.update(doc_id, status="failed", doc_type=doc_type, error=r.error, model=r.model,
                         request_id=r.request_id, cost_usd=cost)
            return
        store.update(doc_id, status="needs_review" if r.warnings else "auto_approved", doc_type=doc_type,
                     data=r.data.model_dump(), warnings=r.warnings, model=r.model,
                     request_id=r.request_id, cost_usd=cost, error=None)
    except Exception as e:  # noqa: BLE001  any failure must end in a visible state, never stuck in 'processing'
        log.exception("document %s failed", doc_id)
        store.update(doc_id, status="failed", error=f"{type(e).__name__}: {e}", cost_usd=cost)


# --------------------------------------------------------------------- auth


@app.get("/health")
def health() -> dict:
    return {"ok": True}


@app.post("/auth/login")
def login(form: Annotated[OAuth2PasswordRequestForm, Depends()]) -> dict:
    """Email (in the `username` field, as OAuth2 requires) + password -> bearer token."""
    user = auth.authenticate(store, form.username, form.password)
    return {"access_token": auth.create_token(user), "token_type": "bearer",
            "expires_in": auth.TOKEN_HOURS * 3600,
            "user": {"email": user["email"], "name": user["name"], "role": user["role"]}}


@app.get("/auth/me")
def me(who: Viewer) -> dict:
    return {"name": who.name, "role": who.role, "kind": who.kind}


class PasswordChange(BaseModel):
    current_password: str
    new_password: str


@app.post("/auth/password")
def change_password(body: PasswordChange, who: Viewer) -> dict:
    if who.kind != "user":
        raise HTTPException(400, "API keys have no password.")
    user = auth.authenticate(store, who.name, body.current_password)
    store.update_user(user["id"], password_hash=auth.hash_password(body.new_password))
    store.audit(who.name, "password_changed")
    return {"ok": True}


# -------------------------------------------------------------------- admin

Role = Literal["viewer", "reviewer", "admin"]


class NewUser(BaseModel):
    email: str
    password: str
    role: Role = "reviewer"
    name: str | None = None


class UserUpdate(BaseModel):
    role: Role | None = None
    active: bool | None = None
    password: str | None = None  # admin reset


@app.get("/users")
def list_users(who: Admin) -> list[dict]:
    return store.list_users()


@app.post("/users", status_code=201)
def create_user(body: NewUser, who: Admin) -> dict:
    if store.get_user(email=body.email):
        raise HTTPException(409, "A user with this email already exists.")
    user_id = store.create_user(body.email, auth.hash_password(body.password), body.role, body.name)
    store.audit(who.name, "user_created", body.email, body.role)
    return {"id": user_id, "email": body.email.lower(), "role": body.role}


@app.patch("/users/{user_id}")
def update_user(user_id: str, body: UserUpdate, who: Admin) -> dict:
    user = store.get_user(user_id=user_id)
    if not user:
        raise HTTPException(404, "User not found.")
    if user_id == who.id and (body.role not in (None, "admin") or body.active is False):
        raise HTTPException(400, "You cannot demote or disable yourself (keeps at least one admin).")
    fields = {}
    if body.role:
        fields["role"] = body.role
    if body.active is not None:
        fields["active"] = int(body.active)
    if body.password:
        fields.update(password_hash=auth.hash_password(body.password), failed_logins=0, locked_until=None)
    if fields:
        store.update_user(user_id, **fields)
        changed = ", ".join(k for k in fields if k not in ("password_hash", "failed_logins", "locked_until"))
        store.audit(who.name, "user_updated", user["email"], changed + (" password reset" if body.password else ""))
    return {k: v for k, v in store.get_user(user_id=user_id).items() if k != "password_hash"}


class NewKey(BaseModel):
    name: str
    role: Role = "reviewer"


@app.get("/api-keys")
def list_keys(who: Admin) -> list[dict]:
    return store.list_api_keys()


@app.post("/api-keys", status_code=201)
def create_key(body: NewKey, who: Admin) -> dict:
    key, prefix, key_hash = auth.new_api_key()
    key_id = store.create_api_key(body.name, prefix, key_hash, body.role, who.name)
    store.audit(who.name, "api_key_created", body.name, body.role)
    return {"id": key_id, "name": body.name, "role": body.role, "key": key,
            "note": "Copy the key now: it is stored only as a hash and cannot be shown again."}


@app.delete("/api-keys/{key_id}")
def revoke_key(key_id: str, who: Admin) -> dict:
    if not store.revoke_api_key(key_id):
        raise HTTPException(404, "API key not found.")
    store.audit(who.name, "api_key_revoked", key_id)
    return {"ok": True}


@app.get("/audit")
def audit_log(who: Admin, limit: int = 200) -> list[dict]:
    return store.list_audit(limit)


# ---------------------------------------------------------------- documents


def _check_budget() -> None:
    if DAILY_BUDGET_USD <= 0:
        return
    today = datetime.now(UTC).strftime("%Y-%m-%d")
    if store.spent_since(today) >= DAILY_BUDGET_USD:
        raise HTTPException(429, f"Daily processing budget (${DAILY_BUDGET_USD:.2f}) reached. "
                                 "Try again tomorrow or ask an admin to raise DOCEXTRACT_DAILY_BUDGET_USD.")


@app.post("/documents", status_code=202)
async def upload(who: Reviewer, background: BackgroundTasks, file: UploadFile = File(...),
                 doc_type: str | None = Form(None)) -> dict:
    """Upload a PDF or image. `doc_type` is optional: without it the document is classified first."""
    if doc_type is not None and doc_type not in DOC_TYPES:
        raise HTTPException(422, f"doc_type must be one of: {', '.join(DOC_TYPES)}")
    if file.content_type not in ALLOWED_TYPES:
        raise HTTPException(415, "Upload a PDF, PNG, JPEG, GIF or WEBP file.")
    content = await file.read()
    if len(content) > MAX_UPLOAD_MB * 1024 * 1024:
        raise HTTPException(413, f"File is larger than {MAX_UPLOAD_MB} MB.")

    sha = hashlib.sha256(content).hexdigest()
    existing = store.find_by_sha(sha)
    if existing:  # same bytes uploaded again (client retry, double click): no second API bill
        return {"id": existing["id"], "status": existing["status"], "duplicate": True}
    _check_budget()

    suffix = Path(file.filename or "upload").suffix.lower() or ".bin"
    dest = DATA_DIR / "files" / f"{sha[:16]}{suffix}"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(content)
    doc_id = store.create(file.filename or dest.name, str(dest), sha, doc_type, uploaded_by=who.name)
    store.audit(who.name, "document_uploaded", doc_id, file.filename)
    background.add_task(process, doc_id)
    log.info("queued %s (%s, %d bytes) by %s", doc_id, file.filename, len(content), who.name)
    return {"id": doc_id, "status": "queued", "duplicate": False}


@app.get("/documents")
def list_documents(who: Viewer, status: str | None = None, limit: int = 200) -> list[dict]:
    return store.list(status, limit)


@app.get("/documents/{doc_id}")
def get_document(doc_id: str, who: Viewer) -> dict:
    doc = store.get(doc_id)
    if not doc:
        raise HTTPException(404, "Document not found.")
    return doc


@app.get("/documents/{doc_id}/file")
def get_file(doc_id: str, who: Viewer) -> FileResponse:
    doc = get_document(doc_id, who)
    return FileResponse(doc["file_path"], filename=doc["filename"])


class Review(BaseModel):
    data: dict
    approve: bool = True


@app.post("/documents/{doc_id}/review")
def review(doc_id: str, body: Review, who: Reviewer) -> dict:
    """A person corrects and approves. The model's original answer is kept next to the correction,
    so corrections can later become new eval cases."""
    doc = get_document(doc_id, who)
    if not doc["doc_type"]:
        raise HTTPException(409, "Document has no type yet.")
    dt = get_doc_type(doc["doc_type"])
    try:
        model = dt.model.model_validate(body.data)
    except ValidationError as e:
        raise HTTPException(422, e.errors(include_url=False)) from e
    warnings = dt.validate(model)
    store.update(doc_id, reviewed_data=model.model_dump(), warnings=warnings, reviewed_by=who.name,
                 status="approved" if body.approve else "needs_review")
    store.audit(who.name, "document_approved" if body.approve else "document_corrected", doc_id)
    return store.get(doc_id)


def _csv_safe(value):
    """Stop CSV/formula injection (OWASP): a vendor name like '=HYPERLINK(...)' printed on a
    malicious invoice would run as a formula when the accountant opens the export in Excel."""
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", chr(9), chr(13)):  # chr(9) tab, chr(13) CR
        return "'" + value
    return value


@app.get("/export.csv")
def export_csv(who: Viewer, doc_type: str = "invoice",
               status: str = "approved,auto_approved") -> StreamingResponse:
    """One row per document with the header fields; line items stay in the JSON API."""
    dt = get_doc_type(doc_type)
    fields = [n for n, f in dt.model.model_fields.items() if n != "line_items"]
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["id", "filename", "status", *fields, "line_item_count", "reviewed_by"])
    statuses = set(status.split(","))
    for doc in store.list(limit=10_000):
        if doc["doc_type"] != doc_type or doc["status"] not in statuses:
            continue
        data = doc["reviewed_data"] or doc["data"] or {}
        row = [doc["id"], doc["filename"], doc["status"], *(data.get(f) for f in fields),
               len(data.get("line_items") or []), doc["reviewed_by"]]
        writer.writerow([_csv_safe(v) for v in row])
    store.audit(who.name, "export", doc_type)
    out.seek(0)
    return StreamingResponse(iter([out.getvalue()]), media_type="text/csv",
                             headers={"Content-Disposition": f"attachment; filename={doc_type}.csv"})
