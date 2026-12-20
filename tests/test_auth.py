import jwt
import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.factory import create_app
from app.object_store import InMemoryObjectStore

ADMIN_EMAIL = "admin@example.com"
ADMIN_PASSWORD = "admin-pass"


@pytest.fixture
def client() -> TestClient:
    app = create_app(settings=get_settings(), object_store=InMemoryObjectStore())
    return TestClient(app)


def test_login_ok(client):
    r = client.post("/api/v1/admin/login", json={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD})
    assert r.status_code == 200
    token = r.json()["token"]
    assert token
    payload = jwt.decode(token, get_settings().jwt_secret, algorithms=["HS256"])
    assert payload["sub"]


def test_login_wrong_password(client):
    r = client.post("/api/v1/admin/login", json={"email": ADMIN_EMAIL, "password": "wrong"})
    assert r.status_code == 401
    assert r.json()["error"]["code"] == "unauthorized"


def test_login_unknown_email(client):
    r = client.post("/api/v1/admin/login", json={"email": "nobody@example.com", "password": "x"})
    assert r.status_code == 401
    assert r.json()["error"]["code"] == "unauthorized"


def test_login_missing_fields(client):
    r = client.post("/api/v1/admin/login", json={"email": ADMIN_EMAIL})
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "validation_error"


def test_me_without_token(client):
    r = client.get("/api/v1/admin/me")
    assert r.status_code == 401
    assert r.json()["error"]["code"] == "unauthorized"


def test_me_with_token(client):
    token = client.post(
        "/api/v1/admin/login", json={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD}
    ).json()["token"]
    r = client.get("/api/v1/admin/me", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200
    body = r.json()
    assert body["email"] == ADMIN_EMAIL
    assert "password_hash" not in body
    assert "id" in body


def test_me_with_bad_signature(client):
    bad = jwt.encode({"sub": "x", "exp": 9999999999}, "other-secret", algorithm="HS256")
    r = client.get("/api/v1/admin/me", headers={"Authorization": f"Bearer {bad}"})
    assert r.status_code == 401
