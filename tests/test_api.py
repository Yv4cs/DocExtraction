"""Offline API tests: the model calls are replaced by fakes, so this costs $0."""

import importlib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from docextract.extractor import ExtractionResult
from docextract.schemas import Invoice

GOOD = dict(
    document_type="invoice", vendor_name="Acme", vendor_address=None, vendor_tax_id=None, country="US",
    customer_name=None, invoice_number="7", invoice_date_as_printed="Nov 15, 2026", invoice_date="2026-11-15",
    due_date=None, currency="USD", line_items=[{"description": "A", "quantity": 1, "unit_price": 10, "amount": 10}],
    prices_include_tax=False, subtotal=10, discount=None, other_charges=None, tax_amount=1, total=11,
)
PASSWORD = "correct horse battery"


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("DOCEXTRACT_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("DOCEXTRACT_JWT_SECRET", "test-secret-" + "x" * 32)
    monkeypatch.setenv("DOCEXTRACT_DAILY_BUDGET_USD", "1")
    import docextract.api as module
    module = importlib.reload(module)  # pick up the env vars above
    calls = {"extract": 0, "correct": 0}

    def fake_classify(path, client=None):
        return "invoice", 0.0001

    def fake_extract(path, doc_type, client=None):
        calls["extract"] += 1
        content = Path(path).read_bytes()
        data = dict(GOOD, total=99) if b"bad" in content else GOOD
        if b"evil" in content:
            data = dict(data, vendor_name="=HYPERLINK(\"http://x\")")
        inv = Invoice(**data)
        from docextract.validation import check_invoice
        cost = 2.0 if b"pricey" in content else 0.03
        return ExtractionResult(doc_type, inv, check_invoice(inv), cost_usd=cost, model="fake", request_id="req_1")

    def fake_correct(path, doc_type, previous, warnings, client=None):
        calls["correct"] += 1
        return ExtractionResult(doc_type, Invoice(**GOOD), [], cost_usd=0.03, model="fake", request_id="req_2")

    monkeypatch.setattr(module, "classify", fake_classify)
    monkeypatch.setattr(module, "extract", fake_extract)
    monkeypatch.setattr(module, "correct", fake_correct)
    for email, role in [("admin@x.com", "admin"), ("rev@x.com", "reviewer"), ("view@x.com", "viewer")]:
        module.store.create_user(email, module.auth.hash_password(PASSWORD), role)
    return module, calls


def client_as(module, email: str) -> TestClient:
    c = TestClient(module.app)
    token = c.post("/auth/login", data={"username": email, "password": PASSWORD}).json()["access_token"]
    c.headers["Authorization"] = f"Bearer {token}"
    return c


@pytest.fixture
def api(env):
    module, calls = env
    return client_as(module, "rev@x.com"), calls


def upload(client, content=b"%PDF-1.4 fake", name="a.pdf"):
    return client.post("/documents", files={"file": (name, content, "application/pdf")})


# ---------------------------------------------------------------- pipeline


def test_upload_classifies_extracts_and_auto_approves(api):
    client, _ = api
    r = upload(client)
    assert r.status_code == 202
    doc = client.get(f"/documents/{r.json()['id']}").json()  # TestClient runs background tasks before returning
    assert doc["status"] == "auto_approved"
    assert doc["doc_type"] == "invoice"
    assert doc["data"]["total"] == 11
    assert doc["request_id"] == "req_1"
    assert doc["uploaded_by"] == "rev@x.com"


def test_same_file_twice_is_not_billed_twice(api):
    client, calls = api
    first, second = upload(client), upload(client)
    assert second.json() == {"id": first.json()["id"], "status": "auto_approved", "duplicate": True}
    assert calls["extract"] == 1


def test_flagged_document_is_self_corrected(api):
    client, calls = api
    doc_id = upload(client, content=b"%PDF-1.4 bad").json()["id"]
    doc = client.get(f"/documents/{doc_id}").json()
    assert calls["correct"] == 1
    assert doc["status"] == "auto_approved" and doc["data"]["total"] == 11
    assert abs(doc["cost_usd"] - 0.0601) < 1e-9  # classify + extract + correct


def test_review_keeps_model_output_and_exports(api):
    client, _ = api
    doc_id = upload(client).json()["id"]
    r = client.post(f"/documents/{doc_id}/review", json={"data": dict(GOOD, invoice_number="7-A")})
    assert r.json()["status"] == "approved"
    assert r.json()["data"]["invoice_number"] == "7"  # original kept for later eval
    assert r.json()["reviewed_by"] == "rev@x.com"
    csv_text = client.get("/export.csv").text
    assert "7-A" in csv_text and "invoice_number" in csv_text.splitlines()[0]


def test_review_rejects_invalid_data(api):
    client, _ = api
    doc_id = upload(client).json()["id"]
    assert client.post(f"/documents/{doc_id}/review", json={"data": {"total": "abc"}}).status_code == 422


def test_unsupported_file_type_is_rejected(api):
    client, _ = api
    r = client.post("/documents", files={"file": ("a.txt", b"hi", "text/plain")})
    assert r.status_code == 415


def test_csv_export_neutralises_formulas(api):
    client, _ = api
    upload(client, content=b"%PDF-1.4 evil")
    csv_text = client.get("/export.csv").text
    assert "'=HYPERLINK" in csv_text


def test_daily_budget_stops_new_uploads(api):
    client, _ = api
    upload(client, content=b"%PDF-1.4 pricey")  # $2 spent, budget is $1
    r = upload(client, content=b"%PDF-1.4 another")
    assert r.status_code == 429


# -------------------------------------------------------------------- auth


def test_everything_except_health_and_login_needs_auth(env):
    module, _ = env
    c = TestClient(module.app)
    assert c.get("/health").status_code == 200
    for method, path in [("get", "/documents"), ("post", "/documents"), ("get", "/export.csv"),
                         ("get", "/users"), ("get", "/audit"), ("get", "/auth/me")]:
        assert getattr(c, method)(path).status_code == 401, path


def test_wrong_password_and_unknown_email_look_the_same(env):
    module, _ = env
    c = TestClient(module.app)
    wrong = c.post("/auth/login", data={"username": "rev@x.com", "password": "nope"})
    unknown = c.post("/auth/login", data={"username": "ghost@x.com", "password": "nope"})
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json() == unknown.json()


def test_account_locks_after_five_wrong_passwords(env):
    module, _ = env
    c = TestClient(module.app)
    for _ in range(5):
        c.post("/auth/login", data={"username": "rev@x.com", "password": "wrong password!"})
    r = c.post("/auth/login", data={"username": "rev@x.com", "password": PASSWORD})
    assert r.status_code == 401  # right password, but locked
    assert any(a["action"] == "login_failed" and a["detail"] == "locked" for a in module.store.list_audit())


def test_tampered_token_is_rejected(env):
    module, _ = env
    c = client_as(module, "rev@x.com")
    c.headers["Authorization"] = c.headers["Authorization"][:-3] + "abc"
    assert c.get("/auth/me").status_code == 401


def test_viewer_can_read_but_not_upload_or_approve(env):
    module, _ = env
    reviewer, viewer = client_as(module, "rev@x.com"), client_as(module, "view@x.com")
    doc_id = upload(reviewer).json()["id"]
    assert viewer.get(f"/documents/{doc_id}").status_code == 200
    assert upload(viewer, content=b"%PDF other").status_code == 403
    assert viewer.post(f"/documents/{doc_id}/review", json={"data": GOOD}).status_code == 403


def test_only_admin_manages_users(env):
    module, _ = env
    reviewer, admin = client_as(module, "rev@x.com"), client_as(module, "admin@x.com")
    new = {"email": "new@x.com", "password": PASSWORD, "role": "viewer"}
    assert reviewer.post("/users", json=new).status_code == 403
    assert admin.post("/users", json=new).status_code == 201
    assert admin.post("/users", json=dict(new, email="short@x.com", password="short")).status_code == 422
    assert any(a["action"] == "user_created" for a in admin.get("/audit").json())


def test_disabled_user_loses_access_immediately(env):
    module, _ = env
    reviewer, admin = client_as(module, "rev@x.com"), client_as(module, "admin@x.com")
    user_id = module.store.get_user(email="rev@x.com")["id"]
    assert admin.patch(f"/users/{user_id}", json={"active": False}).status_code == 200
    assert reviewer.get("/documents").status_code == 401  # token still valid, user is not


def test_admin_cannot_demote_self(env):
    module, _ = env
    admin = client_as(module, "admin@x.com")
    admin_id = module.store.get_user(email="admin@x.com")["id"]
    assert admin.patch(f"/users/{admin_id}", json={"role": "viewer"}).status_code == 400


def test_api_key_lifecycle(env):
    module, _ = env
    admin = client_as(module, "admin@x.com")
    created = admin.post("/api-keys", json={"name": "n8n", "role": "reviewer"}).json()
    machine = TestClient(module.app, headers={"X-API-Key": created["key"]})
    doc_id = upload(machine).json()["id"]
    assert machine.get(f"/documents/{doc_id}").json()["uploaded_by"] == "key:n8n"
    assert machine.get("/users").status_code == 403  # reviewer key, not admin
    assert all("key" not in k and "key_hash" not in k for k in admin.get("/api-keys").json())
    admin.delete(f"/api-keys/{created['id']}")
    assert machine.get("/documents").status_code == 401
