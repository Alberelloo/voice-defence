from fastapi.testclient import TestClient

from app.config import Settings, get_settings
from app.factory import create_app
from app.object_store import InMemoryObjectStore


def _client(store: InMemoryObjectStore) -> TestClient:
    app = create_app(settings=get_settings(), object_store=store)
    return TestClient(app)


def test_healthz_ok():
    client = _client(InMemoryObjectStore(healthy=True))
    r = client.get("/healthz")
    assert r.status_code == 200
    assert r.json() == {"status": "ok", "db": True, "object_store": True}


def test_healthz_degraded_when_object_store_down():
    client = _client(InMemoryObjectStore(healthy=False))
    r = client.get("/healthz")
    assert r.status_code == 503
    body = r.json()
    assert body["status"] == "degraded"
    assert body["db"] is True
    assert body["object_store"] is False


def test_readyz_ok():
    client = _client(InMemoryObjectStore(healthy=True))
    r = client.get("/readyz")
    assert r.status_code == 200
    assert r.json() == {"status": "ready"}


def test_readyz_degraded_when_object_store_down():
    client = _client(InMemoryObjectStore(healthy=False))
    r = client.get("/readyz")
    assert r.status_code == 503
    assert r.json()["status"] == "not_ready"


def test_missing_database_url_raises_config_error(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    try:
        Settings(_env_file=None)
    except Exception as exc:
        assert "database_url" in str(exc).lower()
    else:
        raise AssertionError("expected config validation error for missing DATABASE_URL")
