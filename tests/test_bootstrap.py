"""Start-up accounts and sample documents for the hosted demo (offline, $0)."""

from pathlib import Path

import pytest

from docextract import auth, bootstrap
from docextract.store import Store

SAMPLES = Path(__file__).parents[1] / "data" / "samples"


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "documents.db")


def test_samples_load_once_with_recomputed_warnings(store, tmp_path):
    assert bootstrap.seed_samples(store, SAMPLES, tmp_path / "files") == 3
    docs = {d["filename"]: d for d in store.list()}
    assert docs["invoice_ok.pdf"]["status"] == "auto_approved"
    assert docs["receipt_bad_total.png"]["status"] == "needs_review"  # the total on the paper is wrong
    assert all(d["cost_usd"] == 0 and Path(d["file_path"]).exists() for d in docs.values())
    assert bootstrap.seed_samples(store, SAMPLES, tmp_path / "files") == 0  # database not empty: no duplicates


def test_accounts_created_once_and_never_reset(store):
    assert bootstrap.ensure_user(store, "boss@client.com", "correct horse battery", "admin")
    assert not bootstrap.ensure_user(store, "boss@client.com", "another long password", "admin")
    assert auth.authenticate(store, "boss@client.com", "correct horse battery")["role"] == "admin"
    assert not bootstrap.ensure_user(store, None, None, "admin")  # variables not set: nothing happens


def test_short_password_fails_at_start_up(store):
    with pytest.raises(RuntimeError, match="at least"):
        bootstrap.ensure_user(store, "boss@client.com", "short", "admin")


def test_demo_account_cannot_be_admin(store, tmp_path, monkeypatch):
    monkeypatch.setenv("DOCEXTRACT_DEMO_ROLE", "admin")
    with pytest.raises(RuntimeError, match="viewer or reviewer"):
        bootstrap.run(store, tmp_path)
