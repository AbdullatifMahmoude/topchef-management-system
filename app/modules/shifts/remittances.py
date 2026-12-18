from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import case, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import get_db
from app.core.enums import OrderStatus, OrderType, PaymentMethod, UserRole
from app.core.exceptions import AuthorizationError
from app.modules.infrastructure.delivery import require_delivery_app
from app.modules.infrastructure.dependencies import require_role
from app.modules.orders.models import Order
from app.modules.shifts.cash_custody import (
    active_shift,
    cash_collection_available,
    record_rider_handoff,
)
from app.modules.shifts.models import OrderCashMovement, RiderRemittance
from app.modules.users.models import User
from app.modules.users.schemas import UserResponse

router = APIRouter(tags=["Rider remittances"])
Db = Annotated[AsyncSession, Depends(get_db)]
Captain = Annotated[UserResponse, Depends(require_role(UserRole.DELIVERY))]
Cashier = Annotated[UserResponse, Depends(require_role(UserRole.CASHIER))]
Amount = Annotated[int, Field(strict=True, gt=0, le=999_999_999_999)]
Version = Annotated[int, Field(strict=True, ge=1)]
OPEN = ("pending", "returned")


class RemittanceAmount(BaseModel):
    model_config = ConfigDict(extra="forbid")
    amount_piastres: Amount


class RemittanceCreate(RemittanceAmount):
    request_key: UUID


class RemittanceEdit(RemittanceAmount):
    version: Version


class RemittanceDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: Version
    action: Literal["confirm", "return"]
    counted_piastres: Annotated[int, Field(strict=True, ge=0, le=999_999_999_999)]


class RemittanceResponse(BaseModel):
    id: int
    rider_id: int
    amount_piastres: int
    counted_piastres: int | None = None
    status: str
    version: int


class OutstandingOrderItem(BaseModel):
    order_id: int
    order_number: str | None = None
    balance_piastres: int


class RemittanceAllocationItem(OutstandingOrderItem):
    paid_piastres: int
    remaining_piastres: int


class RemittanceSummaryResponse(BaseModel):
    balance_piastres: int
    orders: list[OutstandingOrderItem]
    requests: list[RemittanceResponse]


class RemittanceQueueItem(RemittanceResponse):
    rider_name: str


class RemittanceQueueResponse(BaseModel):
    delivery_app_enabled: bool
    requests: list[RemittanceQueueItem]
    next_offset: int | None = None


class RemittancePreviewResponse(RemittanceResponse):
    allocations: list[RemittanceAllocationItem]


def request_payload(row: RiderRemittance) -> dict:
    return {
        "id": row.id, "rider_id": row.rider_id, "amount_piastres": row.amount_piastres,
        "counted_piastres": row.counted_piastres, "status": row.status, "version": row.version,
    }


async def ensure_active(db: AsyncSession, actor: UserResponse) -> None:
    if await db.scalar(select(User.id).where(
        User.id == actor.id, User.role == actor.role, User.is_active.is_(True), User.is_deleted.is_(False),
    )) is None:
        raise AuthorizationError("الحساب غير متاح")


async def outstanding(db: AsyncSession, rider_id: int, *, lock: bool = False) -> list[dict]:
    movement = OrderCashMovement
    net = func.sum(case(
        (movement.to_holder == "rider", movement.amount),
        (movement.from_holder == "rider", -movement.amount),
        else_=0,
    ))
    balances = select(movement.order_id, net.label("balance")).where(
        movement.rider_id == rider_id,
    ).group_by(movement.order_id).having(net > 0).subquery()
    scope = (
        Order.delivery_person_id == rider_id, Order.order_type == OrderType.DELIVERY,
        Order.payment_method == PaymentMethod.CASH, Order.order_status == OrderStatus.DELIVERED,
        Order.is_deleted.is_(False),
    )
    query = select(Order.id, Order.order_number, Order.cash_tracking_enabled, balances.c.balance).join(
        balances, balances.c.order_id == Order.id,
    ).where(*scope).order_by(Order.created_at, Order.id)
    if lock:
        # Lock in stable ID order. Recompute balances after any concurrent cash write commits.
        ids = (await db.scalars(select(Order.id).where(
            *scope, Order.id.in_(select(balances.c.order_id)),
        ).order_by(Order.id).with_for_update())).all()
        if not ids:
            return []
        query = query.where(Order.id.in_(ids))
    rows = []
    for order_id, number, tracking, balance in (await db.execute(query)).all():
        if not tracking:
            legacy = await db.get(Order, order_id)
            if not await cash_collection_available(db, legacy):
                continue
        rows.append({"order_id": order_id, "order_number": number, "balance_piastres": int(balance * 100)})
    return rows


def allocate(rows: list[dict], amount: int) -> list[dict]:
    result = []
    left = amount
    for row in rows:
        if left == 0:
            break
        applied = min(row["balance_piastres"], left)
        result.append({**row, "paid_piastres": applied, "remaining_piastres": row["balance_piastres"] - applied})
        left -= applied
    if left:
        raise HTTPException(409, "المبلغ أكبر من العهدة المتاحة للتوريد")
    return result


async def get_request(
    db: AsyncSession, request_id: int, *, rider_id: int | None = None, lock: bool = False,
) -> RiderRemittance:
    query = select(RiderRemittance).where(RiderRemittance.id == request_id)
    if rider_id is not None:
        query = query.where(RiderRemittance.rider_id == rider_id)
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    row = await db.scalar(query)
    if row is None:
        raise HTTPException(404, "طلب التوريد غير موجود")
    return row


