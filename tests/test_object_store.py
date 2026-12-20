import pytest

from app.object_store import InMemoryObjectStore, LocalObjectStore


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


def test_local_object_store_roundtrip(tmp_path):
    store = LocalObjectStore(tmp_path / "objects")
    assert store.health() is True
    assert store.exists("audio/user.wav") is False
    store.put("audio/user.wav", b"data", "audio/wav")
    assert store.exists("audio/user.wav") is True
    assert store.get("audio/user.wav") == b"data"
    store.delete("audio/user.wav")
    assert store.exists("audio/user.wav") is False


def test_object_store_health_toggle():
    store = InMemoryObjectStore(healthy=True)
    assert store.health() is True
    store.set_healthy(False)
    assert store.health() is False
