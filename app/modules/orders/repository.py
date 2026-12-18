from datetime import UTC, date, datetime, timedelta, timezone
from hashlib import sha256
from uuid import UUID

from sqlalchemy import Integer, and_, case, cast, desc, func, literal, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.business_calendar import (
    ORDER_STORAGE_TZ,
    business_day_start_in_order_storage,
    get_current_business_date,
    holiday_name,
    is_weekly_holiday,
    previous_business_date,
)
from app.core.enums import OrderSource, OrderStatus, OrderType, PaymentMethod
from app.modules.offer.models import OfferUsage
from app.modules.orders import models, schemas
from app.modules.shifts.models import CashierShift


def _offer_load_option():
    return selectinload(models.Order.offer_usage).selectinload(OfferUsage.offer)

class OrderRepository:
    def __init__(self, db: AsyncSession):
        self.db = db

    def get_business_date(self) -> date:
        return get_current_business_date()


    async def get_by_id(self, order_id: int) -> models.Order | None:
        query = select(models.Order).options(
            selectinload(models.Order.items).selectinload(models.OrderItem.product),
            selectinload(models.Order.creator),
            selectinload(models.Order.delivery_person),
            selectinload(models.Order.address),
            selectinload(models.Order.modifications),
            _offer_load_option()
        ).where(
            models.Order.id == order_id,
            models.Order.is_deleted == False
        )
        result = await self.db.execute(query)
        return result.scalars().first()

    async def get_by_idempotency_key(self, key: str) -> models.Order | None:
        query = select(models.Order).options(
            selectinload(models.Order.items).selectinload(models.OrderItem.product),
            selectinload(models.Order.creator),
            selectinload(models.Order.delivery_person),
            selectinload(models.Order.address),
            _offer_load_option()
        ).where(
            models.Order.idempotency_key == key,
            models.Order.is_deleted == False
        )
        result = await self.db.execute(query)
        return result.scalars().first()

    async def get_by_number(self, order_number: str, order_date: date | None = None) -> models.Order | None:
        if order_date is None:
            order_date = self.get_business_date()
        query = select(models.Order).options(
            selectinload(models.Order.items).selectinload(models.OrderItem.product),
            selectinload(models.Order.creator),
            selectinload(models.Order.delivery_person),
            selectinload(models.Order.address),
            _offer_load_option()
        ).where(
            models.Order.order_number == order_number,
            models.Order.order_date == order_date,
            models.Order.is_deleted == False
        )
        result = await self.db.execute(query)
        return result.scalars().first()

    async def list_orders_paginated(
        self,
        source: OrderSource | None = None,
        status: OrderStatus | None = None,
        order_type: OrderType | None = None,
        is_printed: bool | None = None,
        page: int = 1,
        page_size: int = 50,
        cashier_id: int | None = None,
        shift: CashierShift | None = None,
        payment_method: PaymentMethod | None = None,
        search: str | None = None,
    ) -> tuple[int, list[models.Order]]:

        """Get paginated orders."""
        query = select(models.Order).options(
            selectinload(models.Order.items).selectinload(models.OrderItem.product),
            selectinload(models.Order.creator),
            selectinload(models.Order.delivery_person),
            selectinload(models.Order.address),
            selectinload(models.Order.modifications),
            _offer_load_option()
        )
        filters = [models.Order.is_deleted == False]
        if source:
            filters.append(models.Order.order_source == source)
        if status:
            filters.append(models.Order.order_status == status)
        if order_type:
            filters.append(models.Order.order_type == order_type)
        if is_printed is not None:
            filters.append(models.Order.is_printed == is_printed)
        if payment_method:
            filters.append(models.Order.payment_method == payment_method)
        if search:
            term = f"%{search.strip()}%"
            filters.append(or_(
                models.Order.order_number.ilike(term),
                models.Order.customer_name.ilike(term),
                models.Order.customer_phone.ilike(term),
            ))
        if cashier_id:
            filters.append(
                or_(
                    and_(models.Order.order_source == OrderSource.CASHIER, models.Order.created_by_user_id == cashier_id),
                    models.Order.order_source == OrderSource.ONLINE,
                )
            )
        if shift:
            start = shift.start_time
            end = shift.end_time
            start_local = start.replace(tzinfo=start.tzinfo or UTC).astimezone(ORDER_STORAGE_TZ).replace(tzinfo=None)
            end_local = end.replace(tzinfo=end.tzinfo or UTC).astimezone(ORDER_STORAGE_TZ).replace(tzinfo=None) if end else datetime.now(ORDER_STORAGE_TZ).replace(tzinfo=None)
            filters.extend((
                models.Order.created_by_user_id == shift.user_id,
                models.Order.created_at >= start_local,
                models.Order.created_at < end_local,
            ))
        else:
            filters.append(models.Order.order_date == self.get_business_date())

        query = query.where(*filters)
        count_query = select(func.count()).select_from(models.Order).where(*filters)
        
        total = await self.db.scalar(count_query) or 0
        
        # Paginate
        offset = (page - 1) * page_size
        query = query.order_by(desc(models.Order.created_at)).offset(offset).limit(page_size)
        
        result = await self.db.execute(query)
        return total, result.scalars().all()

    async def list_orders(
        self,
        source: OrderSource | None = None,
        status: OrderStatus | None = None,
        order_type: OrderType | None = None,
        is_printed: bool | None = None,
        cashier_id: int | None = None
    ) -> list[models.Order]:
        query = select(models.Order).options(
            selectinload(models.Order.items).selectinload(models.OrderItem.product),
            selectinload(models.Order.creator),
            selectinload(models.Order.delivery_person),
            selectinload(models.Order.address),
            selectinload(models.Order.modifications),
            _offer_load_option()
        ).where(models.Order.is_deleted == False)
        if source:
            query = query.where(models.Order.order_source == source)
        if status:
            query = query.where(models.Order.order_status == status)
        if order_type:
            query = query.where(models.Order.order_type == order_type)
        if is_printed is not None:
            query = query.where(models.Order.is_printed == is_printed)

        if cashier_id:
            from sqlalchemy import and_, or_
            query = query.where(
                or_(
                    and_(models.Order.order_source == OrderSource.CASHIER, models.Order.created_by_user_id == cashier_id),
                    models.Order.order_source == OrderSource.ONLINE,
                )
            )

        # Filter by the current business day.
        query = query.where(models.Order.order_date == self.get_business_date())

        query = query.order_by(desc(models.Order.created_at))
        
        result = await self.db.execute(query)
        return result.scalars().all()

    async def list_dashboard_orders(
        self,
        source: OrderSource | None = None,
        status: OrderStatus | None = None,
        order_type: OrderType | None = None,
        is_printed: bool | None = None,
        cashier_id: int | None = None,
    ) -> list[models.Order]:
        """Load only relationships rendered by the operational dashboard."""
        query = select(models.Order).options(
            selectinload(models.Order.items).selectinload(models.OrderItem.product),
        ).where(
            models.Order.is_deleted == False,
            models.Order.order_date == self.get_business_date(),
        )
        if source:
            query = query.where(models.Order.order_source == source)
        if status:
            query = query.where(models.Order.order_status == status)
        if order_type:
            query = query.where(models.Order.order_type == order_type)
        if is_printed is not None:
            query = query.where(models.Order.is_printed == is_printed)
        if cashier_id:
            from sqlalchemy import and_, or_
            query = query.where(
                or_(
                    and_(
                        models.Order.order_source == OrderSource.CASHIER,
                        models.Order.created_by_user_id == cashier_id,
                    ),
                    models.Order.order_source == OrderSource.ONLINE,
                )
            )
        result = await self.db.execute(query.order_by(desc(models.Order.created_at)))
        return result.scalars().all()

    async def get_next_order_number(self, business_date: date | None = None, *, device_id: UUID | None = None) -> str:
        """Atomically increment the per-terminal, per-business-day counter."""
        from app.core.config import settings

        business_date = business_date or self.get_business_date()
        prefix = sha256(device_id.bytes).hexdigest()[:32] if device_id else settings.TERMINAL_ID
        counter = models.DailyOrderCounter
        if self.db.get_bind().dialect.name == "sqlite":
            from sqlalchemy.dialects.sqlite import insert

            # Seed a bucket from its own legacy orders, including soft-deleted numbers.
            digits = cast(func.substr(models.Order.order_number, len(prefix) + 2), Integer)
            seed = select(literal(business_date), literal(prefix), func.coalesce(func.max(digits), 0) + 1).where(
                models.Order.order_date == business_date,
                func.substr(models.Order.order_number, 1, len(prefix) + 1) == f"{prefix}-",
            )
            statement = insert(counter).from_select(["business_date", "terminal_id", "last_value"], seed)
        else:
            from sqlalchemy.dialects.postgresql import insert

            statement = insert(counter).values(business_date=business_date, terminal_id=prefix, last_value=1)
        statement = statement.on_conflict_do_update(
            index_elements=["business_date", "terminal_id"],
            set_={"last_value": counter.last_value + 1},
        ).returning(counter.last_value)
        sequence_number = (await self.db.execute(statement)).scalar_one()
        return f"{prefix}-{sequence_number:04d}"

    async def save_in_transaction(self, order: models.Order) -> models.Order:
        """Adds to session without explicit commit (delegates to context manager)."""
        self.db.add(order)
        await self.db.flush()
        return order

    async def save(self, order: models.Order) -> models.Order:
        """Persist without committing; the request unit of work owns commit."""
        self.db.add(order)
        await self.db.flush()
        return order

    async def update(self, order: models.Order, update_data: schemas.OrderUpdate, changed_by_user_id: int | None = None) -> models.Order:
        """
        Update order status and related fields - database operations only.
        Assumes all validation has been done in the service layer.
        Does NOT commit - transaction management is handled by service layer.
        """
        old_status = order.order_status
        update_dict = update_data.model_dump(exclude_unset=True, exclude={"digital_payment_verified"})
        new_status = update_dict.get('order_status')
        
        for field, value in update_dict.items():
            setattr(order, field, value)
        
        tz = timezone(timedelta(hours=3))
        order.updated_at = datetime.now(tz).replace(tzinfo=None)
        
        # Record history if status changed
        if new_status is not None and old_status != new_status:
            history = models.OrderStatusHistory(
                order_id=order.id,
                status=new_status,
                changed_by_user_id=changed_by_user_id
            )
            self.db.add(history)
        
        self.db.add(order)
        return order

    async def update_order_full(self, order: models.Order, update_data: schemas.OrderUpdateFull, changed_by_user_id: int | None = None) -> models.Order:
        """
        Comprehensive order update - database operations only.
        Assumes all validation has been done in the service layer.
        Does NOT commit - transaction management is handled by service layer.
        """
        # Pricing has already applied waivers and recalculated the persisted totals.
        update_dict = update_data.model_dump(exclude_unset=True, exclude={
            "items", "customer_address", "digital_payment_verified", "delivery_fee",
            "manual_discount_type", "manual_discount_value",
        })
        
        # Update all provided fields
        for field, value in update_dict.items():
            if value is None and field in ["order_type", "subtotal", "total_amount"]:
                continue
            setattr(order, field, value)
        
        # Update timestamp
        tz = timezone(timedelta(hours=3))
        order.updated_at = datetime.now(tz).replace(tzinfo=None)
        
        self.db.add(order)
        return order

    async def get_today_stats(self) -> dict:
        """Fetch aggregate stats for the current business shift."""
        business_date = self.get_business_date()
        
        query = select(
            func.count(models.Order.id).label("total_count"),
            # Dashboard sales use the same net-sales definition as reports and
            # cashier shifts: delivery fees are excluded.
            func.sum(
                models.Order.total_amount
                - case((models.Order.order_type == OrderType.DELIVERY, models.Order.delivery_fee), else_=0)
            ).filter(
                models.Order.order_status.in_([OrderStatus.COMPLETED, OrderStatus.DELIVERED, OrderStatus.NEW, OrderStatus.CONFIRMED, OrderStatus.OUT_FOR_DELIVERY])
            ).label("total_sales"),
            func.count(models.Order.id).filter(models.Order.order_status.in_([OrderStatus.COMPLETED, OrderStatus.DELIVERED])).label("completed_count"),
            func.count(models.Order.id).filter(models.Order.order_status == OrderStatus.CANCELLED).label("cancelled_count"),
        ).where(
            models.Order.order_date == business_date,
            models.Order.is_deleted == False
        )
        
        result = await self.db.execute(query)
        row = result.mappings().first()
        
        # Also get active orders (new or confirmed)
        active_query = select(func.count(models.Order.id)).where(
            models.Order.order_date == business_date,
            models.Order.is_deleted == False,
            models.Order.order_status.in_([OrderStatus.NEW, OrderStatus.CONFIRMED])
        )
        active_count = await self.db.scalar(active_query) or 0

        # Compare like-for-like from the business-day cutoff to the same elapsed
        # point in its business day, rather than yesterday's completed day.
        local_now = datetime.now(timezone(timedelta(hours=3))).replace(tzinfo=None)
        today_start = business_day_start_in_order_storage(business_date)
        elapsed = max(timedelta(0), local_now - today_start)
        comparison_date = previous_business_date(business_date)
        comparison_start = business_day_start_in_order_storage(comparison_date)
        comparison_end = business_day_start_in_order_storage(comparison_date + timedelta(days=1))
        comparison_cutoff = comparison_start + min(elapsed, comparison_end - comparison_start)
        yesterday_sales_query = select(
            func.sum(
                models.Order.total_amount
                - case((models.Order.order_type == OrderType.DELIVERY, models.Order.delivery_fee), else_=0)
            )
        ).where(
            models.Order.order_date == comparison_date,
            models.Order.created_at >= comparison_start,
            models.Order.created_at < comparison_cutoff,
            models.Order.is_deleted == False,
            models.Order.order_status.in_([
                OrderStatus.COMPLETED,
                OrderStatus.DELIVERED,
                OrderStatus.NEW,
                OrderStatus.CONFIRMED,
                OrderStatus.OUT_FOR_DELIVERY,
            ]),
        )
        yesterday_sales = float(await self.db.scalar(yesterday_sales_query) or 0)
        today_sales = float(row["total_sales"] or 0)
        from app.modules.shifts.models import ShiftExpense
        today_expenses = float(await self.db.scalar(select(func.sum(ShiftExpense.amount)).where(
            ShiftExpense.target_date == business_date,
            ShiftExpense.is_deleted == False,
        )) or 0)
        sales_change_percent = (
            ((today_sales - yesterday_sales) / yesterday_sales) * 100
            if yesterday_sales > 0 else None
        )
        
        return {
            "total_count": row["total_count"] or 0,
            "total_sales": today_sales,
            "total_expenses": today_expenses,
            "net_profit": today_sales - today_expenses,
            "yesterday_sales": yesterday_sales,
            "sales_change_percent": sales_change_percent,
            "comparison_date": comparison_date.isoformat(),
            "comparison_label": "آخر يوم تشغيل" if comparison_date != business_date - timedelta(days=1) else "أمس",
            "completed_count": row["completed_count"] or 0,
            "cancelled_count": row["cancelled_count"] or 0,
            "active_count": active_count,
            "is_holiday": is_weekly_holiday(business_date),
            "holiday_name": holiday_name(business_date),
        }
