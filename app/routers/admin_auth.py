from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy.orm import Session as OrmSession

from app.config import Settings, get_settings
from app.deps import get_db, require_admin
from app.errors import ApiError
from app.models import AdminUser
from app.security import create_access_token, verify_password

router = APIRouter(prefix="/api/v1/admin", tags=["admin-auth"])


class LoginRequest(BaseModel):
    email: str
    password: str


@router.post("/login")
def login(payload: LoginRequest, db: OrmSession = Depends(get_db), settings: Settings = Depends(get_settings)):
    admin = db.query(AdminUser).filter(AdminUser.email == payload.email).first()
    if admin is None or not verify_password(payload.password, admin.password_hash):
        raise ApiError(401, "unauthorized", "Invalid credentials")
    token = create_access_token(admin.id, settings.jwt_secret)
    return {"token": token}


@router.get("/me")
def me(admin: AdminUser = Depends(require_admin)):
    return {"id": admin.id, "email": admin.email}
