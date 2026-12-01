"""End-to-end tests across all microservices through a gateway implementing gateway/nginx.conf.template rules."""
from __future__ import annotations

import io
import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import httpx
import pymupdf
import pytest
import uvicorn
from fastapi import FastAPI, Request, Response

ROOT = Path(__file__).resolve().parents[2]
PYTHON = sys.executable
INTERNAL_SECRET = "e2e-internal-secret"
SECRET_KEY = "e2e-session-secret-key-32-bytes!!"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _wait_ready(url: str, timeout: float = 20.0) -> None:
    end = time.time() + timeout
    while time.time() < end:
        try:
            r = httpx.get(url, timeout=1.0)
            if r.status_code == 200:
                return
        except Exception:
            pass
        time.sleep(0.2)
    raise RuntimeError(f"Service did not become ready: {url}")


def _build_gateway_app(auth_url: str, doc_url: str, comp_url: str) -> FastAPI:
    """In-process ASGI proxy mirroring gateway/nginx.conf.template routing and auth_request rules."""
    gw = FastAPI()
    share_re = re.compile(r"^/api/jobs/[0-9a-f-]+(/files/[^/]+)?$")

    @gw.api_route("/{full_path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"])
    async def proxy(request: Request, full_path: str):
        path = "/" + full_path
        query = request.url.query
        qs = f"?{query}" if query else ""

        if path.startswith("/internal/"):
            return Response(status_code=404)

        # Strip spoofable headers from incoming client requests
        fwd_headers = {
            k: v
            for k, v in request.headers.items()
            if k.lower() not in ("host", "content-length", "x-user-id", "x-user-name", "x-user-role", "x-internal-secret")
        }
        fwd_headers["x-forwarded-proto"] = request.url.scheme

        async with httpx.AsyncClient(timeout=60.0) as client:
            if path == "/api/health":
                target = comp_url
            elif path == "/api/limits":
                target = doc_url
            elif path in ("/api/auth/signup", "/api/auth/login", "/api/auth/logout"):
                target = auth_url
            elif path.startswith("/api/auth/me") or path.startswith("/api/admin/"):
                verify = await client.get(
                    f"{auth_url}/internal/verify",
                    headers={
                        "cookie": request.headers.get("cookie", ""),
                        "authorization": request.headers.get("authorization", ""),
                        "x-original-method": request.method,
                        "x-internal-secret": INTERNAL_SECRET,
                    },
                )
                if verify.status_code != 200:
                    return Response(content=verify.content, status_code=verify.status_code, media_type="application/json")
                fwd_headers["x-user-id"] = verify.headers.get("x-user-id", "")
                fwd_headers["x-user-name"] = verify.headers.get("x-user-name", "")
                fwd_headers["x-user-role"] = verify.headers.get("x-user-role", "")
                target = auth_url
            elif path.startswith("/api/references") or path.startswith("/api/precheck") or path.startswith("/api/scan-to-pdf"):
                verify = await client.get(
                    f"{auth_url}/internal/verify",
                    headers={
                        "cookie": request.headers.get("cookie", ""),
                        "authorization": request.headers.get("authorization", ""),
                        "x-original-method": request.method,
                        "x-internal-secret": INTERNAL_SECRET,
                    },
                )
                if verify.status_code != 200:
                    return Response(content=verify.content, status_code=verify.status_code, media_type="application/json")
                fwd_headers["x-user-id"] = verify.headers.get("x-user-id", "")
                fwd_headers["x-user-name"] = verify.headers.get("x-user-name", "")
                fwd_headers["x-user-role"] = verify.headers.get("x-user-role", "")
                target = doc_url
            elif share_re.match(path):
                verify = await client.get(
                    f"{auth_url}/internal/verify?allow_anonymous_get=1",
                    headers={
                        "cookie": request.headers.get("cookie", ""),
                        "authorization": request.headers.get("authorization", ""),
                        "x-original-method": request.method,
                        "x-internal-secret": INTERNAL_SECRET,
                    },
                )
                if verify.status_code != 200:
                    return Response(content=verify.content, status_code=verify.status_code, media_type="application/json")
                fwd_headers["x-user-id"] = verify.headers.get("x-user-id", "")
                fwd_headers["x-user-name"] = verify.headers.get("x-user-name", "")
                fwd_headers["x-user-role"] = verify.headers.get("x-user-role", "")
                target = comp_url
            elif any(path.startswith(p) for p in ("/api/jobs", "/api/batch", "/api/demo", "/api/history", "/api/stats")):
                verify = await client.get(
                    f"{auth_url}/internal/verify",
                    headers={
                        "cookie": request.headers.get("cookie", ""),
                        "authorization": request.headers.get("authorization", ""),
                        "x-original-method": request.method,
                        "x-internal-secret": INTERNAL_SECRET,
                    },
                )
                if verify.status_code != 200:
                    return Response(content=verify.content, status_code=verify.status_code, media_type="application/json")
                fwd_headers["x-user-id"] = verify.headers.get("x-user-id", "")
                fwd_headers["x-user-name"] = verify.headers.get("x-user-name", "")
                fwd_headers["x-user-role"] = verify.headers.get("x-user-role", "")
                target = comp_url
            else:
                return Response(status_code=404)

            body = await request.body()
            upstream = await client.request(
                request.method,
                f"{target}{path}{qs}",
                headers=fwd_headers,
                content=body,
            )
            resp = Response(content=upstream.content, status_code=upstream.status_code)
            for k, v in upstream.headers.multi_items():
                if k.lower() in ("content-length", "transfer-encoding", "connection"):
                    continue
                resp.headers.append(k, v)
            return resp

    return gw


