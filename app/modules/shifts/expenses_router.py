import asyncio
from datetime import date
from decimal import Decimal
from importlib import import_module

from fastapi import APIRouter, Depends, Query
from sqlalchemy import desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.core.database import get_db
from app.core.enums import UserRole
from app.core.exceptions import AuthorizationError, NotFoundError, ValidationError
from app.core.redis import get_redis
from app.modules.auth.dependencies import get_current_user
from app.modules.shifts import schemas
from app.modules.shifts.models import CashierShift, ShiftExpense, ShiftExpenseAudit
from app.modules.shifts.service import ShiftsService
from app.modules.users.models import User

router = APIRouter(tags=["shifts"])


def _shifts_router_module():
    return import_module("app.modules.shifts.router")


def _get_business_date():
    return _shifts_router_module().get_business_date()


async def _get_current_shift(db: AsyncSession, user_id: int, redis):
    return await _shifts_router_module()._current_shift(db, user_id, redis)


def _expense_values(expense) -> dict:
    return {
        "shift_id": expense.shift_id, "target_date": expense.target_date.isoformat(),
        "title": expense.title, "amount": str(expense.amount),
        "paid_from": expense.paid_from, "receipt_reference": expense.receipt_reference,
        "note": expense.note, "is_deleted": expense.is_deleted,
    }


def _audit_expense(db: AsyncSession, expense, actor_id: int, action: str, before: dict | None = None) -> None:
    db.add(ShiftExpenseAudit(
        expense_id=expense.id, actor_id=actor_id, action=action,
        before_values=before, after_values=_expense_values(expense),
    ))


async def _expense_totals(db: AsyncSession, shift_id: int, target_date: date) -> tuple[Decimal, Decimal]:
    shift = await db.get(CashierShift, shift_id)
    shift_total = await db.scalar(select(func.sum(ShiftExpense.amount)).where(
        ShiftExpense.shift_id == shift_id,
        ShiftExpense.is_deleted == False,
        *((ShiftExpense.paid_from == "shift_cash",) if shift and shift.cash_tracking_enabled else ()),
    )) or Decimal(0)
    day_total = await db.scalar(select(func.sum(ShiftExpense.amount)).where(
        ShiftExpense.target_date == target_date,
        ShiftExpense.is_deleted == False,
    )) or Decimal(0)
    return shift_total, day_total


async def _validated_expense_shift(db: AsyncSession, shift_id: int, target_date: date):
    shift = await db.get(CashierShift, shift_id)
    owner = await db.get(User, shift.user_id) if shift else None
    if not shift or shift.target_date != target_date or not owner or owner.role != UserRole.CASHIER:
        raise ValidationError("اختر شيفت كاشير مسجل في يوم المصروف")
    return shift, owner


def _admin_expense_payload(expense, recorder: User, owner: User | None = None) -> dict:
    return {
        "id": expense.id,
        "title": expense.title,
        "amount": float(expense.amount),
        "note": expense.note,
        "paid_from": expense.paid_from,
        "receipt_reference": expense.receipt_reference,
        "target_date": expense.target_date.isoformat(),
        "created_at": expense.created_at.isoformat(),
        "recorded_by": recorder.full_name or recorder.username,
        "shift_id": expense.shift_id,
        "shift_owner": (owner.full_name or owner.username) if owner else None,
        "source": "admin" if recorder.role == UserRole.ADMIN else "cashier",
        "editable_date": expense.shift_id is None,
    }


@router.get("/current/expenses", response_model=schemas.CurrentExpenseListResponse)
async def list_current_expenses(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
    redis=Depends(get_redis),
):
    if current_user.role != UserRole.CASHIER:
        raise AuthorizationError("Only cashier can view shift expenses")
    shift = await _get_current_shift(db, current_user.id, redis)
    if not shift:
        return {"shift_id": None, "total": 0, "items": []}
    rows = (await db.execute(select(ShiftExpense).where(
        ShiftExpense.shift_id == shift.id,
        ShiftExpense.is_deleted == False,
        *((ShiftExpense.paid_from == "shift_cash",) if shift.cash_tracking_enabled else ()),
    ).order_by(desc(ShiftExpense.id)))).scalars().all()
    return {
        "shift_id": shift.id,
        "total": float(sum((row.amount or 0) for row in rows)),
        "items": [{"id": row.id, "title": row.title, "amount": float(row.amount), "note": row.note, "receipt_reference": row.receipt_reference, "paid_from": row.paid_from, "created_at": row.created_at.isoformat(), "can_delete": row.user_id == current_user.id} for row in rows],
    }


