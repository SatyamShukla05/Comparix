from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import patch

import pytest

os.environ["DATABASE_URL"] = "sqlite:///./data/test_auth.db"
os.environ["SECRET_KEY"] = ""
os.environ["SECRET_FILE"] = "./data/test_auth.secret"
os.environ["INTERNAL_SECRET"] = "test-internal-secret"

for _p in ("./data/test_auth.db", "./data/test_auth.secret"):
    if os.path.exists(_p):
        os.remove(_p)

from fastapi.testclient import TestClient  # noqa: E402
from redline_core.internal import HEADER_INTERNAL_SECRET  # noqa: E402

from app import security  # noqa: E402
from app.config import settings  # noqa: E402
from app.main import app  # noqa: E402


@pytest.fixture(scope="module")
def admin_client():
    security.reset_secret_cache()
    with TestClient(app) as client:
        r = client.post("/api/auth/signup", json={"username": "Admin", "password": "secret1", "email": "a@example.com"})
        assert r.status_code == 201
        body = r.json()
        assert body["username"] == "Admin"
        assert body["role"] == "admin"
        yield client


def test_auth_lifecycle_and_validation(admin_client):
    with TestClient(app) as c:
        assert c.get("/api/auth/me").status_code == 401
        assert c.post("/api/auth/login", json={"username": "Admin", "password": "wrong"}).status_code == 401
        assert c.post("/api/auth/signup", json={"username": "admin", "password": "another1"}).status_code == 409
        assert c.post("/api/auth/signup", json={"username": "a b", "password": "another1"}).status_code == 422
        assert c.post("/api/auth/signup", json={"username": "okname", "password": "123"}).status_code == 422

        r = c.post("/api/auth/login", json={"username": "admin", "password": "secret1"})
        assert r.status_code == 200
        assert c.get("/api/auth/me").json()["username"] == "Admin"

        assert c.post("/api/auth/logout").status_code == 204
        assert c.get("/api/auth/me").status_code == 401


def test_signup_disabled_blocks_second_user(admin_client, monkeypatch):
    monkeypatch.setattr(settings, "allow_signup", False)
    with TestClient(app) as c:
        r = c.post("/api/auth/signup", json={"username": "BlockedUser", "password": "secret2"})
        assert r.status_code == 403


def test_user_roles_and_admin_endpoints(admin_client):
    with TestClient(app) as user_client:
        r = user_client.post("/api/auth/signup", json={"username": "Priya", "password": "secret2"})
        assert r.status_code == 201
        priya = r.json()
        assert priya["role"] == "user"
        assert user_client.get("/api/admin/users").status_code == 403
        assert user_client.get("/api/admin/audit").status_code == 403

    users = admin_client.get("/api/admin/users").json()
    assert {u["username"] for u in users} >= {"Admin", "Priya"}
    assert all("comparisons" in u for u in users)

    admin_id = next(u["id"] for u in users if u["username"] == "Admin")
    assert admin_client.post(f"/api/admin/users/{admin_id}/role", json={"role": "user"}).status_code == 400

    promoted = admin_client.post(f"/api/admin/users/{priya['id']}/role", json={"role": "admin"})
    assert promoted.status_code == 200 and promoted.json()["role"] == "admin"

    audit = admin_client.get("/api/admin/audit").json()
    assert {"signup", "login", "role"} <= {a["action"] for a in audit}


def test_login_throttle(admin_client):
    security._fails.clear()
    with TestClient(app) as c:
        for _ in range(8):
            r = c.post("/api/auth/login", json={"username": "Admin", "password": "badpassword"})
            assert r.status_code == 401
        r = c.post("/api/auth/login", json={"username": "Admin", "password": "badpassword"})
        assert r.status_code == 429
    security._fails.clear()


def test_https_sets_secure_cookie(admin_client):
    with TestClient(app) as c:
        r = c.post(
            "/api/auth/login",
            json={"username": "Admin", "password": "secret1"},
            headers={"X-Forwarded-Proto": "https"},
        )
        assert r.status_code == 200
        set_cookie = r.headers.get("set-cookie", "").lower()
        assert "redline_session=" in set_cookie
        assert "httponly" in set_cookie
        assert "secure" in set_cookie


def test_internal_endpoints(admin_client):
    with TestClient(app) as c:
        assert c.get("/internal/verify").status_code == 403
        assert c.get("/internal/verify", headers={HEADER_INTERNAL_SECRET: "wrong"}).status_code == 403

        # Unauthenticated verify
        h = {HEADER_INTERNAL_SECRET: settings.internal_secret}
        assert c.get("/internal/verify", headers=h).status_code == 401

        # Anonymous GET allowed only when allow_anonymous_get=1 and X-Original-Method=GET
        r_anon = c.get(
            "/internal/verify?allow_anonymous_get=1",
            headers={**h, "X-Original-Method": "GET"},
        )
        assert r_anon.status_code == 200
        assert r_anon.headers.get("x-user-id") == ""

        r_del = c.get(
            "/internal/verify?allow_anonymous_get=1",
            headers={**h, "X-Original-Method": "DELETE"},
        )
        assert r_del.status_code == 401

    # Authenticated verify via cookie
    cookie_val = admin_client.cookies.get("redline_session")
    assert cookie_val
    with TestClient(app) as c:
        r_ok = c.get(
            "/internal/verify",
            headers={HEADER_INTERNAL_SECRET: settings.internal_secret, "Authorization": f"Bearer {cookie_val}"},
        )
        assert r_ok.status_code == 200
        assert r_ok.headers["x-user-name"] == "Admin"
        assert r_ok.headers["x-user-role"] == "admin"

        uid = r_ok.headers["x-user-id"]
        r_lookup = c.post(
            "/internal/users/lookup",
            json={"ids": [uid]},
            headers={HEADER_INTERNAL_SECRET: settings.internal_secret},
        )
        assert r_lookup.status_code == 200
        assert r_lookup.json()["users"][uid] == "Admin"

        r_audit = c.post(
            "/internal/audit",
            json={"user_id": uid, "username": "Admin", "action": "compare", "target": "job-1", "detail": "a vs b"},
            headers={HEADER_INTERNAL_SECRET: settings.internal_secret},
        )
        assert r_audit.status_code == 204

    audit = admin_client.get("/api/admin/audit").json()
    assert any(row["action"] == "compare" and row["target"] == "job-1" for row in audit)


def test_refuses_startup_when_secret_cannot_be_created(monkeypatch):
    security.reset_secret_cache()
    monkeypatch.setattr(settings, "secret_key", None)
    monkeypatch.setattr(settings, "secret_file", "./data/uncreatable_secret_test")
    with patch.object(Path, "write_bytes", side_effect=OSError("read-only fs")):
        if Path("./data/uncreatable_secret_test").exists():
            Path("./data/uncreatable_secret_test").unlink()
        with pytest.raises(RuntimeError, match="secret"):
            with TestClient(app):
                pass
    security.reset_secret_cache()