@pytest.fixture(scope="module")
def stack():
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        storage_dir = str(tmp_path / "storage")
        p_auth, p_doc, p_comp, p_gw = _free_port(), _free_port(), _free_port(), _free_port()
        auth_url = f"http://127.0.0.1:{p_auth}"
        doc_url = f"http://127.0.0.1:{p_doc}"
        comp_url = f"http://127.0.0.1:{p_comp}"
        gw_url = f"http://127.0.0.1:{p_gw}"

        base_env = os.environ.copy()
        base_env["INTERNAL_SECRET"] = INTERNAL_SECRET
        base_env["STORAGE_DIR"] = storage_dir

        auth_env = {
            **base_env,
            "DATABASE_URL": f"sqlite:///{(tmp_path / 'auth.db').as_posix()}",
            "SECRET_KEY": SECRET_KEY,
            "COMPARISON_SERVICE_URL": comp_url,
        }
        doc_env = {
            **base_env,
            "DATABASE_URL": f"sqlite:///{(tmp_path / 'documents.db').as_posix()}",
            "AUTH_SERVICE_URL": auth_url,
        }
        comp_env = {
            **base_env,
            "DATABASE_URL": f"sqlite:///{(tmp_path / 'comparisons.db').as_posix()}",
            "USE_CELERY": "false",
            "AUTH_SERVICE_URL": auth_url,
            "DOCUMENT_SERVICE_URL": doc_url,
        }

        procs = [
            subprocess.Popen(
                [PYTHON, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(p_auth)],
                cwd=str(ROOT / "services" / "auth-service"),
                env=auth_env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            ),
            subprocess.Popen(
                [PYTHON, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(p_doc)],
                cwd=str(ROOT / "services" / "document-service"),
                env=doc_env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            ),
            subprocess.Popen(
                [PYTHON, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(p_comp)],
                cwd=str(ROOT / "services" / "comparison-service"),
                env=comp_env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            ),
        ]

        gw_app = _build_gateway_app(auth_url, doc_url, comp_url)
        gw_server = uvicorn.Server(uvicorn.Config(gw_app, host="127.0.0.1", port=p_gw, log_level="warning"))
        gw_thread = threading.Thread(target=gw_server.run, daemon=True)
        gw_thread.start()

        try:
            _wait_ready(f"{auth_url}/health")
            _wait_ready(f"{doc_url}/health")
            _wait_ready(f"{comp_url}/health")
            _wait_ready(f"{gw_url}/api/health")
            yield {"gw": gw_url, "auth": auth_url, "doc": doc_url, "comp": comp_url, "storage": storage_dir}
        finally:
            gw_server.should_exit = True
            gw_thread.join(timeout=5)
            for p in procs:
                p.terminate()
            for p in procs:
                try:
                    p.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    p.kill()


@pytest.fixture(scope="module")
def admin_client(stack):
    with httpx.Client(base_url=stack["gw"], timeout=30.0) as c:
        r = c.post("/api/auth/signup", json={"username": "Admin", "password": "secret1"})
        assert r.status_code == 201 and r.json()["role"] == "admin"
        yield c


