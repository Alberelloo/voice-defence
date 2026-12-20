from __future__ import annotations

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text

from app.config import Settings, get_settings
from app.cost import parse_cost_rates
from app.db import SessionLocal, check_db, engine
from app.errors import ApiError, api_error_handler
from app.object_store import MinioObjectStore, ObjectStore
from app.routers import (
    admin_audit,
    admin_auth,
    admin_dialog_models,
    admin_export,
    admin_links,
    admin_metrics,
    admin_pipelines,
    admin_sessions,
    admin_verifier_models,
    pages,
    student,
    student_ws,
)
from app.routers.pages import STATIC_DIR
from app.voice.qwen import QwenOmniBackend
from app.voice.yandex import YandexRealtimeBackend
from app.security import seed_admin


def create_app(
    settings: Settings | None = None,
    object_store: ObjectStore | None = None,
    voice_backend_factory=None,
    grace_seconds: float = 60.0,
) -> FastAPI:
    settings = settings or get_settings()
    parse_cost_rates(settings)  # невалидный COST_RATES — ошибка на старте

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

    # T02: сидирование админа из env, если его ещё нет.
    with SessionLocal() as db:
        seed_admin(db, settings)

    app = FastAPI(title="Voice Defence", version="0.1.0")
    app.state.settings = settings
    app.state.object_store = object_store
    app.state.grace_seconds = grace_seconds
    if voice_backend_factory is None:
        def voice_backend_factory(config):  # noqa: ANN001
            if config.provider == "qwen_omni_realtime":
                return QwenOmniBackend(
                    url=settings.qwen_realtime_url,
                    api_key=settings.qwen_api_key,
                )
            return YandexRealtimeBackend(
                url=settings.yandex_realtime_url,
                api_key=settings.yandex_api_key,
                folder_id=settings.yandex_folder_id,
            )
    app.state.voice_backend_factory = voice_backend_factory

    app.add_exception_handler(ApiError, api_error_handler)

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(request, exc):  # noqa: ANN001
        return JSONResponse(
            status_code=422,
            content={"error": {"code": "validation_error", "message": "Invalid request payload"}},
        )

    app.include_router(admin_auth.router)
    app.include_router(admin_audit.router)
    app.include_router(admin_dialog_models.router)
    app.include_router(admin_verifier_models.router)
    app.include_router(admin_pipelines.router)
    app.include_router(admin_links.router)
    app.include_router(student.router)
    app.include_router(student_ws.router)
    app.include_router(admin_sessions.router)
    app.include_router(admin_export.router)
    app.include_router(admin_metrics.router)
    app.include_router(pages.router)
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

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
