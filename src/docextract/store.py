"""SQLite storage for uploaded documents and their extraction results.

One table, one row per document. Status moves forward only:

    queued -> processing -> needs_review -> approved
                         -> auto_approved
                         -> failed

SQLite is enough for one server and a few thousand documents a day.
P2 moves to Postgres (same columns) when several servers share one database.
"""

from __future__ import annotations  # lets annotations say list[...] inside a class that has a .list() method

import json
import sqlite3
import uuid
from datetime import UTC, datetime
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
    id            TEXT PRIMARY KEY,
    filename      TEXT NOT NULL,
    file_path     TEXT NOT NULL,
    sha256        TEXT NOT NULL,
    doc_type      TEXT,
    status        TEXT NOT NULL,
    data          TEXT,            -- JSON from the model (never edited)
    reviewed_data TEXT,            -- JSON after a human corrected it
    warnings      TEXT,            -- JSON list of validator warnings
    error         TEXT,
    model         TEXT,
    request_id    TEXT,
    cost_usd      REAL DEFAULT 0,
    uploaded_by   TEXT,            -- user email or "key:<name>"
    reviewed_by   TEXT,
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_documents_status ON documents(status);
CREATE INDEX IF NOT EXISTS idx_documents_sha ON documents(sha256);
CREATE INDEX IF NOT EXISTS idx_documents_created ON documents(created_at);

-- People who log in to the review screen.
CREATE TABLE IF NOT EXISTS users (
    id             TEXT PRIMARY KEY,
    email          TEXT NOT NULL UNIQUE COLLATE NOCASE,
    name           TEXT,
    password_hash  TEXT NOT NULL,   -- Argon2id, never the password itself
    role           TEXT NOT NULL,   -- viewer | reviewer | admin
    active         INTEGER NOT NULL DEFAULT 1,
    failed_logins  INTEGER NOT NULL DEFAULT 0,
    locked_until   TEXT,
    created_at     TEXT NOT NULL
);

