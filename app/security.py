from __future__ import annotations

from datetime import datetime, timedelta, timezone

import jwt
from passlib.context import CryptContext

from app.config import Settings
from app.models import AdminUser

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")

JWT_ALGORITHM = "HS256"
JWT_TTL_HOURS = 12


def hash_password(password: str) -> str:
    return pwd_context.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    return pwd_context.verify(password, password_hash)


def create_access_token(subject: str, secret: str) -> str:
    now = datetime.now(timezone.utc)
    payload = {
        "sub": subject,
        "iat": now,
        "exp": now + timedelta(hours=JWT_TTL_HOURS),
    }
    return jwt.encode(payload, secret, algorithm=JWT_ALGORITHM)


def decode_access_token(token: str, secret: str) -> dict:
    # Бросает jwt.PyJWTError при неверной подписи/истечении.
    return jwt.decode(token, secret, algorithms=[JWT_ALGORITHM])


def seed_admin(db, settings: Settings) -> None:
    """Создать администратора из env, если его ещё нет."""
    if not settings.admin_email or not settings.admin_password:
        return
    existing = db.query(AdminUser).filter(AdminUser.email == settings.admin_email).first()
    if existing:
        return
    db.add(
        AdminUser(
            email=settings.admin_email,
            password_hash=hash_password(settings.admin_password),
        )
    )
    db.commit()
