"""Best-effort internal audit event emitter. Failures must never break a user request."""
from __future__ import annotations

import logging

import httpx

from .internal import HEADER_INTERNAL_SECRET, GatewayUser

logger = logging.getLogger(__name__)


def emit_audit(
    auth_service_url: str,
    internal_secret: str,
    user: GatewayUser | None,
    action: str,
    target: str | None = None,
    detail: str | None = None,
    timeout: float = 2.0,
) -> None:
    if not auth_service_url:
        return
    payload = {
        "user_id": user.id if user else None,
        "username": user.display_name if user else "",
        "action": action,
        "target": target[:255] if target else None,
        "detail": detail,
    }
    try:
        httpx.post(
            f"{auth_service_url.rstrip('/')}/internal/audit",
            json=payload,
            headers={HEADER_INTERNAL_SECRET: internal_secret},
            timeout=timeout,
        )
    except Exception as exc:  # noqa: BLE001 - auditing must never break the request
        logger.debug("Audit event delivery failed: %s", exc)
