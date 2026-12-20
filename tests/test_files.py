import hashlib
import io
import json

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.db import SessionLocal
from app.factory import create_app
from app.models import Link
from app.object_store import InMemoryObjectStore

from helpers import admin_headers, generate_link, setup_pipeline


def _make_pdf(text: str = "Hello PDF") -> bytes:
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode()
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = b"%PDF-1.4\n"
    offsets = []
    for i, obj in enumerate(objs, start=1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + obj + b"\nendobj\n"
    xref_pos = len(out)
    out += f"xref\n0 {len(objs) + 1}\n".encode()
    out += b"0000000000 65535 f \n"
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode()
    return out


def _make_docx(text: str = "Hello DOCX") -> bytes:
    from docx import Document

    doc = Document()
    doc.add_paragraph(text)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _make_notebook() -> bytes:
    nb = {
        "cells": [
            {
                "cell_type": "code",
                "source": ["print('hello')"],
                "outputs": [
                    {"output_type": "stream", "text": ["hello\n"]},
                    {"output_type": "display_data", "data": {"text/plain": ["<Figure>"], "image/png": "BASE64DATA"}},
                ],
            }
        ],
        "metadata": {},
        "nbformat": 4,
        "nbformat_minor": 5,
    }
    return json.dumps(nb).encode()


@pytest.fixture
def client() -> TestClient:
    app = create_app(settings=get_settings(), object_store=InMemoryObjectStore())
    return TestClient(app)


@pytest.fixture
def ctx(client):
    headers = admin_headers(client)
    _, _, pipeline = setup_pipeline(
        client,
        headers,
        max_file_size_bytes=100_000,
        max_total_bytes=200_000,
        max_files=5,
    )
    token, link_id = generate_link(client, headers, pipeline["id"])
    client.post(f"/api/v1/student/{token}/consent")
    return headers, token, link_id


def _upload(client, token, name, data, content_type="application/octet-stream"):
    return client.post(
        f"/api/v1/student/{token}/files",
        files={"file": (name, data, content_type)},
    )


def test_upload_notebook_extracts(client, ctx):
    _, token, _ = ctx
    data = _make_notebook()
    r = _upload(client, token, "work.ipynb", data)
    assert r.status_code == 201
    assert r.json()["kind"] == "notebook"
    assert r.json()["sha256"] == hashlib.sha256(data).hexdigest()
    files = client.get(f"/api/v1/student/{token}/files").json()
    text = files["items"][0]["extracted_text"]
    assert "print('hello')" in text
    assert "hello" in text
    assert "BASE64DATA" not in text


def test_upload_invalid_type(client, ctx):
    _, token, _ = ctx
    r = _upload(client, token, "evil.exe", b"data")
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "file_type_not_allowed"


def test_upload_too_large(client):
    # отдельный клиент с маленьким лимитом
    headers = admin_headers(client)
    _, _, pipeline = setup_pipeline(client, headers, max_file_size_bytes=10, max_total_bytes=100, max_files=5)
    token, _ = generate_link(client, headers, pipeline["id"])
    client.post(f"/api/v1/student/{token}/consent")
    r = _upload(client, token, "a.txt", b"0123456789ABCDEF")
    assert r.status_code == 413
    assert r.json()["error"]["code"] == "file_too_large"


def test_total_size_exceeded(client):
    headers = admin_headers(client)
    _, _, pipeline = setup_pipeline(client, headers, max_file_size_bytes=10, max_total_bytes=15, max_files=5)
    token, _ = generate_link(client, headers, pipeline["id"])
    client.post(f"/api/v1/student/{token}/consent")
    r1 = _upload(client, token, "a.txt", b"0123456789")
    assert r1.status_code == 201
    r2 = _upload(client, token, "b.txt", b"0123456789")
    assert r2.status_code == 413
    assert r2.json()["error"]["code"] == "total_size_exceeded"


def test_upload_before_consent_conflict(client):
    headers = admin_headers(client)
    _, _, pipeline = setup_pipeline(client, headers)
    token, _ = generate_link(client, headers, pipeline["id"])
    r = _upload(client, token, "a.txt", b"hello")
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "conflict"


def test_pdf_and_docx(client, ctx):
    _, token, _ = ctx
    r = _upload(client, token, "a.pdf", _make_pdf("Hello PDF"), "application/pdf")
    assert r.status_code == 201, r.text
    assert r.json()["kind"] == "document"
    r2 = _upload(client, token, "b.docx", _make_docx("Hello DOCX"), "application/vnd.openxmlformats-officedocument.wordprocessingml.document")
    assert r2.status_code == 201, r2.text
    assert r2.json()["kind"] == "document"
    items = client.get(f"/api/v1/student/{token}/files").json()["items"]
    by_name = {i["name"]: i for i in items}
    assert "Hello PDF" in (by_name["a.pdf"]["extracted_text"] or "")
    assert "Hello DOCX" in (by_name["b.docx"]["extracted_text"] or "")


def test_broken_notebook(client, ctx):
    _, token, _ = ctx
    r = _upload(client, token, "bad.ipynb", b"{not json")
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "validation_error"


def test_max_files(client):
    headers = admin_headers(client)
    _, _, pipeline = setup_pipeline(client, headers, max_files=1)
    token, _ = generate_link(client, headers, pipeline["id"])
    client.post(f"/api/v1/student/{token}/consent")
    assert _upload(client, token, "a.txt", b"hi").status_code == 201
    r = _upload(client, token, "b.txt", b"hi")
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "limit_reached"


def test_list_only_own_files(client, ctx):
    headers, token, _ = ctx
    _, _, pipeline2 = setup_pipeline(client, headers)
    token2, _ = generate_link(client, headers, pipeline2["id"])
    client.post(f"/api/v1/student/{token2}/consent")
    _upload(client, token, "a.txt", b"hello")
    r = client.get(f"/api/v1/student/{token2}/files")
    assert r.json()["total"] == 0


def test_delete_flow(client, ctx):
    _, token, link_id = ctx
    up = _upload(client, token, "a.txt", b"hello").json()
    d = client.delete(f"/api/v1/student/{token}/files/{up['id']}")
    assert d.status_code == 200
    assert client.get(f"/api/v1/student/{token}/files").json()["total"] == 0

    up2 = _upload(client, token, "b.txt", b"hello").json()
    with SessionLocal() as db:
        link = db.get(Link, link_id)
        link.status = "in_progress"
        db.commit()
    d2 = client.delete(f"/api/v1/student/{token}/files/{up2['id']}")
    assert d2.status_code == 409
