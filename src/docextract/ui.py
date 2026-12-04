"""Review screen for people who are not engineers: log in, upload, see what was flagged, fix, approve.

    uv run streamlit run src/docextract/ui.py

Talks to the API only (DOCEXTRACT_API_URL), never to the database: the API
stays the single place where login, roles, rules and validation live. The UI
keeps the user's token in the browser session and sends it with every call.
"""

import io
import os

import httpx
import pandas as pd
import pypdfium2 as pdfium
import streamlit as st

API_URL = os.getenv("DOCEXTRACT_API_URL", "http://localhost:8000")
STATUS_LABEL = {
    "needs_review": "🟠 Needs review", "auto_approved": "🟢 Auto-approved", "approved": "✅ Approved",
    "processing": "⏳ Processing", "queued": "⏳ Queued", "failed": "🔴 Failed",
}
ROLES = ["viewer", "reviewer", "admin"]

st.set_page_config(page_title="Document review", layout="wide")


# -------------------------------------------------------------------- login


def login_screen() -> None:
    st.title("Document review")
    demo_email, demo_password = os.getenv("DOCEXTRACT_DEMO_EMAIL"), os.getenv("DOCEXTRACT_DEMO_PASSWORD")
    if demo_email and demo_password:  # set only on the public demo (render.yaml), never at a client
        st.info(f"**Public demo.** Log in as `{demo_email}` with password `{demo_password}`.  \n"
                "Three sample documents are already processed. Do not upload confidential documents: "
                "every visitor sees every upload, and all data is deleted when the server restarts. "
                "Uploads are limited to a small daily budget.")
    with st.form("login"):
        email = st.text_input("Email")
        password = st.text_input("Password", type="password")
        if st.form_submit_button("Log in", type="primary"):
            r = httpx.post(f"{API_URL}/auth/login", data={"username": email, "password": password}, timeout=30)
            if r.status_code == 200:
                st.session_state.token = r.json()["access_token"]
                st.session_state.user = r.json()["user"]
                st.rerun()
            st.error("Wrong email or password, or the account is locked. Ask your administrator for help.")
    st.caption("No account? Ask your administrator: accounts are created by them, there is no sign-up.")


if "token" not in st.session_state:
    login_screen()
    st.stop()

user = st.session_state.user
can_review = ROLES.index(user["role"]) >= ROLES.index("reviewer")
is_admin = user["role"] == "admin"


class Api:
    """httpx with the user's token; an expired or revoked session sends the user back to login."""

    def __init__(self):
        self.http = httpx.Client(base_url=API_URL, timeout=60,
                                 headers={"Authorization": f"Bearer {st.session_state.token}"})

    def __getattr__(self, method):
        def call(*args, **kwargs):
            r = getattr(self.http, method)(*args, **kwargs)
            if r.status_code == 401:
                st.session_state.clear()
                st.warning("Your session ended. Please log in again.")
                st.stop()
            return r
        return call


api = Api()


# ------------------------------------------------------------------ sidebar
with st.sidebar:
    st.write(f"**{user['name'] or user['email']}** · {user['role']}")
    pages = ["Review"] + (["Users & API keys", "Audit log"] if is_admin else [])
    page = st.radio("Page", pages, label_visibility="collapsed")
    col1, col2 = st.columns(2)
    if col1.button("Log out"):
        st.session_state.clear()
        st.rerun()
    if col2.button("Refresh"):
        st.rerun()
    with st.expander("Change password"):
        with st.form("pw", clear_on_submit=True):
            current = st.text_input("Current password", type="password")
            new = st.text_input("New password (12+ characters)", type="password")
            if st.form_submit_button("Change"):
                r = api.post("/auth/password", json={"current_password": current, "new_password": new})
                st.success("Password changed.") if r.status_code == 200 else st.error(r.json().get("detail"))


# -------------------------------------------------------------------- admin
if page == "Users & API keys":
    st.title("Users")
    st.dataframe(pd.DataFrame(api.get("/users").json()), hide_index=True, width="stretch")
    with st.form("new_user", clear_on_submit=True):
        st.subheader("Add a user")
        c1, c2, c3 = st.columns(3)
        email, name = c1.text_input("Email"), c2.text_input("Name")
        role = c3.selectbox("Role", ROLES, index=1, help="viewer: read · reviewer: upload and approve · admin: all")
        password = st.text_input("First password (12+ characters, ask them to change it)", type="password")
        if st.form_submit_button("Add user", type="primary"):
            r = api.post("/users", json={"email": email, "name": name or None, "role": role, "password": password})
            st.success(f"Added {email}.") if r.status_code == 201 else st.error(r.json().get("detail"))

    with st.form("edit_user"):
        st.subheader("Change a user")
        users = {u["email"]: u for u in api.get("/users").json()}
        target = st.selectbox("User", list(users))
        c1, c2 = st.columns(2)
        new_role = c1.selectbox("Role", ROLES, index=ROLES.index(users[target]["role"]) if target else 0)
        active = c2.checkbox("Active", value=bool(users[target]["active"]) if target else True)
        reset = st.text_input("Reset password (leave empty to keep)", type="password")
        if st.form_submit_button("Save") and target:
            body = {"role": new_role, "active": active, **({"password": reset} if reset else {})}
            r = api.patch(f"/users/{users[target]['id']}", json=body)
            st.success("Saved.") if r.status_code == 200 else st.error(r.json().get("detail"))

    st.title("API keys")
    st.caption("For machines: n8n, Zapier, the accounting system. Send as the X-API-Key header.")
    keys = api.get("/api-keys").json()
    st.dataframe(pd.DataFrame(keys), hide_index=True, width="stretch")
    with st.form("new_key", clear_on_submit=True):
        c1, c2 = st.columns(2)
        key_name = c1.text_input("Name (what uses it)", placeholder="n8n-gmail-flow")
        key_role = c2.selectbox("Role", ROLES, index=1)
        if st.form_submit_button("Create key", type="primary"):
            r = api.post("/api-keys", json={"name": key_name, "role": key_role})
            if r.status_code == 201:
                st.code(r.json()["key"])
                st.warning("Copy this key now. It is stored only as a hash and cannot be shown again.")
    active_keys = {f"{k['name']} ({k['prefix']}…)": k["id"] for k in keys if not k["revoked"]}
    if active_keys:
        c1, c2 = st.columns([3, 1])
        to_revoke = c1.selectbox("Revoke a key", list(active_keys))
        if c2.button("Revoke"):
            api.delete(f"/api-keys/{active_keys[to_revoke]}")
            st.rerun()
    st.stop()

