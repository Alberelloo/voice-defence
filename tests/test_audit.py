import pytest
from fastapi.testclient import TestClient

from app.audit import write_audit
from app.config import get_settings
from app.db import SessionLocal
from app.factory import create_app
from app.object_store import InMemoryObjectStore

ADMIN_EMAIL = "admin@example.com"
ADMIN_PASSWORD = "admin-pass"


@pytest.fixture
def client() -> TestClient:
    app = create_app(settings=get_settings(), object_store=InMemoryObjectStore())
    return TestClient(app)


def _token(client: TestClient) -> str:
    r = client.post("/api/v1/admin/login", json={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD})
    return r.json()["token"]


def test_audit_append_and_list(client):
    with SessionLocal() as db:
        write_audit(db, actor=ADMIN_EMAIL, action="create", entity="dialog_model", entity_id="abc", meta={"x": 1})
        db.commit()

    token = _token(client)
    r = client.get("/api/v1/admin/audit", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200
    body = r.json()
    assert body["total"] >= 1
    assert any(i["entity"] == "dialog_model" and i["actor"] == ADMIN_EMAIL for i in body["items"])
    # GET не создаёт новых записей
    r2 = client.get("/api/v1/admin/audit", headers={"Authorization": f"Bearer {token}"})
    assert r2.json()["total"] == body["total"]


def test_audit_filters(client):
    with SessionLocal() as db:
        write_audit(db, actor=ADMIN_EMAIL, action="revoke", entity="link", entity_id="l1")
        db.commit()

    token = _token(client)
    r = client.get("/api/v1/admin/audit?entity=link", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200
    for item in r.json()["items"]:
        assert item["entity"] == "link"


def test_audit_requires_admin(client):
    r = client.get("/api/v1/admin/audit")
    assert r.status_code == 401
