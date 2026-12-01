from __future__ import annotations

import asyncio
import os
import re
import tempfile
import uuid
from contextlib import asynccontextmanager
from typing import Literal
from urllib.parse import quote

from fastapi import Depends, FastAPI, File, Form, HTTPException, Query, Response, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from redline_core.audit_client import emit_audit
from redline_core.engine.pages import auto_match, fingerprints
from redline_core.engine.preflight import compare_pair, ocr_available
from redline_core.engine.scan import images_to_pdf
from redline_core.internal import GatewayUser, make_internal_secret_dependency, require_gateway_user
from redline_core.logging import configure_logging
from redline_core.remote import fetch_drive_pdf
from redline_core.schemas import ReferenceOut
from redline_core.storage import make_storage
from redline_core.validation import vet_pdf

from .config import settings
from .db import Reference, SessionLocal, init_db

LIBRARY = "library"
ID_RE = re.compile(r"^[0-9a-f-]{36}$")
VERSION = "2.0.0"

logger = configure_logging("document-service", settings.log_level)
storage = make_storage(
    storage_dir=settings.storage_dir,
    s3_bucket=settings.s3_bucket,
    s3_endpoint=settings.s3_endpoint,
    s3_region=settings.s3_region,
    s3_access_key=settings.s3_access_key,
    s3_secret_key=settings.s3_secret_key,
)


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    logger.info("document-service started")
    yield