def _pdf(lines, size=12) -> bytes:
    doc = pymupdf.open()
    p = doc.new_page()
    y = 72
    for t in lines:
        p.insert_text((72, y), t, fontsize=size)
        y += 24
    data = doc.tobytes()
    doc.close()
    return data


def _files(**kw):
    return {k: (f"{k}.pdf", v, "application/pdf") for k, v in kw.items()}


def _wait(client: httpx.Client, job_id: str, timeout: float = 30.0) -> dict:
    end = time.time() + timeout
    while time.time() < end:
        j = client.get(f"/api/jobs/{job_id}").json()
        if j["status"] in ("done", "failed"):
            return j
        time.sleep(0.3)
    raise AssertionError("job timed out")


def test_gateway_security_strips_headers_and_blocks_internal(stack, admin_client):
    with httpx.Client(base_url=stack["gw"], timeout=10.0) as anon:
        # Internal routes are never exposed through gateway
        for path in ("/internal/verify", "/internal/audit", "/internal/jobs/counts", "/internal/references/stats"):
            assert anon.get(path).status_code == 404, path

        # Spoofed gateway headers from client must be stripped
        r = anon.get(
            "/api/auth/me",
            headers={"X-User-Id": "fake-id", "X-User-Name": "Admin", "X-User-Role": "admin"},
        )
        assert r.status_code == 401


def test_full_flow_through_gateway(admin_client):
    ref = _pdf(["Hello world line one", "Second line of the document"])
    cand = _pdf(["Hello world line one", "Second line of the document"], size=16)
    r = admin_client.post("/api/jobs", files=_files(reference=ref, candidate=cand))
    assert r.status_code == 202
    job = _wait(admin_client, r.json()["id"])
    assert job["status"] == "done", job.get("error")
    assert job["result"]["summary"]["total_issues"] > 0
    for name in ("report.pdf", "highlighted.pdf", "diff_1.png", "reference.pdf"):
        assert admin_client.get(f"/api/jobs/{job['id']}/files/{name}").status_code == 200, name


def test_rejects_non_pdf_and_path_traversal(admin_client):
    r = admin_client.post("/api/jobs", files=_files(reference=b"nope", candidate=b"%PDF-1.4"))
    assert r.status_code == 400
    r2 = admin_client.get("/api/jobs/00000000-0000-0000-0000-000000000000/files/..%2F..%2Fetc%2Fpasswd")
    assert r2.status_code in (400, 404)


def test_demo_job_and_stats(admin_client):
    r = admin_client.post("/api/demo")
    assert r.status_code == 202
    job = _wait(admin_client, r.json()["id"])
    assert job["status"] == "done", job.get("error")
    assert job["result"]["summary"]["total_issues"] >= 8
    assert len(job["result"]["pages"]) == 2

    st = admin_client.get("/api/stats").json()
    assert st["completed"] >= 1
    assert set(st["verdicts"]) == {"PASS", "REVIEW", "FAIL"}
    assert st["recent"][0]["score"] is not None
    assert len(st["trend"]) >= 1
    assert len(st["daily"]) == 14 and st["daily"][-1]["comparisons"] >= 1
    assert st["storage"]["bytes"] > 0 and st["storage"]["reports"] >= 1
    hist = admin_client.get("/api/history").json()
    assert hist and hist[0]["id"] and "verdict" in hist[0]


