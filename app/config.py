from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Конфигурация сервиса из окружения и .env."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    database_url: str
    jwt_secret: str
    admin_email: str
    admin_password: str

    s3_endpoint: str
    s3_access_key: str
    s3_secret_key: str
    s3_bucket: str
    object_store_backend: str = "minio"
    local_object_store_path: str = "data/objects"

    yandex_api_key: str = ""
    yandex_folder_id: str = ""
    yandex_realtime_url: str = ""
    qwen_api_key: str = ""
    qwen_realtime_url: str = ""
    llm_providers: str = "{}"
    cost_rates: str = "{}"
    rate_limit_enabled: bool = True
    student_rate_limit_per_min: int = 10
    admin_login_rate_limit_per_5min: int = 5

    # Пул соединений SQLAlchemy.
    db_pool_size: int = 20
    db_max_overflow: int = 30
    db_pool_timeout: int = 5
    db_pool_pre_ping: bool = True

    # Выделенный executor для DB/файловой работы (не дефолтный executor loop).
    db_executor_max_workers: int = 64

    # Координатор активных ссылок, reaper и проверяющий worker.
    session_coordinator_backend: str = "in_process"
    reaper_interval_s: int = 60
    job_lease_s: int = 600
    job_max_attempts: int = 3
    verifier_concurrency: int = 2
    shutdown_timeout_s: int = 15
    grace_seconds: float = 60.0

    # Локальное демо без ключей провайдеров: fake-голос и fake-проверка.
    demo_mode: bool = False
    demo_voice: bool = False
    demo_verifier: bool = False


@lru_cache
def get_settings() -> Settings:
    return Settings()
