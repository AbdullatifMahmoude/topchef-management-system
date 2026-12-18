from datetime import UTC
from decimal import Decimal
from importlib import import_module

from fastapi import APIRouter, Depends
from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.enums import OrderStatus, OrderType, PaymentMethod, UserRole
from app.core.exceptions import AuthorizationError, NotFoundError, ValidationError
from app.core.redis import get_redis
from app.modules.auth.dependencies import get_current_user
from app.modules.orders.models import Order
from app.modules.shifts import cash_custody, schemas
from app.modules.shifts.models import (
    CashierShift,
    OrderCashMovement,
    ShiftCashAddition,
    ShiftCashAdjustment,
    ShiftCloseSnapshot,
    ShiftExpense,
)
from app.modules.shifts.service import ShiftsService, is_approved_cutover_shift
from app.modules.users.models import User

router = APIRouter(tags=["shifts"])


def _shifts_router_module():
    return import_module("app.modules.shifts.router")


def _get_business_date():
    return _shifts_router_module().get_business_date()


async def _get_current_shift(db: AsyncSession, user_id: int, redis):
    return await _shifts_router_module()._current_shift(db, user_id, redis)


def _cash_movement_payload(row: OrderCashMovement) -> dict:
    return {
        "id": row.id, "order_id": row.order_id, "shift_id": row.shift_id,
        "rider_id": row.rider_id, "actor_id": row.actor_id,
        "from_holder": row.from_holder, "to_holder": row.to_holder,
        "amount": float(row.amount), "note": row.note,
        "reversal_of_id": row.reversal_of_id, "created_at": row.created_at.isoformat(),
    }


@router.get("/cash/orders/{order_id}", response_model=schemas.OrderCashStatusResponse)
async def get_order_cash_status(
    order_id: int, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user),
):
    order = await db.get(Order, order_id)
    if not order:
        raise NotFoundError("Order")
    if current_user.role not in (UserRole.ADMIN, UserRole.CASHIER, UserRole.DELIVERY):
        raise AuthorizationError("غير مصرح بعرض تفاصيل تحصيل الطلب")
    if current_user.role == UserRole.CASHIER and order.created_by_user_id != current_user.id:
        raise AuthorizationError("لا يمكنك عرض تحصيل طلب كاشير آخر")
    if current_user.role == UserRole.DELIVERY and order.delivery_person_id != current_user.id:
        raise AuthorizationError("الطلب غير مسند لهذا المندوب")
    summary = await cash_custody.movement_summary(db, order)
    available = await cash_custody.cash_collection_available(db, order)
    return {
        **{key: float(value) if isinstance(value, Decimal) else value for key, value in summary.items() if key != "movements"},
        "cash_tracking_enabled": bool(order.cash_tracking_enabled),
        "cash_collection_available": available,
        "legacy_same_shift": available and not order.cash_tracking_enabled,
        "movements": [_cash_movement_payload(row) for row in summary["movements"]],
    }


@router.post("/cash/orders/{order_id}/customer-collection", response_model=schemas.CashMovementResponse)
async def confirm_customer_cash(
    order_id: int, payload: schemas.CashCollectionCreate,
    db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user),
):
    row = await cash_custody.record_customer_collection(
        db, order_id, current_user, payload.idempotency_key, payload.note,
    )
    await db.commit()
    return _cash_movement_payload(row)


@router.post("/cash/orders/{order_id}/rider-handoff", response_model=schemas.CashMovementResponse)
async def confirm_rider_handoff(
    order_id: int, payload: schemas.RiderHandoffCreate,
    db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user),
):
    row = await cash_custody.record_rider_handoff(
        db, order_id, current_user, payload.amount, payload.idempotency_key, payload.note,
    )
    await db.commit()
    return _cash_movement_payload(row)


@router.post("/cash/orders/{order_id}/direct-rider-settlement", response_model=schemas.CashMovementResponse)
async def confirm_direct_rider_settlement(
    order_id: int, payload: schemas.RiderHandoffCreate,
    db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user),
):
    row = await cash_custody.record_direct_rider_settlement(
        db, order_id, current_user, payload.amount, payload.idempotency_key,
    )
    await db.commit()
    return _cash_movement_payload(row)


@router.post("/cash/movements/{movement_id}/reverse", response_model=schemas.CashMovementResponse)
async def reverse_cash_movement(
    movement_id: int, payload: schemas.CashReversalCreate,
    db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user),
):
    row = await cash_custody.reverse_movement(
        db, movement_id, current_user, payload.idempotency_key, payload.reason,
    )
    await db.commit()
    return _cash_movement_payload(row)


