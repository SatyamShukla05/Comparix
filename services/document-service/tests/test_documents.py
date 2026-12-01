from __future__ import annotations

import io
import os

import pymupdf
import pytest
from PIL import Image, ImageDraw

os.environ["DATABASE_URL"] = "sqlite:///./data/test_documents.db"
os.environ["STORAGE_DIR"] = "./data/test_doc_storage"
os.environ["INTERNAL_SECRET"] = "test-internal-secret"
os.environ["AUTH_SERVICE_URL"] = ""

if os.path.exists("./data/test_documents.db"):
    os.remove("./data/test_documents.db")

from fastapi.testclient import TestClient  # noqa: E402
from redline_core.internal import HEADER_INTERNAL_SECRET, HEADER_USER_ID, HEADER_USER_NAME, HEADER_USER_ROLE  # noqa: E402

from app.config import settings  # noqa: E402
from app.main import app  # noqa: E402


def _pdf(lines: list[str], size: int = 12) -> bytes:
    doc = pymupdf.open()
    for page_text in lines:
        p = doc.new_page()
        p.insert_text((72, 100), page_text, fontsize=size)
    data = doc.tobytes()
    doc.close()
    return data


def _hdr(uid: str, name: str, role: str = "user") -> dict[str, str]:
    return {HEADER_USER_ID: uid, HEADER_USER_NAME: name, HEADER_USER_ROLE: role}


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


def test_limits_public(client):
    r = client.get("/api/limits")
    assert r.status_code == 200
    body = r.json()
    assert body["max_upload_mb"] >= 1
    assert body["max_pages"] >= 1
    assert body["max_batch"] >= 1
    assert "ocr_available" in body
    assert body["version"] == "2.0.0"


def test_auth_required_on_protected_routes(client):
    assert client.get("/api/references").status_code == 401
    assert client.post("/api/precheck").status_code == 401
    assert client.post("/api/scan-to-pdf").status_code == 401


def test_references_crud_isolation_and_internal_endpoints(client):
    pdf1 = _pdf(["Golden reference page one"])
    r = client.post(
        "/api/references",
        headers=_hdr("user-1", "Priya"),
        files={"file": ("golden.pdf", pdf1, "application/pdf")},
        data={"name": "Golden"},
    )
    assert r.status_code == 201
    ref_id = r.json()["id"]
    assert r.json()["name"] == "Golden"

    # Owner sees it, other user does not, admin sees all
    assert any(x["id"] == ref_id for x in client.get("/api/references", headers=_hdr("user-1", "Priya")).json())
    assert all(x["id"] != ref_id for x in client.get("/api/references", headers=_hdr("user-2", "Bob")).json())
    assert any(x["id"] == ref_id for x in client.get("/api/references", headers=_hdr("admin-1", "Admin", "admin")).json())

    # File download respects ownership
    assert client.get(f"/api/references/{ref_id}/file", headers=_hdr("user-1", "Priya")).status_code == 200
    assert client.get(f"/api/references/{ref_id}/file", headers=_hdr("user-2", "Bob")).status_code == 404

    # Internal endpoints enforce secret and user isolation
    assert client.get(f"/internal/references/{ref_id}").status_code == 403
    ih = {HEADER_INTERNAL_SECRET: settings.internal_secret}
    assert client.get(f"/internal/references/{ref_id}", params={"user_id": "user-2", "user_role": "user"}, headers=ih).status_code == 404
    r_meta = client.get(f"/internal/references/{ref_id}", params={"user_id": "user-1", "user_role": "user"}, headers=ih)
    assert r_meta.status_code == 200 and r_meta.json()["name"] == "Golden"

    r_bytes = client.get(f"/internal/references/{ref_id}/bytes", params={"user_id": "user-1", "user_role": "user"}, headers=ih)
    assert r_bytes.status_code == 200 and r_bytes.content == pdf1
    assert r_bytes.headers["x-reference-name"] == "Golden"

    r_stats = client.get("/internal/references/stats", params={"user_id": "user-1", "user_role": "user"}, headers=ih)
    assert r_stats.status_code == 200 and r_stats.json()["count"] >= 1

    # Delete removes DB row and file
    assert client.delete(f"/api/references/{ref_id}", headers=_hdr("user-2", "Bob")).status_code == 404
    assert client.delete(f"/api/references/{ref_id}", headers=_hdr("user-1", "Priya")).status_code == 204
    assert client.get(f"/api/references/{ref_id}/file", headers=_hdr("user-1", "Priya")).status_code == 404


def test_precheck_with_uploads_and_saved_reference(client, monkeypatch):
    a = _pdf(["Page one text about contracts"])
    b = _pdf(["Cover sheet for the report", "Page one text about contracts"])

    r = client.post(
        "/api/precheck",
        headers=_hdr("user-1", "Priya"),
        files={
            "reference": ("a.pdf", a, "application/pdf"),
            "candidate": ("b.pdf", b, "application/pdf"),
        },
    )
    assert r.status_code == 200
    pc = r.json()
    assert pc["comparison"]["same_page_count"] is False
    assert pc["comparison"]["difference"] == 1
    assert [o["mode"] for o in pc["comparison"]["options"]] == ["start", "end", "auto", "custom"]
    assert pc["auto_preview"]["pairs"][0]["ref_page"] == 1
    assert pc["auto_preview"]["pairs"][0]["test_page"] == 2
    assert pc["reference"]["match_quality"] == "perfect"

    # Also test invalid uploads & Drive URL rejection
    assert client.post(
        "/api/precheck",
        headers=_hdr("user-1", "Priya"),
        files={"reference": ("a.pdf", b"not-a-pdf", "application/pdf"), "candidate": ("b.pdf", b, "application/pdf")},
    ).status_code == 400

    assert client.post(
        "/api/precheck",
        headers=_hdr("user-1", "Priya"),
        files={"reference": ("a.pdf", a, "application/pdf")},
        data={"candidate_url": "https://evil.example.com/x.pdf"},
    ).status_code == 422

    monkeypatch.setattr(settings, "max_pages", 1)
    assert client.post(
        "/api/precheck",
        headers=_hdr("user-1", "Priya"),
        files={"reference": ("a.pdf", a, "application/pdf"), "candidate": ("b.pdf", b, "application/pdf")},
    ).status_code == 413
    monkeypatch.setattr(settings, "max_pages", 100)


def test_scan_to_pdf(client):
    buf = io.BytesIO()
    im = Image.new("RGB", (900, 1200), "white")
    ImageDraw.Draw(im).text((80, 100), "Scanned page", fill="black")
    im.save(buf, "JPEG")

    for mode in ("color", "gray", "bw"):
        r = client.post(
            "/api/scan-to-pdf",
            headers=_hdr("user-1", "Priya"),
            files=[("images", ("p.jpg", buf.getvalue(), "image/jpeg"))] * 2,
            data={"mode": mode},
        )
        assert r.status_code == 200 and r.content.startswith(b"%PDF-")
        assert len(pymupdf.open(stream=r.content)) == 2

    bad = client.post(
        "/api/scan-to-pdf",
        headers=_hdr("user-1", "Priya"),
        files=[("images", ("p.jpg", b"notanimage", "image/jpeg"))],
    )
    assert bad.status_code == 422
