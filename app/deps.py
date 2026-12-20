from __future__ import annotations

from typing import Generator

import jwt
from fastapi import Depends, Header
from sqlalchemy.orm import Session as OrmSession

from app.config import Settings, get_settings
from app.db import SessionLocal
from app.errors import ApiError
from app.models import AdminUser
from app.security import decode_access_token


def get_db() -> Generator[OrmSession, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def require_admin(
    authorization: str | None = Header(default=None),
    settings: Settings = Depends(get_settings),
    db: OrmSession = Depends(get_db),
) -> AdminUser:
    if not authorization or not authorization.startswith("Bearer "):
        raise ApiError(401, "unauthorized", "Missing or invalid Authorization header")
    token = authorization.split(" ", 1)[1].strip()
    try:
        payload = decode_access_token(token, settings.jwt_secret)
        admin_id = payload.get("sub")
    except jwt.PyJWTError:
        raise ApiError(401, "unauthorized", "Invalid or expired token")
    if not admin_id:
        raise ApiError(401, "unauthorized", "Invalid token payload")
    admin = db.get(AdminUser, admin_id)
    if admin is None:
        raise ApiError(401, "unauthorized", "Admin not found")
    return admin
