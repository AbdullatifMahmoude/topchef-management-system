from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StringConstraints
from sqlalchemy import and_, case, or_, select
from sqlalchemy.orm import load_only, selectinload

from app.core.business_calendar import order_time_in_cairo
from app.core.config import settings
from app.core.enums import OrderSource, OrderStatus, OrderType, PaymentMethod, UserRole
from app.core.events import order_events_manager, queue_delivery_order_change
from app.core.exceptions import AuthorizationError, NotFoundError
from app.modules.auth.dependencies import get_current_user
from app.modules.infrastructure.delivery import require_delivery_app
from app.modules.orders.dependencies import get_order_service
from app.modules.orders.models import (
    DeliveryReturn,
    Order,
    OrderCancellationRequest,
    OrderItem,
)
from app.modules.orders.returns import current_return
from app.modules.orders.schemas import DeliveryAttemptAction, OrderResponse, OrderUpdate
from app.modules.orders.service import OrderService
from app.modules.shifts.cash_custody import (
    movement_summary,
    record_customer_collection,
    restaurant_due,
)
from app.modules.users.models import User
from app.modules.users.schemas import UserResponse

router = APIRouter(tags=["Delivery"])
Actor = Annotated[UserResponse, Depends(get_current_user)]
Service = Annotated[OrderService, Depends(get_order_service)]
ACTIVE = or_(
    Order.order_status.in_((OrderStatus.NEW, OrderStatus.CONFIRMED)),
    and_(Order.order_status == OrderStatus.OUT_FOR_DELIVERY, Order.delivery_ready_at.is_not(None)),
)
CURRENT_RETURN = and_(DeliveryReturn.order_id == Order.id, DeliveryReturn.attempt == Order.delivery_attempt)
PENDING_CANCEL = select(OrderCancellationRequest.id).where(
    OrderCancellationRequest.order_id == Order.id, OrderCancellationRequest.status == "pending",
).exists()


class DeliveryConfirmation(DeliveryAttemptAction):
    cash_collected: StrictBool = False


class DeliveryFailure(DeliveryAttemptAction):
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]


class RetryDelivery(DeliveryAttemptAction):
    captain_id: int = Field(strict=True, ge=1)


class AvailabilityUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    availability: Literal["online", "break", "offline"]


class DeliveryProfileResponse(BaseModel):
    id: int
    username: str
    name: str
    role: str
    availability: str


class AvailabilityResponse(BaseModel):
    availability: Literal["online", "break", "offline"]


class DeliveryOrderItemPayload(BaseModel):
    name: str
    quantity: int
    unit_price_piastres: int


class DeliveryOrderPayloadResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    order_id: str
    order_number: str | None = None
    customer_name: str | None = None
    customer_address: str | None = None
    customer_phone: str | None = None
    payment_method: str | None = None
    amount_due_piastres: int | None = None
    delivery_fee_piastres: int | None = None
    created_at: datetime | None = None
    ready_at: datetime | None = None
    status: str
    attempt: int | None = None
    address_version: str | None = None
    failure_reason: str | None = None
    captain_id: int | None = None
    notes: str | None = None
    restaurant_due_piastres: int | None = None
    items: list[DeliveryOrderItemPayload] | None = None


class DeliveryOrdersListResponse(BaseModel):
    orders: list[DeliveryOrderPayloadResponse]
    next_offset: int | None = None
    captain_id: int | None = None


class DeliveryReadyResponse(BaseModel):
    order_id: str
    delivery_ready_at: datetime


