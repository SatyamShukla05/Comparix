from __future__ import annotations

import os

from celery import Celery

REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")

celery_app = Celery("redline_worker", broker=REDIS_URL, backend=REDIS_URL)
celery_app.conf.update(task_track_started=True, task_time_limit=900, worker_prefetch_multiplier=1)


@celery_app.task(name="run_job", autoretry_for=(), acks_late=True)
def run_job(job_id: str) -> None:
    raise NotImplementedError("Implemented in Phase 4")
