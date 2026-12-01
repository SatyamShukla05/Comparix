from __future__ import annotations

import os

from fastapi import FastAPI
from redline_core.logging import configure_logging

configure_logging("engine-worker", os.getenv("LOG_LEVEL", "INFO"))

health_app = FastAPI(title="Redline Engine Worker Health", version="2.0.0")


@health_app.get("/health")
def health():
    return {"status": "ok", "service": "engine-worker", "version": "2.0.0"}
