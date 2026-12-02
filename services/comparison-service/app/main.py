from __future__ import annotations

import asyncio
import hashlib
import json
import secrets
import os
import re
import tempfile
import uuid
from collections import Counter
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from typing import Any, Literal
from urllib.parse import unquote

import httpx
from fastapi import BackgroundTasks, Body, Depends, FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, ValidationError
from redline_core.audit_client import emit_audit
from redline_core.demo import make_demo_pdfs
from redline_core.engine.pages import parse_pages
from redline_core.engine.snip import snip_compare
from redline_core.internal import (
    HEADER_INTERNAL_SECRET,
    GatewayUser,
    make_internal_secret_dependency,
    require_gateway_user,
)
from redline_core.logging import configure_logging
from redline_core.remote import fetch_drive_pdf
from redline_core.schemas import (
    ApprovalIn,
    IssueReviewIn,
    ShareCreateIn,
    BatchOut,
    CompareOptions,
    CompareResult,
    DailyPoint,
    JobOut,
    RecentJob,
    SnipIn,
    Stats,
    StorageUsage,
    TrendPoint,
)
from redline_core.storage import make_storage
from redline_core.validation import vet_pdf

from .config import settings
from .db import Job, ShareLink, SessionLocal, init_db, utcnow
from .jobs import dispatch_celery_job, process_job_local

ID_RE = re.compile(r"^[0-9a-f-]{36}$")
SHARE_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{40,50}$")
FILE_RE = re.compile(
    r"^(reference\.pdf|candidate\.pdf|reference_view\.pdf|candidate_view\.pdf|highlighted\.pdf|report\.pdf|"
    r"report\.xlsx|summary\.html|result\.json|diff_\d+\.png)$"
)
VERSION = "2.0.0"

logger = configure_logging("comparison-service", settings.log_level)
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
    logger.info("comparison-service started")
    yield