@router.get("/cash/riders/outstanding", response_model=list[schemas.RiderCashDueItem])
async def rider_cash_outstanding(
    db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user),
):
    if current_user.role not in (UserRole.ADMIN, UserRole.CASHIER, UserRole.DELIVERY):
        raise AuthorizationError("غير مصرح بعرض عهدة المندوبين")
    signed_rider_amount = case(
        (OrderCashMovement.to_holder == "rider", OrderCashMovement.amount),
        else_=-OrderCashMovement.amount,
    )
    query = (
        select(OrderCashMovement.rider_id, User.full_name, Order.id, Order.order_number,
               func.sum(signed_rider_amount).label("balance"))
        .join(Order, Order.id == OrderCashMovement.order_id)
        .join(User, User.id == OrderCashMovement.rider_id)
        .where(OrderCashMovement.rider_id.is_not(None))
        .group_by(OrderCashMovement.rider_id, User.full_name, Order.id)
        .having(func.sum(signed_rider_amount) > 0)
        .order_by(OrderCashMovement.rider_id, Order.id)
    )
    if current_user.role == UserRole.DELIVERY:
        query = query.where(OrderCashMovement.rider_id == current_user.id)
    rows = (await db.execute(query)).all()
    return [{"rider_id": rider_id, "rider_name": rider_name, "order_id": order_id, "order_number": order_number,
             "restaurant_cash_due_from_rider": float(balance)}
            for rider_id, rider_name, order_id, order_number, balance in rows]


@router.get("/cash/riders/pending-direct-settlement", response_model=list[schemas.RiderCashDueItem])
async def rider_cash_pending_direct_settlement(
    db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user),
):
    if current_user.role not in (UserRole.ADMIN, UserRole.CASHIER):
        raise AuthorizationError("الكاشير والإدارة فقط يعرضان التسويات المباشرة")
    has_movements = select(OrderCashMovement.id).where(
        OrderCashMovement.order_id == Order.id,
    ).exists()
    active_shifts = (await db.execute(select(CashierShift).where(
        CashierShift.end_time.is_(None),
    ))).scalars().all()
    business_date = _get_business_date()
    active_shifts = [shift for shift in active_shifts if shift.target_date == business_date
                     or is_approved_cutover_shift(shift)]
    active_shifts = [shift for shift in active_shifts if not shift.cash_tracking_enabled and await ShiftsService(db).shift_uses_cash_ledger(shift)]
    legacy_in_shift = or_(*(
        and_(
            Order.cash_tracking_enabled == False,
            Order.created_by_user_id == shift.user_id,
            Order.created_at >= cash_custody.shift_local_time(shift.start_time),
            Order.created_at < cash_custody.shift_local_time(_shifts_router_module().datetime.now(UTC)),
        ) for shift in active_shifts
    )) if active_shifts else False
    rows = (await db.execute(select(
        Order.delivery_person_id, User.full_name, Order.id, Order.order_number,
        (Order.total_amount - Order.delivery_fee).label("due"),
    ).outerjoin(User, User.id == Order.delivery_person_id).where(
        or_(Order.cash_tracking_enabled == True, legacy_in_shift),
        Order.is_deleted == False,
        Order.order_type == OrderType.DELIVERY,
        Order.payment_method == PaymentMethod.CASH,
        Order.order_status.in_((OrderStatus.CONFIRMED, OrderStatus.OUT_FOR_DELIVERY, OrderStatus.DELIVERED)),
        or_(Order.delivery_person_id.is_not(None), and_(legacy_in_shift, Order.order_status == OrderStatus.DELIVERED)),
        Order.total_amount > Order.delivery_fee,
        ~has_movements,
    ).order_by(Order.id.desc()))).all()
    return [{"rider_id": rider_id, "rider_name": rider_name or "مندوب غير مسند في النظام", "order_id": order_id, "order_number": number,
             "restaurant_cash_due_from_rider": float(due)}
            for rider_id, rider_name, order_id, number, due in rows]


@router.post("/{shift_id}/confirm-close", response_model=schemas.ShiftCloseConfirmationResponse)
async def confirm_shift_close(
    shift_id: int, payload: schemas.ShiftCloseConfirmation,
    db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user),
):
    if current_user.role != UserRole.ADMIN:
        raise AuthorizationError("الإدارة فقط تعتمد تسليم الشيفت")
    shift = await db.scalar(select(CashierShift).where(CashierShift.id == shift_id).with_for_update())
    snapshot = await db.scalar(
        select(ShiftCloseSnapshot).where(ShiftCloseSnapshot.shift_id == shift_id).with_for_update()
    )
    if not shift or not snapshot or shift.end_time is None:
        raise ValidationError("الشيفت لم يُقفل بتسوية محفوظة")
    if snapshot.cashier_count is None:
        raise ValidationError("الكاشير لم يسجل عدّ النقد؛ لا يمكن اعتماد التسليم قبل استكماله")
    if snapshot.confirmed_at:
        raise ValidationError("تسليم الشيفت معتمد بالفعل")
    if payload.admin_count != snapshot.cashier_count and not (payload.note or "").strip():
        raise ValidationError("اذكر سبب اختلاف عدّ الإدارة عن عدّ الكاشير")
    snapshot.admin_id = current_user.id
    snapshot.admin_count = payload.admin_count
    snapshot.confirmed_at = _shifts_router_module().datetime.now(UTC)
    snapshot.confirmation_note = (payload.note or "").strip() or None
    await db.commit()
    return {
        "shift_id": shift_id, "cashier_count": float(snapshot.cashier_count),
        "admin_count": float(snapshot.admin_count),
        "count_difference": float(snapshot.admin_count - snapshot.cashier_count),
        "confirmed_at": snapshot.confirmed_at.isoformat(),
    }