@router.post("/current/expenses", response_model=schemas.CurrentExpenseCreateResponse)
async def create_current_expense(
    payload: schemas.ExpenseCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
    redis=Depends(get_redis),
):
    if current_user.role != UserRole.CASHIER:
        raise AuthorizationError("Only cashier can add shift expenses")
    shift = await _get_current_shift(db, current_user.id, redis)
    if not shift:
        raise ValidationError("لا يوجد شيفت نشط لتسجيل المصروف")
    if shift.target_date != _get_business_date():
        raise ValidationError("الشيفت من يوم عمل سابق؛ أكمل العدّ والتسليم قبل تسجيل مصروفات جديدة")
    ledger_mode = await ShiftsService(db).shift_uses_cash_ledger(shift)
    if ledger_mode and shift.opening_confirmed_at is None:
        raise ValidationError("أكد عدّ عهدة بداية الشيفت قبل تسجيل المصروف")
    expense = ShiftExpense(shift_id=shift.id, user_id=current_user.id, target_date=shift.target_date, title=payload.title.strip(), amount=payload.amount, note=payload.note.strip() if payload.note else None, receipt_reference=payload.receipt_reference, paid_from="shift_cash")
    db.add(expense)
    if ledger_mode:
        await db.flush()
        _audit_expense(db, expense, current_user.id, "created")
    await db.commit()
    await db.refresh(expense)
    shift_total, day_total = await _shifts_router_module()._expense_totals(db, shift.id, shift.target_date)
    from app.core.events import order_events_manager
    asyncio.create_task(order_events_manager.emit({"type": "EXPENSE_UPDATED", "data": {"shift_id": shift.id, "target_date": shift.target_date.isoformat(), "shift_total": float(shift_total), "day_total": float(day_total)}}))
    return {
        "id": expense.id,
        "title": expense.title,
        "amount": float(expense.amount),
        "note": expense.note,
        "paid_from": expense.paid_from,
        "receipt_reference": expense.receipt_reference,
        "created_at": expense.created_at.isoformat(),
        "can_delete": True,
        "shift_total": float(shift_total),
        "day_total": float(day_total),
    }


@router.delete("/current/expenses/{expense_id}", response_model=schemas.ExpenseDeleteResponse)
async def delete_current_expense(
    expense_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
    redis=Depends(get_redis),
):
    if current_user.role != UserRole.CASHIER:
        raise AuthorizationError("Only cashier can delete shift expenses")
    shift = await _get_current_shift(db, current_user.id, redis)
    expense = await db.scalar(select(ShiftExpense).where(ShiftExpense.id == expense_id, ShiftExpense.user_id == current_user.id, ShiftExpense.shift_id == (shift.id if shift else -1), ShiftExpense.is_deleted == False))
    if not expense:
        raise NotFoundError("Expense")
    before = _expense_values(expense) if shift and await ShiftsService(db).shift_uses_cash_ledger(shift) else None
    expense.is_deleted = True
    if before is not None:
        _audit_expense(db, expense, current_user.id, "deleted", before)
    await db.commit()
    shift_total, day_total = await _shifts_router_module()._expense_totals(db, expense.shift_id, expense.target_date)
    from app.core.events import order_events_manager
    asyncio.create_task(order_events_manager.emit({"type": "EXPENSE_UPDATED", "data": {"shift_id": expense.shift_id, "target_date": expense.target_date.isoformat(), "shift_total": float(shift_total), "day_total": float(day_total)}}))
    return {"message": "Expense deleted", "shift_total": float(shift_total), "day_total": float(day_total)}


