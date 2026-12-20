import pytest

from app.object_store import InMemoryObjectStore


def test_object_store_roundtrip():
    store = InMemoryObjectStore()
    assert store.health() is True
    assert store.exists("k") is False

    store.put("k", b"data", "text/plain")
    assert store.exists("k") is True
    assert store.get("k") == b"data"

    store.delete("k")
    assert store.exists("k") is False
    with pytest.raises(KeyError):
        store.get("k")


def test_object_store_health_toggle():
    store = InMemoryObjectStore(healthy=True)
    assert store.health() is True
    store.set_healthy(False)
    assert store.health() is False
