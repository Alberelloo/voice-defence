from __future__ import annotations

import asyncio
import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text

from app.config import Settings, get_settings
from app.cost import parse_cost_rates
from app.db import SessionLocal, check_db_fast, engine
from app.errors import ApiError, api_error_handler
from app.object_store import LocalObjectStore, MinioObjectStore, ObjectStore
from app.rate_limit import SlidingWindowLimiter
from app.recovery import Reaper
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
from app.session_coordinator import SessionCoordinator, build_coordinator
from app.voice.demo import DemoVoiceBackend
from app.voice.qwen import QwenOmniBackend
from app.voice.yandex import YandexRealtimeBackend
from app.security import seed_admin

logger = logging.getLogger("voice_defence")

# Health-check'и не должны ждать освобождения потоков DB-экзекьютора или
# дефолтного executor'а Starlette: для них отдельный маленький ленивый пул.
HEALTH_EXECUTOR_MAX_WORKERS = 2
_health_executor: ThreadPoolExecutor | None = None
_health_executor_lock = threading.Lock()


def get_health_executor() -> ThreadPoolExecutor:
    """Лениво создать/вернуть отдельный executor для /healthz и /readyz."""
    global _health_executor
    # Позволяем тестам подменить executor модульным атрибутом HEALTH_EXECUTOR.
    override = globals().get("HEALTH_EXECUTOR")
    if override is not None:
        return override
    if _health_executor is None:
        with _health_executor_lock:
            if _health_executor is None:
                _health_executor = ThreadPoolExecutor(
                    max_workers=HEALTH_EXECUTOR_MAX_WORKERS,
                    thread_name_prefix="vd-health",
                )
    return _health_executor


def __getattr__(name: str):
    """Ленивый доступ к ``HEALTH_EXECUTOR`` как к модульному атрибуту."""
    if name == "HEALTH_EXECUTOR":
        return get_health_executor()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def create_app(
    settings: Settings | None = None,
    object_store: ObjectStore | None = None,
    voice_backend_factory=None,
    grace_seconds: float | None = None,
) -> FastAPI:
    settings = settings or get_settings()
    parse_cost_rates(settings)  # невалидный COST_RATES — ошибка на старте

    if grace_seconds is None:
        grace_seconds = float(getattr(settings, "grace_seconds", 60.0))
    else:
        grace_seconds = float(grace_seconds)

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

    # При недоступной БД на старте — падаем с понятной ошибкой.
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception as exc:  # pragma: no cover - зависит от окружения
        raise RuntimeError(
            "Database is unavailable at startup. Проверьте DATABASE_URL и доступность PostgreSQL."
        ) from exc

    # Создаём администратора из env, если его ещё нет.
    with SessionLocal() as db:
        seed_admin(db, settings)

    shutdown_timeout_s = float(getattr(settings, "shutdown_timeout_s", 15.0) or 15.0)

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        """Старт/остановка фоновых компонентов: coordinator и reaper.

        FastAPI вызывает shutdown по SIGTERM/SIGINT. На остановке перестаём
        принимать новые запросы (флаг ``shutting_down`` + uvicorn), закрываем
        активные WebSocket (штатный disconnect-путь сохранит частичные данные),
        ждём завершения обработчиков не дольше ``SHUTDOWN_TIMEOUT_S`` и
        освобождаем ресурсы координатора.
        """
        coordinator: SessionCoordinator | None = getattr(
            application.state, "coordinator", None
        )
        reaper: Reaper | None = getattr(application.state, "reaper", None)
        if coordinator is not None:
            try:
                await coordinator.start()
            except Exception:  # pragma: no cover - зависит от окружения
                logger.exception("lifespan.coordinator_start_failed")
        if reaper is not None:
            await reaper.start()
        try:
            yield
        finally:
            application.state.shutting_down = True
            loop = asyncio.get_running_loop()
            deadline = loop.time() + max(0.0, shutdown_timeout_s)

            if reaper is not None:
                try:
                    await reaper.stop(timeout=max(0.1, deadline - loop.time()))
                except Exception:  # pragma: no cover - зависит от окружения
                    logger.exception("lifespan.reaper_stop_failed")
            if coordinator is not None:
                try:
                    await coordinator.close_active_sockets(code=1012)
                except Exception:  # pragma: no cover - зависит от окружения
                    logger.exception("lifespan.close_sockets_failed")
                try:
                    await coordinator.wait_until_idle(
                        timeout=max(0.0, deadline - loop.time())
                    )
                except Exception:  # pragma: no cover - зависит от окружения
                    logger.exception("lifespan.wait_idle_failed")
                try:
                    await coordinator.aclose()
                except Exception:  # pragma: no cover - зависит от окружения
                    logger.exception("lifespan.coordinator_close_failed")

    app = FastAPI(title="Voice Defence", version="0.1.0", lifespan=lifespan)
    app.state.settings = settings
    app.state.object_store = object_store
    app.state.grace_seconds = grace_seconds
    app.state.shutting_down = False

    coordinator = build_coordinator(settings)
    app.state.coordinator = coordinator
    try:
        reaper_interval_s = float(getattr(settings, "reaper_interval_s", 60.0) or 60.0)
    except (TypeError, ValueError):
        reaper_interval_s = 60.0
    app.state.reaper = Reaper(
        interval_s=reaper_interval_s, grace_seconds=grace_seconds
    )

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
        if getattr(app.state, "shutting_down", False):
            return JSONResponse(
                status_code=503,
                content={
                    "error": {
                        "code": "shutting_down",
                        "message": "Server is shutting down",
                    }
                },
            )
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
    async def healthz():
        loop = asyncio.get_running_loop()
        executor = get_health_executor()
        db_ok, os_ok = await asyncio.gather(
            loop.run_in_executor(executor, check_db_fast),
            loop.run_in_executor(executor, object_store.health),
        )
        os_ok = bool(os_ok)
        if db_ok and os_ok:
            return {"status": "ok", "db": True, "object_store": True}
        return JSONResponse(
            status_code=503,
            content={"status": "degraded", "db": db_ok, "object_store": os_ok},
        )

    @app.get("/readyz")
    async def readyz():
        loop = asyncio.get_running_loop()
        executor = get_health_executor()
        db_ok = bool(await loop.run_in_executor(executor, check_db_fast))
        os_ok = False
        if db_ok:
            os_ok = bool(await loop.run_in_executor(executor, object_store.health))
        if db_ok and os_ok:
            return {"status": "ready"}
        return JSONResponse(status_code=503, content={"status": "not_ready"})

    return app