if page == "Audit log":
    st.title("Audit log")
    st.caption("Who did what, newest first. Append-only.")
    st.dataframe(pd.DataFrame(api.get("/audit").json()), hide_index=True, width="stretch")
    st.stop()


# ------------------------------------------------------------------- review


def show_file(doc_id: str, filename: str) -> None:
    content = api.get(f"/documents/{doc_id}/file").content
    if filename.lower().endswith(".pdf"):
        pdf = pdfium.PdfDocument(content)
        for i in range(len(pdf)):
            st.image(pdf[i].render(scale=1.5).to_pil(), caption=f"Page {i + 1}", width="stretch")
    else:
        st.image(io.BytesIO(content), width="stretch")


with st.sidebar:
    st.divider()
    if can_review:
        st.header("Upload")
        files = st.file_uploader("PDF or image", type=["pdf", "png", "jpg", "jpeg", "webp"],
                                 accept_multiple_files=True)
        doc_type = st.selectbox("Document type", ["auto-detect", "invoice", "insurance_estimate", "purchase_order"])
        if st.button("Extract", disabled=not files, type="primary"):
            for f in files:
                form = {} if doc_type == "auto-detect" else {"doc_type": doc_type}
                r = api.post("/documents", files={"file": (f.name, f.getvalue(), f.type)}, data=form)
                body = r.json()
                st.write(f"{f.name}: " + ("already uploaded" if body.get("duplicate")
                                          else body.get("status") or body.get("detail", r.text)))
        st.divider()
    show = st.radio("Show", ["needs_review", "all"],
                    format_func=lambda s: "Needs review" if s == "needs_review" else "All")
    export_type = st.selectbox("Export", ["invoice", "insurance_estimate", "purchase_order"])
    st.download_button(f"Download approved {export_type} (CSV)", file_name=f"{export_type}.csv", mime="text/csv",
                       data=lambda: api.get("/export.csv", params={"doc_type": export_type}).content)

docs = api.get("/documents", params={} if show == "all" else {"status": show}).json()
st.title("Document review")
if not docs:
    st.info("Nothing to review." + (" Upload documents in the sidebar." if can_review else ""))
    st.stop()

table = pd.DataFrame([{
    "status": STATUS_LABEL.get(d["status"], d["status"]), "file": d["filename"], "type": d["doc_type"],
    "issues": len(d["warnings"] or []), "cost $": round(d["cost_usd"] or 0, 4),
    "uploaded by": d.get("uploaded_by"), "reviewed by": d.get("reviewed_by"), "id": d["id"],
} for d in docs])
st.dataframe(table, hide_index=True, width="stretch")

choice = st.selectbox("Open document", table["id"], format_func=lambda i: table.set_index("id").loc[i, "file"])
doc = api.get(f"/documents/{choice}").json()

left, right = st.columns([1, 1])
with left:
    show_file(doc["id"], doc["filename"])
with right:
    st.subheader(STATUS_LABEL.get(doc["status"], doc["status"]))
    if doc["error"]:
        st.error(doc["error"])
    for w in doc["warnings"] or []:
        st.warning(w)
    data = doc["reviewed_data"] or doc["data"]
    if data:
        header = {k: v for k, v in data.items() if k != "line_items"}
        edited_header = st.data_editor(
            pd.DataFrame({"field": list(header), "value": [None if v is None else str(v) for v in header.values()]}),
            hide_index=True, width="stretch", disabled=["field"] if can_review else True, key=f"h-{doc['id']}",
        )
        st.caption("Line items")
        lines = st.data_editor(pd.DataFrame(data.get("line_items") or []), num_rows="dynamic" if can_review else "fixed",
                               disabled=not can_review, width="stretch", key=f"l-{doc['id']}")
        if can_review and st.button("Approve", type="primary"):
            # Empty cells come back as NaN or "": both mean "not printed" (null).
            new = {row.field: (None if pd.isna(row.value) or row.value in ("", "None") else row.value)
                   for row in edited_header.itertuples()}
            for k, v in new.items():  # values came back as text: restore numbers / booleans
                original = header.get(k)
                if v is not None and isinstance(original, bool):
                    new[k] = v.lower() == "true"
                elif v is not None and isinstance(original, (int, float)):
                    new[k] = float(v)
            new["line_items"] = [{k: (None if pd.isna(v) else v) for k, v in row.items()}
                                 for row in lines.to_dict("records")]
            r = api.post(f"/documents/{doc['id']}/review", json={"data": new})
            if r.status_code == 200:
                st.success("Approved." + (" Note: the checks still see issues." if r.json()["warnings"] else ""))
            else:
                st.error(r.text)
        with st.expander("Raw model output (JSON)"):
            st.json(doc["data"])
