"""SQLAlchemy-модели сервиса."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID as PGUUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _uuid() -> str:
    return str(uuid.uuid4())


class Base(DeclarativeBase):
    pass


class AdminUser(Base):
    __tablename__ = "admin_users"

    id: Mapped[str] = mapped_column(PGUUID(as_uuid=False), primary_key=True, default=_uuid)
    email: Mapped[str] = mapped_column(String(320), unique=True, nullable=False)
    password_hash: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class DialogModel(Base):
    __tablename__ = "dialog_models"

    id: Mapped[str] = mapped_column(PGUUID(as_uuid=False), primary_key=True, default=_uuid)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    provider: Mapped[str] = mapped_column(String(64), nullable=False)
    model_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    voice: Mapped[str] = mapped_column(String(128), nullable=False)
    language: Mapped[str] = mapped_column(String(32), nullable=False, default="ru-RU")
    role_prompt: Mapped[str] = mapped_column(Text, nullable=False, default="")
    question_bank: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    probing_instructions: Mapped[str] = mapped_column(Text, nullable=False, default="")
    turn_detection: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    file_access: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    max_turns: Mapped[int] = mapped_column(Integer, nullable=False, default=20)
    max_duration_s: Mapped[int] = mapped_column(Integer, nullable=False, default=900)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)


class VerifierModel(Base):
    __tablename__ = "verifier_models"

    id: Mapped[str] = mapped_column(PGUUID(as_uuid=False), primary_key=True, default=_uuid)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    provider: Mapped[str] = mapped_column(String(128), nullable=False)
    model_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    role_prompt: Mapped[str] = mapped_column(Text, nullable=False, default="")
    criteria: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    reference_materials: Mapped[str] = mapped_column(Text, nullable=False, default="")
    output_schema: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)


class Pipeline(Base):
    __tablename__ = "pipelines"

    id: Mapped[str] = mapped_column(PGUUID(as_uuid=False), primary_key=True, default=_uuid)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    dialog_model_id: Mapped[str] = mapped_column(PGUUID(as_uuid=False), ForeignKey("dialog_models.id"), nullable=False, index=True)
    verifier_model_id: Mapped[str] = mapped_column(PGUUID(as_uuid=False), ForeignKey("verifier_models.id"), nullable=False, index=True)
    dialog_config: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    verifier_config: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    allowed_file_types: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    max_file_size_bytes: Mapped[int] = mapped_column(Integer, nullable=False, default=10_000_000)
    max_total_bytes: Mapped[int] = mapped_column(Integer, nullable=False, default=50_000_000)
    max_files: Mapped[int] = mapped_column(Integer, nullable=False, default=20)
    default_duration_s: Mapped[int] = mapped_column(Integer, nullable=False, default=900)
    consent_text: Mapped[str] = mapped_column(Text, nullable=False, default="")
    student_texts: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="draft")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)


class Link(Base):
    __tablename__ = "links"

    id: Mapped[str] = mapped_column(PGUUID(as_uuid=False), primary_key=True, default=_uuid)
    pipeline_id: Mapped[str] = mapped_column(PGUUID(as_uuid=False), ForeignKey("pipelines.id"), nullable=False, index=True)
    student_label: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="created")
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    consent_accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    config_snapshot: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class ActiveLink(Base):
    """Активная WebSocket-ссылка (для PostgresCoordinator)."""

    __tablename__ = "active_links"

    link_id: Mapped[str] = mapped_column(PGUUID(as_uuid=False), primary_key=True)
    session_id: Mapped[str] = mapped_column(PGUUID(as_uuid=False), nullable=False)
    ws_id: Mapped[str] = mapped_column(PGUUID(as_uuid=False), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)


class SubmissionFile(Base):
    __tablename__ = "submission_files"

    id: Mapped[str] = mapped_column(PGUUID(as_uuid=False), primary_key=True, default=_uuid)
    link_id: Mapped[str] = mapped_column(PGUUID(as_uuid=False), ForeignKey("links.id"), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(512), nullable=False)
    kind: Mapped[str] = mapped_column(String(32), nullable=False, default="other")
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    storage_key: Mapped[str] = mapped_column(String(512), nullable=False)
    extracted_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class Session(Base):
    __tablename__ = "sessions"
    __table_args__ = (
        Index(
            "uq_sessions_one_in_progress_per_link",
            "link_id",
            unique=True,
            postgresql_where=text("status = 'in_progress'"),
        ),
    )

    id: Mapped[str] = mapped_column(PGUUID(as_uuid=False), primary_key=True, default=_uuid)
    link_id: Mapped[str] = mapped_column(PGUUID(as_uuid=False), ForeignKey("links.id"), nullable=False, index=True)
    pipeline_id: Mapped[str] = mapped_column(PGUUID(as_uuid=False), ForeignKey("pipelines.id"), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="in_progress")
    provider: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    model_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    voice: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    language: Mapped[str] = mapped_column(String(32), nullable=False, default="ru-RU")
    config_snapshot: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    user_audio_storage_key: Mapped[str | None] = mapped_column(String(512), nullable=True)
    user_audio_duration_s: Mapped[float | None] = mapped_column(Float, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    usage_cost: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    pause_total_s: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    pause_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class Turn(Base):
    __tablename__ = "turns"
    __table_args__ = (
        UniqueConstraint("session_id", "seq", name="uq_turns_session_seq"),
    )

    id: Mapped[str] = mapped_column(PGUUID(as_uuid=False), primary_key=True, default=_uuid)
    session_id: Mapped[str] = mapped_column(PGUUID(as_uuid=False), ForeignKey("sessions.id"), nullable=False, index=True)
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False, default="")
    ts_start: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    ts_end: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    thinking_time_s: Mapped[float | None] = mapped_column(Float, nullable=True)
    agent_audio_storage_key: Mapped[str | None] = mapped_column(String(512), nullable=True)
    audio_duration_s: Mapped[float | None] = mapped_column(Float, nullable=True)
    tool_events: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    barge_in: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class Assessment(Base):
    __tablename__ = "assessments"

    id: Mapped[str] = mapped_column(PGUUID(as_uuid=False), primary_key=True, default=_uuid)
    session_id: Mapped[str] = mapped_column(PGUUID(as_uuid=False), ForeignKey("sessions.id"), nullable=False, unique=True, index=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="draft")
    criteria_results: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    summary: Mapped[str] = mapped_column(Text, nullable=False, default="")
    gaps: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    recommended_followup: Mapped[str] = mapped_column(Text, nullable=False, default="")
    verifier_config: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    finalized_by: Mapped[str | None] = mapped_column(String(320), nullable=True)
    finalized_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Job(Base):
    __tablename__ = "jobs"
    __table_args__ = (
        Index("uq_jobs_job_key", "job_key", unique=True),
    )

    id: Mapped[str] = mapped_column(PGUUID(as_uuid=False), primary_key=True, default=_uuid)
    type: Mapped[str] = mapped_column(String(32), nullable=False)
    job_key: Mapped[str | None] = mapped_column(String(255), nullable=True)
    payload: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending", index=True)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    locked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class AuditLog(Base):
    __tablename__ = "audit_logs"

    id: Mapped[str] = mapped_column(PGUUID(as_uuid=False), primary_key=True, default=_uuid)
    actor: Mapped[str] = mapped_column(String(320), nullable=False)
    action: Mapped[str] = mapped_column(String(32), nullable=False)
    entity: Mapped[str] = mapped_column(String(64), nullable=False)
    entity_id: Mapped[str] = mapped_column(String(64), nullable=False)
    meta: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
