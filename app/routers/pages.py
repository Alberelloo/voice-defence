from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import FileResponse, RedirectResponse

router = APIRouter()
STATIC_DIR = Path(__file__).resolve().parent.parent / "static"


@router.get("/", include_in_schema=False)
def root():
    return RedirectResponse(url="/admin")


@router.get("/admin", include_in_schema=False)
def admin_page():
    return FileResponse(STATIC_DIR / "admin.html")


@router.get("/i/{token}", include_in_schema=False)
def student_page(token: str):
    return FileResponse(STATIC_DIR / "student.html")