@router.get("/admin/expense-shifts", response_model=list[schemas.AdminExpenseShiftOption])
async def list_admin_expense_shifts(
    target_date: date = Query(...),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    if current_user.role != UserRole.ADMIN:
        raise AuthorizationError("Only admin can manage expenses")
    rows = (await db.execute(
        select(CashierShift, User)
        .join(User, User.id == CashierShift.user_id)
        .where(CashierShift.target_date == target_date, User.role == UserRole.CASHIER)
        .order_by(CashierShift.start_time, CashierShift.id)
    )).all()
    return [{
        "id": shift.id,
        "cashier_name": owner.full_name or owner.username,
        "start_time": shift.start_time.isoformat() if shift.start_time else None,
        "end_time": shift.end_time.isoformat() if shift.end_time else None,
    } for shift, owner in rows]


@router.get("/admin/expenses", response_model=schemas.AdminExpenseListResponse)
async def list_admin_expenses(
    start_date: date = Query(...),
    end_date: date = Query(...),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    if current_user.role != UserRole.ADMIN:
        raise AuthorizationError("Only admin can manage expenses")
    if start_date > end_date:
        raise ValidationError("تاريخ البداية يجب أن يسبق تاريخ النهاية")
    shift_owner = aliased(User)
    rows = (await db.execute(
        select(ShiftExpense, User, shift_owner)
        .join(User, User.id == ShiftExpense.user_id)
        .outerjoin(CashierShift, CashierShift.id == ShiftExpense.shift_id)
        .outerjoin(shift_owner, shift_owner.id == CashierShift.user_id)
        .where(
            ShiftExpense.target_date >= start_date,
            ShiftExpense.target_date <= end_date,
            ShiftExpense.is_deleted == False,
        )
        .order_by(ShiftExpense.target_date.desc(), ShiftExpense.created_at.desc())
    )).all()
    items = [_admin_expense_payload(expense, recorder, owner) for expense, recorder, owner in rows]
    total = sum((expense.amount or Decimal(0)) for expense, _, _ in rows)
    return {"items": items, "count": len(items), "total": float(total)}


@router.post("/admin/expenses", response_model=schemas.AdminExpenseResponse)
async def create_admin_expense(
    payload: schemas.AdminExpenseCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    if current_user.role != UserRole.ADMIN:
        raise AuthorizationError("Only admin can manage expenses")
    title = payload.title.strip()
    if len(title) < 2:
        raise ValidationError("اسم بند المصروف مطلوب")
    shift, owner = await _validated_expense_shift(db, payload.shift_id, payload.target_date)
    expense = ShiftExpense(
        shift_id=shift.id,
        user_id=current_user.id,
        target_date=payload.target_date,
        title=title,
        amount=payload.amount,
        note=payload.note.strip() if payload.note else None,
        receipt_reference=payload.receipt_reference,
        paid_from=payload.paid_from,
    )
    db.add(expense)
    if await ShiftsService(db).shift_uses_cash_ledger(shift):
        await db.flush()
        _audit_expense(db, expense, current_user.id, "created")
    await db.commit()
    await db.refresh(expense)
    shift_total, day_total = await _shifts_router_module()._expense_totals(db, shift.id, expense.target_date)
    from app.core.events import order_events_manager
    asyncio.create_task(order_events_manager.emit({"type": "EXPENSE_UPDATED", "data": {"shift_id": shift.id, "target_date": expense.target_date.isoformat(), "shift_total": float(shift_total), "day_total": float(day_total)}}))
    return _admin_expense_payload(expense, current_user, owner)


@router.patch("/admin/expenses/{expense_id}", response_model=schemas.AdminExpenseResponse)
async def update_admin_expense(
    expense_id: int,
    payload: schemas.AdminExpenseUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    if current_user.role != UserRole.ADMIN:
        raise AuthorizationError("Only admin can manage expenses")
    expense = await db.scalar(select(ShiftExpense).where(ShiftExpense.id == expense_id, ShiftExpense.is_deleted == False))
    if not expense:
        raise NotFoundError("Expense")
    original_shift = await db.get(CashierShift, expense.shift_id) if expense.shift_id else None
    original_uses_ledger = bool(original_shift and await ShiftsService(db).shift_uses_cash_ledger(original_shift))
    if original_uses_ledger and original_shift.end_time is not None:
        raise ValidationError("مصروف الشيفت المغلق ثابت؛ سجل تصحيحًا لاحقًا بدل تعديل الأصل")
    before = _expense_values(expense) if original_uses_ledger else None
    changes = payload.model_dump(exclude_unset=True)
    if "paid_from" in changes and changes["paid_from"] is None:
        raise ValidationError("حدد مصدر النقد للمصروف")
    if "target_date" in changes and changes["target_date"] is None:
        raise ValidationError("يوم المصروف مطلوب")
    recorder = await db.get(User, expense.user_id)
    if expense.shift_id is not None and "target_date" in changes and changes["target_date"] != expense.target_date and "shift_id" not in changes:
        raise ValidationError("لا يمكن تغيير يوم مصروف مرتبط بشيفت كاشير")
    owner = None
    if "shift_id" in changes:
        if not recorder or recorder.role != UserRole.ADMIN or changes["shift_id"] is None:
            raise ValidationError("لا يمكن تغيير شيفت مصروف الكاشير")
        target_shift, owner = await _validated_expense_shift(
            db, changes["shift_id"], changes.get("target_date") or expense.target_date,
        )
        if await ShiftsService(db).shift_uses_cash_ledger(target_shift) and target_shift.end_time is not None:
            raise ValidationError("لا تنقل المصروف إلى شيفت مغلق؛ سجل تسوية لاحقة")
    if "title" in changes:
        changes["title"] = changes["title"].strip()
        if len(changes["title"]) < 2:
            raise ValidationError("اسم بند المصروف مطلوب")
    for field, value in changes.items():
        if field == "note" and value is not None:
            value = value.strip() or None
        setattr(expense, field, value)
    if before is not None:
        _audit_expense(db, expense, current_user.id, "updated", before)
    await db.commit()
    await db.refresh(expense)
    if expense.shift_id is not None and owner is None:
        shift = await db.get(CashierShift, expense.shift_id)
        owner = await db.get(User, shift.user_id) if shift else None
    from app.core.events import order_events_manager
    asyncio.create_task(order_events_manager.emit({"type": "EXPENSE_UPDATED", "data": {"shift_id": expense.shift_id, "target_date": expense.target_date.isoformat()}}))
    return _admin_expense_payload(expense, recorder, owner)


@router.get("/admin/expenses/{expense_id}/audit", response_model=list[schemas.ExpenseAuditEntryResponse])
async def get_expense_audit(
    expense_id: int, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user),
):
    if current_user.role != UserRole.ADMIN:
        raise AuthorizationError("الإدارة فقط تعرض سجل تعديل المصروف")
    rows = (await db.execute(select(ShiftExpenseAudit).where(
        ShiftExpenseAudit.expense_id == expense_id
    ).order_by(ShiftExpenseAudit.id))).scalars().all()
    return [{"id": row.id, "actor_id": row.actor_id, "action": row.action,
             "before": row.before_values, "after": row.after_values,
             "created_at": row.created_at.isoformat()} for row in rows]


@router.delete("/admin/expenses/{expense_id}", response_model=schemas.ExpenseDeleteResponse)
async def delete_admin_expense(
    expense_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    if current_user.role != UserRole.ADMIN:
        raise AuthorizationError("Only admin can manage expenses")
    expense = await db.scalar(select(ShiftExpense).where(ShiftExpense.id == expense_id, ShiftExpense.is_deleted == False))
    if not expense:
        raise NotFoundError("Expense")
    shift = await db.get(CashierShift, expense.shift_id) if expense.shift_id else None
    shift_uses_ledger = bool(shift and await ShiftsService(db).shift_uses_cash_ledger(shift))
    if shift_uses_ledger and shift.end_time is not None:
        raise ValidationError("لا تحذف مصروف شيفت مغلق؛ سجل تصحيحًا لاحقًا")
    before = _expense_values(expense) if shift_uses_ledger else None
    expense.is_deleted = True
    if before is not None:
        _audit_expense(db, expense, current_user.id, "deleted", before)
    await db.commit()
    from app.core.events import order_events_manager
    asyncio.create_task(order_events_manager.emit({"type": "EXPENSE_UPDATED", "data": {"shift_id": expense.shift_id, "target_date": expense.target_date.isoformat()}}))
    return {"message": "Expense deleted"}