@router.post("/{shift_id}/admin-close", response_model=schemas.ShiftActionMessageResponse)
async def admin_close_shift(
    shift_id: int, payload: schemas.AdminForceCloseShift,
    db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user),
    redis = Depends(get_redis),
):
    if current_user.role != UserRole.ADMIN:
        raise AuthorizationError("الإدارة فقط يمكنها إغلاق شيفت الكاشير")
    shift = await db.scalar(select(CashierShift).where(CashierShift.id == shift_id).with_for_update())
    if not shift:
        raise NotFoundError("Shift")
    if shift.end_time is not None:
        raise ValidationError("الشيفت مغلق بالفعل")
    admin_name = current_user.full_name or current_user.username
    note = (payload.closing_note or "").strip()
    shift.actual_closing_cash = payload.actual_closing_cash
    shift.closing_note = f"إغلاق إداري بواسطة {admin_name} — العدّ من الإدارة" + (f": {note}" if note else "")
    if not shift.opening_confirmed_at:
        shift.opening_confirmed_at = _shifts_router_module().datetime.now(UTC)
    uses_ledger = await ShiftsService(db).shift_uses_cash_ledger(shift)
    if uses_ledger:
        shift.cash_tracking_enabled = True
    shift.end_time = _shifts_router_module().datetime.now(UTC).replace(tzinfo=None)
    await db.flush()
    await ShiftsService(db, redis)._freeze_shift(shift)
    await db.commit()
    remaining = await db.scalar(select(func.count(CashierShift.id)).where(CashierShift.end_time.is_(None))) or 0
    if not remaining:
        from app.modules.settings.service import SettingsService
        await SettingsService(db, redis).toggle_web_orders(False)
        await db.commit()
    return {"message": "Shift closed successfully by admin", "shift_id": shift.id}


