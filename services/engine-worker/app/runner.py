from __future__ import annotations

import os
import threading

import uvicorn

from .health import health_app


def main() -> None:
    port = int(os.getenv("WORKER_HEALTH_PORT", "8004"))
    server = threading.Thread(
        target=uvicorn.run,
        args=(health_app,),
        kwargs={"host": "0.0.0.0", "port": port, "log_level": "warning"},
        daemon=True,
    )
    server.start()
    from .tasks import celery_app

    celery_app.worker_main(["worker", "--loglevel=info", "--concurrency=2"])


if __name__ == "__main__":
    main()
