"""Local background job runner (used when USE_CELERY=false) and Celery dispatcher."""
from __future__ import annotations

import json
import logging
import os
import tempfile
import traceback

from celery import Celery
from redline_core.engine.pipeline import run_validation
from redline_core.schemas import CompareOptions
from redline_core.storage import LocalStorage, S3Storage

from .config import settings
from .db import Job, SessionLocal, utcnow

logger = logging.getLogger(__name__)
_celery_client: Celery | None = None


def dispatch_celery_job(job_id: str) -> None:
    global _celery_client
    if _celery_client is None:
        _celery_client = Celery("redline_client", broker=settings.redis_url, backend=settings.redis_url)
    _celery_client.send_task("run_job", args=[job_id])


def process_job_local(job_id: str, storage: LocalStorage | S3Storage) -> None:
    with SessionLocal() as db:
        job = db.get(Job, job_id)
        if job is None:
            return
        job.status = "running"
        job.progress_pct = max(job.progress_pct or 0, 1)
        job.progress_stage = "Starting comparison"
        db.commit()

        def report(value: int, stage: str) -> None:
            job.progress_pct = value
            job.progress_stage = stage
            db.commit()

        try:
            opts = CompareOptions(**(job.options or {}))
            with tempfile.TemporaryDirectory() as tmp:
                ref, test, out = (os.path.join(tmp, n) for n in ("reference.pdf", "candidate.pdf", "out"))
                storage.download(job_id, "reference.pdf", ref)
                storage.download(job_id, "candidate.pdf", test)
                result = run_validation(ref, test, out, opts, job.reference_name, job.candidate_name, progress=report)
                for name in sorted(os.listdir(out)):
                    storage.put_file(job_id, name, os.path.join(out, name))
            job.result = json.loads(result.model_dump_json())
            job.status = "done"
            job.progress_pct = 100
            job.progress_stage = "Comparison ready"
        except ValueError as e:
            job.status = "failed"
            job.progress_stage = "Comparison failed"
            job.error = str(e)
        except Exception as e:  # noqa: BLE001
            job.status = "failed"
            job.progress_stage = "Comparison failed"
            job.error = f"{type(e).__name__}: {e}"
            logger.exception("Job %s failed", job_id)
            traceback.print_exc()
        job.finished_at = utcnow()
        db.commit()
