from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base


class CashierShift(Base):
    __tablename__ = "cashier_shifts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id", ondelete="CASCADE"), index=True)
    start_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow)
    end_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    target_date: Mapped[date] = mapped_column(Date, index=True)
    cash_tracking_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="false")
    opening_cash: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False, default=0, server_default="0")
    opening_confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    cash_expenses: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False, default=0, server_default="0")
    actual_closing_cash: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    closing_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Closing/reopening a shift updates this timestamp.
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=datetime.utcnow,
        onupdate=datetime.utcnow,
        server_default=func.now(),
        nullable=False,
    )
    
    # Optional metadata or computed stats stored here if we wanted to denormalize, 
    # but we can also just compute dynamically in the API.
    
    user = relationship("User", backref="shifts")


class ShiftExpense(Base):
    __tablename__ = "shift_expenses"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    # New admin expenses are linked to the selected cashier shift. Older
    # day-wide admin expenses may still have no shift.
    shift_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("cashier_shifts.id", ondelete="CASCADE"), nullable=True, index=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id", ondelete="CASCADE"), index=True)
    target_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(120), nullable=False)
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow, server_default=func.now(), nullable=False)
    is_deleted: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="false")
    paid_from: Mapped[str] = mapped_column(String(20), nullable=False, default="legacy_unverified", server_default="legacy_unverified")
    receipt_reference: Mapped[str | None] = mapped_column(String(200), nullable=True)

    shift = relationship("CashierShift", backref="expenses")
    user = relationship("User")


class ShiftCashAddition(Base):
    __tablename__ = "shift_cash_additions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    shift_id: Mapped[int] = mapped_column(Integer, ForeignKey("cashier_shifts.id", ondelete="CASCADE"), index=True)
    admin_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id", ondelete="RESTRICT"), index=True)
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    reason: Mapped[str] = mapped_column(String(500), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow, server_default=func.now(), nullable=False)

    shift = relationship("CashierShift", backref="cash_additions")
    admin = relationship("User")

    __table_args__ = (
        CheckConstraint("amount > 0", name="ck_shift_cash_additions_positive_amount"),
    )


class RiderRemittance(Base):
    __tablename__ = "rider_remittances"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    rider_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), index=True)
    request_key: Mapped[str] = mapped_column(String(36), unique=True)
    amount_piastres: Mapped[int] = mapped_column(BigInteger)
    counted_piastres: Mapped[int | None] = mapped_column(BigInteger)
    status: Mapped[str] = mapped_column(String(12), default="pending")
    version: Mapped[int] = mapped_column(Integer, default=1)
    cashier_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        Index("ux_rider_remittances_open", "rider_id", unique=True,
              postgresql_where=text("status IN ('pending', 'returned')"),
              sqlite_where=text("status IN ('pending', 'returned')")),
        Index("ix_rider_remittances_queue", "status", "id"),
        CheckConstraint("status IN ('pending', 'returned', 'confirmed')", name="ck_rider_remittances_status"),
        CheckConstraint("amount_piastres > 0 AND (counted_piastres IS NULL OR counted_piastres >= 0)",
                        name="ck_rider_remittances_amount"),
    )


class OrderCashMovement(Base):
    """An append-only record of restaurant-owned cash changing hands."""

    __tablename__ = "order_cash_movements"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    order_id: Mapped[int] = mapped_column(Integer, ForeignKey("orders.id", ondelete="RESTRICT"), nullable=False, index=True)
    shift_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("cashier_shifts.id", ondelete="RESTRICT"), index=True)
    rider_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("users.id", ondelete="RESTRICT"), index=True)
    remittance_id: Mapped[int | None] = mapped_column(ForeignKey("rider_remittances.id", ondelete="RESTRICT"), index=True)
    actor_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    from_holder: Mapped[str] = mapped_column(String(16), nullable=False)
    to_holder: Mapped[str] = mapped_column(String(16), nullable=False)
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    note: Mapped[str | None] = mapped_column(String(500))
    idempotency_key: Mapped[str] = mapped_column(String(100), nullable=False, unique=True)
    reversal_of_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("order_cash_movements.id", ondelete="RESTRICT"), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    __table_args__ = (
        CheckConstraint("amount > 0", name="ck_order_cash_movements_positive"),
        CheckConstraint("from_holder <> to_holder", name="ck_order_cash_movements_distinct_holders"),
    )


class ShiftCloseSnapshot(Base):
    """The figures visible at close; later corrections never rewrite them."""

    __tablename__ = "shift_close_snapshots"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    shift_id: Mapped[int] = mapped_column(Integer, ForeignKey("cashier_shifts.id", ondelete="RESTRICT"), nullable=False, unique=True)
    closed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    opening_cash: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    confirmed_cash: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    unconfirmed_cash_sales: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    cash_expenses: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    expected_cash: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    cashier_count: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    difference: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    admin_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("users.id", ondelete="RESTRICT"))
    admin_count: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    confirmation_note: Mapped[str | None] = mapped_column(String(500))


class ShiftCashAdjustment(Base):
    """Audited post-close cash correction, separate from the frozen snapshot."""

    __tablename__ = "shift_cash_adjustments"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    shift_id: Mapped[int] = mapped_column(Integer, ForeignKey("cashier_shifts.id", ondelete="RESTRICT"), nullable=False, index=True)
    actor_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    reason: Mapped[str] = mapped_column(String(500), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(100), nullable=False, unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    __table_args__ = (CheckConstraint("amount <> 0", name="ck_shift_cash_adjustments_nonzero"),)


class ShiftExpenseAudit(Base):
    __tablename__ = "shift_expense_audit"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    expense_id: Mapped[int] = mapped_column(Integer, ForeignKey("shift_expenses.id", ondelete="RESTRICT"), nullable=False, index=True)
    actor_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    action: Mapped[str] = mapped_column(String(16), nullable=False)
    before_values: Mapped[dict | None] = mapped_column(JSON)
    after_values: Mapped[dict | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
