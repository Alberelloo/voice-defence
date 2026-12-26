from __future__ import annotations

from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from app.config import get_settings

_settings = get_settings()
engine = create_engine(
    _settings.database_url,
    pool_size=_settings.db_pool_size,
    max_overflow=_settings.db_max_overflow,
    pool_timeout=_settings.db_pool_timeout,
    pool_pre_ping=_settings.db_pool_pre_ping,
)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)

# Отдельный маленький пул для /healthz и /readyz: проверка не должна
# вставать в очередь за основным пулом под нагрузкой.
_health_connect_args = (
    {"connect_timeout": 1} if _settings.database_url.startswith("postgresql") else {}
)
health_engine = create_engine(
    _settings.database_url,
    pool_size=1,
    max_overflow=1,
    pool_timeout=1,
    pool_pre_ping=_settings.db_pool_pre_ping,
    connect_args=_health_connect_args,
)


def check_db() -> bool:
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


def check_db_fast() -> bool:
    try:
        with health_engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False