def test_reference_library_batch_and_rerun_across_services(admin_client):
    ref = _pdf(["Golden reference line", "Second line"])
    r = admin_client.post("/api/references", files={"file": ("golden.pdf", ref, "application/pdf")}, data={"name": "Golden"})
    assert r.status_code == 201
    rid = r.json()["id"]
    assert any(x["id"] == rid for x in admin_client.get("/api/references").json())

    # comparison-service fetches saved reference from document-service via internal API
    r = admin_client.post("/api/jobs", files=_files(candidate=_pdf(["Golden reference line", "Second line"])), data={"reference_id": rid})
    assert r.status_code == 202
    job = _wait(admin_client, r.json()["id"])
    assert job["status"] == "done" and job["reference_name"] == "Golden"

    cands = [("candidates", (f"c{i}.pdf", _pdf(["Golden reference line", f"Variant {i}"]), "application/pdf")) for i in range(3)]
    r = admin_client.post("/api/batch", files=cands, data={"reference_id": rid})
    assert r.status_code == 202
    bid = r.json()["batch_id"]
    assert len(r.json()["jobs"]) == 3
    for j in r.json()["jobs"]:
        _wait(admin_client, j["id"])
    b = admin_client.get(f"/api/batch/{bid}").json()
    assert all(j["status"] == "done" and j["score"] is not None for j in b["jobs"])

    r = admin_client.post(f"/api/jobs/{job['id']}/rerun", json={"visual": False})
    assert r.status_code == 202
    rerun = _wait(admin_client, r.json()["id"])
    assert rerun["status"] == "done" and rerun["options"]["visual"] is False

    assert admin_client.delete(f"/api/references/{rid}").status_code == 204
    assert admin_client.post("/api/jobs", files=_files(candidate=ref), data={"reference_id": rid}).status_code == 404
    assert admin_client.post("/api/jobs", files=_files(candidate=ref)).status_code == 422


def test_auth_required_and_session_flow(stack, admin_client):
    with httpx.Client(base_url=stack["gw"], timeout=20.0) as c:
        for path in ("/api/history", "/api/stats", "/api/references", "/api/auth/me", "/api/jobs"):
            assert c.get(path).status_code == 401, path
        assert c.post("/api/demo").status_code == 401
        assert c.post("/api/auth/login", json={"username": "Admin", "password": "wrong"}).status_code == 401
        assert c.post("/api/auth/signup", json={"username": "Admin", "password": "another1"}).status_code == 409
        assert c.post("/api/auth/signup", json={"username": "a b", "password": "another1"}).status_code == 422
        assert c.post("/api/auth/signup", json={"username": "okname", "password": "123"}).status_code == 422
        r = c.post("/api/auth/login", json={"username": "admin", "password": "secret1"})
        assert r.status_code == 200 and c.get("/api/auth/me").json()["username"] == "Admin"
        assert c.post("/api/auth/logout").status_code == 204
        assert c.get("/api/auth/me").status_code == 401


def test_users_isolated_admin_sees_audit_and_delete_hardening(stack, admin_client):
    job = _wait(admin_client, admin_client.post("/api/demo").json()["id"])
    with httpx.Client(base_url=stack["gw"], timeout=20.0) as other:
        r = other.post("/api/auth/signup", json={"username": "Priya", "password": "secret2"})
        assert r.status_code == 201 and r.json()["role"] == "user"
        assert other.get("/api/history").json() == []
        assert other.get("/api/admin/users").status_code == 403
        assert other.post(f"/api/jobs/{job['id']}/rerun", json={}).status_code == 404
        assert other.delete(f"/api/jobs/{job['id']}").status_code == 404
        # Share link works anonymously / for other users
        assert other.get(f"/api/jobs/{job['id']}").status_code == 200
        assert other.get(f"/api/jobs/{job['id']}/files/report.pdf").status_code == 200
        mine = _wait(other, other.post("/api/demo").json()["id"])
        assert len(other.get("/api/history").json()) == 1

    # Admin sees all users (with comparison counts from comparison-service) and audit events
    users = admin_client.get("/api/admin/users").json()
    by_name = {u["username"]: u for u in users}
    assert {"Admin", "Priya"} <= set(by_name)
    assert by_name["Priya"]["comparisons"] >= 1
    assert any(h["owner"] == "Priya" for h in admin_client.get("/api/history").json())
    actions = {a["action"] for a in admin_client.get("/api/admin/audit").json()}
    assert {"signup", "compare"} <= actions
    assert mine["status"] == "done"

    # Hardening: delete job cleans files and share link returns 404
    assert admin_client.delete(f"/api/jobs/{job['id']}").status_code == 204
    assert not (Path(stack["storage"]) / job["id"]).exists()
    assert admin_client.get(f"/api/jobs/{job['id']}/files/report.pdf").status_code == 404


