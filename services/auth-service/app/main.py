from __future__ import annotations

import uuid
from contextlib import asynccontextmanager
from typing import Literal

import httpx
from fastapi import Body, Depends, FastAPI, Query, Request, Response, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from redline_core.internal import (
    HEADER_INTERNAL_SECRET,
    HEADER_USER_ID,
    HEADER_USER_NAME,
    HEADER_USER_ROLE,
    make_internal_secret_dependency,
)
from redline_core.logging import configure_logging
from redline_core.schemas import AuditRow, LoginIn, SignupIn, UserOut

from . import security
from .config import settings
from .db import AuditLog, SessionLocal, User, init_db, record_audit

logger = configure_logging("auth-service", settings.log_level)
VERSION = "2.0.0"


@asynccontextmanager
async def lifespan(_: FastAPI):
    security.resolve_secret_key()
    init_db()
    logger.info("auth-service started")
    yield


app = FastAPI(title="Redline Auth Service", version=VERSION, lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

Admin = Depends(security.admin_user)
InternalAuth = Depends(make_internal_secret_dependency(settings.internal_secret))


def _user_out(u: User) -> UserOut:
    return UserOut(
        id=u.id,
        username=u.display_name,
        email=u.email,
        role=u.role,
        created_at=u.created_at.isoformat(),
    )


def _fetch_job_counts() -> dict[str, int]:
    if not settings.comparison_service_url:
        return {}
    try:
        r = httpx.get(
            f"{settings.comparison_service_url.rstrip('/')}/internal/jobs/counts",
            headers={HEADER_INTERNAL_SECRET: settings.internal_secret},
            timeout=2.0,
        )
        if r.status_code == 200:
            data = r.json().get("counts", {})
            return {str(k): int(v) for k, v in data.items()}
    except Exception as exc:  # noqa: BLE001
        logger.warning("Failed to fetch job counts from comparison-service: %s", exc)
    return {}


# ==============================================================================
# Health
# ==============================================================================
@app.get("/health")
def health():
    return {"status": "ok", "service": "auth-service", "version": VERSION}


# ==============================================================================
# Public / User / Admin API
# ==============================================================================
@app.post("/api/auth/signup", response_model=UserOut, status_code=201)
def signup(body: SignupIn, request: Request, response: Response):
    with SessionLocal() as db:
        first = db.query(User).count() == 0
        if not first and not settings.allow_signup:
            raise HTTPException(403, "Sign-up is switched off. Ask an administrator for an account")
        name = body.username.strip()
        if not security.USERNAME_RE.match(name):
            raise HTTPException(422, "Username: 3 to 32 letters, numbers, dot, dash or underscore")
        if db.query(User).filter(User.username == name.lower()).first():
            raise HTTPException(409, "That username is already taken")
        user = User(
            id=str(uuid.uuid4()),
            username=name.lower(),
            display_name=name,
            email=(body.email or "").strip() or None,
            password_hash=security.hash_password(body.password),
            role="admin" if first else "user",
        )
        db.add(user)
        db.commit()
        db.refresh(user)
    security.set_session(response, request, user)
    record_audit(user.id, user.display_name, "signup", detail="first account (admin)" if first else None)
    return _user_out(user)


@app.post("/api/auth/login", response_model=UserOut)
def login(body: LoginIn, request: Request, response: Response):
    key = f"{security.client_ip(request)}|{body.username.lower()}"
    security.throttle(key)
    with SessionLocal() as db:
        user = db.query(User).filter(User.username == body.username.strip().lower()).first()
    if user is None or not security.verify_password(body.password, user.password_hash):
        security.record_failure(key)
        raise HTTPException(401, "Wrong username or password")
    security.clear_failures(key)
    security.set_session(response, request, user)
    record_audit(user.id, user.display_name, "login")
    return _user_out(user)


@app.post("/api/auth/logout", status_code=204)
def logout(request: Request, response: Response, user: User | None = Depends(security.optional_user)):
    security.clear_session(response, request)
    if user:
        record_audit(user.id, user.display_name, "logout")


@app.get("/api/auth/me", response_model=UserOut)
def me(user: User = Depends(security.current_user)):
    return _user_out(user)


@app.get("/api/admin/users")
def admin_users(_: User = Admin):
    with SessionLocal() as db:
        users = db.query(User).order_by(User.created_at.asc()).all()
    counts = _fetch_job_counts()
    return [{**_user_out(u).model_dump(), "comparisons": counts.get(u.id, 0)} for u in users]


@app.post("/api/admin/users/{user_id}/role", response_model=UserOut)
def admin_set_role(user_id: str, role: Literal["admin", "user"] = Body(..., embed=True), me_: User = Admin):
    with SessionLocal() as db:
        u = db.get(User, user_id)
        if u is None:
            raise HTTPException(404, "User not found")
        if u.id == me_.id and role != "admin":
            raise HTTPException(400, "You cannot remove your own admin role")
        u.role = role
        db.commit()
        db.refresh(u)
    record_audit(me_.id, me_.display_name, "role", u.display_name, role)
    return _user_out(u)


@app.get("/api/admin/audit", response_model=list[AuditRow])
def admin_audit(limit: int = 200, _: User = Admin):
    with SessionLocal() as db:
        rows = db.query(AuditLog).order_by(AuditLog.id.desc()).limit(min(max(limit, 1), 1000)).all()
    return [
        AuditRow(
            id=r.id,
            at=r.at.isoformat(),
            user=r.username or "(anonymous)",
            action=r.action,
            target=r.target,
            detail=r.detail,
        )
        for r in rows
    ]


# ==============================================================================
# Internal Endpoints (never exposed via gateway)
# ==============================================================================
class AuditEventIn(BaseModel):
    user_id: str | None = None
    username: str = ""
    action: str
    target: str | None = None
    detail: str | None = None


class UserLookupIn(BaseModel):
    ids: list[str] = []


@app.get("/internal/verify", dependencies=[InternalAuth])
def internal_verify(
    request: Request,
    response: Response,
    allow_anonymous_get: int = Query(default=0),
):
    user = security.resolve_user_from_token(request)
    if user is None:
        orig_method = (request.headers.get("x-original-method") or "").upper()
        if allow_anonymous_get == 1 and orig_method == "GET":
            response.headers[HEADER_USER_ID] = ""
            response.headers[HEADER_USER_NAME] = ""
            response.headers[HEADER_USER_ROLE] = ""
            return {"authenticated": False}
        raise HTTPException(401, "Please sign in")

    response.headers[HEADER_USER_ID] = user.id
    response.headers[HEADER_USER_NAME] = user.display_name
    response.headers[HEADER_USER_ROLE] = user.role
    return {"authenticated": True, "id": user.id, "username": user.display_name, "role": user.role}


@app.post("/internal/audit", status_code=204, dependencies=[InternalAuth])
def internal_audit(event: AuditEventIn):
    record_audit(event.user_id, event.username, event.action, event.target, event.detail)


@app.post("/internal/users/lookup", dependencies=[InternalAuth])
def internal_users_lookup(body: UserLookupIn):
    ids = {i for i in body.ids if i}
    if not ids:
        return {"users": {}}
    with SessionLocal() as db:
        rows = db.query(User).filter(User.id.in_(ids)).all()
    return {"users": {u.id: u.display_name for u in rows}}
