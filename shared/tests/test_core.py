from __future__ import annotations

import os
from unittest.mock import patch

import httpx
import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from redline_core.demo import make_demo_pdfs
from redline_core.internal import (
    HEADER_INTERNAL_SECRET,
    HEADER_USER_ID,
    HEADER_USER_NAME,
    HEADER_USER_ROLE,
    make_internal_secret_dependency,
    require_admin_user,
    require_gateway_user,
)
from redline_core.remote import _target, fetch_drive_pdf
from redline_core.storage import LocalStorage


def test_drive_target_validation():
    url, name = _target("https://drive.google.com/file/d/1AbCdEfGhIjKlMnOp/view?usp=sharing")
    assert "drive.usercontent.google.com" in url
    assert name.startswith("drive-")

    with pytest.raises(ValueError):
        _target("http://drive.google.com/file/d/1AbCdEfGhIjKlMnOp/view")
    with pytest.raises(ValueError):
        _target("https://evil.example.com/file.pdf")


def test_drive_redirect_rejects_disallowed_host():
    class _FakeResp:
        def __init__(self, status_code: int, headers: dict[str, str], body: bytes = b""):
            self.status_code = status_code
            self.headers = headers
            self._body = body

        @property
        def is_redirect(self) -> bool:
            return self.status_code in (301, 302, 303, 307, 308)

        def raise_for_status(self) -> None:
            if self.status_code >= 400:
                raise httpx.HTTPStatusError("err", request=None, response=None)  # type: ignore[arg-type]

        def iter_bytes(self):
            yield self._body

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    class _FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def stream(self, method: str, url: str):
            return _FakeResp(302, {"location": "https://evil.example.com/steal.pdf"})

    with patch("redline_core.remote.httpx.Client", _FakeClient):
        with pytest.raises(ValueError, match="Google Drive"):
            fetch_drive_pdf("https://drive.google.com/file/d/1AbCdEfGhIjKlMnOp/view")


def test_local_storage_crud_and_delete_prefix(tmp_path):
    st = LocalStorage(str(tmp_path))
    st.put_bytes("job-1", "reference.pdf", b"%PDF-1.4\nhello")
    st.put_bytes("job-1", "report.pdf", b"%PDF-1.4\nreport")
    assert st.get_bytes("job-1", "reference.pdf") == b"%PDF-1.4\nhello"
    size, reports = st.usage()
    assert size > 0 and reports == 1
    resp = st.response("job-1", "report.pdf", download=True, as_name="Report_test.pdf")
    assert resp is not None
    st.delete_prefix("job-1")
    assert not (tmp_path / "job-1").exists()


def test_internal_headers_and_secret():
    app = FastAPI()
    verify = make_internal_secret_dependency("top-secret")

    @app.get("/user")
    def user_route(u=Depends(require_gateway_user)):
        return {"id": u.id, "name": u.display_name, "role": u.role}

    @app.get("/admin")
    def admin_route(u=Depends(require_admin_user)):
        return {"id": u.id}

    @app.get("/internal", dependencies=[Depends(verify)])
    def internal_route():
        return {"ok": True}

    with TestClient(app) as client:
        assert client.get("/user").status_code == 401
        r = client.get("/user", headers={HEADER_USER_ID: "u1", HEADER_USER_NAME: "Alice", HEADER_USER_ROLE: "user"})
        assert r.status_code == 200 and r.json() == {"id": "u1", "name": "Alice", "role": "user"}
        assert client.get("/admin", headers={HEADER_USER_ID: "u1", HEADER_USER_ROLE: "user"}).status_code == 403
        assert client.get("/admin", headers={HEADER_USER_ID: "u1", HEADER_USER_ROLE: "admin"}).status_code == 200
        assert client.get("/internal").status_code == 403
        assert client.get("/internal", headers={HEADER_INTERNAL_SECRET: "wrong"}).status_code == 403
        assert client.get("/internal", headers={HEADER_INTERNAL_SECRET: "top-secret"}).status_code == 200


def test_demo_pdfs_generate():
    ref, cand = make_demo_pdfs()
    assert ref.startswith(b"%PDF-") and cand.startswith(b"%PDF-")
    assert len(ref) > 500 and len(cand) > 500