app = FastAPI(title="Redline Document Service", version=VERSION, lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

InternalAuth = Depends(make_internal_secret_dependency(settings.internal_secret))


def _ref_out(r: Reference) -> ReferenceOut:
    return ReferenceOut(id=r.id, name=r.name, size=r.size, created_at=r.created_at.isoformat())


def _visible_refs(q, user_id: str | None, user_role: str):
    return q if user_role == "admin" else q.filter(Reference.owner_id == user_id)


async def _vet_async(data: bytes, label: str, filename: str = "") -> dict:
    return await asyncio.to_thread(vet_pdf, data, label, filename, settings.max_upload_mb, settings.max_pages)


async def _upload(f: UploadFile | None, url: str | None, label: str) -> tuple[bytes, str, dict] | None:
    if f is not None and f.filename:
        data = await f.read()
        info = await _vet_async(data, label, f.filename)
        return data, f.filename, info
    if url and url.strip():
        try:
            data, name = await asyncio.to_thread(fetch_drive_pdf, url, settings.max_upload_mb)
        except ValueError as e:
            raise HTTPException(422, f"{label}: {e}") from e
        info = await _vet_async(data, label, name)
        return data, name, info
    return None


async def _resolve_reference(
    reference: UploadFile | None,
    reference_id: str | None,
    reference_url: str | None,
    user: GatewayUser,
) -> tuple[bytes, str, dict]:
    got = await _upload(reference, reference_url, "Reference")
    if got:
        return got
    if reference_id:
        if not ID_RE.match(reference_id):
            raise HTTPException(400, "Invalid reference_id")
        with SessionLocal() as db:
            ref = db.get(Reference, reference_id)
        if ref is None or (user.role != "admin" and ref.owner_id not in (user.id, None)):
            raise HTTPException(404, "Saved reference not found")
        data = await asyncio.to_thread(storage.get_bytes, LIBRARY, f"{ref.id}.pdf")
        info = await _vet_async(data, "Reference", ref.name)
        return data, ref.name, info
    raise HTTPException(422, "Provide a reference PDF (upload it, paste a Drive link, or pick one from the library)")


def _compute_auto_preview(ref_bytes: bytes, test_bytes: bytes) -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        a, b = os.path.join(tmp, "a.pdf"), os.path.join(tmp, "b.pdf")
        with open(a, "wb") as fa:
            fa.write(ref_bytes)
        with open(b, "wb") as fb:
            fb.write(test_bytes)
        pairs, um_r, um_t = auto_match(fingerprints(a), fingerprints(b))
    return {
        "pairs": [{"ref_page": p[0], "test_page": p[1], "similarity": p[2]} for p in pairs],
        "unmatched_ref": um_r,
        "unmatched_test": um_t,
    }


# ==============================================================================
# Health & Limits
# ==============================================================================
@app.get("/health")
def health():
    return {"status": "ok", "service": "document-service", "version": VERSION}


@app.get("/api/limits")
def limits():
    return {
        "max_upload_mb": settings.max_upload_mb,
        "max_pages": settings.max_pages,
        "max_batch": settings.max_batch,
        "ocr_available": ocr_available(),
        "signup_enabled": settings.allow_signup,
        "version": VERSION,
    }


# ==============================================================================
# Reference Library
# ==============================================================================
@app.get("/api/references", response_model=list[ReferenceOut])
def list_references(user: GatewayUser = Depends(require_gateway_user)):
    with SessionLocal() as db:
        rows = _visible_refs(db.query(Reference), user.id, user.role).order_by(Reference.created_at.desc()).all()
    return [_ref_out(r) for r in rows]


@app.post("/api/references", response_model=ReferenceOut, status_code=201)
async def save_reference(
    file: UploadFile = File(...),
    name: str | None = Form(None),
    user: GatewayUser = Depends(require_gateway_user),
):
    data = await file.read()
    await _vet_async(data, "Reference", file.filename or "")
    ref = Reference(
        id=str(uuid.uuid4()),
        name=(name or file.filename or "reference.pdf")[:255],
        size=len(data),
        owner_id=user.id,
    )
    await asyncio.to_thread(storage.put_bytes, LIBRARY, f"{ref.id}.pdf", data)
    with SessionLocal() as db:
        db.add(ref)
        db.commit()
        db.refresh(ref)
    return _ref_out(ref)


@app.get("/api/references/{ref_id}/file")
def reference_file(ref_id: str, user: GatewayUser = Depends(require_gateway_user)):
    if not ID_RE.match(ref_id):
        raise HTTPException(400, "Invalid id")
    with SessionLocal() as db:
        ref = _visible_refs(db.query(Reference).filter(Reference.id == ref_id), user.id, user.role).first()
    resp = storage.response(LIBRARY, f"{ref_id}.pdf") if ref else None
    if resp is None:
        raise HTTPException(404, "File not found")
    return resp


@app.delete("/api/references/{ref_id}", status_code=204)
def delete_reference(ref_id: str, user: GatewayUser = Depends(require_gateway_user)):
    if not ID_RE.match(ref_id):
        raise HTTPException(400, "Invalid id")
    with SessionLocal() as db:
        ref = _visible_refs(db.query(Reference).filter(Reference.id == ref_id), user.id, user.role).first()
        if not ref:
            raise HTTPException(404, "Reference not found")
        db.delete(ref)
        db.commit()
    try:
        storage.delete(LIBRARY, f"{ref_id}.pdf")
    except Exception:  # noqa: BLE001
        pass


# ==============================================================================
# Precheck & Scan-to-PDF
# ==============================================================================
@app.post("/api/precheck")
async def precheck(
    reference: UploadFile | None = File(None),
    candidate: UploadFile | None = File(None),
    reference_id: str | None = Form(None),
    reference_url: str | None = Form(None),
    candidate_url: str | None = Form(None),
    user: GatewayUser = Depends(require_gateway_user),
):
    ref = await _resolve_reference(reference, reference_id, reference_url, user)
    test = await _upload(candidate, candidate_url, "Candidate")
    if test is None:
        raise HTTPException(422, "Provide a candidate PDF")
    out = {"reference": ref[2], "candidate": test[2], "comparison": compare_pair(ref[2], test[2])}
    out["reference"]["name"], out["candidate"]["name"] = ref[1], test[1]
    out["auto_preview"] = None
    if out["comparison"]["can_compare"] and not out["comparison"]["same_page_count"]:
        out["auto_preview"] = await asyncio.to_thread(_compute_auto_preview, ref[0], test[0])
    return out


@app.post("/api/scan-to-pdf")
async def scan_to_pdf(
    images: list[UploadFile] = File(...),
    mode: Literal["color", "gray", "bw"] = Form("color"),
    crop: bool = Form(True),
    user: GatewayUser = Depends(require_gateway_user),
):
    if len(images) > 40:
        raise HTTPException(413, "At most 40 pages per scan")
    blobs = []
    for f in images:
        b = await f.read()
        if len(b) > 20 * 1024 * 1024:
            raise HTTPException(413, f"{f.filename or 'An image'} is larger than 20 MB")
        blobs.append(b)
    try:
        pdf = await asyncio.to_thread(images_to_pdf, blobs, mode, crop)
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    await asyncio.to_thread(
        emit_audit, settings.auth_service_url, settings.internal_secret, user, "scan", None, f"{len(blobs)} page(s)"
    )
    return Response(pdf, media_type="application/pdf", headers={"Content-Disposition": 'attachment; filename="scan.pdf"'})


# ==============================================================================
# Internal Endpoints (never exposed via gateway)
# ==============================================================================
@app.get("/internal/references/stats", dependencies=[InternalAuth])
def internal_reference_stats(
    user_id: str | None = Query(default=None),
    user_role: str = Query(default="user"),
):
    with SessionLocal() as db:
        count = _visible_refs(db.query(Reference), user_id, user_role).count()
    return {"count": count}


@app.get("/internal/references/{ref_id}", dependencies=[InternalAuth])
def internal_get_reference(
    ref_id: str,
    user_id: str | None = Query(default=None),
    user_role: str = Query(default="user"),
):
    if not ID_RE.match(ref_id):
        raise HTTPException(400, "Invalid reference_id")
    with SessionLocal() as db:
        ref = db.get(Reference, ref_id)
    if ref is None or (user_role != "admin" and ref.owner_id not in (user_id, None)):
        raise HTTPException(404, "Saved reference not found")
    return _ref_out(ref)


@app.get("/internal/references/{ref_id}/bytes", dependencies=[InternalAuth])
def internal_get_reference_bytes(
    ref_id: str,
    user_id: str | None = Query(default=None),
    user_role: str = Query(default="user"),
):
    if not ID_RE.match(ref_id):
        raise HTTPException(400, "Invalid reference_id")
    with SessionLocal() as db:
        ref = db.get(Reference, ref_id)
    if ref is None or (user_role != "admin" and ref.owner_id not in (user_id, None)):
        raise HTTPException(404, "Saved reference not found")
    try:
        data = storage.get_bytes(LIBRARY, f"{ref.id}.pdf")
    except FileNotFoundError as exc:
        raise HTTPException(404, "Saved reference file not found") from exc
    return Response(
        content=data,
        media_type="application/pdf",
        headers={"X-Reference-Name": quote(ref.name)},
    )
