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


@pytest.fixture(scope="session", autouse=True)
def _ensure_schema():
    import app.models  # noqa: F401
    from app.db import engine
    from app.models import Base

    Base.metadata.create_all(engine)
    yield