@router.get("/delivery/finances/summary", response_model=RemittanceSummaryResponse, dependencies=[Depends(require_delivery_app)])
async def summary(captain: Captain, db: Db):
    await ensure_active(db, captain)
    orders = await outstanding(db, captain.id)
    requests = await db.scalars(select(RiderRemittance).where(
        RiderRemittance.rider_id == captain.id,
    ).order_by(RiderRemittance.id.desc()).limit(10))
    return {
        "balance_piastres": sum(row["balance_piastres"] for row in orders),
        "orders": orders, "requests": [request_payload(row) for row in requests],
    }


@router.post("/delivery/remittances", response_model=RemittanceResponse, status_code=201, dependencies=[Depends(require_delivery_app)])
async def submit(data: RemittanceCreate, captain: Captain, db: Db):
    await ensure_active(db, captain)
    key = str(data.request_key)
    existing_query = select(RiderRemittance).where(
        RiderRemittance.request_key == key, RiderRemittance.rider_id == captain.id,
    )
    existing = await db.scalar(existing_query)
    if existing:
        if existing.version != 1 or existing.amount_piastres != data.amount_piastres:
            raise HTTPException(409, "طلب التوريد اتغير. حدّث القائمة")
        return request_payload(existing)
    allocate(await outstanding(db, captain.id), data.amount_piastres)
    row = RiderRemittance(rider_id=captain.id, request_key=key, amount_piastres=data.amount_piastres)
    db.add(row)
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        existing = await db.scalar(existing_query)
        if existing and existing.version == 1 and existing.amount_piastres == data.amount_piastres:
            return request_payload(existing)
        raise HTTPException(409, "فيه طلب توريد مفتوح بالفعل. حدّث القائمة") from exc
    return request_payload(row)


@router.patch("/delivery/remittances/{request_id}", response_model=RemittanceResponse, dependencies=[Depends(require_delivery_app)])
async def edit(request_id: int, data: RemittanceEdit, captain: Captain, db: Db):
    await ensure_active(db, captain)
    row = await get_request(db, request_id, rider_id=captain.id, lock=True)
    if row.status == "pending" and row.version == data.version + 1 and row.amount_piastres == data.amount_piastres:
        return request_payload(row)
    if row.status != "returned" or row.version != data.version:
        raise HTTPException(409, "حالة طلب التوريد اتغيرت. حدّث القائمة")
    allocate(await outstanding(db, captain.id), data.amount_piastres)
    row.amount_piastres = data.amount_piastres
    row.counted_piastres = None
    row.cashier_id = None
    row.status = "pending"
    row.version += 1
    await db.commit()
    return request_payload(row)


@router.get("/shifts/cash/remittances", response_model=RemittanceQueueResponse)
async def queue(cashier: Cashier, db: Db, offset: Annotated[int, Query(ge=0)] = 0):
    await ensure_active(db, cashier)
    page_size = 25
    rows = (await db.execute(select(RiderRemittance, User.full_name, User.username).join(
        User, User.id == RiderRemittance.rider_id,
    ).where(RiderRemittance.status == "pending").order_by(RiderRemittance.id).limit(page_size + 1).offset(offset))).all()
    return {
        "delivery_app_enabled": settings.delivery_app_enabled,
        "requests": [{**request_payload(row), "rider_name": name or username} for row, name, username in rows[:page_size]],
        "next_offset": offset + page_size if len(rows) > page_size else None,
    }


@router.get("/shifts/cash/remittances/{request_id}/preview", response_model=RemittancePreviewResponse)
async def preview(request_id: int, cashier: Cashier, db: Db):
    await ensure_active(db, cashier)
    row = await get_request(db, request_id)
    if row.status != "pending":
        raise HTTPException(409, "حالة طلب التوريد اتغيرت. حدّث القائمة")
    return {**request_payload(row), "allocations": allocate(await outstanding(db, row.rider_id), row.amount_piastres)}


@router.post("/shifts/cash/remittances/{request_id}/decision", response_model=RemittanceResponse)
async def decide(request_id: int, data: RemittanceDecision, cashier: Cashier, db: Db):
    await ensure_active(db, cashier)
    row = await get_request(db, request_id, lock=True)
    target = "confirmed" if data.action == "confirm" else "returned"
    if (
        row.status == target and row.version == data.version + 1
        and row.cashier_id == cashier.id and row.counted_piastres == data.counted_piastres
    ):
        return request_payload(row)
    if row.status != "pending" or row.version != data.version:
        raise HTTPException(409, "حالة طلب التوريد اتغيرت. حدّث القائمة")
    if data.action == "confirm":
        if data.counted_piastres != row.amount_piastres:
            raise HTTPException(409, "المبلغ مختلف. رجّع الطلب للكابتن للتعديل")
        plan = allocate(await outstanding(db, row.rider_id, lock=True), row.amount_piastres)
        shift = await active_shift(db, cashier.id, lock=True)
        for part in plan:
            order_id = part["order_id"]
            await record_rider_handoff(
                db, order_id, cashier, Decimal(part["paid_piastres"]).scaleb(-2),
                f"rider-remittance:{row.id}:{order_id}", remittance_id=row.id, shift=shift,
            )
    row.status = target
    row.counted_piastres = data.counted_piastres
    row.cashier_id = cashier.id
    row.version += 1
    await db.commit()
    return request_payload(row)
