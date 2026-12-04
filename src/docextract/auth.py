"""Authentication and roles for an internal, self-hosted system.

Two kinds of callers, one check (`require(role)`):

  People    log in with email + password  -> short-lived JWT (Authorization: Bearer ...)
  Machines  n8n, Zapier, the client's app -> API key        (X-API-Key: dex_...)

Roles, each one includes the rights of the one before it:

  viewer    read documents and exports
  reviewer  + upload, correct and approve documents
  admin     + manage users and API keys, read the audit log

Choices (from the FastAPI security docs and OWASP guidance):
  - Passwords: Argon2id via pwdlib, the hash FastAPI's docs recommend. Never stored or logged in clear.
  - API keys: 32 random bytes, stored as SHA-256. A fast hash is fine here because the key is
    random and long (nothing to brute-force), and it lets us look the key up by its hash.
  - JWT: HS256 signed with DOCEXTRACT_JWT_SECRET, 8 h expiry (one working day). Holds only the
    user id: role and "active" are re-read from the database on every request, so disabling a
    user or changing a role takes effect at once, not when the token expires.
  - Brute force: 5 wrong passwords lock the account for 15 minutes.
  - Same error and same work for "no such user" and "wrong password", so attackers cannot
    discover which emails exist.
"""

import hashlib
import logging
import os
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Annotated

import jwt
from fastapi import Depends, Header, HTTPException, status
from pwdlib import PasswordHash

from .store import Store

log = logging.getLogger("docextract.auth")

ROLES = ("viewer", "reviewer", "admin")
TOKEN_HOURS = 8
MAX_FAILED_LOGINS = 5
LOCK_MINUTES = 15
MIN_PASSWORD_LENGTH = 12
KEY_PREFIX = "dex_"

hasher = PasswordHash.recommended()  # Argon2id
_DUMMY_HASH = hasher.hash("timing-equaliser")  # verified when the email is unknown, so both paths cost the same


_EPHEMERAL_SECRET = secrets.token_urlsafe(48)
if not os.getenv("DOCEXTRACT_JWT_SECRET"):
    log.warning("DOCEXTRACT_JWT_SECRET is not set: using a random secret, sessions end on restart.")


def jwt_secret() -> str:
    secret = os.getenv("DOCEXTRACT_JWT_SECRET")
    if not secret:
        return _EPHEMERAL_SECRET  # works, but every restart logs everyone out: production must set it
    if len(secret) < 32:  # RFC 7518: an HS256 key must be at least 256 bits
        raise RuntimeError("DOCEXTRACT_JWT_SECRET must be at least 32 characters. "
                           "Generate one: python -c \"import secrets; print(secrets.token_urlsafe(48))\"")
    return secret


@dataclass(frozen=True)
class Principal:
    """Who is calling: a logged-in person or an API key."""
    id: str
    name: str  # email for people, "key:<name>" for API keys: written into documents and the audit log
    role: str
    kind: str  # "user" | "api_key"

    def can(self, role: str) -> bool:
        return ROLES.index(self.role) >= ROLES.index(role)


# ----------------------------------------------------------------- passwords


def check_password_policy(password: str) -> None:
    # Length beats complexity rules (NIST SP 800-63B): a long passphrase is easy to remember and hard to guess.
    if len(password) < MIN_PASSWORD_LENGTH:
        raise HTTPException(422, f"Password must be at least {MIN_PASSWORD_LENGTH} characters.")


def hash_password(password: str) -> str:
    check_password_policy(password)
    return hasher.hash(password)


def authenticate(store: Store, email: str, password: str) -> dict:
    """Return the user if email + password are right; raise 401 otherwise."""
    fail = HTTPException(status.HTTP_401_UNAUTHORIZED, "Wrong email or password, or the account is locked.",
                         headers={"WWW-Authenticate": "Bearer"})
    user = store.get_user(email=email)
    if user is None:
        hasher.verify(password, _DUMMY_HASH)
        raise fail
    now = datetime.now(UTC)
    if user["locked_until"] and datetime.fromisoformat(user["locked_until"]) > now:
        raise fail
    if not hasher.verify(password, user["password_hash"]) or not user["active"]:
        failed = user["failed_logins"] + 1
        locked = (now + timedelta(minutes=LOCK_MINUTES)).isoformat() if failed >= MAX_FAILED_LOGINS else None
        store.update_user(user["id"], failed_logins=0 if locked else failed, locked_until=locked)
        store.audit(user["email"], "login_failed", detail="locked" if locked else f"attempt {failed}")
        raise fail
    store.update_user(user["id"], failed_logins=0, locked_until=None)
    store.audit(user["email"], "login")
    return user


# -------------------------------------------------------------------- tokens


def create_token(user: dict) -> str:
    now = datetime.now(UTC)
    claims = {"sub": user["id"], "iat": now, "exp": now + timedelta(hours=TOKEN_HOURS)}
    return jwt.encode(claims, jwt_secret(), algorithm="HS256")


def new_api_key() -> tuple[str, str, str]:
    """Return (key shown once, prefix kept for display, hash stored)."""
    key = KEY_PREFIX + secrets.token_urlsafe(32)
    return key, key[:10], hash_api_key(key)


def hash_api_key(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


# -------------------------------------------------------------- dependencies


def get_principal_factory(get_store):
    """Build the FastAPI dependency that turns request headers into a Principal."""

    def get_principal(
        authorization: Annotated[str | None, Header()] = None,
        x_api_key: Annotated[str | None, Header()] = None,
    ) -> Principal:
        store: Store = get_store()
        unauthorized = HTTPException(status.HTTP_401_UNAUTHORIZED, "Log in, or send a valid X-API-Key header.",
                                     headers={"WWW-Authenticate": "Bearer"})
        if x_api_key:
            key = store.find_api_key(hash_api_key(x_api_key))
            if not key:
                raise unauthorized
            return Principal(key["id"], f"key:{key['name']}", key["role"], "api_key")

        if authorization and authorization.lower().startswith("bearer "):
            try:
                claims = jwt.decode(authorization[7:], jwt_secret(), algorithms=["HS256"])
            except jwt.PyJWTError:
                raise unauthorized from None
            user = store.get_user(user_id=claims.get("sub"))
            if not user or not user["active"]:
                raise unauthorized
            return Principal(user["id"], user["email"], user["role"], "user")

        raise unauthorized

    return get_principal


def require_factory(get_principal):
    def require(role: str):
        def check(principal: Annotated[Principal, Depends(get_principal)]) -> Principal:
            if not principal.can(role):
                raise HTTPException(status.HTTP_403_FORBIDDEN, f"This needs the '{role}' role.")
            return principal
        return check
    return require
