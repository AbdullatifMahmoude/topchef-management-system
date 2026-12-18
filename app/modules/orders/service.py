import contextlib
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.business_calendar import is_weekly_holiday
from app.core.enums import OrderSource, OrderStatus, OrderType, PaymentMethod, UserRole
from app.core.events import order_events_manager, queue_delivery_order_change
from app.core.exceptions import AuthorizationError, NotFoundError, ValidationError
from app.core.protocols import (
    CacheStore,
    OfferServiceInterface,
    PricingServiceInterface,
)
from app.modules.customer.loyalty import award_order_points, reverse_order_points
from app.modules.offer.service import OfferService
from app.modules.orders import creation, editing, models, schemas
from app.modules.orders.notifications import (
    AccountOrderNotifications,
    OrderNotificationPort,
)
from app.modules.orders.repository import OrderRepository
from app.modules.orders.returns import current_return
from app.modules.pricing.service import PricingService
from app.modules.settings.service import SettingsService

__all__ = ["OrderService", "is_weekly_holiday", "order_events_manager"]


class OrderService:
    def __init__(
        self,
        db: AsyncSession,
        redis: CacheStore | None = None,
        pricing_service: PricingServiceInterface | None = None,
        offer_service: OfferServiceInterface | None = None,
        notification_service: OrderNotificationPort | None = None,
    ):
        self.db = db
        self.repository = OrderRepository(db)
        self.redis = redis
        self.pricing_service = pricing_service or PricingService(db)
        self.offer_service = offer_service or OfferService(db, redis=redis)
        self.settings_service = SettingsService(db, redis=redis)
        self.notifications = notification_service or AccountOrderNotifications(db)

    @contextlib.asynccontextmanager
    async def _transaction_scope(self):
        if self.db.in_transaction():
            yield
        else:
            async with self.db.begin():
                yield

    async def _require_assignable_captain(self, captain_id: int) -> None:
        from app.core.config import settings
        from app.modules.users.models import User

        checks_availability = settings.delivery_app_enabled
        field = User.delivery_availability if checks_availability else User.id
        value = await self.db.scalar(select(field).where(
            User.id == captain_id, User.role == UserRole.DELIVERY,
            User.is_active.is_(True), User.is_deleted.is_(False),
        ).with_for_update())
        if value is None:
            raise ValidationError("المندوب المختار غير متاح")
        if not checks_availability:
            return
        if value == "break":
            raise ValidationError("المندوب في استراحة حاليًا. اختار مندوب تاني")
        if value != "online":
            raise ValidationError("المندوب غير متصل حاليًا. اختار مندوب متصل وجاهز")

    async def _validate_order_items(self, items: list[schemas.OrderItemCreate]):
        """Validate products exist and are available."""
        from app.modules.menu.service import ProductService

        product_ids = [item.product_id for item in items]
        if not product_ids:
            raise ValidationError("أضف صنفًا واحدًا على الأقل قبل إرسال الطلب")

        menu_service = ProductService(self.db)
        products = await menu_service.get_products_by_ids(product_ids)
        products_by_id = {p.id: p for p in products}

        for item in items:
            if item.product_id not in products_by_id:
                raise ValidationError("أحد الأصناف لم يعد موجودًا. حدّث المنيو وحاول تاني")

            product = products_by_id[item.product_id]
            if not product.is_available:
                raise ValidationError(f"الصنف «{product.product_name}» غير متاح حاليًا")
            if getattr(product, "is_temporarily_unavailable", False):
                raise ValidationError(f"الصنف «{product.product_name}» غير متاح لباقي يوم العمل. احذفه من السلة وحاول تاني")
            if not product.category or not product.category.is_active or product.category.is_deleted:
                raise ValidationError(f"قسم الصنف «{product.product_name}» غير متاح حاليًا")

            requested_price = Decimal(str(item.unit_price)).quantize(Decimal("0.01"))
            allowed_prices = {
                Decimal(str(variant.price)).quantize(Decimal("0.01"))
                for variant in product.variants
                if not variant.is_deleted
            }
            if requested_price not in allowed_prices:
                raise ValidationError(f"سعر الصنف «{product.product_name}» اتغير. حدّث المنيو واختاره من جديد")

    async def create_order(
        self,
        order_data: schemas.OrderCreate,
        current_user_id: int | None = None,
        redeeming_customer: dict | None = None,
    ) -> models.Order:
        import asyncio as _asyncio

        from sqlalchemy.exc import OperationalError as _OperationalError

        from app.core.logging import logger as _logger

        _max_retries = 3
        for _attempt in range(_max_retries):
            try:
                return await self._create_order_inner(order_data, current_user_id, redeeming_customer)
            except _OperationalError as exc:
                if "database is locked" in str(exc).lower() and _attempt < _max_retries - 1:
                    _logger.warning(
                        "Database locked during order creation (attempt %d/%d). Retrying in %.1fs...",
                        _attempt + 1, _max_retries, 0.5 * (_attempt + 1),
                    )
                    await _asyncio.sleep(0.5 * (_attempt + 1))
                else:
                    raise

    async def _create_order_inner(
        self,
        order_data: schemas.OrderCreate,
        current_user_id: int | None = None,
        redeeming_customer: dict | None = None,
    ) -> models.Order:
        return await creation.create_order_inner(self, order_data, current_user_id, redeeming_customer)

    async def get_order(self, order_id: int) -> models.Order:
        order = await self.repository.get_by_id(order_id)
        if not order:
            raise NotFoundError(f"Order with ID {order_id}")
        return order

    async def list_orders_paginated(
        self,
        source: str | None = None,
        status: str | None = None,
        order_type: str | None = None,
        is_printed: bool | None = None,
        page: int = 1,
        page_size: int = 50,
        cashier_id: int | None = None,
        shift=None,
        payment_method: PaymentMethod | None = None,
        search: str | None = None,
    ) -> tuple[int, list[models.Order]]:
        return await self.repository.list_orders_paginated(
            source=source,
            status=status,
            order_type=order_type,
            is_printed=is_printed,
            page=page,
            page_size=page_size,
            cashier_id=cashier_id,
            shift=shift,
            payment_method=payment_method,
            search=search,
        )

    async def list_orders(self, cashier_id: int | None = None, **kwargs) -> list[models.Order]:
        return await self.repository.list_orders(cashier_id=cashier_id, **kwargs)

    async def list_orders_for_business_day(
        self,
        source: str | None = None,
        status: str | None = None,
        order_type: str | None = None,
        cashier_id: int | None = None,
    ) -> list[models.Order]:
        return await self.repository.list_dashboard_orders(
            source=source,
            status=status,
            order_type=order_type,
            cashier_id=cashier_id,
        )

    async def mark_order_printed(self, order_id: int) -> models.Order:
        async with self._transaction_scope():
            order = await self.get_order(order_id)
            order.is_printed = True
            await self.repository.save(order)
            completed_order = await self.get_order(order.id)
            completed_schema = schemas.OrderResponse.model_validate(completed_order)
            payload_data = completed_schema.model_dump(mode='json')
            await order_events_manager.emit({
                "type": "ORDER_UPDATED",
                "event": "order.updated",
                "data": payload_data,
            })
            return completed_order

    async def request_cancellation(
        self, order_id: int, current_user_id: int, *, delivery_attempt: int | None = None,
    ) -> models.OrderCancellationRequest:
        async with self._transaction_scope():
            order = await self.db.scalar(select(models.Order).where(
                models.Order.id == order_id, models.Order.is_deleted.is_(False),
            ).with_for_update().execution_options(populate_existing=True))
            if order is None:
                raise NotFoundError(f"Order with ID {order_id}")
            if not order.can_transition_to(OrderStatus.CANCELLED):
                raise ValidationError("لا يمكن إلغاء طلب بحالته الحالية")
            returned = await current_return(self.db, order) if order.order_status == OrderStatus.OUT_FOR_DELIVERY else None
            if delivery_attempt is not None:
                if order.created_by_user_id != current_user_id:
                    raise AuthorizationError("لا يمكنك تعديل طلب كاشير آخر")
                if order.delivery_attempt != delivery_attempt or returned is None:
                    raise ValidationError("محاولة التوصيل اتغيّرت. حدّث الطلب")
            if returned and returned.returned_at is None:
                raise ValidationError("أكد رجوع الطلب للفرع قبل طلب الإلغاء")
            pending = await self.db.scalar(select(models.OrderCancellationRequest).where(
                models.OrderCancellationRequest.order_id == order_id,
                models.OrderCancellationRequest.status == "pending",
            ).with_for_update())
            if pending:
                return pending
            request = models.OrderCancellationRequest(
                order_id=order_id, requested_by_user_id=current_user_id, status="pending",
            )
            self.db.add(request)
            await self.db.flush()
        await self.db.commit()
        await order_events_manager.emit({
            "type": "CANCELLATION_REQUEST_UPDATED", "data": {"order_id": order_id},
        }, channel="admin")
        return request

    async def list_pending_cancellations(self) -> list[dict]:
        from app.modules.users.models import User

        rows = (await self.db.execute(
            select(models.OrderCancellationRequest, models.Order.order_number, User.full_name, User.username)
            .join(models.Order, models.Order.id == models.OrderCancellationRequest.order_id)
            .join(User, User.id == models.OrderCancellationRequest.requested_by_user_id)
            .where(models.OrderCancellationRequest.status == "pending")
            .order_by(models.OrderCancellationRequest.requested_at.desc())
        )).all()
        return [
            {
                "id": request.id, "order_id": request.order_id, "order_number": order_number,
                "requester_name": full_name or username, "status": request.status,
                "requested_at": request.requested_at,
            }
            for request, order_number, full_name, username in rows
        ]

    async def reject_cancellation(self, request_id: int, admin_id: int) -> None:
        async with self._transaction_scope():
            request = await self.db.scalar(select(models.OrderCancellationRequest).where(
                models.OrderCancellationRequest.id == request_id,
            ).with_for_update())
            if not request or request.status != "pending":
                raise ValidationError("طلب الإلغاء غير موجود أو تمت مراجعته")
            request.status = "rejected"
            request.decided_by_user_id = admin_id
            request.decided_at = datetime.now(timezone(timedelta(hours=3))).replace(tzinfo=None)
            await self.db.flush()
        await self.db.commit()
        await order_events_manager.emit({
            "type": "CANCELLATION_REQUEST_UPDATED", "data": {"order_id": request.order_id},
        })

    async def approve_cancellation(self, request_id: int, admin_id: int) -> models.Order:
        request = await self.db.get(models.OrderCancellationRequest, request_id)
        if not request:
            raise ValidationError("طلب الإلغاء غير موجود")
        return await self.update_order_status(
            request.order_id, schemas.OrderUpdate(order_status=OrderStatus.CANCELLED),
            current_user_id=admin_id, cancellation_request_id=request_id,
        )

    async def update_order_status(
        self,
        order_id: int,
        update_data: schemas.OrderUpdate,
        current_user_id: int | None = None,
        cancellation_request_id: int | None = None,
        *,
        commit_before_event: bool = False,
    ) -> models.Order:
        from app.core.config import settings

        async with self._transaction_scope():
            await self.db.scalar(select(models.Order).where(models.Order.id == order_id)
                                 .with_for_update().execution_options(populate_existing=True))
            order = await self.get_order(order_id)
            previous_captain = order.delivery_person_id
            if (settings.delivery_app_enabled and order.order_type == OrderType.DELIVERY and not commit_before_event
                    and update_data.order_status in (OrderStatus.OUT_FOR_DELIVERY, OrderStatus.DELIVERED)
                    and (order.delivery_ready_at or order.order_status == OrderStatus.CONFIRMED)
                    and update_data.order_status != order.order_status):
                raise ValidationError("الكابتن يؤكد استلام وتسليم هذا الطلب من تطبيق الدليفري")
            if (not settings.delivery_app_enabled and update_data.order_status == OrderStatus.DELIVERED
                    and order.order_status == OrderStatus.OUT_FOR_DELIVERY
                    and order.delivery_ready_at and await current_return(self.db, order)):
                raise ValidationError("الطلب عليه بلاغ تعذّر. راجعه من مرتجعات الدليفري")
            if update_data.digital_payment_verified and not (
                update_data.order_status == OrderStatus.CONFIRMED
                and order.order_status == OrderStatus.NEW
                and order.payment_method in (PaymentMethod.INSTAPAY, PaymentMethod.WALLET)
            ):
                raise ValidationError("تأكيد التحويل متاح عند قبول طلب رقمي جديد فقط")
            actor = None
            if update_data.order_status == OrderStatus.CANCELLED:
                if order.order_status == OrderStatus.OUT_FOR_DELIVERY:
                    returned = await current_return(self.db, order)
                    if returned and returned.returned_at is None:
                        raise ValidationError("أكد رجوع الطلب للفرع قبل الإلغاء")
                from app.modules.shifts.cash_custody import (
                    assert_financial_change_clear,
                    reverse_for_cancellation,
                )
                from app.modules.users.models import User

                actor = await self.db.get(User, current_user_id) if current_user_id else None
                if actor and actor.role == UserRole.ADMIN and order.order_status == OrderStatus.DELIVERED:
                    await reverse_for_cancellation(self.db, order, actor)
                else:
                    await assert_financial_change_clear(self.db, order)
            if "delivery_person_id" in update_data.model_fields_set and update_data.delivery_person_id != order.delivery_person_id:
                from app.modules.shifts.cash_custody import (
                    assert_financial_change_clear,
                )
                await assert_financial_change_clear(self.db, order)
                if order.delivery_ready_at and order.order_status == OrderStatus.OUT_FOR_DELIVERY:
                    raise ValidationError("لا يمكن تغيير الكابتن بعد استلام الطلب")
                if update_data.delivery_person_id is not None:
                    await self._require_assignable_captain(update_data.delivery_person_id)
                order.delivery_ready_at = None
            pending_cancellation = await self.db.scalar(select(models.OrderCancellationRequest).where(
                models.OrderCancellationRequest.order_id == order_id,
                models.OrderCancellationRequest.status == "pending",
            ).with_for_update().execution_options(populate_existing=True))
            if cancellation_request_id and (
                not pending_cancellation or pending_cancellation.id != cancellation_request_id
                or update_data.order_status != OrderStatus.CANCELLED
            ):
                raise ValidationError("طلب الإلغاء غير موجود أو تمت مراجعته")
            status_changed = bool(update_data.order_status and order.order_status != update_data.order_status)
            if update_data.order_status and order.order_status != update_data.order_status:
                if update_data.order_status == OrderStatus.CONFIRMED and order.order_source == OrderSource.ONLINE:
                    from app.modules.shifts.cash_custody import active_shift
                    from app.modules.users.models import User

                    actor = await self.db.get(User, current_user_id) if current_user_id else None
                    if actor and actor.role == UserRole.CASHIER:
                        await active_shift(self.db, actor.id)
                    if order.payment_method in (PaymentMethod.INSTAPAY, PaymentMethod.WALLET):
                        if not update_data.digital_payment_verified or not actor or actor.role != UserRole.CASHIER:
                            raise ValidationError("الكاشير لازم يتأكد إن التحويل وصل قبل قبول الطلب")
                        order.digital_payment_verified_at = datetime.now(UTC)
                        order.digital_payment_verified_by_user_id = actor.id
                target_rider_id = update_data.delivery_person_id or order.delivery_person_id
                if (
                    update_data.order_status == OrderStatus.CONFIRMED
                    and order.order_type == OrderType.DELIVERY
                    and not target_rider_id
                ):
                    raise ValidationError("يجب إسناد مندوب قبل قبول طلب الدليفري")
                if order.order_type == OrderType.DELIVERY and target_rider_id and update_data.order_status != OrderStatus.CANCELLED:
                    from app.modules.users.models import User
                    rider = await self.db.get(User, target_rider_id)
                    if not rider or rider.role != UserRole.DELIVERY or not rider.is_active or rider.is_deleted:
                        raise ValidationError("المندوب المختار غير متاح")
                if update_data.order_status == OrderStatus.OUT_FOR_DELIVERY and not target_rider_id:
                    raise ValidationError("A delivery rider must be assigned before dispatch")
                admin_cancel_delivered = (
                    update_data.order_status == OrderStatus.CANCELLED
                    and order.order_status == OrderStatus.DELIVERED
                    and actor and actor.role == UserRole.ADMIN
                )
                if not admin_cancel_delivered and not order.can_transition_to(update_data.order_status):
                    raise ValidationError(f"Invalid status transition from {order.order_status} to {update_data.order_status}")

                if (
                    update_data.order_status == OrderStatus.CONFIRMED
                    and order.order_source == OrderSource.ONLINE
                    and not order.created_by_user_id
                    and current_user_id
                ):
                    order.created_by_user_id = current_user_id

            updated_order = await self.repository.update(order, update_data, changed_by_user_id=current_user_id)
            if status_changed and pending_cancellation:
                if updated_order.order_status == OrderStatus.CANCELLED:
                    pending_cancellation.status = "approved"
                elif updated_order.order_status in (OrderStatus.COMPLETED, OrderStatus.DELIVERED):
                    pending_cancellation.status = "rejected"
                if pending_cancellation.status != "pending":
                    pending_cancellation.decided_by_user_id = current_user_id
                    pending_cancellation.decided_at = datetime.now(timezone(timedelta(hours=3))).replace(tzinfo=None)
            await self.db.flush()
            if status_changed and updated_order.order_status == OrderStatus.CONFIRMED:
                if updated_order.loyalty_status == "reserved":
                    updated_order.loyalty_status = "consumed"
                await award_order_points(self.db, updated_order)
            elif status_changed and updated_order.order_status == OrderStatus.CANCELLED:
                if updated_order.loyalty_status in ("reserved", "consumed"):
                    updated_order.loyalty_status = "reversed"
                await reverse_order_points(self.db, updated_order.id)
            completed_order = await self.get_order(updated_order.id)
            completed_schema = schemas.OrderResponse.model_validate(completed_order)
            payload_data = completed_schema.model_dump(mode='json')
            await self.notifications.enqueue(payload_data, "status_changed" if status_changed else "updated")
            if completed_order.order_type == OrderType.DELIVERY:
                queue_delivery_order_change(self.db, previous_captain, completed_order.delivery_person_id)
        if commit_before_event or (pending_cancellation and pending_cancellation.status != "pending"):
            await self.db.commit()
        await order_events_manager.emit({
            "type": "ORDER_UPDATED",
            "event": "order.updated",
            "data": payload_data,
        })
        if pending_cancellation and pending_cancellation.status != "pending":
            await order_events_manager.emit({
                "type": "CANCELLATION_REQUEST_UPDATED", "data": {"order_id": order_id},
            })
        return completed_order

    async def update_order(
        self,
        order_id: int,
        update_data: schemas.OrderUpdateFull,
        current_user_id: int | None = None,
    ) -> models.Order:
        return await editing.update_order_full(self, order_id, update_data, current_user_id)

    @staticmethod
    def _apply_resolved_address(order, update_data, address) -> None:
        editing.apply_resolved_address(order, update_data, address)

    async def get_today_stats(self) -> dict:
        return await self.repository.get_today_stats()
