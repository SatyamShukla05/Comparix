"""Passwords, HMAC session tokens, HTTPS Secure cookie handling, and login throttling."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import time
from collections import defaultdict, deque
from pathlib import Path

from fastapi import Depends, HTTPException, Request, Response
from redline_core.internal import HEADER_USER_ID

from .config import settings
from .db import SessionLocal, User

COOKIE = "redline_session"
USERNAME_RE = re.compile(r"^[A-Za-z0-9_.-]{3,32}$")
_ITER = 200_000
_cached_secret: bytes | None = None


def reset_secret_cache() -> None:
    global _cached_secret
    _cached_secret = None


def resolve_secret_key() -> bytes:
    """Return configured SECRET_KEY or read/create the secret file.

    Hardening: refuse to start if a secret key cannot be obtained or created.
    """
    global _cached_secret
    if _cached_secret is not None:
        return _cached_secret

    if settings.secret_key:
        _cached_secret = settings.secret_key.encode()
        return _cached_secret

    f = Path(settings.secret_file)
    try:
        if f.exists():
            data = f.read_bytes()
            if not data:
                raise RuntimeError(f"Secret file {f} is empty")
            _cached_secret = data
            return data
        f.parent.mkdir(parents=True, exist_ok=True)
        key = secrets.token_bytes(32)
        f.write_bytes(key)
        _cached_secret = key
        return key
    except OSError as exc:
        raise RuntimeError(f"Cannot read or create secret key at {f}: {exc}") from exc


# ---- passwords ---------------------------------------------------------------
def hash_password(password: str) -> str:
    salt = os.urandom(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, _ITER)
    return f"pbkdf2${_ITER}${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _, it, salt, dk = stored.split("$")
        calc = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), int(it))
        return hmac.compare_digest(calc.hex(), dk)
    except Exception:  # noqa: BLE001
        return False


# ---- signed session tokens ---------------------------------------------------
def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def make_token(user_id: str) -> str:
    secret = resolve_secret_key()
    body = _b64(json.dumps({"uid": user_id, "exp": int(time.time()) + settings.session_days * 86400}).encode())
    sig = _b64(hmac.new(secret, body.encode(), hashlib.sha256).digest())
    return f"{body}.{sig}"


def read_token(token: str | None) -> str | None:
    try:
        secret = resolve_secret_key()
        body, sig = (token or "").split(".")
        expected = _b64(hmac.new(secret, body.encode(), hashlib.sha256).digest())
        if not hmac.compare_digest(expected, sig):
            return None
        data = json.loads(_unb64(body))
        return data["uid"] if data["exp"] > time.time() else None
    except Exception:  # noqa: BLE001
        return None


def is_https(request: Request) -> bool:
    proto = request.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower()
    return proto == "https" or request.url.scheme == "https"


def set_session(resp: Response, request: Request, user: User) -> None:
    resp.set_cookie(
        COOKIE,
        make_token(user.id),
        max_age=settings.session_days * 86400,
        httponly=True,
        samesite="lax",
        secure=is_https(request),
        path="/",
    )


def clear_session(resp: Response, request: Request) -> None:
    resp.delete_cookie(COOKIE, path="/", secure=is_https(request), httponly=True, samesite="lax")


# ---- dependencies ------------------------------------------------------------
def token_from_request(request: Request) -> str | None:
    auth = request.headers.get("authorization", "")
    return auth[7:] if auth.lower().startswith("bearer ") else request.cookies.get(COOKIE)


def resolve_user_from_token(request: Request) -> User | None:
    uid = read_token(token_from_request(request))
    if not uid:
        return None
    with SessionLocal() as db:
        return db.get(User, uid)


def optional_user(request: Request) -> User | None:
    # Prefer trusted gateway header if present; fall back to cookie/Bearer token for direct calls & logout.
    gw_uid = (request.headers.get(HEADER_USER_ID) or "").strip()
    if gw_uid:
        with SessionLocal() as db:
            return db.get(User, gw_uid)
    return resolve_user_from_token(request)


def current_user(user: User | None = Depends(optional_user)) -> User:
    if user is None:
        raise HTTPException(401, "Please sign in")
    return user


def admin_user(user: User = Depends(current_user)) -> User:
    if user.role != "admin":
        raise HTTPException(403, "Admins only")
    return user


# ---- brute-force guard -------------------------------------------------------
_fails: dict[str, deque] = defaultdict(deque)


def client_ip(request: Request) -> str:
    real_ip = (request.headers.get("x-real-ip") or "").strip()
    if real_ip:
        return real_ip
    xff = (request.headers.get("x-forwarded-for") or "").split(",")[0].strip()
    if xff:
        return xff
    return request.client.host if request.client else "?"


def throttle(key: str) -> None:
    q = _fails[key]
    now = time.time()
    while q and now - q[0] > 900:
        q.popleft()
    if len(q) >= 8:
        raise HTTPException(429, "Too many failed attempts. Try again in a few minutes.")


def record_failure(key: str) -> None:
    _fails[key].append(time.time())


def clear_failures(key: str) -> None:
    _fails.pop(key, None)
