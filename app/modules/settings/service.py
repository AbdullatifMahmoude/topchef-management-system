import contextlib
import json

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.exceptions import ValidationError
from app.core.logging import logger
from app.modules.menu.models import Product
from app.modules.settings import schemas
from app.modules.settings.repository import SettingsRepository

DEFAULT_TRANSFER_NUMBER = "01009515031"
DEFAULT_WALLET_NUMBER = "01212758001"


class SettingsService:
    INSTAPAY_ENABLED = "instapay_enabled"
    INSTAPAY_ACCOUNT = "instapay_account"
    WALLET_ENABLED = "wallet_enabled"
    WALLET_NUMBER = "wallet_number"
    PAYMENT_ACCOUNT_NAME = "payment_account_name"
    LOYALTY_RULES = "loyalty_rules"
    def __init__(self, db: AsyncSession, redis=None):
        self.db = db
        self.redis = redis
        self.repo = SettingsRepository(db)

    @contextlib.asynccontextmanager
    async def _transaction_scope(self):
        if self.db.in_transaction():
            yield
        else:
            async with self.db.begin():
                yield

    async def get_web_orders_status(self) -> bool:
        """Check if web orders are enabled, with Redis fallback."""
        cache_key = "settings:web_orders_enabled"
        
        # 1. Try Cache
        if self.redis:
            try:
                cached = await self.redis.get(cache_key)
                if cached is not None:
                    return cached.lower() == "true"
            except Exception as exc:  # noqa: BLE001
                logger.warning("Settings cache read failed for %s: %s", cache_key, exc)

        # 2. Get DB
        setting = await self.repo.get_setting("web_orders_enabled")
        status = setting.value_bool if setting else True # Default to True
        
        # 3. Update Cache
        if self.redis:
            try:
                await self.redis.setex(cache_key, 3600, str(status).lower())
            except Exception as exc:  # noqa: BLE001
                logger.warning("Settings cache write failed for %s: %s", cache_key, exc)
        
        return status

    async def toggle_web_orders(self, enabled: bool):
        async with self._transaction_scope():
            setting = await self.repo.create_or_update_setting(
                key="web_orders_enabled",
                value_bool=enabled,
                description="Toggle receiving online orders from web menu"
            )
            
            # 4. Emit WebSocket Event for real-time UI
            from app.core.events import order_events_manager
            
            await order_events_manager.emit({
                "type": "SETTING_UPDATED",
                "data": {
                    "key": "web_orders_enabled",
                    "value_bool": enabled
                }
            })

            # Invalidate Cache
            if self.redis:
                try:
                    await self.redis.setex("settings:web_orders_enabled", 3600, str(enabled).lower())
                    await self.redis.delete("settings:menu_checkout")
                except Exception as exc:  # noqa: BLE001
                    logger.warning("Web-order settings cache update failed: %s", exc)
            
            logger.info(f"Web orders status toggled to: {enabled}")
            return setting

    async def get_payment_settings(self) -> schemas.PaymentSettingsResponse:
        keys = (self.INSTAPAY_ENABLED, self.INSTAPAY_ACCOUNT, self.WALLET_ENABLED,
                self.WALLET_NUMBER, self.PAYMENT_ACCOUNT_NAME)
        values = await self.repo.get_settings(keys)
        text = lambda key: (values.get(key).value_text or "") if values.get(key) else ""
        flag = lambda key: bool(values.get(key) and values.get(key).value_bool)
        return schemas.PaymentSettingsResponse(
            instapay_enabled=flag(self.INSTAPAY_ENABLED),
            instapay_account=text(self.INSTAPAY_ACCOUNT).strip() or DEFAULT_TRANSFER_NUMBER,
            wallet_enabled=flag(self.WALLET_ENABLED),
            wallet_number=(
                DEFAULT_WALLET_NUMBER
                if text(self.WALLET_NUMBER).strip() in ("", DEFAULT_TRANSFER_NUMBER)
                else text(self.WALLET_NUMBER).strip()
            ),
            payment_account_name=text(self.PAYMENT_ACCOUNT_NAME),
        )

    async def get_loyalty_settings(self) -> schemas.LoyaltySettingsResponse:
        row = await self.repo.get_setting(self.LOYALTY_RULES)
        if not row or not row.value_text:
            return schemas.LoyaltySettingsResponse()
        try:
            data = schemas.LoyaltySettingsUpdate.model_validate(json.loads(row.value_text))
        except (ValueError, TypeError) as exc:
            logger.error("Invalid loyalty rules stored in app_settings: %s", type(exc).__name__)
            return schemas.LoyaltySettingsResponse()
        return schemas.LoyaltySettingsResponse(
            **data.model_dump(), configured=bool(data.tiers), active=data.enabled and bool(data.tiers),
            redemption_active=data.redemption_enabled and bool(data.redemption_rules),
        )

    async def update_loyalty_settings(self, data: schemas.LoyaltySettingsUpdate) -> schemas.LoyaltySettingsResponse:
        async with self._transaction_scope():
            for rule in data.redemption_rules:
                if rule.reward_type != "free_product":
                    continue
                product = await self.db.scalar(select(Product).where(Product.id == rule.product_id).options(
                    selectinload(Product.variants), selectinload(Product.category),
                ))
                if not product or product.is_deleted or not product.is_available or not product.category \
                        or not product.category.is_active or product.category.is_deleted \
                        or not any(variant.id == rule.variant_id and not variant.is_deleted and variant.price > 0
                                   for variant in product.variants):
                    raise ValidationError("اختر صنفًا وحجمًا متاحين لقاعدة الصنف المجاني")
            await self.repo.create_or_update_text_setting(
                self.LOYALTY_RULES, data.model_dump_json(), "Customer loyalty earning rules",
            )
            await self.db.flush()
        return await self.get_loyalty_settings()

    async def update_payment_settings(self, data: schemas.PaymentSettingsUpdate) -> schemas.PaymentSettingsResponse:
        async with self._transaction_scope():
            for key, enabled in ((self.INSTAPAY_ENABLED, data.instapay_enabled),
                                 (self.WALLET_ENABLED, data.wallet_enabled)):
                await self.repo.create_or_update_setting(key, enabled, "Enable menu payment method")
            for key, value in ((self.INSTAPAY_ACCOUNT, data.instapay_account),
                               (self.WALLET_NUMBER, data.wallet_number),
                               (self.PAYMENT_ACCOUNT_NAME, data.payment_account_name)):
                await self.repo.create_or_update_text_setting(key, value.strip(), "Public transfer details")
            await self.db.flush()
        if self.redis:
            try:
                await self.redis.delete("settings:menu_checkout")
            except Exception as exc:  # noqa: BLE001
                logger.warning("Menu-checkout cache invalidation failed: %s", exc)
        return await self.get_payment_settings()

    async def get_menu_checkout_settings(self) -> schemas.MenuCheckoutSettings:
        from sqlalchemy import func, select

        from app.core.business_calendar import (
            get_current_business_date,
            is_weekly_holiday,
        )
        from app.modules.shifts.models import CashierShift
        if self.redis:
            try:
                cached = await self.redis.get("settings:menu_checkout")
                if cached:
                    return schemas.MenuCheckoutSettings.model_validate_json(cached)
            except Exception as exc:  # noqa: BLE001
                logger.warning("Menu-checkout cache read failed: %s", exc)
        payment = await self.get_payment_settings()
        if is_weekly_holiday():
            enabled, reason, message = False, "weekly_holiday", "النهارده إجازتنا الأسبوعية. مستنيينك بكرة بإذن الله."
        else:
            active = await self.db.scalar(select(func.count(CashierShift.id)).where(
                CashierShift.target_date == get_current_business_date(), CashierShift.end_time.is_(None))) or 0
            manually_enabled = await self.get_web_orders_status()
            if not active:
                enabled, reason, message = False, "closed", "المطعم مش شغال دلوقتي. الطلب هيفتح مع بداية الشيفت."
            elif not manually_enabled:
                enabled, reason, message = False, "busy", "عندنا ضغط طلبات دلوقتي. جرّب تطلب كمان ربع ساعة."
            else:
                enabled, reason, message = True, "open", "الطلبات متاحة"
        result = schemas.MenuCheckoutSettings(
            **payment.model_dump(), ordering_enabled=enabled,
            ordering_reason=reason, ordering_message=message,
        )
        if self.redis:
            try:
                await self.redis.setex("settings:menu_checkout", 30, result.model_dump_json())
            except Exception as exc:  # noqa: BLE001
                logger.warning("Menu-checkout cache write failed: %s", exc)
        return result
