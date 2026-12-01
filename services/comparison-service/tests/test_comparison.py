from __future__ import annotations

import os
import time
from pathlib import Path

import pymupdf
import pytest

os.environ["DATABASE_URL"] = "sqlite:///./data/test_comparisons.db"
os.environ["STORAGE_DIR"] = "./data/test_comp_storage"
os.environ["USE_CELERY"] = "false"
os.environ["INTERNAL_SECRET"] = "test-internal-secret"
os.environ["AUTH_SERVICE_URL"] = ""
os.environ["DOCUMENT_SERVICE_URL"] = ""

if os.path.exists("./data/test_comparisons.db"):
    os.remove("./data/test_comparisons.db")

from fastapi.testclient import TestClient  # noqa: E402
from redline_core.internal import HEADER_INTERNAL_SECRET, HEADER_USER_ID, HEADER_USER_NAME, HEADER_USER_ROLE  # noqa: E402

from app.config import settings  # noqa: E402
from app.main import app  # noqa: E402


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


def _hdr(uid: str, name: str, role: str = "user") -> dict[str, str]:
    return {HEADER_USER_ID: uid, HEADER_USER_NAME: name, HEADER_USER_ROLE: role}


def _wait(client: TestClient, job_id: str, timeout: float = 30.0) -> dict:
    end = time.time() + timeout
    while time.time() < end:
        j = client.get(f"/api/jobs/{job_id}").json()
        if j["status"] in ("done", "failed"):
            return j
        time.sleep(0.2)
    raise AssertionError("job timed out")


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


def test_health_and_auth_guards(client):
    assert client.get("/api/health").json() == {"status": "ok", "version": "2.0.0"}
    for path in ("/api/jobs", "/api/history", "/api/stats"):
        assert client.get(path).status_code == 401
    assert client.post("/api/demo").status_code == 401


def test_full_comparison_share_links_and_delete_hardening(client):
    ref = _pdf(["Hello world line one", "Second line of the document"])
    cand = _pdf(["Hello world line one", "Second line of the document"], size=16)
    r = client.post(
        "/api/jobs",
        headers=_hdr("u1", "Admin", "admin"),
        files={
            "reference": ("a.pdf", ref, "application/pdf"),
            "candidate": ("b.pdf", cand, "application/pdf"),
        },
    )
    assert r.status_code == 202
    job = _wait(client, r.json()["id"])
    jid = job["id"]
    assert job["status"] == "done", job.get("error")
    assert job["result"]["summary"]["total_issues"] > 0

    # Share link (anonymous GET) works for job and files
    assert client.get(f"/api/jobs/{jid}").status_code == 200
    for name in ("report.pdf", "highlighted.pdf", "diff_1.png", "reference.pdf", "summary.html", "report.xlsx"):
        f = client.get(f"/api/jobs/{jid}/files/{name}")
        assert f.status_code == 200, name

    d = client.get(f"/api/jobs/{jid}/files/highlighted.pdf?download=true")
    assert d.status_code == 200 and "Redline_" in d.headers["content-disposition"]
    assert client.get(f"/api/jobs/{jid}/files/summary.html").headers["content-security-policy"].startswith("default-src")

    # Other user cannot delete or rerun
    assert client.delete(f"/api/jobs/{jid}").status_code == 401
    assert client.delete(f"/api/jobs/{jid}", headers=_hdr("u2", "Priya")).status_code == 404
    assert client.post(f"/api/jobs/{jid}/rerun", headers=_hdr("u2", "Priya"), json={}).status_code == 404

    # Hardening: deleting job removes DB row AND stored files, and file downloads return 404
    job_dir = Path(settings.storage_dir) / jid
    assert job_dir.exists()
    assert client.delete(f"/api/jobs/{jid}", headers=_hdr("u1", "Admin", "admin")).status_code == 204
    assert not job_dir.exists()
    assert client.get(f"/api/jobs/{jid}").status_code == 404
    assert client.get(f"/api/jobs/{jid}/files/report.pdf").status_code == 404


def test_demo_snip_approval_rerun_batch_stats(client):
    r = client.post("/api/demo", headers=_hdr("u1", "Admin", "admin"))
    assert r.status_code == 202
    job = _wait(client, r.json()["id"])
    jid = job["id"]
    assert job["status"] == "done" and job["result"]["summary"]["total_issues"] >= 8

    # Snip
    sn = client.post(
        f"/api/jobs/{jid}/snip",
        headers=_hdr("u1", "Admin", "admin"),
        json={"side": "reference", "page": 1, "bbox": [40, 40, 400, 140]},
    )
    assert sn.status_code == 200 and sn.json()["found"]
    assert sn.json()["images"]["diff"].startswith("data:image/png")
    assert (
        client.post(
            f"/api/jobs/{jid}/snip",
            headers=_hdr("u1", "Admin", "admin"),
            json={"side": "reference", "page": 1, "bbox": [40, 40, 42, 42]},
        ).status_code
        == 422
    )

    # Approval
    ap = client.post(
        f"/api/jobs/{jid}/approval",
        headers=_hdr("u1", "Admin", "admin"),
        json={"status": "approved", "note": "looks good"},
    )
    assert ap.status_code == 200 and ap.json()["approval"]["by"] == "Admin"
    assert (
        client.post(
            f"/api/jobs/{jid}/approval",
            headers=_hdr("u1", "Admin", "admin"),
            json={"status": "none"},
        ).json()["approval"]
        is None
    )

    # Rerun
    rr = client.post(f"/api/jobs/{jid}/rerun", headers=_hdr("u1", "Admin", "admin"), json={"visual": False})
    assert rr.status_code == 202
    rerun = _wait(client, rr.json()["id"])
    assert rerun["status"] == "done" and rerun["options"]["visual"] is False

    # Chain batch
    files = [("candidates", (f"v{i}.pdf", _pdf(["Contract text", f"Revision {i}"]), "application/pdf")) for i in (1, 2, 3)]
    b = client.post("/api/batch", headers=_hdr("u2", "Priya"), files=files, data={"mode": "chain"})
    assert b.status_code == 202 and len(b.json()["jobs"]) == 2
    bid = b.json()["batch_id"]
    for item in b.json()["jobs"]:
        assert _wait(client, item["id"])["status"] == "done"
    assert client.get(f"/api/batch/{bid}", headers=_hdr("u2", "Priya")).status_code == 200
    assert client.get(f"/api/batch/{bid}", headers=_hdr("u3", "Other")).status_code == 404

    # History, jobs list, stats
    jobs_list = client.get("/api/jobs", headers=_hdr("u1", "Admin", "admin")).json()
    assert jobs_list and jobs_list[0]["result"] is None
    st = client.get("/api/stats", headers=_hdr("u1", "Admin", "admin")).json()
    assert st["completed"] >= 2 and len(st["daily"]) == 14


def test_internal_job_endpoints(client):
    assert client.get("/internal/jobs/counts").status_code == 403
    ih = {HEADER_INTERNAL_SECRET: settings.internal_secret}
    r = client.get("/internal/jobs/counts", headers=ih)
    assert r.status_code == 200 and r.json()["counts"]["u1"] >= 1
