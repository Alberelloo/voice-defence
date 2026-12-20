from __future__ import annotations

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app.config import Settings, get_settings
from app.db import engine, check_db
from app.object_store import MinioObjectStore, ObjectStore


def create_app(settings: Settings | None = None, object_store: ObjectStore | None = None) -> FastAPI:
    settings = settings or get_settings()

    if object_store is None:
        object_store = MinioObjectStore(
            settings.s3_endpoint,
            settings.s3_access_key,
            settings.s3_secret_key,
            settings.s3_bucket,
        )

    # Требование T01: при недоступной БД на старте — падаем с понятной ошибкой.
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception as exc:  # pragma: no cover - зависит от окружения
        raise RuntimeError(
            "Database is unavailable at startup. Проверьте DATABASE_URL и доступность PostgreSQL."
        ) from exc

    app = FastAPI(title="Voice Defence", version="0.1.0")
    app.state.settings = settings
    app.state.object_store = object_store

    @app.get("/healthz")
    def healthz():
        db_ok = check_db()
        os_ok = bool(object_store.health())
        if db_ok and os_ok:
            return {"status": "ok", "db": True, "object_store": True}
        return JSONResponse(
            status_code=503,
            content={"status": "degraded", "db": db_ok, "object_store": os_ok},
        )

    @app.get("/readyz")
    def readyz():
        if check_db() and bool(object_store.health()):
            return {"status": "ready"}
        return JSONResponse(status_code=503, content={"status": "not_ready"})

    return app
