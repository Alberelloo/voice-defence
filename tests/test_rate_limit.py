from fastapi.testclient import TestClient

from app.config import get_settings
from app.factory import create_app
from app.object_store import InMemoryObjectStore

from helpers import admin_headers, generate_link, setup_pipeline


def _app(**overrides):
    settings = get_settings().model_copy(update=overrides)
    return create_app(settings=settings, object_store=InMemoryObjectStore())


def test_student_rate_limit():
    app = _app(
        rate_limit_enabled=True,
        student_rate_limit_per_min=2,
        admin_login_rate_limit_per_5min=100,
    )
    client = TestClient(app)
    headers = admin_headers(client)
    _, _, pipeline = setup_pipeline(client, headers)
    token, _ = generate_link(client, headers, pipeline["id"])

    assert client.get(f"/api/v1/student/{token}").status_code == 200
    assert client.get(f"/api/v1/student/{token}").status_code == 200
    r = client.get(f"/api/v1/student/{token}")
    assert r.status_code == 429
    assert r.json()["error"]["code"] == "rate_limited"


def test_admin_login_rate_limit():
    app = _app(
        rate_limit_enabled=True,
        student_rate_limit_per_min=100,
        admin_login_rate_limit_per_5min=2,
    )
    client = TestClient(app)
    for _ in range(2):
        r = client.post(
            "/api/v1/admin/login",
            json={"email": "nobody@example.com", "password": "bad"},
        )
        assert r.status_code == 401
    r = client.post(
        "/api/v1/admin/login",
        json={"email": "nobody@example.com", "password": "bad"},
    )
    assert r.status_code == 429
    assert r.json()["error"]["code"] == "rate_limited"