-- Machine access (n8n, Zapier, the client's own app). Only a hash is stored:
-- the key is shown once at creation, like a GitHub token.
CREATE TABLE IF NOT EXISTS api_keys (
    id          TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    prefix      TEXT NOT NULL,      -- first characters, to recognise a key in lists and logs
    key_hash    TEXT NOT NULL UNIQUE,
    role        TEXT NOT NULL,
    created_by  TEXT,
    revoked     INTEGER NOT NULL DEFAULT 0,
    last_used   TEXT,
    created_at  TEXT NOT NULL
);

-- Who did what, for the client's auditors. Append-only.
CREATE TABLE IF NOT EXISTS audit_log (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    at      TEXT NOT NULL,
    actor   TEXT NOT NULL,
    action  TEXT NOT NULL,
    target  TEXT,
    detail  TEXT
);
"""

# Columns added after the first release: added to existing databases on start.
MIGRATIONS = [
    "ALTER TABLE documents ADD COLUMN uploaded_by TEXT",
    "ALTER TABLE documents ADD COLUMN reviewed_by TEXT",
]

JSON_COLUMNS = ("data", "reviewed_data", "warnings")


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class Store:
    def __init__(self, db_path: str | Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            for statement in MIGRATIONS:  # before SCHEMA: its indexes may use the new columns
                try:
                    db.execute(statement)
                except sqlite3.OperationalError:
                    pass  # new database (table not created yet) or column already there
            db.executescript(SCHEMA)

    def _connect(self) -> sqlite3.Connection:
        # A new connection per call: safe across the API's worker threads.
        db = sqlite3.connect(self.db_path, timeout=30)
        db.row_factory = sqlite3.Row
        return db

    def create(self, filename: str, file_path: str, sha256: str, doc_type: str | None,
               uploaded_by: str | None = None) -> str:
        doc_id = uuid.uuid4().hex[:12]
        with self._connect() as db:
            db.execute(
                "INSERT INTO documents (id, filename, file_path, sha256, doc_type, status, uploaded_by,"
                " created_at, updated_at) VALUES (?, ?, ?, ?, ?, 'queued', ?, ?, ?)",
                (doc_id, filename, file_path, sha256, doc_type, uploaded_by, _now(), _now()),
            )
        return doc_id

    def spent_since(self, since_iso: str) -> float:
        """API spend of documents created since a time: used for the daily budget cap."""
        with self._connect() as db:
            row = db.execute("SELECT COALESCE(SUM(cost_usd), 0) FROM documents WHERE created_at >= ?",
                             (since_iso,)).fetchone()
        return float(row[0])

    def find_by_sha(self, sha256: str) -> dict | None:
        """Idempotency: the same file uploaded twice returns the first job, not a second bill."""
        with self._connect() as db:
            row = db.execute(
                "SELECT * FROM documents WHERE sha256 = ? AND status != 'failed' ORDER BY created_at LIMIT 1",
                (sha256,),
            ).fetchone()
        return self._decode(row)

    def update(self, doc_id: str, **fields) -> None:
        for key in JSON_COLUMNS:
            if key in fields and fields[key] is not None:
                fields[key] = json.dumps(fields[key], ensure_ascii=False)
        fields["updated_at"] = _now()
        cols = ", ".join(f"{k} = ?" for k in fields)
        with self._connect() as db:
            db.execute(f"UPDATE documents SET {cols} WHERE id = ?", (*fields.values(), doc_id))

    def get(self, doc_id: str) -> dict | None:
        with self._connect() as db:
            row = db.execute("SELECT * FROM documents WHERE id = ?", (doc_id,)).fetchone()
        return self._decode(row)

    def list(self, status: str | None = None, limit: int = 200) -> list[dict]:
        query, args = "SELECT * FROM documents", []
        if status:
            query, args = query + " WHERE status = ?", [status]
        with self._connect() as db:
            rows = db.execute(query + " ORDER BY created_at DESC LIMIT ?", (*args, limit)).fetchall()
        return [self._decode(r) for r in rows]

    @staticmethod
    def _decode(row: sqlite3.Row | None) -> dict | None:
        if row is None:
            return None
        doc = dict(row)
        for key in JSON_COLUMNS:
            if doc.get(key):
                doc[key] = json.loads(doc[key])
        return doc

    # ------------------------------------------------------------- users

    def create_user(self, email: str, password_hash: str, role: str, name: str | None = None) -> str:
        user_id = uuid.uuid4().hex[:12]
        with self._connect() as db:
            db.execute("INSERT INTO users (id, email, name, password_hash, role, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                       (user_id, email.strip().lower(), name, password_hash, role, _now()))
        return user_id

    def get_user(self, user_id: str | None = None, email: str | None = None) -> dict | None:
        key, value = ("id", user_id) if user_id else ("email", (email or "").strip().lower())
        with self._connect() as db:
            row = db.execute(f"SELECT * FROM users WHERE {key} = ?", (value,)).fetchone()
        return dict(row) if row else None

    def list_users(self) -> list[dict]:
        with self._connect() as db:
            rows = db.execute("SELECT id, email, name, role, active, locked_until, created_at FROM users"
                              " ORDER BY created_at").fetchall()
        return [dict(r) for r in rows]

    def update_user(self, user_id: str, **fields) -> None:
        cols = ", ".join(f"{k} = ?" for k in fields)
        with self._connect() as db:
            db.execute(f"UPDATE users SET {cols} WHERE id = ?", (*fields.values(), user_id))

    def count_users(self) -> int:
        with self._connect() as db:
            return db.execute("SELECT COUNT(*) FROM users").fetchone()[0]

    # ---------------------------------------------------------- api keys

    def create_api_key(self, name: str, prefix: str, key_hash: str, role: str, created_by: str) -> str:
        key_id = uuid.uuid4().hex[:12]
        with self._connect() as db:
            db.execute("INSERT INTO api_keys (id, name, prefix, key_hash, role, created_by, created_at)"
                       " VALUES (?, ?, ?, ?, ?, ?, ?)", (key_id, name, prefix, key_hash, role, created_by, _now()))
        return key_id

    def find_api_key(self, key_hash: str) -> dict | None:
        with self._connect() as db:
            row = db.execute("SELECT * FROM api_keys WHERE key_hash = ? AND revoked = 0", (key_hash,)).fetchone()
            if row:
                db.execute("UPDATE api_keys SET last_used = ? WHERE id = ?", (_now(), row["id"]))
        return dict(row) if row else None

    def list_api_keys(self) -> list[dict]:
        with self._connect() as db:
            rows = db.execute("SELECT id, name, prefix, role, created_by, revoked, last_used, created_at"
                              " FROM api_keys ORDER BY created_at").fetchall()
        return [dict(r) for r in rows]

    def revoke_api_key(self, key_id: str) -> bool:
        with self._connect() as db:
            return db.execute("UPDATE api_keys SET revoked = 1 WHERE id = ?", (key_id,)).rowcount == 1

    # ------------------------------------------------------------- audit

    def audit(self, actor: str, action: str, target: str | None = None, detail: str | None = None) -> None:
        with self._connect() as db:
            db.execute("INSERT INTO audit_log (at, actor, action, target, detail) VALUES (?, ?, ?, ?, ?)",
                       (_now(), actor, action, target, detail))

    def list_audit(self, limit: int = 200) -> list[dict]:
        with self._connect() as db:
            rows = db.execute("SELECT * FROM audit_log ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]
