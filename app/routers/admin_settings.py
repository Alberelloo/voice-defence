from __future__ import annotations

from fastapi import APIRouter, Depends

from app.config import get_settings
from app.deps import require_admin
from app.llm import parse_providers
from app.models import AdminUser

router = APIRouter(prefix="/api/v1/admin", tags=["admin-settings"])


@router.get("/llm-providers")
def list_llm_providers(admin: AdminUser = Depends(require_admin)):
    """Имена настроенных LLM-провайдеров (без ключей) для формы проверяющей модели."""
    return {"providers": sorted(parse_providers(get_settings()).keys())}
