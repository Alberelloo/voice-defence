"""editable student texts per pipeline

Revision ID: 0003_student_texts
Revises: 0002_timing_pauses
Create Date: 2026-12-20
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect
from sqlalchemy.dialects.postgresql import JSONB

revision = "0003_student_texts"
down_revision = "0002_timing_pauses"
branch_labels = None
depends_on = None


def upgrade() -> None:
    columns = {col["name"] for col in inspect(op.get_bind()).get_columns("pipelines")}
    if "student_texts" not in columns:
        op.add_column(
            "pipelines",
            sa.Column("student_texts", JSONB(), nullable=False, server_default="{}"),
        )


def downgrade() -> None:
    columns = {col["name"] for col in inspect(op.get_bind()).get_columns("pipelines")}
    if "student_texts" in columns:
        op.drop_column("pipelines", "student_texts")
