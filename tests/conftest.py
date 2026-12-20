import os

import pytest

os.environ.setdefault("DATABASE_URL", "postgresql+psycopg://vd:vd@localhost:55432/voice_defense")
os.environ.setdefault("JWT_SECRET", "test-secret")
os.environ.setdefault("ADMIN_EMAIL", "admin@example.com")
os.environ.setdefault("ADMIN_PASSWORD", "admin-pass")
os.environ.setdefault("S3_ENDPOINT", "http://localhost:59000")
os.environ.setdefault("S3_ACCESS_KEY", "minioadmin")
os.environ.setdefault("S3_SECRET_KEY", "minioadmin")
os.environ.setdefault("S3_BUCKET", "voice-defense")
os.environ.setdefault("RATE_LIMIT_ENABLED", "false")
os.environ.setdefault("DEMO_MODE", "false")
os.environ.setdefault("DEMO_VOICE", "false")
os.environ.setdefault("DEMO_VERIFIER", "false")
os.environ.setdefault("COST_RATES", "{}")
os.environ.setdefault("OBJECT_STORE_BACKEND", "minio")
os.environ.setdefault(
    "LLM_PROVIDERS",
    '{"test": {"base_url": "http://localhost:9999/v1", "api_key": "test-key", "default_model": "test-model"}}',
)


@pytest.fixture(scope="session", autouse=True)
def _ensure_schema():
    import app.models  # noqa: F401
    from app.db import engine
    from app.models import Base

    Base.metadata.create_all(engine)
    yield
