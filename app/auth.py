"""Team authentication: scrypt password hashes + opaque server-side sessions.

* Passwords: hashlib.scrypt (n=2**14, r=8, p=1) with a per-user random salt.
* Sessions: a random 256-bit token in an HttpOnly, SameSite=Lax cookie; only its SHA-256
  is stored, so a leaked database can't be replayed as a login.
* CSRF: state-changing team endpoints require the `X-Requested-With: ClinicPulse` header,
  which a cross-site form can't send (and SameSite=Lax blocks the cookie anyway).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException, Request

COOKIE = "cp_session"
SESSION_DAYS = 14
_N, _R, _P = 2 ** 14, 8, 1


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, n=_N, r=_R, p=_P, dklen=32)
    return f"scrypt${_N}${_R}${_P}${base64.b64encode(salt).decode()}${base64.b64encode(dk).decode()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _, n, r, p, salt, dk = stored.split("$")
        got = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt), n=int(n), r=int(r), p=int(p),
                             dklen=len(base64.b64decode(dk)))
        return hmac.compare_digest(got, base64.b64decode(dk))
    except (ValueError, TypeError):
        return False


# A real hash to compare against when the email doesn't exist, so timing doesn't leak which emails are valid.
_DUMMY_HASH = hash_password(secrets.token_urlsafe(16))


def check_login(store, email: str, password: str) -> dict | None:
    user = store.get_user_by_email(email)
    ok = verify_password(password, user["password_hash"] if user else _DUMMY_HASH)
    return user if (user and ok and user["active"]) else None


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def start_session(store, user_id: int) -> str:
    token = secrets.token_urlsafe(32)
    expires = (datetime.now(timezone.utc) + timedelta(days=SESSION_DAYS)).isoformat(timespec="seconds")
    store.create_session(token_hash(token), user_id, expires)
    return token


def set_cookie(response, token: str, secure: bool) -> None:
    response.set_cookie(COOKIE, token, max_age=SESSION_DAYS * 86400, httponly=True,
                        samesite="lax", secure=secure, path="/")


def public_user(u: dict) -> dict:
    return {k: u[k] for k in ("id", "email", "name", "role", "active", "created_at", "last_login_at") if k in u}


def current_user(request: Request) -> dict:
    token = request.cookies.get(COOKIE)
    user = request.app.state.store.session_user(token_hash(token)) if token else None
    if not user:
        raise HTTPException(401, "Please sign in.")
    if request.method not in ("GET", "HEAD", "OPTIONS") and request.headers.get("x-requested-with") != "ClinicPulse":
        raise HTTPException(403, "Missing CSRF header.")
    return user


def require_admin(request: Request) -> dict:
    user = current_user(request)
    if user["role"] not in ("owner", "admin"):
        raise HTTPException(403, "Only admins can do that.")
    return user
