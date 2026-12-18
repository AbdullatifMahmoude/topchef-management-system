from fastapi import HTTPException

from app.core.config import settings


def require_delivery_app() -> None:
    if not settings.delivery_app_enabled:
        raise HTTPException(404, "تطبيق الدليفري غير مربوط بالسيستم")
