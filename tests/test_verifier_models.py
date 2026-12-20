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


@pytest.fixture
def headers(client) -> dict:
    r = client.post("/api/v1/admin/login", json={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD})
    return {"Authorization": f"Bearer {r.json()['token']}"}


def _payload(**overrides):
    base = {
        "name": "Проверяющий",
        "provider": "test",
        "model_id": "test-model",
        "role_prompt": "Ты проверяющий",
        "criteria": [
            {
                "id": "c1",
                "label": "Обоснование метода",
                "levels": [
                    {"level": 0, "description": "нет"},
                    {"level": 1, "description": "частично"},
                    {"level": 2, "description": "полно"},
                ],
            }
        ],
        "reference_materials": "Эталон разбора",
    }
    base.update(overrides)
    return base


def test_create_and_get(client, headers):
    r = client.post("/api/v1/admin/verifier-models", json=_payload(), headers=headers)
    assert r.status_code == 201
    body = r.json()
    assert body["version"] == 1
    assert body["criteria"][0]["id"] == "c1"

    r2 = client.get(f"/api/v1/admin/verifier-models/{body['id']}", headers=headers)
    assert r2.status_code == 200


def test_create_audit_written(client, headers):
    r = client.post("/api/v1/admin/verifier-models", json=_payload(), headers=headers)
    assert r.status_code == 201
    audit = client.get("/api/v1/admin/audit?entity=verifier_model", headers=headers).json()
    assert any(i["action"] == "create" and i["entity_id"] == r.json()["id"] for i in audit["items"])


def test_unknown_provider_rejected(client, headers):
    r = client.post("/api/v1/admin/verifier-models", json=_payload(provider="unknown"), headers=headers)
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "validation_error"


def test_empty_criteria_rejected(client, headers):
    r = client.post("/api/v1/admin/verifier-models", json=_payload(criteria=[]), headers=headers)
    assert r.status_code == 422


def test_duplicate_criteria_ids_rejected(client, headers):
    payload = _payload(
        criteria=[
            {"id": "c1", "label": "A", "levels": [{"level": 0, "description": "x"}]},
            {"id": "c1", "label": "B", "levels": [{"level": 0, "description": "y"}]},
        ]
    )
    r = client.post("/api/v1/admin/verifier-models", json=payload, headers=headers)
    assert r.status_code == 422


def test_put_increments_version(client, headers):
    created = client.post("/api/v1/admin/verifier-models", json=_payload(), headers=headers).json()
    mid = created["id"]
    r1 = client.put(f"/api/v1/admin/verifier-models/{mid}", json=_payload(name="v2"), headers=headers)
    assert r1.status_code == 200
    assert r1.json()["version"] == 2
    r2 = client.put(f"/api/v1/admin/verifier-models/{mid}", json=_payload(name="v3"), headers=headers)
    assert r2.json()["version"] == 3