app = FastAPI(title="Redline Comparison Service", version=VERSION, lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

InternalAuth = Depends(make_internal_secret_dependency(settings.internal_secret))


# ==============================================================================
# Helpers & Inter-service Clients
# ==============================================================================
def _lookup_names(ids: set[str | None], current: GatewayUser | None = None) -> dict[str, str]:
    clean = {i for i in ids if i}
    out: dict[str, str] = {}
    if current and current.id in clean:
        out[current.id] = current.display_name
    missing = clean - set(out)
    if missing and settings.auth_service_url:
        try:
            r = httpx.post(
                f"{settings.auth_service_url.rstrip('/')}/internal/users/lookup",
                json={"ids": sorted(missing)},
                headers={HEADER_INTERNAL_SECRET: settings.internal_secret},
                timeout=2.0,
            )
            if r.status_code == 200:
                out.update({str(k): str(v) for k, v in r.json().get("users", {}).items()})
        except Exception as exc:  # noqa: BLE001
            logger.warning("Failed to lookup user names: %s", exc)
    return out


def _fetch_reference_count(user: GatewayUser) -> int:
    if not settings.document_service_url:
        return 0
    try:
        r = httpx.get(
            f"{settings.document_service_url.rstrip('/')}/internal/references/stats",
            params={"user_id": user.id, "user_role": user.role},
            headers={HEADER_INTERNAL_SECRET: settings.internal_secret},
            timeout=2.0,
        )
        if r.status_code == 200:
            return int(r.json().get("count", 0))
    except Exception as exc:  # noqa: BLE001
        logger.warning("Failed to fetch reference stats: %s", exc)
    return 0


def _fetch_saved_reference(ref_id: str, user: GatewayUser) -> tuple[bytes, str]:
    if not ID_RE.match(ref_id):
        raise HTTPException(400, "Invalid reference_id")
    if not settings.document_service_url:
        raise HTTPException(503, "Document service is not configured")
    try:
        r = httpx.get(
            f"{settings.document_service_url.rstrip('/')}/internal/references/{ref_id}/bytes",
            params={"user_id": user.id, "user_role": user.role},
            headers={HEADER_INTERNAL_SECRET: settings.internal_secret},
            timeout=15.0,
        )
    except httpx.HTTPError as exc:
        raise HTTPException(503, "Document service is unavailable") from exc
    if r.status_code == 400:
        raise HTTPException(400, "Invalid reference_id")
    if r.status_code == 404:
        raise HTTPException(404, "Saved reference not found")
    if r.status_code != 200:
        raise HTTPException(502, "Failed to retrieve saved reference")
    raw_name = r.headers.get("x-reference-name") or "reference.pdf"
    return r.content, unquote(raw_name)


def _to_out(j: Job, names: dict[str, str] | None = None) -> JobOut:
    names = names if names is not None else _lookup_names({j.owner_id})
    return JobOut(
        id=j.id,
        status=j.status,
        progress_pct=j.progress_pct,
        progress_stage=j.progress_stage,
        issue_reviews=j.issue_reviews or {},
        reference_name=j.reference_name,
        candidate_name=j.candidate_name,
        error=j.error,
        created_at=j.created_at.isoformat(),
        finished_at=j.finished_at.isoformat() if j.finished_at else None,
        options=j.options,
        owner=names.get(j.owner_id or ""),
        approval=j.approval,
        result=CompareResult(**j.result) if j.result else None,
    )


def _recent(j: Job, names: dict[str, str]) -> RecentJob:
    s = j.result["summary"] if j.status == "done" and j.result else None
    return RecentJob(
        id=j.id,
        status=j.status,
        progress_pct=j.progress_pct,
        progress_stage=j.progress_stage,
        reference_name=j.reference_name,
        candidate_name=j.candidate_name,
        created_at=j.created_at.isoformat(),
        score=s["overall_score"] if s else None,
        verdict=s["verdict"] if s else None,
        issues=s["total_issues"] if s else None,
        owner=names.get(j.owner_id or ""),
        approval=(j.approval or {}).get("status"),
    )


def _mine(q, user: GatewayUser):
    return q if user.role == "admin" else q.filter(Job.owner_id == user.id)


def _own_job(job_id: str, user: GatewayUser) -> Job:
    if not ID_RE.match(job_id):
        raise HTTPException(400, "Invalid id")
    with SessionLocal() as db:
        job = db.get(Job, job_id)
    if job is None or (user.role != "admin" and job.owner_id != user.id):
        raise HTTPException(404, "Job not found")
    return job


def _options(raw: str) -> CompareOptions:
    try:
        return CompareOptions(**json.loads(raw or "{}"))
    except (json.JSONDecodeError, ValidationError, TypeError) as e:
        raise HTTPException(422, f"Invalid options: {e}") from e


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


async def _reference(
    reference: UploadFile | None,
    reference_id: str | None,
    reference_url: str | None,
    user: GatewayUser,
) -> tuple[bytes, str, dict]:
    got = await _upload(reference, reference_url, "Reference")
    if got:
        return got
    if reference_id:
        data, name = await asyncio.to_thread(_fetch_saved_reference, reference_id, user)
        info = await _vet_async(data, "Reference", name)
        return data, name, info
    raise HTTPException(422, "Provide a reference PDF (upload it, paste a Drive link, or pick one from the library)")


def _check_plan(opts: CompareOptions, n_ref: int, n_test: int) -> None:
    if opts.page_mode != "custom":
        return
    try:
        a = parse_pages(opts.ref_pages, n_ref, "Reference pages")
        b = parse_pages(opts.test_pages or opts.ref_pages, n_test, "Candidate pages")
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    if len(a) != len(b):
        raise HTTPException(
            422,
            f"You picked {len(a)} reference page(s) but {len(b)} candidate page(s). Pick the same number on both sides",
        )


def _audit(user: GatewayUser | None, action: str, target: str | None = None, detail: str | None = None) -> None:
    emit_audit(settings.auth_service_url, settings.internal_secret, user, action, target, detail)


def _enqueue(
    background: BackgroundTasks,
    user: GatewayUser,
    ref_bytes: bytes,
    test_bytes: bytes,
    ref_name: str,
    test_name: str,
    opts: CompareOptions,
    batch_id: str | None = None,
) -> JobOut:
    job_id = str(uuid.uuid4())
    storage.put_bytes(job_id, "reference.pdf", ref_bytes)
    storage.put_bytes(job_id, "candidate.pdf", test_bytes)
    with SessionLocal() as db:
        job = Job(
            id=job_id,
            reference_name=ref_name,
            candidate_name=test_name,
            options=opts.model_dump(),
            batch_id=batch_id,
            owner_id=user.id,
        )
        db.add(job)
        db.commit()
        db.refresh(job)
    _audit(user, "compare", job_id, f"{ref_name} vs {test_name}")
    if settings.use_celery:
        dispatch_celery_job(job_id)
    else:
        background.add_task(process_job_local, job_id, storage)
    return _to_out(job, {user.id: user.display_name})


# ==============================================================================
# Health
# ==============================================================================
@app.get("/health")
def health():
    return {"status": "ok", "service": "comparison-service", "version": VERSION}


@app.get("/api/health")
def api_health():
    return {"status": "ok", "version": VERSION}


# ==============================================================================
# Comparisons
# ==============================================================================
@app.post("/api/jobs", response_model=JobOut, status_code=202)
async def create_job(
    background: BackgroundTasks,
    candidate: UploadFile | None = File(None),
    reference: UploadFile | None = File(None),
    reference_id: str | None = Form(None),
    reference_url: str | None = Form(None),
    candidate_url: str | None = Form(None),
    options: str = Form("{}"),
    user: GatewayUser = Depends(require_gateway_user),
):
    opts = _options(options)
    ref = await _reference(reference, reference_id, reference_url, user)
    test = await _upload(candidate, candidate_url, "Candidate")
    if test is None:
        raise HTTPException(422, "Provide a candidate PDF (upload it or paste a Drive link)")
    _check_plan(opts, ref[2]["pages"], test[2]["pages"])
    return await asyncio.to_thread(_enqueue, background, user, ref[0], test[0], ref[1], test[1], opts)


@app.post("/api/jobs/{job_id}/rerun", response_model=JobOut, status_code=202)
def rerun_job(
    job_id: str,
    background: BackgroundTasks,
    options: CompareOptions = Body(...),
    user: GatewayUser = Depends(require_gateway_user),
):
    job = _own_job(job_id, user)
    return _enqueue(
        background,
        user,
        storage.get_bytes(job_id, "reference.pdf"),
        storage.get_bytes(job_id, "candidate.pdf"),
        job.reference_name,
        job.candidate_name,
        options,
    )


@app.post("/api/batch", response_model=BatchOut, status_code=202)
async def create_batch(
    background: BackgroundTasks,
    candidates: list[UploadFile] = File(default=[]),
    reference: UploadFile | None = File(None),
    reference_id: str | None = Form(None),
    reference_url: str | None = Form(None),
    options: str = Form("{}"),
    mode: Literal["one_to_many", "chain"] = Form("one_to_many"),
    user: GatewayUser = Depends(require_gateway_user),
):
    if len(candidates) > settings.max_batch:
        raise HTTPException(413, f"At most {settings.max_batch} PDFs per batch")
    opts = _options(options)
    files = []
    for i, c in enumerate(candidates):
        name = c.filename or f"file-{i + 1}.pdf"
        data = await c.read()
        info = await _vet_async(data, name, name)
        files.append((data, name, info))
    batch_id = str(uuid.uuid4())
    if mode == "chain":
        if len(files) < 2:
            raise HTTPException(422, "A version chain needs at least two PDFs (oldest first)")
        for a, b in zip(files, files[1:]):
            _check_plan(opts, a[2]["pages"], b[2]["pages"])
            await asyncio.to_thread(_enqueue, background, user, a[0], b[0], a[1], b[1], opts, batch_id)
    else:
        if not files:
            raise HTTPException(422, "Add at least one PDF to compare")
        ref = await _reference(reference, reference_id, reference_url, user)
        for data, name, info in files:
            _check_plan(opts, ref[2]["pages"], info["pages"])
            await asyncio.to_thread(_enqueue, background, user, ref[0], data, ref[1], name, opts, batch_id)
    return _batch(batch_id, user)


def _batch(batch_id: str, user: GatewayUser) -> BatchOut:
    with SessionLocal() as db:
        rows = _mine(db.query(Job).filter(Job.batch_id == batch_id), user).order_by(Job.created_at.asc()).all()
    if not rows:
        raise HTTPException(404, "Batch not found")
    names = _lookup_names({j.owner_id for j in rows}, user)
    return BatchOut(batch_id=batch_id, jobs=[_recent(j, names) for j in rows])


@app.get("/api/batch/{batch_id}", response_model=BatchOut)
def get_batch(batch_id: str, user: GatewayUser = Depends(require_gateway_user)):
    return _batch(batch_id, user)


@app.post("/api/demo", response_model=JobOut, status_code=202)
def create_demo(background: BackgroundTasks, user: GatewayUser = Depends(require_gateway_user)):
    ref, test = make_demo_pdfs()
    return _enqueue(
        background,
        user,
        ref,
        test,
        "offer-letter-original.pdf",
        "offer-letter-customised.pdf",
        CompareOptions(),
    )


@app.get("/api/jobs", response_model=list[JobOut])
def list_jobs(limit: int = 20, user: GatewayUser = Depends(require_gateway_user)):
    with SessionLocal() as db:
        rows = _mine(db.query(Job), user).order_by(Job.created_at.desc()).limit(min(limit, 100)).all()
    names = _lookup_names({j.owner_id for j in rows}, user)
    out = []
    for j in rows:
        o = _to_out(j, names)
        o.result = None
        out.append(o)
    return out


def _share_summary(link: ShareLink) -> dict[str, Any]:
    return {
        "id": link.id,
        "job_id": link.job_id,
        "created_at": link.created_at.isoformat(),
        "expires_at": link.expires_at.isoformat(),
        "revoked_at": link.revoked_at.isoformat() if link.revoked_at else None,
    }


def _live_share(token: str) -> tuple[ShareLink, Job]:
    if not SHARE_TOKEN_RE.match(token):
        raise HTTPException(404, "Share link is unavailable")
    digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    with SessionLocal() as db:
        link = db.query(ShareLink).filter(
            ShareLink.token_hash == digest,
            ShareLink.revoked_at.is_(None),
            ShareLink.expires_at > utcnow(),
        ).first()
        if link is None:
            raise HTTPException(404, "Share link has expired or was revoked")
        job = db.get(Job, link.job_id)
        if job is None:
            raise HTTPException(404, "Comparison is unavailable")
        db.expunge(link)
        db.expunge(job)
    return link, job


@app.post("/api/jobs/{job_id}/shares", status_code=201)
def create_share(job_id: str, body: ShareCreateIn, user: GatewayUser = Depends(require_gateway_user)):
    job = _own_job(job_id, user)
    if job.status != "done" or not job.result:
        raise HTTPException(409, "A share link can be created after the comparison is complete")
    token = secrets.token_urlsafe(32)
    now = utcnow()
    link = ShareLink(
        id=str(uuid.uuid4()),
        job_id=job_id,
        token_hash=hashlib.sha256(token.encode("utf-8")).hexdigest(),
        created_by=user.id,
        created_at=now,
        expires_at=now + timedelta(days=body.expires_in_days),
    )
    with SessionLocal() as db:
        db.add(link)
        db.commit()
        db.refresh(link)
    _audit(user, "share_create", job_id, f"expires in {body.expires_in_days} days")
    return {**_share_summary(link), "token": token}


@app.get("/api/jobs/{job_id}/shares")
def list_shares(job_id: str, user: GatewayUser = Depends(require_gateway_user)):
    _own_job(job_id, user)
    with SessionLocal() as db:
        links = db.query(ShareLink).filter(
            ShareLink.job_id == job_id,
            ShareLink.revoked_at.is_(None),
            ShareLink.expires_at > utcnow(),
        ).order_by(ShareLink.created_at.desc()).all()
        return [_share_summary(link) for link in links]


@app.delete("/api/jobs/{job_id}/shares/{share_id}", status_code=204)
def revoke_share(job_id: str, share_id: str, user: GatewayUser = Depends(require_gateway_user)):
    _own_job(job_id, user)
    with SessionLocal() as db:
        link = db.get(ShareLink, share_id)
        if link is None or link.job_id != job_id:
            raise HTTPException(404, "Share link not found")
        if link.revoked_at is None:
            link.revoked_at = utcnow()
            db.commit()
    _audit(user, "share_revoke", job_id, share_id)


@app.get("/api/shared/{token}")
def get_shared_job(token: str):
    link, job = _live_share(token)
    return {"job": _to_out(job, {}), "share": _share_summary(link)}


@app.get("/api/shared/{token}/files/{name}")
def get_shared_file(token: str, name: str):
    if not FILE_RE.match(name):
        raise HTTPException(400, "Invalid file")
    link, job = _live_share(token)
    resp = storage.response(job.id, name, False)
    if resp is None:
        raise HTTPException(404, "File not found")
    if name == "summary.html":
        resp.headers["Content-Security-Policy"] = "default-src 'none'; style-src 'unsafe-inline'; img-src data:"
    return resp


@app.get("/api/jobs/{job_id}", response_model=JobOut)
def get_job(job_id: str, user: GatewayUser = Depends(require_gateway_user)):
    job = _own_job(job_id, user)
    return _to_out(job, {user.id: user.display_name})


_FRIENDLY = {
    "highlighted.pdf": "Redline",
    "report.pdf": "Report",
    "report.xlsx": "Report",
    "summary.html": "Summary",
    "result.json": "Result",
}


@app.get("/api/jobs/{job_id}/files/{name}")
def get_file(
    job_id: str,
    name: str,
    download: bool = False,
    user: GatewayUser = Depends(require_gateway_user),
):
    if not FILE_RE.match(name) or not ID_RE.match(job_id):
        raise HTTPException(400, "Invalid file")
    job = _own_job(job_id, user)
    as_name = None
    if download and name in _FRIENDLY:
        stem = re.sub(r"[^\w.-]+", "_", re.sub(r"\.pdf$", "", job.candidate_name, flags=re.I))[:60]
        as_name = f"{_FRIENDLY[name]}_{stem}.{name.rsplit('.', 1)[1]}"
        _audit(user, "download", job_id, as_name)
    resp = storage.response(job_id, name, download, as_name)
    if resp is None:
        raise HTTPException(404, "File not found")
    if name == "summary.html":
        resp.headers["Content-Security-Policy"] = "default-src 'none'; style-src 'unsafe-inline'; img-src data:"
    return resp


@app.post("/api/jobs/{job_id}/snip")
async def snip(job_id: str, body: SnipIn, user: GatewayUser = Depends(require_gateway_user)):
    job = _own_job(job_id, user)
    if job.status != "done" or not job.result:
        raise HTTPException(409, "The comparison is not finished yet")
    files = job.result.get("files", {})
    names = {
        "reference": files.get("reference_view", "reference.pdf"),
        "candidate": files.get("candidate_view", "candidate.pdf"),
    }
    src_side, dst_side = (body.side, "candidate" if body.side == "reference" else "reference")

    def _run_snip():
        with tempfile.TemporaryDirectory() as tmp:
            src, dst = os.path.join(tmp, "src.pdf"), os.path.join(tmp, "dst.pdf")
            storage.download(job_id, names[src_side], src)
            storage.download(job_id, names[dst_side], dst)
            return snip_compare(src, body.page, body.bbox, dst, body.all_pages)

    try:
        out = await asyncio.to_thread(_run_snip)
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    out["source_side"], out["target_side"] = src_side, dst_side
    await asyncio.to_thread(_audit, user, "snip", job_id, f"{src_side} p{body.page}")
    return out


@app.post("/api/jobs/{job_id}/approval", response_model=JobOut)
def set_approval(job_id: str, body: ApprovalIn, user: GatewayUser = Depends(require_gateway_user)):
    _own_job(job_id, user)
    with SessionLocal() as db:
        job = db.get(Job, job_id)
        job.approval = (
            None
            if body.status == "none"
            else {
                "status": body.status,
                "note": body.note.strip(),
                "by": user.display_name,
                "at": utcnow().isoformat(),
            }
        )
        db.commit()
        db.refresh(job)
    _audit(user, "approval", job_id, f"{body.status}: {body.note.strip()}"[:200])
    return _to_out(job, {user.id: user.display_name})


@app.patch("/api/jobs/{job_id}/issues/{issue_id}", response_model=JobOut)
def review_issue(job_id: str, issue_id: str, body: IssueReviewIn, user: GatewayUser = Depends(require_gateway_user)):
    _own_job(job_id, user)
    with SessionLocal() as db:
        job = db.get(Job, job_id)
        if not job or not job.result:
            raise HTTPException(409, "The comparison is not finished yet")
        known = {str(issue.get("id")) for issue in job.result.get("issues", [])}
        if issue_id not in known:
            raise HTTPException(404, "Issue not found")
        reviews = dict(job.issue_reviews or {})
        if body.status == "accepted":
            reviews[issue_id] = {
                "status": "accepted",
                "note": body.note.strip(),
                "at": utcnow().isoformat(),
                "by": user.display_name,
            }
        else:
            reviews.pop(issue_id, None)
        job.issue_reviews = reviews
        db.commit()
        db.refresh(job)
    _audit(user, "issue_review", job_id, f"{issue_id}: {body.status}")
    return _to_out(job, {user.id: user.display_name})


@app.delete("/api/jobs/{job_id}", status_code=204)
def delete_job(job_id: str, user: GatewayUser = Depends(require_gateway_user)):
    _own_job(job_id, user)
    with SessionLocal() as db:
        job = db.get(Job, job_id)
        db.query(ShareLink).filter(ShareLink.job_id == job_id).delete(synchronize_session=False)
        db.delete(job)
        db.commit()
    # Hardening: deleting a job must also delete its stored files
    try:
        storage.delete_prefix(job_id)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Failed to delete storage files for job %s: %s", job_id, exc)
    _audit(user, "delete", job_id)


@app.get("/api/history", response_model=list[RecentJob])
def history(limit: int = 200, user: GatewayUser = Depends(require_gateway_user)):
    with SessionLocal() as db:
        rows = _mine(db.query(Job), user).order_by(Job.created_at.desc()).limit(min(max(limit, 1), 1000)).all()
    names = _lookup_names({j.owner_id for j in rows}, user)
    return [_recent(j, names) for j in rows]


@app.get("/api/stats", response_model=Stats)
def get_stats(user: GatewayUser = Depends(require_gateway_user)):
    with SessionLocal() as db:
        rows = _mine(db.query(Job), user).order_by(Job.created_at.asc()).all()
    refs = _fetch_reference_count(user)
    names = _lookup_names({j.owner_id for j in rows}, user)

    done = [j for j in rows if j.status == "done" and j.result]
    verdicts: Counter = Counter()
    sev: Counter = Counter()
    cats: Counter = Counter()
    dims = {"text": 0.0, "format": 0.0, "layout": 0.0, "visual": 0.0}
    dim_n = {"visual": 0}
    trend: list[TrendPoint] = []
    total_issues = 0
    for j in done:
        s = j.result["summary"]
        verdicts[s["verdict"]] += 1
        sev.update(s["by_severity"])
        cats.update(s["by_category"])
        total_issues += s["total_issues"]
        dims["text"] += s["text_score"]
        dims["format"] += s["format_score"]
        dims["layout"] += s["layout_score"]
        if s.get("visual_score") is not None:
            dims["visual"] += s["visual_score"]
            dim_n["visual"] += 1
        trend.append(
            TrendPoint(
                id=j.id,
                label=j.created_at.strftime("%d %b %H:%M"),
                score=s["overall_score"],
                issues=s["total_issues"],
                verdict=s["verdict"],
            )
        )
    n = len(done)
    dim_avg = {
        "text": dims["text"] / n if n else 0.0,
        "format": dims["format"] / n if n else 0.0,
        "layout": dims["layout"] / n if n else 0.0,
        "visual": dims["visual"] / dim_n["visual"] if dim_n["visual"] else 0.0,
    }
    recent = [_recent(j, names) for j in reversed(rows[-12:])]
    today = utcnow().date()
    days = [(today - timedelta(days=d)).isoformat() for d in range(13, -1, -1)]
    per_day = {d: [0, 0] for d in days}
    for j in rows:
        key = j.created_at.date().isoformat()
        if key in per_day:
            per_day[key][0] += 1
            if j.status == "done" and j.result:
                per_day[key][1] += j.result["summary"]["total_issues"]
    daily = [DailyPoint(date=d, comparisons=c, differences=k) for d, (c, k) in per_day.items()]
    try:
        size, reports = storage.usage()
        usage = StorageUsage(bytes=size, documents=2 * len(rows) + refs, reports=reports)
    except Exception:  # noqa: BLE001
        usage = None

    return Stats(
        daily=daily,
        storage=usage,
        total=len(rows),
        completed=n,
        failed=sum(1 for j in rows if j.status == "failed"),
        avg_score=sum(t.score for t in trend) / n if n else 0.0,
        pass_rate=verdicts["PASS"] / n if n else 0.0,
        total_issues=total_issues,
        verdicts={k: verdicts.get(k, 0) for k in ("PASS", "REVIEW", "FAIL")},
        severities={k: sev.get(k, 0) for k in ("critical", "major", "minor")},
        categories=dict(cats),
        dimensions=dim_avg,
        trend=trend[-20:],
        recent=recent,
    )


# ==============================================================================
# Internal Endpoints (never exposed via gateway)
# ==============================================================================
class JobStatusUpdateIn(BaseModel):
    status: Literal["running", "done", "failed"]
    result: dict[str, Any] | None = None
    error: str | None = None
    finished_at: str | None = None
    progress_pct: int | None = None
    progress_stage: str | None = None


@app.get("/internal/jobs/counts", dependencies=[InternalAuth])
def internal_job_counts():
    with SessionLocal() as db:
        rows = db.query(Job.owner_id).all()
    counts = Counter(r[0] for r in rows if r[0])
    return {"counts": dict(counts)}


@app.get("/internal/jobs/{job_id}", dependencies=[InternalAuth])
def internal_get_job(job_id: str):
    if not ID_RE.match(job_id):
        raise HTTPException(400, "Invalid id")
    with SessionLocal() as db:
        job = db.get(Job, job_id)
    if job is None:
        raise HTTPException(404, "Job not found")
    return {
        "id": job.id,
        "status": job.status,
        "reference_name": job.reference_name,
        "candidate_name": job.candidate_name,
        "options": job.options or {},
    }


@app.post("/internal/jobs/{job_id}/status", status_code=204, dependencies=[InternalAuth])
def internal_update_job_status(job_id: str, body: JobStatusUpdateIn):
    if not ID_RE.match(job_id):
        raise HTTPException(400, "Invalid id")
    with SessionLocal() as db:
        job = db.get(Job, job_id)
        if job is None:
            raise HTTPException(404, "Job not found")
        job.status = body.status
        if body.progress_pct is not None:
            job.progress_pct = max(0, min(100, body.progress_pct))
        if body.progress_stage is not None:
            job.progress_stage = body.progress_stage[:120]
        if body.result is not None:
            job.result = body.result
        if body.error is not None:
            job.error = body.error
        if body.finished_at:
            job.finished_at = datetime.fromisoformat(body.finished_at)
        elif body.status in ("done", "failed"):
            job.finished_at = utcnow()
        db.commit()
