from __future__ import annotations

from celery import Celery
from redline_core.logging import configure_logging

from .config import settings

configure_logging("engine-worker", settings.log_level)

celery_app = Celery("redline_worker", broker=settings.redis_url, backend=settings.redis_url)
celery_app.conf.update(task_track_started=True, task_time_limit=900, worker_prefetch_multiplier=1)


@celery_app.task(name="run_job", autoretry_for=(), acks_late=True)
def run_job(job_id: str) -> None:
    from .worker import execute_job

    execute_job(job_id)