@router.post("/{shift_id}/post-close-adjustments", response_model=schemas.ShiftCashAdjustmentResponse)
async def record_post_close_adjustment(
    shift_id: int, payload: schemas.ShiftCashAdjustmentCreate,
    db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user),
):
    if current_user.role != UserRole.ADMIN:
        raise AuthorizationError("الإدارة فقط تسجل تسوية بعد الإقفال")
    shift = await db.scalar(select(CashierShift).where(CashierShift.id == shift_id).with_for_update())
    if not shift or shift.end_time is None:
        raise ValidationError("التسوية اللاحقة تتطلب شيفتًا مغلقًا")
    if not await ShiftsService(db).shift_uses_cash_ledger(shift):
        raise ValidationError("الشيفت قديم؛ استخدم إضافة العهدة التاريخية")
    if payload.amount == 0:
        raise ValidationError("مبلغ التسوية لا يمكن أن يكون صفرًا")
    existing = await db.scalar(select(ShiftCashAdjustment).where(
        ShiftCashAdjustment.idempotency_key == payload.idempotency_key
    ))
    if existing:
        if existing.shift_id != shift_id or existing.amount != payload.amount or existing.reason != payload.reason.strip():
            raise ValidationError("مفتاح التسوية مستخدم لعملية مختلفة")
        return {"id": existing.id, "shift_id": existing.shift_id, "amount": float(existing.amount),
                "reason": existing.reason, "actor_id": existing.actor_id, "created_at": existing.created_at.isoformat()}
    row = ShiftCashAdjustment(
        shift_id=shift_id, actor_id=current_user.id,
        amount=payload.amount, reason=payload.reason.strip(), idempotency_key=payload.idempotency_key,
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return {"id": row.id, "shift_id": row.shift_id, "amount": float(row.amount),
            "reason": row.reason, "actor_id": row.actor_id, "created_at": row.created_at.isoformat()}


@router.get("/current/cash", response_model=schemas.CurrentShiftCashResponse)
async def get_current_shift_cash(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
    redis=Depends(get_redis),
):
    if current_user.role != UserRole.CASHIER:
        raise AuthorizationError("Only cashier can view the current shift")
    shift = await _get_current_shift(db, current_user.id, redis)
    if not shift:
        return {"active": False}
    ledger_mode = await ShiftsService(db).shift_uses_cash_ledger(shift)
    expenses = await db.scalar(select(func.sum(ShiftExpense.amount)).where(
        ShiftExpense.shift_id == shift.id,
        ShiftExpense.is_deleted == False,
        *((ShiftExpense.paid_from == "shift_cash",) if shift.cash_tracking_enabled else ()),
    )) or Decimal(0)
    return {
        "active": True,
        "shift_id": shift.id,
        "target_date": shift.target_date.isoformat(),
        "stale_shift": shift.target_date != _get_business_date(),
        "opening_cash": float(shift.opening_cash or 0),
        "opening_confirmed": bool(shift.opening_confirmed_at) if ledger_mode else True,
        "opening_cash_editable": True,
        "cash_tracking_enabled": ledger_mode,
        "actual_closing_cash": float(shift.actual_closing_cash) if shift.actual_closing_cash is not None else None,
        "closing_note": shift.closing_note or "",
        "expenses_total": float(expenses),
    }


@router.patch("/current/cash", response_model=schemas.ShiftActionMessageResponse)
async def update_current_shift_cash(
    payload: schemas.ShiftCashUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
    redis=Depends(get_redis),
):
    if current_user.role != UserRole.CASHIER:
        raise AuthorizationError("Only cashier can reconcile the current shift")
    shift = await _get_current_shift(db, current_user.id, redis)
    if not shift:
        raise ValidationError("لا يوجد شيفت نشط لتسويته")
    shift = await db.scalar(
        select(CashierShift).where(
            CashierShift.id == shift.id,
            CashierShift.user_id == current_user.id,
            CashierShift.end_time.is_(None),
        ).with_for_update().execution_options(populate_existing=True)
    )
    if not shift:
        raise ValidationError("لا يوجد شيفت نشط لتسويته")
    changes = payload.model_dump(exclude_unset=True)
    if "opening_cash" in changes and changes["opening_cash"] is None:
        raise ValidationError("عهدة بداية الشيفت لا يمكن تركها فارغة")
    if "opening_cash" in changes and changes["opening_cash"] is not None and not shift.opening_confirmed_at:
        shift.opening_confirmed_at = _shifts_router_module().datetime.now(UTC)
    for field, value in changes.items():
        setattr(shift, field, value)
    await db.commit()
    return {"message": "Shift cash updated", "shift_id": shift.id}


@router.get("/current/reconciliation", response_model=schemas.ShiftReportItemResponse)
async def current_reconciliation(
    db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user),
    redis=Depends(get_redis),
):
    if current_user.role != UserRole.CASHIER:
        raise AuthorizationError("الكاشير فقط يعرض تسوية شيفته")
    shift = await _get_current_shift(db, current_user.id, redis)
    if not shift:
        return {"active": False}
    report = await ShiftsService(db).get_shifts_report(shift.target_date)
    return next(item for item in report if item["id"] == shift.id)


@router.post("/{shift_id}/cash-additions", response_model=schemas.CashAdditionResponse)
async def create_shift_cash_addition(
    shift_id: int,
    payload: schemas.CashAdditionCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    if current_user.role != UserRole.ADMIN:
        raise AuthorizationError("Only admin can add recovered shift cash")

    shift = await db.scalar(
        select(CashierShift).where(CashierShift.id == shift_id).with_for_update()
    )
    if not shift:
        raise NotFoundError("Shift")
    if await ShiftsService(db).shift_uses_cash_ledger(shift):
        raise ValidationError("استخدم التسوية اللاحقة للشيفتات ذات سجل التحصيل الجديد")
    if shift.end_time is None:
        raise ValidationError("لا يمكن إضافة مبلغ قبل إغلاق الشيفت")
    if shift.actual_closing_cash is None:
        raise ValidationError("يجب تسجيل النقد الفعلي للشيفت قبل إضافة المبلغ")

    reason = payload.reason.strip()
    if len(reason) < 2:
        raise ValidationError("سبب إضافة المبلغ مطلوب")

    addition = ShiftCashAddition(
        shift_id=shift.id,
        admin_id=current_user.id,
        amount=payload.amount,
        reason=reason,
    )
    db.add(addition)
    await db.commit()
    await db.refresh(addition)

    additions_total = await db.scalar(select(func.sum(ShiftCashAddition.amount)).where(
        ShiftCashAddition.shift_id == shift.id,
    )) or Decimal(0)
    adjusted_closing_cash = (shift.actual_closing_cash or Decimal(0)) + additions_total
    return {
        "id": addition.id,
        "shift_id": shift.id,
        "amount": float(addition.amount),
        "reason": addition.reason,
        "admin_id": addition.admin_id,
        "created_at": addition.created_at.isoformat(),
        "cash_additions_total": float(additions_total),
        "adjusted_closing_cash": float(adjusted_closing_cash),
    }
