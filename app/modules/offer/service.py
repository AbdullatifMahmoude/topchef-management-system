import contextlib
import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import NotFoundError, ValidationError
from app.core.logging import logger
from app.modules.offer.evaluator import (
    evaluate_and_apply_offer,
    parse_offer_time,
    validate_offer_configuration,
)
from app.modules.offer.repository import OfferRepository
from app.modules.offer.schemas import (
    ApplyOfferResponse,
    OfferAnalyticsResponse,
    OfferCreate,
    OfferResponse,
    OfferUpdate,
    OfferUsageActivity,
)

__all__ = ["OfferService", "parse_offer_time"]


class OfferService:
    def __init__(self, db: AsyncSession, redis=None):
        self.db = db
        self.redis = redis
        self.repository = OfferRepository(db)

    @contextlib.asynccontextmanager
    async def _transaction_scope(self):
        if self.db.in_transaction():
            yield
        else:
            async with self.db.begin():
                yield

    async def _invalidate_cache(self, offer=None):
        if self.redis:
            try:
                await self.redis.incr("offers:version")
                if offer:
                    await self.redis.delete(f"offer:code:{offer.code}")
                    await self.redis.delete(f"offer:id:{offer.offer_id}")
            except Exception as e:  # noqa: BLE001
                logger.warning(f"Redis error invalidating offers cache: {e}")

    async def _emit_offer_change(self, action: str, offer_id: int) -> None:
        try:
            from app.core.events import order_events_manager
            await order_events_manager.emit({
                "type": "OFFER_UPDATED",
                "data": {"id": offer_id, "action": action},
            })
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"Could not broadcast offer update {offer_id}: {exc}")

    async def _get_cached_offer(self, key_prefix: str, identifier: str) -> OfferResponse | None:
        if not self.redis:
            return None
        try:
            cache_key = f"offer:{key_prefix}:{identifier}"
            cached = await self.redis.get(cache_key)
            if cached:
                data = json.loads(cached)
                offer = OfferResponse(**data)
                cairo_now = datetime.now(ZoneInfo("Africa/Cairo")).replace(tzinfo=None)
                if offer.is_active and offer.valid_to < cairo_now:
                    return None
                return offer
        except Exception as e:  # noqa: BLE001
            logger.warning(f"Redis error reading granular offer cache {identifier}: {e}")
        return None

    async def _cache_offer(self, offer_res: OfferResponse):
        if not self.redis:
            return
        try:
            data = json.dumps(offer_res.model_dump(mode='json'))
            await self.redis.setex(f"offer:code:{offer_res.code}", 3600, data)
            await self.redis.setex(f"offer:id:{offer_res.offer_id}", 3600, data)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"Redis error caching offer {offer_res.code}: {e}")

    async def _resolve_products(self, product_ids: list[int]):
        if not product_ids:
            return []
        from app.modules.menu.models import Product
        unique_ids = list(dict.fromkeys(product_ids))
        products = list((await self.db.execute(select(Product).where(
            Product.id.in_(unique_ids),
            Product.is_deleted == False,
            Product.is_available == True,
        ))).scalars().all())
        if len(products) != len(unique_ids):
            raise ValidationError("بعض الأصناف المختارة غير موجودة أو موقوفة")
        return products

    @staticmethod
    def _validate_configuration(offer) -> None:
        validate_offer_configuration(offer)

    async def create_offer(self, offer_data: OfferCreate) -> OfferResponse:
        async with self._transaction_scope():
            offer_data.code = offer_data.code.strip().upper()
            existing_offer = await self.repository.get_by_code(offer_data.code)
            if existing_offer:
                raise ValidationError(f"Offer with code '{offer_data.code}' already exists")

            offer = await self.repository.create(offer_data)
            offer.products = await self._resolve_products(offer_data.product_ids)
            self._validate_configuration(offer)
            await self.db.flush()
            logger.info(f"Offer created: code='{offer.code}', type='{offer.discount_type}'")
            await self._invalidate_cache(offer)

        if self.db.in_transaction():
            await self.db.commit()
        await self._invalidate_cache(offer)
        response = OfferResponse.model_validate(offer)
        await self._emit_offer_change("created", offer.offer_id)
        return response

    async def list_all_offers(self, only_active: bool = False) -> list[OfferResponse]:
        version = "1"
        if self.redis:
            try:
                version = await self.redis.get("offers:version") or "1"
            except Exception as exc:  # noqa: BLE001
                logger.warning("Offer version cache read failed: %s", exc)

        cache_key = f"offers:{'active' if only_active else 'all'}:v{version}"

        if self.redis:
            try:
                cached = await self.redis.get(cache_key)
                if cached:
                    data = json.loads(cached)
                    return [OfferResponse(**item) for item in data]
            except Exception as e:  # noqa: BLE001
                logger.warning(f"Redis error reading offers: {e}")

        async with self._transaction_scope():
            offers = await self.repository.list_offers(only_active=only_active)

            if not only_active:
                for offer in offers:
                    offer.deactivate_if_expired()
                    offer.deactivate_if_usage_full()
                await self.db.flush()

            response = [OfferResponse.model_validate(offer) for offer in offers]

            if self.redis:
                try:
                    serializable = [o.model_dump(mode='json') for o in response]
                    await self.redis.setex(cache_key, 300, json.dumps(serializable))
                except Exception as e:  # noqa: BLE001
                    logger.warning(f"Redis error writing offers cache: {e}")

        return response

    async def get_analytics(self) -> OfferAnalyticsResponse:
        egypt_tz = ZoneInfo("Africa/Cairo")
        local_now = datetime.now(egypt_tz)
        start_local = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
        start_utc = start_local.astimezone(UTC).replace(tzinfo=None)
        end_utc = (start_local + timedelta(days=1)).astimezone(UTC).replace(tzinfo=None)
        offers = await self.repository.list_offers(only_active=False)
        now = datetime.now(egypt_tz).replace(tzinfo=None)
        active_now = sum(1 for offer in offers if offer.is_active and offer.valid_from <= now <= offer.valid_to and not offer.is_usage_limit_reached())
        scheduled = sum(1 for offer in offers if offer.is_active and offer.valid_from > now)
        stopped_or_ended = len(offers) - active_now - scheduled
        redemptions, total_discount, rows = await self.repository.usage_analytics(start_utc, end_utc)
        activity = [OfferUsageActivity(
            offer_name=display_name or code,
            offer_code=code,
            customer_phone=usage.customer_phone,
            cashier_name=full_name,
            order_id=usage.order_id,
            discount_amount=usage.discount_amount,
            applied_at=usage.applied_at,
        ) for usage, display_name, code, full_name in rows]
        return OfferAnalyticsResponse(
            active_now=active_now, scheduled=scheduled, stopped_or_ended=stopped_or_ended,
            redemptions_today=redemptions, discounts_today=total_discount,
            recent_activity=activity,
        )

    async def get_offer_by_id(self, offer_id: int, check_cache: bool = True) -> OfferResponse:
        if check_cache and self.redis:
            cached = await self._get_cached_offer("id", str(offer_id))
            if cached:
                return cached

        async with self._transaction_scope():
            offer = await self.repository.get_by_id(offer_id)
            if not offer:
                raise NotFoundError(f"Offer with id:{offer_id}")

            deactivated_exp = offer.deactivate_if_expired()
            deactivated_usage = offer.deactivate_if_usage_full()

            if deactivated_exp or deactivated_usage:
                logger.info(f"Offer code '{offer.code}' deactivated automatically on access.")
                await self.db.flush()
                await self._invalidate_cache(offer)

            response = OfferResponse.model_validate(offer)
            if check_cache:
                await self._cache_offer(response)
            return response

    async def get_offer_by_code(self, code: str, check_cache: bool = True) -> OfferResponse:
        if check_cache and self.redis:
            cached = await self._get_cached_offer("code", code)
            if cached:
                return cached

        async with self._transaction_scope():
            offer = await self.repository.get_by_code(code)
            if not offer:
                raise NotFoundError(f"Offer code '{code}'")

            deactivated_exp = offer.deactivate_if_expired()
            deactivated_usage = offer.deactivate_if_usage_full()

            if deactivated_exp or deactivated_usage:
                logger.info(f"Offer code '{offer.code}' deactivated automatically on access.")
                await self.db.flush()
                await self._invalidate_cache(offer)

            response = OfferResponse.model_validate(offer)
            if check_cache:
                await self._cache_offer(response)
            return response

    async def update_offer(self, offer_id: int, offer_data: OfferUpdate) -> OfferResponse:
        async with self._transaction_scope():
            offer = await self.repository.get_by_id(offer_id)
            if not offer:
                raise NotFoundError(f"Offer with id:{offer_id}")

            update_dict = offer_data.model_dump(exclude_unset=True)
            product_ids = update_dict.pop("product_ids", None)
            if update_dict.get("code"):
                update_dict["code"] = update_dict["code"].strip().upper()
                duplicate = await self.repository.get_by_code(update_dict["code"])
                if duplicate and duplicate.offer_id != offer_id:
                    raise ValidationError(f"Offer with code '{update_dict['code']}' already exists")
            for key in ["valid_from", "valid_to"]:
                if isinstance(update_dict.get(key), datetime):
                    update_dict[key] = update_dict[key].replace(tzinfo=None)

            offer.update_info(update_dict)
            if product_ids is not None:
                offer.products = await self._resolve_products(product_ids)
            self._validate_configuration(offer)

            await self.db.flush()
            logger.info(f"Offer updated: id={offer_id}, code='{offer.code}'")
            await self._invalidate_cache(offer)

        if self.db.in_transaction():
            await self.db.commit()
        await self._invalidate_cache(offer)
        response = OfferResponse.model_validate(offer)
        await self._emit_offer_change("updated", offer.offer_id)
        return response

    async def delete_offer(self, offer_id: int) -> bool:
        async with self._transaction_scope():
            offer = await self.repository.get_by_id(offer_id)
            if not offer:
                raise NotFoundError(f"Offer with id:{offer_id}")

            await self.repository.delete(offer)
            logger.info(f"Offer deleted: id={offer_id}")
            await self._invalidate_cache(offer)
            deleted_id = offer.offer_id
        if self.db.in_transaction():
            await self.db.commit()
        await self._invalidate_cache(offer)
        await self._emit_offer_change("deleted", deleted_id)
        return True

    async def apply_offer(
        self,
        code: str,
        subtotal: Decimal,
        items: list | None = None,
        customer_phone: str | None = None,
        cashier_id: int | None = None,
        commit_usage: bool = False,
        order_id: int | None = None,
        existing_order_id: int | None = None,
    ) -> ApplyOfferResponse:
        """Delegate offer validation, calculation, and atomic usage tracking to evaluator."""
        return await evaluate_and_apply_offer(
            self,
            code=code,
            subtotal=subtotal,
            items=items,
            customer_phone=customer_phone,
            cashier_id=cashier_id,
            commit_usage=commit_usage,
            order_id=order_id,
            existing_order_id=existing_order_id,
        )