class CashierDeliveryQueueOrder(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: int
    order_number: str | None = None
    customer_name: str | None = None
    order_status: OrderStatus
    delivery_person_id: int | None = None
    delivery_ready_at: datetime | None = None
    delivery_attempt: int
    delivery_fee: Decimal
    full_name: str | None = None
    username: str | None = None
    reason: str | None = None
    returned_at: datetime | None = None
    return_id: int | None = None
    cancellation_pending: bool


class CashierDeliveryQueueResponse(BaseModel):
    delivery_app_enabled: bool
    orders: list[CashierDeliveryQueueOrder]
    next_offset: int | None = None


class DeliveryReturnAckResponse(BaseModel):
    status: str
    returned_at: datetime


class DeliveryRetryResponse(BaseModel):
    status: str
    attempt: int


def active_captain(captain_id: int):
    return select(User).where(
        User.id == captain_id, User.role == UserRole.DELIVERY, User.is_active.is_(True), User.is_deleted.is_(False),
    ).options(load_only(User.id, User.role, User.username, User.full_name, User.delivery_availability))


async def require_captain(actor: Actor, service: Service) -> User:
    require_delivery_app()
    if actor.role != UserRole.DELIVERY:
        raise AuthorizationError("الخدمة متاحة للكابتن النشط فقط")
    captain = await service.db.scalar(active_captain(actor.id))
    if captain is None:
        raise AuthorizationError("الخدمة متاحة للكابتن النشط فقط")
    return captain


Captain = Annotated[User, Depends(require_captain)]


def order_query():
    return select(Order).where(Order.order_type == OrderType.DELIVERY, Order.is_deleted.is_(False))


def piastres(amount: Decimal) -> int:
    return int(amount * 100)


def order_payload(order: Order, *, include_details: bool, returned: DeliveryReturn | None = None) -> dict:
    status = order.order_status.value
    if returned:
        status = "returned" if returned.returned_at else "awaiting_return"
    elif order.order_status in (OrderStatus.NEW, OrderStatus.CONFIRMED):
        status = "ready" if order.order_status == OrderStatus.CONFIRMED and order.delivery_ready_at else "pending"
    payload = {
        "order_id": str(order.id),
        "order_number": order.order_number,
        "customer_name": order.customer_name,
        "customer_address": order.customer_address if include_details or status != "delivered" else None,
        "payment_method": order.payment_method.value,
        "amount_due_piastres": piastres(order.total_amount),
        "delivery_fee_piastres": piastres(order.delivery_fee),
        "created_at": order_time_in_cairo(order.created_at),
        "ready_at": order.delivery_ready_at,
        "status": status,
        "attempt": returned.attempt if returned else order.delivery_attempt,
    }
    if status == "out_for_delivery":
        payload["address_version"] = order.updated_at.isoformat() if order.updated_at else None
    if returned:
        payload["failure_reason"] = returned.reason
    if status != "delivered" or include_details:
        payload["customer_phone"] = order.customer_phone
    if include_details:
        payload["captain_id"] = order.delivery_person_id
        payload["notes"] = order.customer_notes
        payload["restaurant_due_piastres"] = piastres(restaurant_due(order))
        payload["items"] = [
            {"name": item.product_name, "quantity": item.quantity, "unit_price_piastres": piastres(item.unit_price)}
            for item in order.items if not item.is_deleted
        ]
    return payload


async def locked_order(service: OrderService, order_id: int, captain_id: int | None = None) -> Order:
    query = order_query().where(Order.id == order_id)
    if captain_id is not None:
        query = query.where(Order.delivery_person_id == captain_id)
    order = await service.db.scalar(query.with_for_update().execution_options(populate_existing=True))
    if order is None:
        raise NotFoundError("Delivery order")
    return order


async def order_details(service: OrderService, order_id: int, captain_id: int) -> dict:
    order = await service.db.scalar(order_query().where(
        Order.id == order_id, Order.delivery_person_id == captain_id,
        or_(ACTIVE, Order.order_status == OrderStatus.DELIVERED),
    ).options(selectinload(Order.address), selectinload(Order.items).selectinload(OrderItem.product)))
    if order is None:
        raise NotFoundError("Delivery order")
    returned = await current_return(service.db, order) if order.order_status == OrderStatus.OUT_FOR_DELIVERY else None
    return order_payload(order, include_details=True, returned=returned)


def verify_attempt(order: Order, attempt: int) -> None:
    if order.delivery_attempt != attempt:
        raise HTTPException(409, "محاولة التوصيل اتغيّرت. حدّث الطلب")


@router.get("/delivery/me", response_model=DeliveryProfileResponse)
async def profile(captain: Captain):
    return {"id": captain.id, "username": captain.username, "name": captain.full_name or captain.username,
            "role": "delivery", "availability": captain.delivery_availability}


@router.patch("/delivery/me/availability", response_model=AvailabilityResponse)
async def set_availability(data: AvailabilityUpdate, captain: Captain, service: Service):
    row = await service.db.scalar(active_captain(captain.id).with_for_update().execution_options(populate_existing=True))
    if row is None:
        raise AuthorizationError("الخدمة متاحة للكابتن النشط فقط")
    row.delivery_availability = data.availability
    await service.db.commit()
    return {"availability": data.availability}


@router.get("/delivery/orders", response_model=DeliveryOrdersListResponse, response_model_exclude_unset=True)
async def list_orders(
    captain: Captain, service: Service,
    view: Literal["active", "history"] = "active",
    payment: Literal["all", "cash", "digital"] = "all",
    outcome: Literal["all", "failed"] = "all",
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
):
    if outcome == "failed":
        if view != "history" or payment != "all":
            raise HTTPException(422, "فلتر التعذّر مخصص لسجل التوصيل")
        rows = (await service.db.execute(select(DeliveryReturn, Order.order_number, Order.customer_name).join(
            Order, Order.id == DeliveryReturn.order_id,
        ).where(DeliveryReturn.rider_id == captain.id).order_by(
            DeliveryReturn.reported_at.desc(), DeliveryReturn.id.desc(),
        ).offset(offset).limit(limit + 1))).all()
        return {
            "orders": [
                {"order_id": str(item.order_id), "order_number": number, "customer_name": name,
                 "status": "returned" if item.returned_at else "awaiting_return", "failure_reason": item.reason}
                for item, number, name in rows[:limit]
            ],
            "next_offset": offset + limit if len(rows) > limit else None,
        }
    query = order_query().where(Order.delivery_person_id == captain.id)
    columns = (
        Order.id, Order.order_number, Order.customer_name, Order.payment_method,
        Order.total_amount, Order.delivery_fee, Order.created_at, Order.delivery_ready_at, Order.order_status,
        Order.delivery_attempt,
    )
    if view == "active":
        query = query.add_columns(DeliveryReturn).outerjoin(DeliveryReturn, CURRENT_RETURN).where(
            ACTIVE, DeliveryReturn.returned_at.is_(None),
        ).options(
            load_only(*columns, Order.customer_phone, Order.guest_address, Order.address_id, Order.updated_at),
            selectinload(Order.address),
        )
        query = query.order_by(Order.created_at, Order.id)
    else:
        query = query.where(Order.order_status == OrderStatus.DELIVERED).options(load_only(*columns))
        query = query.order_by(Order.updated_at.desc(), Order.id.desc())
    if payment == "cash":
        query = query.where(Order.payment_method == PaymentMethod.CASH)
    elif payment == "digital":
        query = query.where(Order.payment_method.in_((PaymentMethod.INSTAPAY, PaymentMethod.WALLET)))
    orders = (await service.db.execute(query.offset(offset).limit(limit + 1))).all()
    return {
        "orders": [
            order_payload(row[0], include_details=False, returned=row[1] if view == "active" else None)
            for row in orders[:limit]
        ],
        "next_offset": offset + limit if len(orders) > limit else None,
        **({"captain_id": captain.id} if view == "active" else {}),
    }


@router.get("/delivery/orders/{order_id}", response_model=DeliveryOrderPayloadResponse, response_model_exclude_unset=True)
async def details(order_id: int, captain: Captain, service: Service):
    return await order_details(service, order_id, captain.id)


@router.post("/orders/{order_id}/ready-for-pickup", response_model=DeliveryReadyResponse, dependencies=[Depends(require_delivery_app)])
async def mark_ready(order_id: int, actor: Actor, service: Service, data: DeliveryAttemptAction | None = None):
    if actor.role not in (UserRole.CASHIER, UserRole.ADMIN) or not actor.is_active:
        raise AuthorizationError("تسجيل الجاهزية للكاشير أو الإدارة فقط")
    order = await locked_order(service, order_id)
    if actor.role == UserRole.CASHIER and order.created_by_user_id != actor.id:
        raise AuthorizationError("لا يمكنك تعديل طلب كاشير آخر")
    if data:
        verify_attempt(order, data.attempt)
    assigned = await service.db.scalar(select(User.id).where(
        User.id == order.delivery_person_id, User.role == UserRole.DELIVERY,
        User.is_active.is_(True), User.is_deleted.is_(False),
    ))
    if order.order_status != OrderStatus.CONFIRMED or assigned is None:
        raise HTTPException(409, "الطلب لازم يكون مؤكد ومسند لكابتن نشط")
    if order.delivery_ready_at is None:
        order.delivery_ready_at = datetime.now(UTC)
        await service.db.commit()
        queue_delivery_order_change(service.db, assigned)
    return {"order_id": str(order.id), "delivery_ready_at": order.delivery_ready_at}


@router.post("/delivery/orders/{order_id}/pickup", response_model=DeliveryOrderPayloadResponse, response_model_exclude_unset=True)
async def pickup(order_id: int, captain: Captain, service: Service, data: DeliveryAttemptAction | None = None):
    order = await locked_order(service, order_id, captain.id)
    verify_attempt(order, data.attempt if data else 1)
    if await current_return(service.db, order):
        raise HTTPException(409, "تم تسجيل تعذّر تسليم المحاولة دي")
    if order.delivery_ready_at is None:
        raise HTTPException(409, "الطلب لسه مش جاهز للاستلام")
    if order.order_status == OrderStatus.CONFIRMED:
        await service.update_order_status(
            order_id, OrderUpdate(order_status=OrderStatus.OUT_FOR_DELIVERY), captain.id, commit_before_event=True,
        )
    elif order.order_status != OrderStatus.OUT_FOR_DELIVERY:
        raise HTTPException(409, "حالة الطلب لا تسمح بالاستلام")
    return await order_details(service, order_id, captain.id)


@router.post("/delivery/orders/{order_id}/deliver", response_model=DeliveryOrderPayloadResponse, response_model_exclude_unset=True)
async def deliver(order_id: int, payload: DeliveryConfirmation, captain: Captain, service: Service):
    order = await locked_order(service, order_id, captain.id)
    verify_attempt(order, payload.attempt)
    if await current_return(service.db, order):
        raise HTTPException(409, "تم تسجيل تعذّر تسليم المحاولة دي")
    if not order.delivery_ready_at or order.order_status not in (OrderStatus.OUT_FOR_DELIVERY, OrderStatus.DELIVERED):
        raise HTTPException(409, "أكد استلام الطلب أولاً")
    is_cash = order.payment_method == PaymentMethod.CASH
    if payload.cash_collected != is_cash:
        raise HTTPException(422, "تأكيد النقد لازم يطابق طريقة الدفع")
    if order.order_status == OrderStatus.OUT_FOR_DELIVERY:
        if is_cash and restaurant_due(order) > 0:
            cash = await movement_summary(service.db, order)
            if cash["customer_paid"] == 0:
                await record_customer_collection(service.db, order.id, captain, f"delivery-app:{order.id}:{captain.id}")
            elif cash["customer_paid"] != cash["restaurant_due"]:
                raise HTTPException(409, "التحصيل المسجل لا يطابق مستحقات المطعم")
        await service.update_order_status(
            order_id, OrderUpdate(order_status=OrderStatus.DELIVERED), captain.id, commit_before_event=True,
        )
    return await order_details(service, order_id, captain.id)


@router.post("/delivery/orders/{order_id}/fail", response_model=DeliveryOrderPayloadResponse, response_model_exclude_unset=True)
async def fail(order_id: int, data: DeliveryFailure, captain: Captain, service: Service):
    order = await locked_order(service, order_id, captain.id)
    verify_attempt(order, data.attempt)
    if not order.delivery_ready_at or order.order_status != OrderStatus.OUT_FOR_DELIVERY:
        raise HTTPException(409, "سجّل التعذّر بعد استلام طلب ما زال في التوصيل")
    previous = await current_return(service.db, order)
    if previous:
        if previous.reason != data.reason:
            raise HTTPException(409, "المحاولة مسجل لها سبب تعذّر بالفعل")
        return await order_details(service, order_id, captain.id)
    if order.payment_method == PaymentMethod.CASH and (await movement_summary(service.db, order))["customer_paid"] > 0:
        raise HTTPException(409, "الأوردر عليه تحصيل مسجل. راجع الكاشير")
    service.db.add(DeliveryReturn(
        order_id=order.id, attempt=order.delivery_attempt, rider_id=captain.id, reason=data.reason,
    ))
    await service.db.commit()
    queue_delivery_order_change(service.db, captain.id)
    return await order_details(service, order_id, captain.id)


async def cashier_order(service: OrderService, actor: UserResponse, order_id: int) -> Order:
    if actor.role != UserRole.CASHIER or not actor.is_active:
        raise AuthorizationError("عمليات رجوع الطلب للكاشير فقط")
    order = await locked_order(service, order_id)
    if order.created_by_user_id != actor.id:
        raise AuthorizationError("لا يمكنك تعديل طلب كاشير آخر")
    return order


@router.get("/cashier/delivery/orders", response_model=CashierDeliveryQueueResponse)
async def cashier_queue(
    actor: Actor, service: Service, offset: Annotated[int, Query(ge=0)] = 0,
):
    if actor.role != UserRole.CASHIER or not actor.is_active:
        raise AuthorizationError("تشغيل الدليفري للكاشير فقط")
    rider = User.__table__.alias()
    query = select(
        Order.id, Order.order_number, Order.customer_name, Order.order_status, Order.delivery_person_id,
        Order.delivery_ready_at, Order.delivery_attempt, Order.delivery_fee, rider.c.full_name, rider.c.username,
        DeliveryReturn.reason, DeliveryReturn.returned_at, DeliveryReturn.id.label("return_id"),
        PENDING_CANCEL.label("cancellation_pending"),
    ).outerjoin(DeliveryReturn, CURRENT_RETURN).outerjoin(rider, rider.c.id == Order.delivery_person_id).where(
        Order.order_type == OrderType.DELIVERY, Order.is_deleted.is_(False),
        Order.order_status.in_((OrderStatus.NEW, OrderStatus.CONFIRMED, OrderStatus.OUT_FOR_DELIVERY)),
        or_(Order.created_by_user_id == actor.id, and_(
            Order.order_source == OrderSource.ONLINE, Order.order_status == OrderStatus.NEW,
            Order.created_by_user_id.is_(None),
        )),
    )
    if not settings.delivery_app_enabled:
        query = query.where(DeliveryReturn.id.is_not(None))
    query = query.order_by(case((DeliveryReturn.id.is_not(None), 0), else_=1), Order.created_at.desc(), Order.id.desc())
    size = 25
    rows = (await service.db.execute(query.offset(offset).limit(size + 1))).mappings().all()
    return {
        "delivery_app_enabled": settings.delivery_app_enabled,
        "orders": [dict(row) for row in rows[:size]],
        "next_offset": offset + size if len(rows) > size else None,
    }


@router.post("/cashier/delivery/orders/{order_id}/return", response_model=DeliveryReturnAckResponse)
async def receive_return(order_id: int, data: DeliveryAttemptAction, actor: Actor, service: Service):
    order = await cashier_order(service, actor, order_id)
    verify_attempt(order, data.attempt)
    row = await current_return(service.db, order)
    if not row:
        raise HTTPException(409, "مفيش بلاغ تعذّر للمحاولة دي")
    if row.returned_at is None:
        if order.order_status != OrderStatus.OUT_FOR_DELIVERY:
            raise HTTPException(409, "حالة الطلب لا تسمح بتسجيل المرتجع")
        row.returned_at = datetime.now(UTC)
        row.returned_by = actor.id
        await service.db.commit()
        queue_delivery_order_change(service.db, row.rider_id)
    return {"status": "returned", "returned_at": row.returned_at}


@router.post("/cashier/delivery/orders/{order_id}/retry", response_model=DeliveryRetryResponse)
async def retry_delivery(order_id: int, data: RetryDelivery, actor: Actor, service: Service):
    order = await cashier_order(service, actor, order_id)
    verify_attempt(order, data.attempt)
    row = await current_return(service.db, order)
    if order.order_status != OrderStatus.OUT_FOR_DELIVERY or not row or row.returned_at is None:
        raise HTTPException(409, "أكد استلام المرتجع قبل إعادة الإسناد")
    if await service.db.scalar(select(OrderCancellationRequest.id).where(
        OrderCancellationRequest.order_id == order.id, OrderCancellationRequest.status == "pending",
    ).limit(1)) is not None:
        raise HTTPException(409, "فيه طلب إلغاء قيد المراجعة")
    await service._require_assignable_captain(data.captain_id)
    order.delivery_attempt += 1
    order.delivery_ready_at = None
    await service.repository.update(
        order, OrderUpdate(order_status=OrderStatus.CONFIRMED, delivery_person_id=data.captain_id),
        changed_by_user_id=actor.id,
    )
    await service.db.flush()
    updated = OrderResponse.model_validate(await service.get_order(order.id)).model_dump(mode="json")
    await service.db.commit()
    queue_delivery_order_change(service.db, data.captain_id)
    await order_events_manager.emit({"type": "ORDER_UPDATED", "event": "order.updated", "data": updated})
    return {"status": "confirmed", "attempt": order.delivery_attempt}
