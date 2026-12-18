import asyncio
import json
import time
from typing import Any

from fastapi import APIRouter, Depends, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import get_db
from app.core.enums import OrderSource, OrderStatus, OrderType, PaymentMethod, UserRole
from app.core.events import order_events_manager
from app.core.exceptions import (
    AuthenticationError,
    AuthorizationError,
    NotFoundError,
    ValidationError,
)
from app.core.logging import logger
from app.core.rate_limit import enforce_rate_limit, extract_client_ip
from app.core.redis import get_redis
from app.core.security import decode_token
from app.core.token_blacklist import TokenBlacklist
from app.modules.auth.dependencies import get_current_user, get_optional_user
from app.modules.auth.repository import AuthRepository
from app.modules.customer.account_security import decode_customer_access
from app.modules.orders import schemas
from app.modules.orders.dependencies import get_order_service
from app.modules.orders.service import OrderService

router = APIRouter(prefix="/orders", tags=["Orders"])
customer_bearer = HTTPBearer(auto_error=False)

WS_CHANNEL_ROLES = {
    "admin": {UserRole.ADMIN.value},
    "cashier": {UserRole.ADMIN.value, UserRole.CASHIER.value},
    "default": {UserRole.ADMIN.value, UserRole.CASHIER.value},
    "delivery": {UserRole.DELIVERY.value},
}


async def authorize_cashier_order_access(service: OrderService, order_id: int, current_user: Any) -> Any:
    if current_user.role == UserRole.DELIVERY:
        raise AuthorizationError("استخدم مسارات الطلبات الخاصة بالمندوب")
    order = await service.get_order(order_id)
    if (current_user.role == UserRole.CASHIER
            and order.order_source == OrderSource.CASHIER
            and order.created_by_user_id != current_user.id):
        raise AuthorizationError("لا يمكنك الوصول إلى طلب كاشير آخر")
    return order


def authorize_websocket_token(token: str | None, channel: str) -> dict | None:
    if not token or channel not in WS_CHANNEL_ROLES:
        return None
    payload = decode_token(token)
    if not payload or payload.get("role") not in WS_CHANNEL_ROLES[channel]:
        return None
    if not payload.get("user_id"):
        return None
    return payload


def websocket_protocol_token(header: str | None) -> str | None:
    protocols = [item.strip() for item in (header or "").split(",")]
    if len(protocols) == 2 and protocols[0] == "access_token":
        return protocols[1]
    return None

@router.post("/", response_model=schemas.OrderResponse)
async def create_order(
    order_data: schemas.OrderCreate,
    request: Request,
    service: OrderService = Depends(get_order_service),
    current_user: Any | None = Depends(get_optional_user),
    customer_credentials: HTTPAuthorizationCredentials | None = Depends(customer_bearer),
    redis=Depends(get_redis),
):
    user_id = current_user.id if current_user else None
    is_staff = bool(current_user and current_user.role in {UserRole.ADMIN, UserRole.CASHIER})
    if order_data.source == OrderSource.CASHIER and not is_staff:
        raise AuthorizationError("إنشاء طلب كاشير يتطلب حساب كاشير أو أدمن")
    if not is_staff:
        await enforce_rate_limit(
            redis,
            bucket="guest_orders_ip",
            key=extract_client_ip(request),
            max_requests=20,
            window_seconds=300,
        )
    customer_payload = None
    if order_data.loyalty_rule_id:
        if not customer_credentials:
            raise AuthenticationError("سجّل الدخول لاستبدال نقاطك")
        customer_payload = decode_customer_access(customer_credentials.credentials)
    return await service.create_order(order_data, current_user_id=user_id, redeeming_customer=customer_payload)

