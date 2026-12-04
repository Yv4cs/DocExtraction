"""Start-up setup for hosted demos and fresh installs, driven only by environment variables.

On a free host (Render) the disk is wiped at every restart, so the admin account, the demo
account and the sample documents are recreated from settings each time the API starts.
Every step is skipped when its variables are not set: a client install behaves as before
(accounts made with docextract-admin, no samples).

    DOCEXTRACT_ADMIN_EMAIL / DOCEXTRACT_ADMIN_PASSWORD    first admin, created if missing
    DOCEXTRACT_DEMO_EMAIL / DOCEXTRACT_DEMO_PASSWORD      shared demo account (shown on the login page)
    DOCEXTRACT_DEMO_ROLE                                  viewer | reviewer (default reviewer: may upload)
    DOCEXTRACT_SEED_SAMPLES=1                             load data/samples/*.result.json when the database is empty
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
from pathlib import Path

from fastapi import HTTPException

from . import auth
from .doctypes import get_doc_type
from .store import Store

log = logging.getLogger("docextract.bootstrap")
SAMPLE_SUFFIXES = (".pdf", ".png", ".jpg", ".jpeg", ".webp", ".gif")


def ensure_user(store: Store, email: str | None, password: str | None, role: str) -> bool:
    """Create the account if it does not exist yet. Never resets an existing password."""
    if not (email and password) or store.get_user(email=email):
        return False
    try:
        store.create_user(email, auth.hash_password(password), role)
    except HTTPException as e:  # password policy: fail loudly at start-up, not at first login
        raise RuntimeError(f"Start-up account {email}: {e.detail}") from e
    store.audit("bootstrap", "user_created", email, role)
    log.info("created %s account %s", role, email)
    return True


def seed_samples(store: Store, samples_dir: Path, files_dir: Path) -> int:
    """Load the sample documents with saved model answers, so a visitor sees results at $0.

    Only into an empty database, so it never mixes with real work. Warnings are recomputed
    with the current validator; cost is recorded as 0 because it was paid when the sample
    was first run, and samples must not use up today's budget.
    """
    if store.list(limit=1):
        return 0
    count = 0
    for result_path in sorted(samples_dir.glob("*.result.json")):
        stem = result_path.name.removesuffix(".result.json")
        source = next((p for p in samples_dir.glob(stem + ".*") if p.suffix.lower() in SAMPLE_SUFFIXES), None)
        if source is None:
            continue
        record = json.loads(result_path.read_text(encoding="utf-8"))
        dt = get_doc_type(record["doc_type"])
        data = dt.model.model_validate(record["data"])
        warnings = dt.validate(data)
        content = source.read_bytes()
        sha = hashlib.sha256(content).hexdigest()
        dest = files_dir / f"{sha[:16]}{source.suffix.lower()}"
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, dest)
        doc_id = store.create(source.name, str(dest), sha, record["doc_type"], uploaded_by="sample")
        store.update(doc_id, status="needs_review" if warnings else "auto_approved", data=data.model_dump(),
                     warnings=warnings, model=record.get("model"), cost_usd=0)
        count += 1
    if count:
        store.audit("bootstrap", "samples_loaded", None, str(count))
        log.info("loaded %d sample documents", count)
    return count


def run(store: Store, data_dir: Path) -> None:
    env = os.getenv
    ensure_user(store, env("DOCEXTRACT_ADMIN_EMAIL"), env("DOCEXTRACT_ADMIN_PASSWORD"), "admin")
    demo_role = env("DOCEXTRACT_DEMO_ROLE", "reviewer")
    if demo_role not in ("viewer", "reviewer"):  # a shared, publicly shown account must never be admin
        raise RuntimeError("DOCEXTRACT_DEMO_ROLE must be viewer or reviewer.")
    ensure_user(store, env("DOCEXTRACT_DEMO_EMAIL"), env("DOCEXTRACT_DEMO_PASSWORD"), demo_role)
    if env("DOCEXTRACT_SEED_SAMPLES") == "1":
        seed_samples(store, Path(env("DOCEXTRACT_SAMPLES_DIR", "data/samples")), data_dir / "files")
