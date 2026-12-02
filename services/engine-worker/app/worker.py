"""Job execution inside engine-worker: runs pipeline, writes outputs to storage, reports status to comparison-service."""
from __future__ import annotations

import json
import logging
import os
import tempfile
from datetime import datetime, timezone

import httpx
from redline_core.engine.pipeline import run_validation
from redline_core.internal import HEADER_INTERNAL_SECRET
from redline_core.schemas import CompareOptions
from redline_core.storage import LocalStorage, S3Storage, make_storage

from .config import settings

logger = logging.getLogger(__name__)


def build_storage() -> LocalStorage | S3Storage:
    return make_storage(
        storage_dir=settings.storage_dir,
        s3_bucket=settings.s3_bucket,
        s3_endpoint=settings.s3_endpoint,
        s3_region=settings.s3_region,
        s3_access_key=settings.s3_access_key,
        s3_secret_key=settings.s3_secret_key,
    )


def execute_job(
    job_id: str,
    storage: LocalStorage | S3Storage | None = None,
    http_client: httpx.Client | None = None,
) -> None:
    store = storage or build_storage()
    base = settings.comparison_service_url.rstrip("/")
    headers = {HEADER_INTERNAL_SECRET: settings.internal_secret}
    own_client = http_client is None
    client = http_client or httpx.Client(timeout=30.0)
    try:
        r = client.get(f"{base}/internal/jobs/{job_id}", headers=headers)
        if r.status_code == 404:
            logger.warning("Job %s not found in comparison-service", job_id)
            return
        r.raise_for_status()
        meta = r.json()

        def report(value: int, stage: str) -> None:
            try:
                client.post(
                    f"{base}/internal/jobs/{job_id}/status",
                    json={"status": "running", "progress_pct": value, "progress_stage": stage},
                    headers=headers,
                ).raise_for_status()
            except httpx.HTTPError as exc:
                logger.warning("Could not update progress for job %s: %s", job_id, exc)

        report(1, "Starting comparison")

        try:
            opts = CompareOptions(**(meta.get("options") or {}))
            with tempfile.TemporaryDirectory() as tmp:
                ref, test, out = (os.path.join(tmp, n) for n in ("reference.pdf", "candidate.pdf", "out"))
                store.download(job_id, "reference.pdf", ref)
                store.download(job_id, "candidate.pdf", test)
                result = run_validation(
                    ref,
                    test,
                    out,
                    opts,
                    meta["reference_name"],
                    meta["candidate_name"],
                    progress=report,
                )
                for name in sorted(os.listdir(out)):
                    store.put_file(job_id, name, os.path.join(out, name))

            payload = {
                "status": "done",
                "progress_pct": 100,
                "progress_stage": "Comparison ready",
                "result": json.loads(result.model_dump_json()),
                "finished_at": datetime.now(timezone.utc).isoformat(),
            }
        except ValueError as exc:
            payload = {
                "status": "failed",
                "progress_stage": "Comparison failed",
                "error": str(exc),
                "finished_at": datetime.now(timezone.utc).isoformat(),
            }
        except Exception as exc:  # noqa: BLE001
            logger.exception("Comparison job %s failed", job_id)
            payload = {
                "status": "failed",
                "progress_stage": "Comparison failed",
                "error": f"{type(exc).__name__}: {exc}",
                "finished_at": datetime.now(timezone.utc).isoformat(),
            }

        client.post(f"{base}/internal/jobs/{job_id}/status", json=payload, headers=headers).raise_for_status()
    finally:
        if own_client:
            client.close()
