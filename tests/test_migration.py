from alembic import command
from alembic.config import Config
from sqlalchemy import inspect, text

import app.models  # noqa: F401
from app.db import engine
from app.models import Base

EXPECTED_TABLES = {
    "admin_users",
    "dialog_models",
    "verifier_models",
    "pipelines",
    "links",
    "submission_files",
    "sessions",
    "turns",
    "assessments",
    "jobs",
    "audit_logs",
}


def test_migration_creates_all_tables():
    Base.metadata.drop_all(engine)
    with engine.begin() as conn:
        conn.execute(text("DROP TABLE IF EXISTS alembic_version"))

    cfg = Config("alembic.ini")
    command.upgrade(cfg, "head")

    tables = set(inspect(engine).get_table_names())
    missing = EXPECTED_TABLES - tables
    assert not missing, f"missing tables: {sorted(missing)}"


def test_migration_upgrade_is_idempotent():
    cfg = Config("alembic.ini")
    command.upgrade(cfg, "head")  # повторный прогон должен быть no-op
    tables = set(inspect(engine).get_table_names())
    assert EXPECTED_TABLES <= tables
