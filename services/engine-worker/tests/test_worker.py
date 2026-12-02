from __future__ import annotations

import json

import httpx
import pymupdf
from redline_core.internal import HEADER_INTERNAL_SECRET
from redline_core.storage import LocalStorage

from app.config import settings
from app.worker import execute_job


def _pdf(lines: list[str], size: int = 12) -> bytes:
    doc = pymupdf.open()
    p = doc.new_page()
    y = 72
    for t in lines:
        p.insert_text((72, y), t, fontsize=size)
        y += 24
    data = doc.tobytes()
    doc.close()
    return data


def test_execute_job_success(tmp_path):
    store = LocalStorage(str(tmp_path / "storage"))
    job_id = "11111111-1111-1111-1111-111111111111"
    store.put_bytes(job_id, "reference.pdf", _pdf(["Line one", "Line two"], size=12))
    store.put_bytes(job_id, "candidate.pdf", _pdf(["Line one", "Line two"], size=16))

    updates: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers.get(HEADER_INTERNAL_SECRET) == settings.internal_secret
        if request.method == "GET" and request.url.path == f"/internal/jobs/{job_id}":
            return httpx.Response(
                200,
                json={
                    "id": job_id,
                    "reference_name": "ref.pdf",
                    "candidate_name": "cand.pdf",
                    "options": {},
                },
            )
        if request.method == "POST" and request.url.path == f"/internal/jobs/{job_id}/status":
            updates.append(json.loads(request.content.decode()))
            return httpx.Response(204)
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(handler)) as mock_client:
        execute_job(job_id, storage=store, http_client=mock_client)

    assert len(updates) >= 3
    assert updates[0]["status"] == "running"
    assert updates[-1]["status"] == "done"
    assert [u["progress_pct"] for u in updates[:-1]] == sorted(u["progress_pct"] for u in updates[:-1])
    assert updates[1]["result"]["summary"]["total_issues"] > 0
    for expected_file in ("report.pdf", "report.xlsx", "summary.html", "highlighted.pdf", "result.json", "diff_1.png"):
        assert (tmp_path / "storage" / job_id / expected_file).exists(), expected_file


def test_execute_job_failure_reports_value_error(tmp_path):
    store = LocalStorage(str(tmp_path / "storage"))
    job_id = "22222222-2222-2222-2222-222222222222"
    store.put_bytes(job_id, "reference.pdf", b"%PDF-1.7\ncorrupted")
    store.put_bytes(job_id, "candidate.pdf", _pdf(["Valid"]))

    updates: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(
                200,
                json={
                    "id": job_id,
                    "reference_name": "ref.pdf",
                    "candidate_name": "cand.pdf",
                    "options": {},
                },
            )
        if request.method == "POST":
            updates.append(json.loads(request.content.decode()))
            return httpx.Response(204)
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(handler)) as mock_client:
        execute_job(job_id, storage=store, http_client=mock_client)

    assert len(updates) >= 2
    assert updates[0]["status"] == "running"
    assert updates[-1]["status"] == "failed"
    assert "Reference PDF cannot be compared" in updates[1]["error"]
