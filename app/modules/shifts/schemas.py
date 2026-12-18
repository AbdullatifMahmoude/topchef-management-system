from datetime import date
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

# ─── Request Schemas ────────────────────────────────────────────


class ShiftCashUpdate(BaseModel):
    opening_cash: Decimal | None = Field(default=None, ge=0)
    actual_closing_cash: Decimal | None = Field(default=None, ge=0)
    closing_note: str | None = Field(default=None, max_length=500)


class ExpenseCreate(BaseModel):
    title: str = Field(min_length=2, max_length=120)
    amount: Decimal = Field(gt=0)
    note: str | None = Field(default=None, max_length=500)
    receipt_reference: str | None = Field(default=None, max_length=200)


class AdminExpenseCreate(ExpenseCreate):
    target_date: date
    shift_id: int = Field(gt=0)
    paid_from: str = Field(pattern="^(shift_cash|admin_cash)$")


class AdminExpenseUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=2, max_length=120)
    amount: Decimal | None = Field(default=None, gt=0)
    note: str | None = Field(default=None, max_length=500)
    target_date: date | None = None
    shift_id: int | None = Field(default=None, gt=0)
    paid_from: str | None = Field(default=None, pattern="^(shift_cash|admin_cash)$")
    receipt_reference: str | None = Field(default=None, max_length=200)


class CashCollectionCreate(BaseModel):
    idempotency_key: str = Field(min_length=8, max_length=100)
    note: str | None = Field(default=None, max_length=500)


class RiderHandoffCreate(CashCollectionCreate):
    amount: Decimal = Field(gt=0, max_digits=12, decimal_places=2)


class CashReversalCreate(CashCollectionCreate):
    reason: str = Field(min_length=3, max_length=500)


class ShiftCloseConfirmation(BaseModel):
    admin_count: Decimal = Field(ge=0, max_digits=12, decimal_places=2)
    note: str | None = Field(default=None, max_length=500)


class ShiftCashAdjustmentCreate(BaseModel):
    amount: Decimal = Field(max_digits=12, decimal_places=2)
    reason: str = Field(min_length=3, max_length=500)
    idempotency_key: str = Field(min_length=8, max_length=100)


class AdminForceCloseShift(BaseModel):
    actual_closing_cash: Decimal = Field(ge=0, max_digits=12, decimal_places=2)
    closing_note: str | None = Field(default=None, max_length=500)


class CashAdditionCreate(BaseModel):
    amount: Decimal = Field(gt=0, max_digits=12, decimal_places=2)
    reason: str = Field(min_length=2, max_length=500)


# ─── Response Schemas ───────────────────────────────────────────


class CashMovementResponse(BaseModel):
    id: int
    order_id: int
    shift_id: int | None = None
    rider_id: int | None = None
    actor_id: int
    from_holder: str
    to_holder: str
    amount: float
    note: str | None = None
    reversal_of_id: int | None = None
    created_at: str


class OrderCashStatusResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    cash_tracking_enabled: bool
    cash_collection_available: bool
    legacy_same_shift: bool
    movements: list[CashMovementResponse]


class RiderCashDueItem(BaseModel):
    rider_id: int | None = None
    rider_name: str
    order_id: int
    order_number: str | None = None
    restaurant_cash_due_from_rider: float


class ShiftCloseConfirmationResponse(BaseModel):
    shift_id: int
    cashier_count: float
    admin_count: float
    count_difference: float
    confirmed_at: str


class ShiftActionMessageResponse(BaseModel):
    message: str
    shift_id: int


class ShiftCashAdjustmentResponse(BaseModel):
    id: int
    shift_id: int
    amount: float
    reason: str
    actor_id: int
    created_at: str


class CashAdditionResponse(BaseModel):
    id: int
    shift_id: int
    amount: float
    reason: str
    admin_id: int
    created_at: str
    cash_additions_total: float
    adjusted_closing_cash: float


class CurrentShiftCashResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    active: bool
    shift_id: int | None = None
    target_date: str | None = None
    stale_shift: bool | None = None
    opening_cash: float | None = None
    opening_confirmed: bool | None = None
    opening_cash_editable: bool | None = None
    cash_tracking_enabled: bool | None = None
    actual_closing_cash: float | None = None
    closing_note: str | None = None
    expenses_total: float | None = None


class ShiftReportItemResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: int | None = None
    active: bool | None = None
    user_id: int | None = None
    cashier_name: str | None = None
    start_time: str | None = None
    end_time: str | None = None
    total_orders: int | None = None
    successful_orders: int | None = None
    cancelled_orders: int | None = None
    total_sales: float | None = None
    average_order: float | None = None
    total_discount: float | None = None
    total_delivery_fee: float | None = None
    cash_sales: float | None = None
    opening_cash: float | None = None
    cash_expenses: float | None = None
    expected_cash: float | None = None
    actual_closing_cash: float | None = None


class ShiftBusinessDateResponse(BaseModel):
    business_date: str


class CurrentExpenseItemResponse(BaseModel):
    id: int
    title: str
    amount: float
    note: str | None = None
    receipt_reference: str | None = None
    paid_from: str
    created_at: str
    can_delete: bool


class CurrentExpenseListResponse(BaseModel):
    shift_id: int | None = None
    total: float
    items: list[CurrentExpenseItemResponse]


class CurrentExpenseCreateResponse(CurrentExpenseItemResponse):
    shift_total: float
    day_total: float


class ExpenseDeleteResponse(BaseModel):
    message: str
    shift_total: float | None = None
    day_total: float | None = None


class AdminExpenseShiftOption(BaseModel):
    id: int
    cashier_name: str
    start_time: str | None = None
    end_time: str | None = None


class AdminExpenseResponse(BaseModel):
    id: int
    title: str
    amount: float
    note: str | None = None
    paid_from: str
    receipt_reference: str | None = None
    target_date: str
    created_at: str
    recorded_by: str
    shift_id: int | None = None
    shift_owner: str | None = None
    source: str
    editable_date: bool


class AdminExpenseListResponse(BaseModel):
    items: list[AdminExpenseResponse]
    count: int
    total: float


class ExpenseAuditEntryResponse(BaseModel):
    id: int
    actor_id: int
    action: str
    before: dict[str, Any] | None = None
    after: dict[str, Any] | None = None
    created_at: str