@router.get("/", response_model=schemas.OrderListResponse)  # Change to dict with pagination
async def list_orders(
    source: OrderSource | None = None,
    status: OrderStatus | None = None,
    order_type: OrderType | None = None,
    is_printed: bool | None = None,
    payment_method: PaymentMethod | None = None,
    shift_id: int | None = Query(default=None, ge=1),
    search: str | None = Query(default=None, max_length=100),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=500),
    service: OrderService = Depends(get_order_service),
    current_user: Any = Depends(get_current_user)
):
    cashier_id = None
    if current_user.role == UserRole.DELIVERY:
        raise AuthorizationError("استخدم مسارات الطلبات الخاصة بالمندوب")
    if current_user and hasattr(current_user, 'role') and current_user.role == UserRole.CASHIER:
        cashier_id = current_user.id

    shift = None
    if shift_id is not None:
        from app.modules.shifts.models import CashierShift

        if source != OrderSource.CASHIER:
            raise ValidationError("فلتر الشيفت مخصص لطلبات الكاشير")
        shift = await service.db.get(CashierShift, shift_id)
        if not shift:
            raise NotFoundError("Shift")
        if current_user.role == UserRole.CASHIER and shift.user_id != current_user.id:
            raise AuthorizationError("لا يمكنك عرض طلبات شيفت كاشير آخر")

    total, orders = await service.list_orders_paginated(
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

    return {
        "total": total,
        "page": page,
        "page_size": page_size,
        "orders": orders
    }


@router.get("/cancellation-requests", response_model=list[schemas.CancellationRequestResponse])
async def list_cancellation_requests(
    service: OrderService = Depends(get_order_service),
    current_user: Any = Depends(get_current_user),
):
    if current_user.role != UserRole.ADMIN:
        raise AuthorizationError("مراجعة طلبات الإلغاء متاحة للأدمن فقط")
    return await service.list_pending_cancellations()


@router.patch("/cancellation-requests/{request_id}", response_model=schemas.CancellationDecisionResponse)
async def decide_cancellation_request(
    request_id: int,
    decision: schemas.CancellationDecision,
    service: OrderService = Depends(get_order_service),
    current_user: Any = Depends(get_current_user),
):
    if current_user.role != UserRole.ADMIN:
        raise AuthorizationError("تأكيد إلغاء الطلب متاح للأدمن فقط")
    if decision.approve:
        order = await service.approve_cancellation(request_id, current_user.id)
        return {"status": "approved", "order_id": order.id}
    await service.reject_cancellation(request_id, current_user.id)
    return {"status": "rejected"}


@router.post("/{order_id}/cancellation-request", response_model=schemas.CancellationRequestCreatedResponse)
async def request_order_cancellation(
    order_id: int,
    data: schemas.DeliveryAttemptAction | None = None,
    service: OrderService = Depends(get_order_service),
    current_user: Any = Depends(get_current_user),
):
    if current_user.role != UserRole.CASHIER:
        raise AuthorizationError("طلب الإلغاء متاح للكاشير فقط")
    await authorize_cashier_order_access(service, order_id, current_user)
    request = await service.request_cancellation(order_id, current_user.id, delivery_attempt=data.attempt if data else None)
    return {"request_id": request.id, "status": request.status}

@router.get("/{order_id}", response_model=schemas.OrderDetailResponse)
async def get_order_detail(
    order_id: int,
    service: OrderService = Depends(get_order_service),
    current_user: Any = Depends(get_current_user)
):
    return await authorize_cashier_order_access(service, order_id, current_user)

@router.get("/dashboard/stats", response_model=schemas.DashboardStatsResponse)
async def get_dashboard_stats(
    service: OrderService = Depends(get_order_service),
    current_user: Any = Depends(get_current_user)
):
    if current_user.role == UserRole.DELIVERY:
        raise AuthorizationError("إحصاءات لوحة التحكم مخصصة لموظفي المطعم")
    return await service.get_today_stats()

@router.get("/dashboard/today", response_model=schemas.DashboardOrderListResponse)
async def list_dashboard_today_orders(
    source: OrderSource | None = None,
    status: OrderStatus | None = None,
    order_type: OrderType | None = None,
    service: OrderService = Depends(get_order_service),
    current_user: Any = Depends(get_current_user)
):
    if current_user.role == UserRole.DELIVERY:
        raise AuthorizationError("استخدم مسارات الطلبات الخاصة بالمندوب")
    cashier_id = None
    if current_user and hasattr(current_user, 'role') and current_user.role == UserRole.CASHIER:
        cashier_id = current_user.id

    orders = await service.list_orders_for_business_day(
        source=source,
        status=status,
        order_type=order_type,
        cashier_id=cashier_id,
    )

    return {
        "total": len(orders),
        "page": 1,
        "page_size": len(orders),
        "orders": orders,
    }

@router.get("/riders/stats", response_model=schemas.RiderStatsResponse)
async def get_rider_stats(
    db: AsyncSession = Depends(get_db),
    current_user: Any = Depends(get_current_user)
):
    """Return the live delivery desk snapshot for the current business day."""
    from datetime import datetime

    from sqlalchemy import and_, or_, select
    from sqlalchemy.orm import selectinload

    from app.core.business_calendar import (
        ORDER_STORAGE_TZ,
        get_current_business_date,
        order_time_in_cairo,
    )
    from app.core.business_calendar import (
        business_day_start as get_business_day_start,
    )
    from app.core.enums import OrderStatus, OrderType, PaymentMethod, UserRole
    from app.modules.orders.models import Order, has_active_delivery
    from app.modules.users.models import User

    if getattr(current_user, "role", None) == UserRole.DELIVERY:
        raise AuthorizationError("لوحة متابعة التوصيل مخصصة لموظفي المطعم")

    # `order_date` is set from the 7 AM business-day boundary when the order is
    # created. It is the authoritative order response.
    # browser/device timestamps or page-limited frontend lists.
    business_date = get_current_business_date()
    business_day_start = get_business_day_start(business_date)
    now = datetime.now(ORDER_STORAGE_TZ).replace(tzinfo=None)
    users_result = await db.execute(
        select(User, has_active_delivery(User.id))
        .where(and_(User.role == UserRole.DELIVERY, User.is_deleted == False))
        .order_by(User.full_name, User.username)
    )
    delivery_users = users_result.all()

    orders_result = await db.execute(
        select(Order).options(selectinload(Order.delivery_person), selectinload(Order.address))
        .where(and_(
            Order.order_date == business_date,
            Order.is_deleted == False,
            or_(Order.order_type == OrderType.DELIVERY, Order.delivery_person_id.isnot(None)),
        ))
        .order_by(Order.created_at.desc())
    )
    day_orders = list(orders_result.scalars().all())
    connected_delivery = settings.delivery_app_enabled

    riders: dict[int, dict] = {
        user.id: {
            "id": user.id,
            "name": user.full_name or user.username,
            "username": user.username,
            "phone": user.phone,
            "availability": (
                ({"break": "busy", "online": "busy" if on_delivery else "available"}
                 .get(user.delivery_availability, "offline") if connected_delivery
                 else "busy" if on_delivery else "available")
                if user.is_active else "offline"
            ),
            "can_assign": user.is_active and (not connected_delivery or user.delivery_availability == "online"),
            "active_orders": 0,
            "delivered_orders": 0,
            "total_orders": 0,
            "total_amount": 0.0,
            "order_value": 0.0,
            "cash_amount": 0.0,
            "digital_amount": 0.0,
            "delivery_fees": 0.0,
            "order_numbers": [],
        }
        for user, on_delivery in delivery_users
    }

    operational_orders = []
    for order in day_orders:
        if order.order_status == OrderStatus.CANCELLED:
            continue
        rider = riders.get(order.delivery_person_id)
        if not rider and order.delivery_person_id:
            rider = {
                "id": order.delivery_person_id,
                "name": order.delivery_person_name or "مندوب غير نشط",
                "username": "", "phone": "", "availability": "offline", "can_assign": False,
                "active_orders": 0, "delivered_orders": 0, "total_orders": 0,
                "total_amount": 0.0, "order_value": 0.0, "cash_amount": 0.0,
                "digital_amount": 0.0, "delivery_fees": 0.0, "order_numbers": [],
            }
            riders[order.delivery_person_id] = rider
        if rider:
            order_value = max(0.0, float(order.total_amount or 0) - float(order.delivery_fee or 0))
            rider["total_orders"] += 1
            rider["total_amount"] += float(order.total_amount or 0)
            rider["order_value"] += order_value
            rider["delivery_fees"] += float(order.delivery_fee or 0)
            rider["order_numbers"].append(order.order_number or str(order.id))
            if order.order_status == OrderStatus.DELIVERED:
                rider["delivered_orders"] += 1
            elif order.order_status in [OrderStatus.CONFIRMED, OrderStatus.OUT_FOR_DELIVERY]:
                rider["active_orders"] += 1
            # A rider settlement needs to show the full amount attached to the
            # payment method.  The rider fee is already exposed separately in
            # `delivery_fees`, while `order_value` is the amount to remit to the
            # restaurant (gross total minus the rider-owned delivery fee).
            gross_amount = float(order.total_amount or 0)
            if order.payment_method == PaymentMethod.CASH:
                rider["cash_amount"] += gross_amount
            else:
                rider["digital_amount"] += gross_amount

        if order.order_status in [OrderStatus.CONFIRMED, OrderStatus.OUT_FOR_DELIVERY]:
            age_minutes = max(0, int((now - order.created_at).total_seconds() // 60))
            operational_orders.append({
                "id": order.id,
                "order_number": order.order_number or str(order.id),
                "customer_name": order.customer_name or "عميل",
                "customer_phone": order.customer_phone,
                "customer_address": order.customer_address,
                "status": order.order_status.value,
                "payment_method": order.payment_method.value,
                "total_amount": float(order.total_amount or 0),
                "delivery_fee": float(order.delivery_fee or 0),
                "rider_id": order.delivery_person_id,
                "rider_name": order.delivery_person_name,
                "delivery_ready_at": order.delivery_ready_at,
                "created_at": order_time_in_cairo(order.created_at).isoformat(),
                "age_minutes": age_minutes,
            })

    non_cancelled_delivery_orders = [order for order in day_orders if order.order_status != OrderStatus.CANCELLED]
    unassigned = sum(1 for order in non_cancelled_delivery_orders if not order.delivery_person_id)
    assigned = sum(1 for order in non_cancelled_delivery_orders if order.delivery_person_id)
    out_for_delivery = sum(1 for order in operational_orders if order["status"] == OrderStatus.OUT_FOR_DELIVERY.value)
    
    return {
        "delivery_app_enabled": connected_delivery,
        "business_day_start": business_day_start.isoformat(),
        "business_date": business_date.isoformat(),
        "stats": list(riders.values()),
        "orders": operational_orders,
        "summary": {
            "active_riders": sum(1 for rider in riders.values() if rider["availability"] == "busy"),
            "available_riders": sum(1 for rider in riders.values() if rider["availability"] == "available"),
            "unassigned_orders": unassigned,
            "assigned_orders": assigned,
            "total_delivery_orders": len(non_cancelled_delivery_orders),
            "cancelled_delivery_orders": sum(1 for order in day_orders if order.order_status == OrderStatus.CANCELLED),
            "orders_value": sum(max(0.0, float(order.total_amount or 0) - float(order.delivery_fee or 0)) for order in non_cancelled_delivery_orders),
            "out_for_delivery": out_for_delivery,
            "delivered_orders": sum(rider["delivered_orders"] for rider in riders.values()),
            "cash_to_collect": sum(rider["cash_amount"] for rider in riders.values()),
        },
    }

@router.patch("/{order_id}", response_model=schemas.OrderResponse)
async def update_order(
    order_id: int,
    update_data: schemas.OrderUpdateFull,
    service: OrderService = Depends(get_order_service),
    current_user: Any = Depends(get_current_user)
):
    await authorize_cashier_order_access(service, order_id, current_user)
    user_id = current_user.id if current_user else None
    return await service.update_order(order_id, update_data, current_user_id=user_id)

@router.patch("/{order_id}/status", response_model=schemas.OrderResponse)
async def update_order_status(
    order_id: int,
    update_data: schemas.OrderUpdate,
    service: OrderService = Depends(get_order_service),
    current_user: Any = Depends(get_current_user)
):
    await authorize_cashier_order_access(service, order_id, current_user)
    if update_data.order_status == OrderStatus.CANCELLED and current_user.role != UserRole.ADMIN:
        raise AuthorizationError("إلغاء الطلب يتطلب موافقة الأدمن؛ أرسل طلب إلغاء")
    user_id = current_user.id if current_user else None
    return await service.update_order_status(order_id, update_data, current_user_id=user_id)

@router.post("/{order_id}/mark-printed", response_model=schemas.OrderResponse)
async def mark_order_printed(
    order_id: int,
    service: OrderService = Depends(get_order_service),
    current_user: Any = Depends(get_current_user),
):
    await authorize_cashier_order_access(service, order_id, current_user)
    return await service.mark_order_printed(order_id)

@router.websocket("/ws/online")
async def websocket_online(websocket: WebSocket):
    """Anonymous, payload-free invalidation stream for the customer website."""
    await websocket.accept()
    await order_events_manager.connect(websocket, "online", already_accepted=True)
    try:
        while True:
            message = await websocket.receive_text()
            try:
                public_payload = json.loads(message)
            except json.JSONDecodeError:
                continue
            if public_payload.get("type") in {"heartbeat", "HEARTBEAT", "HEARTBEAT_ACK"}:
                await websocket.send_json({"type": "HEARTBEAT_ACK"})
    except WebSocketDisconnect:
        pass
    finally:
        await order_events_manager.disconnect(websocket, "online")


@router.websocket("/ws")
@router.websocket("/ws/{channel}")
async def websocket_orders(
    websocket: WebSocket,
    channel: str = "default",
    db: AsyncSession = Depends(get_db),
):

    token = websocket_protocol_token(websocket.headers.get("sec-websocket-protocol"))
    # Negotiate first so browsers receive the private close code instead of
    # an opaque HTTP 403 that triggers an endless reconnect loop.
    await websocket.accept(subprotocol="access_token")
    payload = authorize_websocket_token(token, channel)
    if not payload:
        logger.warning("WebSocket authentication rejected channel=%s", channel)
        await websocket.close(code=4401, reason="Authentication required")
        return
    revocation_status = await TokenBlacklist().is_revoked(token)
    if revocation_status is None or revocation_status:
        logger.warning("WebSocket token revoked or blacklist unavailable channel=%s", channel)
        await websocket.close(code=4401, reason="Authentication revoked or unavailable")
        return
    user = await AuthRepository(db).get_user_by_id(payload["user_id"])
    if not user or not user.is_active or user.role.value not in WS_CHANNEL_ROLES[channel]:
        logger.warning("WebSocket authorization rejected channel=%s user_id=%s", channel, payload["user_id"])
        await websocket.close(code=4403, reason="Not authorized for this channel")
        return
    delivery_timeout = None
    if channel == "delivery":
        delivery_timeout = max(0, payload["exp"] - time.time())
        channel = f"delivery:{user.id}"
        await db.rollback()
    await order_events_manager.connect(websocket, channel, already_accepted=True)
    try:
        # Initial order data is fetched through the paginated HTTP endpoints.
        # Keeping WebSocket startup payload-free avoids materializing hundreds
        # of orders and all eager-loaded relationships for every reconnect.
        await websocket.send_json({"type": "CONNECTION_READY"})

        async with asyncio.timeout(delivery_timeout):
            while True:
                message = await websocket.receive_text()
                try:
                    payload = json.loads(message)
                except json.JSONDecodeError:
                    continue

                if isinstance(payload, dict) and payload.get("type") in {"heartbeat", "HEARTBEAT"}:
                    await websocket.send_json({"type": "HEARTBEAT_ACK"})
    except TimeoutError:
        await websocket.close(code=4401, reason="Authentication expired")
    except WebSocketDisconnect:
        pass
    finally:
        await order_events_manager.disconnect(websocket, channel)
