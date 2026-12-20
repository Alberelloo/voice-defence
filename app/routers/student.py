from __future__ import annotations

import hashlib
import io
import json
import os
import uuid
from datetime import datetime, timezone

import docx
import pypdf
from fastapi import APIRouter, Depends, File, Request, UploadFile
from sqlalchemy.orm import Session as OrmSession

from app.deps import get_db
from app.errors import ApiError
from app.models import Link, Pipeline, Session, SubmissionFile, Turn
from app.student_texts import merge_student_texts

router = APIRouter(prefix="/api/v1/student", tags=["student"])

TEXT_EXTS = {"txt", "md", "csv", "log", "py", "json"}
MAX_EXTRACTED_CHARS = 200_000


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def resolve_link(db: OrmSession, token: str) -> Link:
    link = db.query(Link).filter(Link.token_hash == _hash_token(token)).first()
    if link is None:
        raise ApiError(404, "link_invalid", "Link not found")
    if link.status == "revoked":
        raise ApiError(403, "link_revoked", "Link revoked")
    if link.status == "expired":
        raise ApiError(403, "link_expired", "Link expired")
    if link.expires_at is not None and link.expires_at <= _now():
        raise ApiError(403, "link_expired", "Link expired")
    return link


def _pipeline_of(db: OrmSession, link: Link) -> Pipeline:
    pipeline = db.get(Pipeline, link.pipeline_id)
    if pipeline is None:
        raise ApiError(404, "not_found", "Pipeline not found")
    return pipeline


def _pipeline_public(pipeline: Pipeline, link: Link) -> dict:
    pcfg = (link.config_snapshot or {}).get("pipeline", {})
    return {
        "name": pipeline.name,
        "consent_text": pcfg.get("consent_text", ""),
        "student_texts": merge_student_texts(pipeline.student_texts),
        "allowed_file_types": pcfg.get("allowed_file_types", []),
        "max_file_size_bytes": pcfg.get("max_file_size_bytes", 0),
        "max_total_bytes": pcfg.get("max_total_bytes", 0),
        "max_files": pcfg.get("max_files", 0),
        "default_duration_s": pcfg.get("default_duration_s", 0),
    }


def _session_public(db: OrmSession, link: Link) -> dict | None:
    session = (
        db.query(Session)
        .filter(Session.link_id == link.id, Session.status == "in_progress")
        .order_by(Session.created_at.desc())
        .first()
    )
    if session is None:
        return None
    turns = (
        db.query(Turn)
        .filter(Turn.session_id == session.id)
        .order_by(Turn.seq.asc())
        .all()
    )
    return {
        "id": session.id,
        "status": session.status,
        "turns": [
            {"seq": turn.seq, "role": turn.role, "text": turn.text}
            for turn in turns
            if (turn.text or "").strip()
        ],
    }


def _page_payload(link: Link, pipeline: Pipeline, session: dict | None) -> dict:
    return {
        "link": {
            "status": link.status,
            "expires_at": link.expires_at.isoformat() if link.expires_at else None,
        },
        "pipeline": _pipeline_public(pipeline, link),
        "student_label": link.student_label,
        "consent_required": True,
        "consent_accepted": link.consent_accepted_at is not None,
        "callable": link.status in ("opened", "in_progress"),
        "session": session,
    }


@router.get("/{token}")
def get_student_page(token: str, db: OrmSession = Depends(get_db)):
    link = resolve_link(db, token)
    pipeline = _pipeline_of(db, link)

    if link.status == "created":
        link.status = "opened"
        db.commit()
        db.refresh(link)

    return _page_payload(link, pipeline, _session_public(db, link))


@router.post("/{token}/consent")
def accept_consent(token: str, db: OrmSession = Depends(get_db)):
    link = resolve_link(db, token)
    if link.consent_accepted_at is None:
        link.consent_accepted_at = _now()
        db.commit()
        db.refresh(link)
    return {
        "consent_accepted": link.consent_accepted_at is not None,
        "consent_accepted_at": link.consent_accepted_at.isoformat() if link.consent_accepted_at else None,
    }


def _kind(ext: str) -> str:
    if ext in ("txt", "md"):
        return "text"
    if ext in ("json", "log", "csv"):
        return "data"
    if ext == "py":
        return "code"
    if ext == "ipynb":
        return "notebook"
    if ext in ("pdf", "docx"):
        return "document"
    return "other"


def _extract_notebook(data: bytes) -> str:
    try:
        nb = json.loads(data)
    except Exception:
        raise ApiError(422, "validation_error", "Invalid notebook JSON")
    parts: list[str] = []
    for cell in nb.get("cells", []):
        source = cell.get("source", [])
        if isinstance(source, list):
            source = "".join(source)
        if source:
            parts.append(source)
        for output in cell.get("outputs", []) or []:
            text = output.get("text")
            if isinstance(text, list):
                text = "".join(text)
            if text:
                parts.append(text)
            data_out = output.get("data") or {}
            text_plain = data_out.get("text/plain")
            if isinstance(text_plain, list):
                text_plain = "".join(text_plain)
            if text_plain:
                parts.append(text_plain)
    return "\n".join(parts)