def test_corrupted_locked_and_drive_rules(admin_client):
    good = _pdf(["fine"])
    junk = b"%PDF-1.7\nthis is not really a pdf"
    r = admin_client.post("/api/jobs", files=_files(reference=good, candidate=junk))
    assert r.status_code == 422 and "Candidate" in r.json()["detail"]

    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), "x")
    locked = doc.tobytes(encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="pw", owner_pw="pw")
    r = admin_client.post("/api/jobs", files=_files(reference=locked, candidate=good))
    assert r.status_code == 422 and "password" in r.json()["detail"].lower()

    r = admin_client.post("/api/jobs", files=_files(reference=_pdf(["a"])), data={"candidate_url": "https://evil.example.com/x.pdf"})
    assert r.status_code == 422 and "Drive" in r.json()["detail"]
    r = admin_client.post("/api/jobs", files=_files(reference=_pdf(["a"])), data={"candidate_url": "https://drive.google.com/drive/my-drive"})
    assert r.status_code == 422


def test_limits_precheck_page_modes_snip_approval_chain_and_scan(admin_client):
    lim = admin_client.get("/api/limits").json()
    assert lim["max_pages"] >= 1 and lim["max_upload_mb"] >= 1 and "ocr_available" in lim

    a = _pdf(["Page one text about contracts"])
    two = pymupdf.open()
    for t in ("Cover sheet for the report", "Page one text about contracts"):
        two.new_page().insert_text((72, 100), t, fontsize=12)
    cand = two.tobytes()

    pc = admin_client.post("/api/precheck", files=_files(reference=a, candidate=cand)).json()
    assert pc["comparison"]["same_page_count"] is False and pc["comparison"]["difference"] == 1
    assert [o["mode"] for o in pc["comparison"]["options"]] == ["start", "end", "auto", "custom"]
    assert pc["auto_preview"]["pairs"][0]["ref_page"] == 1 and pc["auto_preview"]["pairs"][0]["test_page"] == 2

    bad = admin_client.post("/api/jobs", files=_files(reference=a, candidate=cand), data={"options": '{"page_mode":"custom","ref_pages":"1","test_pages":"7"}'})
    assert bad.status_code == 422 and "does not exist" in bad.json()["detail"]

    r = admin_client.post("/api/jobs", files=_files(reference=a, candidate=cand), data={"options": '{"page_mode":"auto"}'})
    job = _wait(admin_client, r.json()["id"])
    assert job["status"] == "done"
    plan = job["result"]["page_plan"]
    assert plan["pairs"][0]["ref_page"] == 1 and plan["pairs"][0]["test_page"] == 2 and plan["unmatched_test"] == [1]

    d = admin_client.get(f"/api/jobs/{job['id']}/files/highlighted.pdf?download=true")
    assert d.status_code == 200 and "Redline_" in d.headers["content-disposition"]
    assert admin_client.get(f"/api/jobs/{job['id']}/files/summary.html").headers["content-security-policy"].startswith("default-src")

    # Snip + approval
    demo = _wait(admin_client, admin_client.post("/api/demo").json()["id"])
    sn = admin_client.post(f"/api/jobs/{demo['id']}/snip", json={"side": "reference", "page": 1, "bbox": [40, 40, 400, 140]})
    assert sn.status_code == 200 and sn.json()["found"] and sn.json()["images"]["diff"].startswith("data:image/png")
    ap = admin_client.post(f"/api/jobs/{demo['id']}/approval", json={"status": "approved", "note": "looks fine"})
    assert ap.status_code == 200 and ap.json()["approval"]["by"] == "Admin"

    # Chain batch
    files = [("candidates", (f"v{i}.pdf", _pdf(["Contract text", f"Revision {i}"]), "application/pdf")) for i in (1, 2, 3)]
    cb = admin_client.post("/api/batch", files=files, data={"mode": "chain"})
    assert cb.status_code == 202 and len(cb.json()["jobs"]) == 2
    for j in cb.json()["jobs"]:
        assert _wait(admin_client, j["id"])["status"] == "done"

    # Scan to PDF
    from PIL import Image, ImageDraw

    buf = io.BytesIO()
    im = Image.new("RGB", (900, 1200), "white")
    ImageDraw.Draw(im).text((80, 100), "Scanned page", fill="black")
    im.save(buf, "JPEG")
    for mode in ("color", "gray", "bw"):
        sc = admin_client.post("/api/scan-to-pdf", files=[("images", ("p.jpg", buf.getvalue(), "image/jpeg"))] * 2, data={"mode": mode})
        assert sc.status_code == 200 and sc.content.startswith(b"%PDF-")
        assert len(pymupdf.open(stream=sc.content)) == 2
