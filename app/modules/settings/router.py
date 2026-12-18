from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.business_calendar import is_weekly_holiday
from app.core.database import get_db
from app.core.enums import UserRole
from app.core.redis import get_redis
from app.modules.auth.dependencies import get_current_user
from app.modules.infrastructure.dependencies import require_role
from app.modules.settings import schemas, service

router = APIRouter(prefix="/settings", tags=["Settings"])

@router.get("/menu-checkout", response_model=schemas.MenuCheckoutSettings)
async def get_menu_checkout_settings(db: AsyncSession = Depends(get_db), redis=Depends(get_redis)):
    return await service.SettingsService(db, redis).get_menu_checkout_settings()

@router.get("/payments", response_model=schemas.PaymentSettingsResponse)
async def get_payment_settings(db: AsyncSession = Depends(get_db), redis=Depends(get_redis),
                               _current_user=Depends(require_role(UserRole.ADMIN))):
    return await service.SettingsService(db, redis).get_payment_settings()


@router.get("/loyalty", response_model=schemas.LoyaltySettingsResponse)
async def get_loyalty_settings(db: AsyncSession = Depends(get_db),
                               _current_user=Depends(require_role(UserRole.ADMIN))):
    return await service.SettingsService(db).get_loyalty_settings()


@router.patch("/loyalty", response_model=schemas.LoyaltySettingsResponse)
async def update_loyalty_settings(update_data: schemas.LoyaltySettingsUpdate,
                                  db: AsyncSession = Depends(get_db),
                                  _current_user=Depends(require_role(UserRole.ADMIN))):
    return await service.SettingsService(db).update_loyalty_settings(update_data)

@router.patch("/payments", response_model=schemas.PaymentSettingsResponse)
async def update_payment_settings(update_data: schemas.PaymentSettingsUpdate,
                                  db: AsyncSession = Depends(get_db), redis=Depends(get_redis),
                                  _current_user=Depends(require_role(UserRole.ADMIN))):
    return await service.SettingsService(db, redis).update_payment_settings(update_data)

@router.get("/web-orders", response_model=bool)
async def get_web_orders_status(
    db: AsyncSession = Depends(get_db),
    redis = Depends(get_redis),
    _current_user = Depends(get_current_user),
):
    """Check if web orders are currently enabled."""
    if is_weekly_holiday():
        return False
    settings_service = service.SettingsService(db, redis)
    return await settings_service.get_web_orders_status()

@router.patch("/web-orders", response_model=schemas.SettingResponse)
async def toggle_web_orders(
    update_data: schemas.SettingUpdate,
    db: AsyncSession = Depends(get_db),
    redis = Depends(get_redis),
    _current_user = Depends(require_role(UserRole.ADMIN, UserRole.CASHIER))
):
    """Toggle online orders availability (Admin and Cashier only)."""
    settings_service = service.SettingsService(db, redis)
    return await settings_service.toggle_web_orders(update_data.value_bool)
