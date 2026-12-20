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
from app.object_store import LocalObjectStore, MinioObjectStore, ObjectStore
from app.rate_limit import SlidingWindowLimiter
from app.routers import (
    admin_audit,
    admin_auth,
    admin_dialog_models,
    admin_export,
    admin_links,
    admin_metrics,
    admin_pipelines,
    admin_sessions,
    admin_settings,
    admin_verifier_models,
    pages,
    student,
    student_ws,
)
from app.routers.pages import STATIC_DIR
from app.voice.demo import DemoVoiceBackend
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
        if settings.object_store_backend.lower() == "local":
            object_store = LocalObjectStore(settings.local_object_store_path)
        else:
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
        if settings.demo_mode or settings.demo_voice:
            def voice_backend_factory(config):  # noqa: ANN001
                return DemoVoiceBackend()
        else:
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

    student_limiter = SlidingWindowLimiter(settings.student_rate_limit_per_min, 60.0)
    login_limiter = SlidingWindowLimiter(settings.admin_login_rate_limit_per_5min, 300.0)

    @app.middleware("http")
    async def rate_limit_middleware(request, call_next):  # noqa: ANN001
        if settings.rate_limit_enabled:
            ip = request.client.host if request.client else "unknown"
            path = request.url.path
            limiter = None
            if path.startswith("/api/v1/student/"):
                limiter = student_limiter
            elif request.method == "POST" and path == "/api/v1/admin/login":
                limiter = login_limiter
            if limiter is not None and not limiter.allow(ip):
                return JSONResponse(
                    status_code=429,
                    content={
                        "error": {
                            "code": "rate_limited",
                            "message": "Too many requests, try again later",
                        }
                    },
                )
        return await call_next(request)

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
    app.include_router(admin_settings.router)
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
