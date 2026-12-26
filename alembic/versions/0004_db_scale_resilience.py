"""db scale resilience: job_key, active_links and one in-progress session per link

Revision ID: 0004_db_scale_resilience
Revises: 0003_student_texts
Create Date: 2026-12-26
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect
from sqlalchemy.dialects.postgresql import UUID as PGUUID

revision = "0004_db_scale_resilience"
down_revision = "0003_student_texts"
branch_labels = None
depends_on = None


def _column_names(table: str) -> set[str]:
    return {col["name"] for col in inspect(op.get_bind()).get_columns(table)}


def _index_names(table: str) -> set[str]:
    return {ix["name"] for ix in inspect(op.get_bind()).get_indexes(table)}


def _table_names() -> set[str]:
    return set(inspect(op.get_bind()).get_table_names())


def upgrade() -> None:
    if "job_key" not in _column_names("jobs"):
        op.add_column("jobs", sa.Column("job_key", sa.String(length=255), nullable=True))
    if "uq_jobs_job_key" not in _index_names("jobs"):
        op.create_index("uq_jobs_job_key", "jobs", ["job_key"], unique=True)

    if "active_links" not in _table_names():
        op.create_table(
            "active_links",
            sa.Column("link_id", PGUUID(as_uuid=False), primary_key=True, nullable=False),
            sa.Column("session_id", PGUUID(as_uuid=False), nullable=False),
            sa.Column("ws_id", PGUUID(as_uuid=False), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        )

    if "uq_sessions_one_in_progress_per_link" not in _index_names("sessions"):
        op.create_index(
            "uq_sessions_one_in_progress_per_link",
            "sessions",
            ["link_id"],
            unique=True,
            postgresql_where=sa.text("status = 'in_progress'"),
        )


def downgrade() -> None:
    if "uq_sessions_one_in_progress_per_link" in _index_names("sessions"):
        op.drop_index("uq_sessions_one_in_progress_per_link", table_name="sessions")
    if "active_links" in _table_names():
        op.drop_table("active_links")
    if "uq_jobs_job_key" in _index_names("jobs"):
        op.drop_index("uq_jobs_job_key", table_name="jobs")
    if "job_key" in _column_names("jobs"):
        op.drop_column("jobs", "job_key")
