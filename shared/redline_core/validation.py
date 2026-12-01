"""Shared PDF upload validation helpers."""
from __future__ import annotations

import os
import tempfile

from fastapi import HTTPException

from .engine.preflight import inspect_pdf


def vet_pdf(
    data: bytes,
    label: str,
    filename: str = "",
    max_upload_mb: int = 30,
    max_pages: int = 100,
) -> dict:
    """Size, header, corruption, password and page-limit checks.

    Returns the preflight report; raises HTTPException on any blocker.
    """
    if len(data) > max_upload_mb * 1024 * 1024:
        raise HTTPException(413, f"{label} is larger than the {max_upload_mb} MB limit")
    if data.lstrip()[:5] != b"%PDF-":
        raise HTTPException(400, f"{label} is not a valid PDF")
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "f.pdf")
        with open(path, "wb") as f:
            f.write(data)
        info = inspect_pdf(path, filename or label, max_pages)
    if info["status"] in ("corrupted", "blocked"):
        code = 413 if "over the limit" in info["problems"][0] else 422
        raise HTTPException(code, f"{label}: {info['problems'][0]}")
    return info