def _extract_pdf(data: bytes) -> str:
    try:
        reader = pypdf.PdfReader(io.BytesIO(data))
        return "\n".join((page.extract_text() or "") for page in reader.pages)
    except Exception:
        raise ApiError(422, "validation_error", "Invalid PDF")


def _extract_docx(data: bytes) -> str:
    try:
        document = docx.Document(io.BytesIO(data))
    except Exception:
        raise ApiError(422, "validation_error", "Invalid DOCX")
    parts = [p.text for p in document.paragraphs if p.text]
    for table in document.tables:
        for row in table.rows:
            for cell in row.cells:
                if cell.text:
                    parts.append(cell.text)
    return "\n".join(parts)


def _extract_text(ext: str, data: bytes) -> str | None:
    if ext in TEXT_EXTS:
        text = data.decode("utf-8", errors="replace")
    elif ext == "ipynb":
        text = _extract_notebook(data)
    elif ext == "pdf":
        text = _extract_pdf(data)
    elif ext == "docx":
        text = _extract_docx(data)
    else:
        return None
    if len(text) > MAX_EXTRACTED_CHARS:
        text = text[:MAX_EXTRACTED_CHARS] + "\n...[truncated]"
    return text


def _serialize_file(row: SubmissionFile, with_text: bool = False) -> dict:
    data = {
        "id": row.id,
        "name": row.name,
        "kind": row.kind,
        "size_bytes": row.size_bytes,
        "sha256": row.sha256,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }
    if with_text:
        data["extracted_text"] = row.extracted_text
    return data


@router.post("/{token}/files", status_code=201)
def upload_file(
    token: str,
    request: Request,
    file: UploadFile = File(...),
    db: OrmSession = Depends(get_db),
):
    link = resolve_link(db, token)
    if link.status not in ("created", "opened"):
        raise ApiError(409, "conflict", "Cannot upload files in current link status")
    if link.consent_accepted_at is None:
        raise ApiError(409, "conflict", "Consent required before upload")

    pcfg = (link.config_snapshot or {}).get("pipeline", {})
    allowed = pcfg.get("allowed_file_types", [])
    max_file_size_bytes = pcfg.get("max_file_size_bytes", 0)
    max_total_bytes = pcfg.get("max_total_bytes", 0)
    max_files = pcfg.get("max_files", 0)

    name = os.path.basename(file.filename or "file")
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    if not ext or ext not in allowed:
        raise ApiError(422, "file_type_not_allowed", f"File type .{ext} is not allowed")

    data = file.file.read()
    size = len(data)
    if size > max_file_size_bytes:
        raise ApiError(413, "file_too_large", "File exceeds max_file_size_bytes")

    existing = (
        db.query(SubmissionFile)
        .filter(SubmissionFile.link_id == link.id)
        .all()
    )
    if len(existing) >= max_files:
        raise ApiError(409, "limit_reached", "Too many files")
    if sum(f.size_bytes for f in existing) + size > max_total_bytes:
        raise ApiError(413, "total_size_exceeded", "Total size exceeds max_total_bytes")

    file_id = str(uuid.uuid4())
    sha256 = hashlib.sha256(data).hexdigest()
    extracted_text = _extract_text(ext, data)
    storage_key = f"files/{link.id}/{file_id}"

    store = request.app.state.object_store
    store.put(storage_key, data, file.content_type or "application/octet-stream")

    row = SubmissionFile(
        id=file_id,
        link_id=link.id,
        name=name,
        kind=_kind(ext),
        size_bytes=size,
        sha256=sha256,
        storage_key=storage_key,
        extracted_text=extracted_text,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return _serialize_file(row)


@router.get("/{token}/files")
def list_files(token: str, db: OrmSession = Depends(get_db)):
    link = resolve_link(db, token)
    rows = (
        db.query(SubmissionFile)
        .filter(SubmissionFile.link_id == link.id)
        .order_by(SubmissionFile.created_at.asc())
        .all()
    )
    return {"items": [_serialize_file(row, with_text=True) for row in rows], "total": len(rows)}


@router.delete("/{token}/files/{file_id}")
def delete_file(
    token: str,
    file_id: uuid.UUID,
    request: Request,
    db: OrmSession = Depends(get_db),
):
    link = resolve_link(db, token)
    if link.status not in ("created", "opened"):
        raise ApiError(409, "conflict", "Cannot delete files in current link status")
    row = (
        db.query(SubmissionFile)
        .filter(SubmissionFile.id == str(file_id), SubmissionFile.link_id == link.id)
        .first()
    )
    if row is None:
        raise ApiError(404, "not_found", "File not found")
    request.app.state.object_store.delete(row.storage_key)
    db.delete(row)
    db.commit()
    return {"deleted": True}
