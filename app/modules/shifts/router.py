from datetime import date, datetime

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.enums import UserRole
from app.core.exceptions import AuthorizationError
from app.modules.auth.dependencies import get_current_user
from app.modules.shifts import schemas
from app.modules.shifts.cash_router import (
    _cash_movement_payload,
    admin_close_shift,
    confirm_customer_cash,
    confirm_direct_rider_settlement,
    confirm_rider_handoff,
    confirm_shift_close,
    create_shift_cash_addition,
    current_reconciliation,
    get_current_shift_cash,
    get_order_cash_status,
    record_post_close_adjustment,
    reverse_cash_movement,
    rider_cash_outstanding,
    rider_cash_pending_direct_settlement,
    update_current_shift_cash,
)
from app.modules.shifts.cash_router import router as cash_router
from app.modules.shifts.expenses_router import (
    _admin_expense_payload,
    _audit_expense,
    _expense_totals,
    _expense_values,
    _validated_expense_shift,
    create_admin_expense,
    create_current_expense,
    delete_admin_expense,
    delete_current_expense,
    get_expense_audit,
    list_admin_expense_shifts,
    list_admin_expenses,
    list_current_expenses,
    update_admin_expense,
)
from app.modules.shifts.expenses_router import router as expenses_router
from app.modules.shifts.schemas import (
    AdminExpenseCreate,
    AdminExpenseUpdate,
    AdminForceCloseShift,
    CashAdditionCreate,
    CashCollectionCreate,
    CashReversalCreate,
    ExpenseCreate,
    RiderHandoffCreate,
    ShiftCashAdjustmentCreate,
    ShiftCashUpdate,
    ShiftCloseConfirmation,
)
from app.modules.shifts.service import (
    ShiftsService,
    get_business_date,
    is_approved_cutover_shift,
)
from app.modules.users.models import User

router = APIRouter(prefix="/shifts", tags=["shifts"])


async def _current_shift(db: AsyncSession, user_id: int, redis):
    return await ShiftsService(db, redis).start_shift(user_id, sync_web_orders=True)


@router.get("", response_model=list[schemas.ShiftReportItemResponse])
async def get_shifts(
    target_date: date | None = Query(default=None),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    if current_user.role != UserRole.ADMIN:
        raise AuthorizationError("Only admin can view shifts report")

    shifts_service = ShiftsService(db)
    dt = target_date or get_business_date()
    return await shifts_service.get_shifts_report(dt)


@router.get("/business-date", response_model=schemas.ShiftBusinessDateResponse)
async def get_shift_business_date(
    current_user: User = Depends(get_current_user),
):
    if current_user.role != UserRole.ADMIN:
        raise AuthorizationError("Only admin can view shifts report")
    return {"business_date": get_business_date().isoformat()}


router.include_router(cash_router)
router.include_router(expenses_router)

__all__ = [
    "AdminExpenseCreate",
    "AdminExpenseUpdate",
    "AdminForceCloseShift",
    "CashAdditionCreate",
    "CashCollectionCreate",
    "CashReversalCreate",
    "ExpenseCreate",
    "RiderHandoffCreate",
    "ShiftCashAdjustmentCreate",
    "ShiftCashUpdate",
    "ShiftCloseConfirmation",
    "_admin_expense_payload",
    "_audit_expense",
    "_cash_movement_payload",
    "_current_shift",
    "_expense_totals",
    "_expense_values",
    "_validated_expense_shift",
    "admin_close_shift",
    "confirm_customer_cash",
    "confirm_direct_rider_settlement",
    "confirm_rider_handoff",
    "confirm_shift_close",
    "create_admin_expense",
    "create_current_expense",
    "create_shift_cash_addition",
    "current_reconciliation",
    "datetime",
    "delete_admin_expense",
    "delete_current_expense",
    "get_business_date",
    "get_current_shift_cash",
    "get_expense_audit",
    "get_order_cash_status",
    "get_shift_business_date",
    "get_shifts",
    "is_approved_cutover_shift",
    "list_admin_expense_shifts",
    "list_admin_expenses",
    "list_current_expenses",
    "record_post_close_adjustment",
    "reverse_cash_movement",
    "rider_cash_outstanding",
    "rider_cash_pending_direct_settlement",
    "router",
    "update_admin_expense",
    "update_current_shift_cash",
]
