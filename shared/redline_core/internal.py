"""Gateway user context and internal service-to-service secret verification."""
from __future__ import annotations

import hmac
from dataclasses import dataclass

from fastapi import Header, HTTPException, Request

HEADER_USER_ID = "X-User-Id"
HEADER_USER_NAME = "X-User-Name"
HEADER_USER_ROLE = "X-User-Role"
HEADER_INTERNAL_SECRET = "X-Internal-Secret"


@dataclass(frozen=True)
class GatewayUser:
    id: str
    display_name: str
    role: str  # "admin" | "user"


def optional_gateway_user(request: Request) -> GatewayUser | None:
    uid = (request.headers.get(HEADER_USER_ID) or "").strip()
    if not uid:
        return None
    name = (request.headers.get(HEADER_USER_NAME) or "").strip()
    role = (request.headers.get(HEADER_USER_ROLE) or "user").strip().lower()
    if role not in ("admin", "user"):
        role = "user"
    return GatewayUser(id=uid, display_name=name or uid, role=role)


def require_gateway_user(request: Request) -> GatewayUser:
    user = optional_gateway_user(request)
    if user is None:
        raise HTTPException(401, "Please sign in")
    return user


def require_admin_user(request: Request) -> GatewayUser:
    user = require_gateway_user(request)
    if user.role != "admin":
        raise HTTPException(403, "Admins only")
    return user


def make_internal_secret_dependency(expected_secret: str):
    if not expected_secret:
        raise RuntimeError("INTERNAL_SECRET must be configured and non-empty")

    def _verify(x_internal_secret: str | None = Header(default=None, alias=HEADER_INTERNAL_SECRET)) -> None:
        if not x_internal_secret or not hmac.compare_digest(x_internal_secret, expected_secret):
            raise HTTPException(403, "Forbidden")

    return _verify
