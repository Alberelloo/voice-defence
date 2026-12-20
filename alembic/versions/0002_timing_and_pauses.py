"""timing and pause metrics

Revision ID: 0002_timing_pauses
Revises: 0001_initial
Create Date: 2026-12-20
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect

revision = "0002_timing_pauses"
down_revision = "0001_initial"
branch_labels = None
depends_on = None


def _columns(table: str) -> set[str]:
    return {col["name"] for col in inspect(op.get_bind()).get_columns(table)}


def upgrade() -> None:
    turn_columns = _columns("turns")
    if "thinking_time_s" not in turn_columns:
        op.add_column("turns", sa.Column("thinking_time_s", sa.Float(), nullable=True))
    session_columns = _columns("sessions")
    if "pause_total_s" not in session_columns:
        op.add_column(
            "sessions",
            sa.Column("pause_total_s", sa.Float(), nullable=False, server_default="0"),
        )
    if "pause_count" not in session_columns:
        op.add_column(
            "sessions",
            sa.Column("pause_count", sa.Integer(), nullable=False, server_default="0"),
        )


def downgrade() -> None:
    turn_columns = _columns("turns")
    if "thinking_time_s" in turn_columns:
        op.drop_column("turns", "thinking_time_s")
    session_columns = _columns("sessions")
    if "pause_count" in session_columns:
        op.drop_column("sessions", "pause_count")
    if "pause_total_s" in session_columns:
        op.drop_column("sessions", "pause_total_s")
