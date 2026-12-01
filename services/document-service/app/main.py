from __future__ import annotations

import os

from fastapi import FastAPI
from redline_core.logging import configure_logging

configure_logging("document-service", os.getenv("LOG_LEVEL", "INFO"))

app = FastAPI(title="Redline Document Service", version="2.0.0")


@app.get("/health")
def health():
    return {"status": "ok", "service": "document-service", "version": "2.0.0"}
