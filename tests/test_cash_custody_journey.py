"""Cash custody journeys use an isolated database and never touch live orders."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import Depends, FastAPI, Header
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.main  # noqa: F401 - register all ORM tables
from app.core.business_calendar import business_day_start, get_current_business_date
from app.core.config import settings
from app.core.database import Base, get_db
from app.core.enums import (
    OrderSource,
    OrderStatus,
    OrderType,
    PaymentMethod,
    ProductType,
    UserRole,
)
from app.core.events import order_events_manager, publish_delivery_order_changes
from app.core.exceptions import AuthorizationError, ValidationError
from app.core.redis import get_redis
from app.modules.auth import register_auth
from app.modules.auth.dependencies import get_current_user, get_optional_user
from app.modules.menu.models import Category, Product, Variant
from app.modules.orders import register_orders
from app.modules.orders.dependencies import get_order_service
from app.modules.orders.models import (
    DeliveryReturn,
    Order,
    OrderModificationHistory,
    OrderStatusHistory,
)
from app.modules.orders.repository import OrderRepository
from app.modules.orders.router import list_orders
from app.modules.orders.schemas import (
    OrderCreate,
    OrderItemCreate,
    OrderUpdate,
    OrderUpdateFull,
)
from app.modules.orders.service import OrderService
from app.modules.report.service import get_report_data, get_report_orders
from app.modules.shifts import register_shifts, remittances
from app.modules.shifts.cash_custody import (
    assert_financial_change_clear,
    movement_summary,
    record_customer_collection,
    record_direct_rider_settlement,
    record_rider_handoff,
    reverse_movement,
)
from app.modules.shifts.models import (
    CashierShift,
    OrderCashMovement,
    ShiftCloseSnapshot,
    ShiftExpense,
    ShiftExpenseAudit,
)
from app.modules.shifts.router import (
    AdminExpenseCreate,
    AdminExpenseUpdate,
    ShiftCashAdjustmentCreate,
    ShiftCloseConfirmation,
    confirm_shift_close,
    create_admin_expense,
    get_order_cash_status,
    record_post_close_adjustment,
    rider_cash_outstanding,
    rider_cash_pending_direct_settlement,
    update_admin_expense,
)
from app.modules.shifts.service import ShiftsService
from app.modules.users import register_user
from app.modules.users.models import User
from app.modules.users.schemas import UserResponse


@pytest.fixture(autouse=True)
def fixed_journey_clock(monkeypatch):
    # Orders in these journeys start at 08:00 and some occur at 09:00.
    # Keep the clock after those events, regardless of the time tests run.
    real_datetime = datetime
    today = get_current_business_date()
    instant = real_datetime.combine(today, real_datetime.min.time(), tzinfo=UTC) + timedelta(hours=9)

    class JourneyDateTime(real_datetime):
        @classmethod
        def now(cls, tz=None):
            return instant.astimezone(tz) if tz else instant.replace(tzinfo=None)

    monkeypatch.setattr(__import__(__name__, fromlist=["datetime"]), "datetime", JourneyDateTime)
    for name in ("app.modules.shifts.service", "app.modules.shifts.cash_custody",
                 "app.modules.shifts.router", "app.modules.report.service", "app.modules.orders.repository"):
        monkeypatch.setattr(import_module(name), "datetime", JourneyDateTime)


@pytest.fixture
async def cash_db():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        yield session
    await engine.dispose()


@pytest.mark.asyncio
async def test_opening_cash_can_be_corrected_while_shift_is_open(cash_db, monkeypatch):
    router = import_module("app.modules.shifts.router")

    cashier, other, _, _, shift, _ = await seed(cash_db)
    shift.opening_cash = Decimal("0.00")
    await cash_db.commit()
    monkeypatch.setattr(router, "_current_shift", AsyncMock(return_value=shift))
    current = await router.get_current_shift_cash(db=cash_db, current_user=cashier, redis=None)
    assert current["opening_cash_editable"] is True
    await router.update_current_shift_cash(router.ShiftCashUpdate(opening_cash=Decimal("125.00")),
                                           db=cash_db, current_user=cashier, redis=None)
    current = await router.get_current_shift_cash(db=cash_db, current_user=cashier, redis=None)
    assert current["opening_cash"] == 125
    assert current["opening_cash_editable"] is True
    await router.update_current_shift_cash(router.ShiftCashUpdate(opening_cash=Decimal("150.00")),
                                           db=cash_db, current_user=cashier, redis=None)
    current = await router.get_current_shift_cash(db=cash_db, current_user=cashier, redis=None)
    assert current["opening_cash"] == 150
    report = await ShiftsService(cash_db).get_shifts_report(shift.target_date)
    assert next(item for item in report if item["id"] == shift.id)["expected_cash"] == 150
    with pytest.raises(ValidationError):
        await router.update_current_shift_cash(router.ShiftCashUpdate(opening_cash=Decimal("150.00")),
                                               db=cash_db, current_user=other, redis=None)
    shift.end_time = datetime.now(UTC)
    await cash_db.commit()
    with pytest.raises(ValidationError):
        await router.update_current_shift_cash(router.ShiftCashUpdate(opening_cash=Decimal("200.00")),
                                               db=cash_db, current_user=cashier, redis=None)


async def seed(cash_db):
    target_date = get_current_business_date()
    local_start = business_day_start(target_date)
    cashier = User(username="custody-cashier", full_name="Cashier", role=UserRole.CASHIER,
                   phone="01000003001", hashed_password="test")
    other = User(username="custody-other", full_name="Other", role=UserRole.CASHIER,
                 phone="01000003002", hashed_password="test")
    rider = User(username="custody-rider", full_name="Rider", role=UserRole.DELIVERY,
                 phone="01000003003", hashed_password="test", delivery_availability="online")
    admin = User(username="custody-admin", full_name="Admin", role=UserRole.ADMIN,
                 phone="01000003004", hashed_password="test")
    cash_db.add_all([cashier, other, rider, admin])
    await cash_db.flush()
    shift = CashierShift(user_id=cashier.id, target_date=target_date,
                         start_time=local_start - timedelta(hours=3),
                         opening_cash=Decimal("300.00"), cash_tracking_enabled=True,
                         opening_confirmed_at=datetime.now(UTC))
    other_shift = CashierShift(user_id=other.id, target_date=target_date,
                               start_time=local_start - timedelta(hours=3),
                               opening_cash=Decimal("300.00"), cash_tracking_enabled=True,
                               opening_confirmed_at=datetime.now(UTC))
    cash_db.add_all([shift, other_shift])
    await cash_db.flush()
    return cashier, other, rider, admin, shift, local_start + timedelta(hours=1)


async def order(cash_db, number, cashier, created_at, amount, kind=OrderType.TAKEAWAY, rider=None, fee="0.00"):
    row = Order(order_number=number, order_date=get_current_business_date(),
                order_source=OrderSource.CASHIER, order_status=OrderStatus.CONFIRMED,
                order_type=kind, payment_method=PaymentMethod.CASH,
                created_by_user_id=cashier.id, delivery_person_id=rider.id if rider else None,
                created_at=created_at, subtotal=Decimal(amount) - Decimal(fee),
                total_amount=Decimal(amount), delivery_fee=Decimal(fee),
                discount_amount=Decimal("0.00"), cash_tracking_enabled=True)
    cash_db.add(row)
    await cash_db.flush()
    return row


@pytest.mark.asyncio
async def test_failed_delivery_requires_return_before_retry_or_cancellation(cash_db, monkeypatch):
    cashier, other, rider, admin, _, created_at = await seed(cash_db)
    original = await order(cash_db, "APP-RETURN", cashier, created_at, "150.00", OrderType.DELIVERY, rider, "20.00")
    await cash_db.commit()
    api, _ = delivery_api(cash_db, monkeypatch, cashier, other, rider, admin)
    captain = {"X-Actor": rider.username}
    owner = {"X-Actor": cashier.username}
    wrong_owner = {"X-Actor": other.username}
    administrator = {"X-Actor": admin.username}
    queue = "/cashier/delivery/orders"
    prefix = f"/delivery/orders/{original.id}"
    returned = f"{queue}/{original.id}/return"
    retry = f"{queue}/{original.id}/retry"
    cancel = f"/orders/{original.id}/cancellation-request"
    ready = f"/orders/{original.id}/ready-for-pickup"
    history = "/delivery/orders?view=history&outcome=failed"
    first = {"attempt": 1}
    failure = {**first, "reason": "  العميل لا يرد  "}
    assignment = {**first, "captain_id": rider.id}

    async with AsyncClient(transport=ASGITransport(app=api, raise_app_exceptions=False), base_url="http://test") as client:
        assert (await client.post(f"{prefix}/fail", headers=captain, json=failure)).status_code == 409
        assert (await client.post(ready, headers=owner)).is_success
        assert (await client.post(f"{prefix}/pickup", headers=captain, json=first)).is_success
        assert (await client.post(f"{prefix}/fail", headers=captain, json={**first, "reason": " "})).status_code == 422
        for _ in range(2):
            response = await client.post(f"{prefix}/fail", headers=captain, json=failure)
            assert response.status_code == 200, response.text
            assert response.json()["status"] == "awaiting_return"
        assert (await client.get("/delivery/orders", headers=captain)).json()["orders"][0]["status"] == "awaiting_return"
        rejected_edit = await client.patch(
            f"/orders/{original.id}", headers=owner, json={"customer_address": "Late correction"},
        )
        assert rejected_edit.status_code == 400
        assert "تعذّر التسليم" in rejected_edit.json()["detail"]
        assert (await client.post(f"{prefix}/deliver", headers=captain, json={**first, "cash_collected": True})).status_code == 409
        assert (await client.post(retry, headers=owner, json=assignment)).status_code == 409
        assert (await client.post(cancel, headers=owner)).status_code == 400
        assert (await client.post(returned, headers=wrong_owner, json=first)).status_code == 403
        assert (await client.post(returned, headers=captain, json=first)).status_code == 403
        assert (await client.get(queue, headers=wrong_owner)).json()["orders"] == []
        board = (await client.get(queue, headers=owner)).json()["orders"]
        assert [(row["reason"], row["returned_at"]) for row in board] == [("العميل لا يرد", None)]
        for _ in range(2):
            assert (await client.post(returned, headers=owner, json=first)).json()["status"] == "returned"
        assert (await client.get("/delivery/orders", headers=captain)).json()["orders"] == []
        assert (await client.get(history, headers=captain)).json()["orders"][0]["status"] == "returned"
        assert await cash_db.scalar(select(OrderCashMovement.id).where(OrderCashMovement.order_id == original.id)) is None

        cancellation = (await client.post(cancel, headers=owner, json=first)).json()
        assert cancellation["status"] == "pending"
        assert (await client.get(queue, headers=owner)).json()["orders"][0]["cancellation_pending"] is True
        assert (await client.post(retry, headers=owner, json=assignment)).status_code == 409
        decision = f"/orders/cancellation-requests/{cancellation['request_id']}"
        assert (await client.patch(decision, headers=owner, json={"approve": False})).status_code == 403
        assert (await client.patch(decision, headers=administrator, json={"approve": False})).is_success
        availability = "/delivery/me/availability"
        assert (await client.patch(availability, headers=captain, json={"availability": "break"})).is_success
        assert (await client.post(retry, headers=owner, json=assignment)).status_code == 400
        assert (await client.patch(availability, headers=captain, json={"availability": "online"})).is_success
        response = await client.post(retry, headers=owner, json=assignment)
        assert response.status_code == 200, response.text
        assert response.json() == {"attempt": 2, "status": "confirmed"}
        current = (await client.get("/delivery/orders", headers=captain)).json()["orders"]
        assert [(row["attempt"], row["status"], row["ready_at"]) for row in current] == [(2, "pending", None)]
        assert (await client.get(prefix, headers=captain)).json()["status"] == "pending"
        assert (await client.post(f"{prefix}/pickup", headers=captain, json={"attempt": 2})).status_code == 409
        assert (await client.post(returned, headers=owner, json=first)).status_code == 409
        assert (await client.post(cancel, headers=owner, json=first)).status_code == 400
        assert (await client.post(ready, headers=owner, json=first)).status_code == 409
        assert (await client.post(ready, headers=owner, json={"attempt": 2})).is_success
        assert (await client.post(f"{prefix}/pickup", headers=captain, json=first)).status_code == 409
        assert (await client.post(f"{prefix}/pickup", headers=captain, json={"attempt": 2})).is_success
        assert (await client.post(f"{prefix}/fail", headers=captain, json=failure)).status_code == 409
        delivery = await client.post(f"{prefix}/deliver", headers=captain, json={"attempt": 2, "cash_collected": True})
        assert delivery.status_code == 200, delivery.text
        assert delivery.json()["status"] == "delivered"
        assert (await client.get(queue, headers=owner)).json()["orders"] == []

    record = (await cash_db.execute(select(DeliveryReturn).where(DeliveryReturn.order_id == original.id))).scalar_one()
    assert (record.attempt, record.rider_id, record.returned_by, record.reason) == (1, rider.id, cashier.id, "العميل لا يرد")
    assert (await movement_summary(cash_db, original))["customer_paid"] == Decimal("130.00")


def delivery_api(cash_db, monkeypatch, *users, connected=True):
    monkeypatch.setattr(settings, "DELIVERY_SERVICE_URL", "https://delivery.test" if connected else None)
    actors = {user.username: UserResponse.model_validate(user) for user in users}
    monkeypatch.setattr("app.modules.orders.service.order_events_manager.emit", AsyncMock())
    monkeypatch.setattr("app.modules.orders.service.is_weekly_holiday", lambda _: False)
    service = OrderService(cash_db, notification_service=AsyncMock())
    api = FastAPI()
    register_orders(api)
    register_user(api)

    async def current_user(x_actor: str = Header()):
        return actors[x_actor]

    async def db():
        try:
            yield cash_db
            if cash_db.in_transaction():
                await cash_db.commit()
            await publish_delivery_order_changes(cash_db)
        except Exception:
            await cash_db.rollback()
            raise

    async def order_service(session=Depends(get_db)):
        assert session is service.db
        return service

    api.dependency_overrides.update({
        get_db: db, get_current_user: current_user, get_optional_user: current_user, get_order_service: order_service,
        get_redis: lambda: None,
    })
    return api, service


@pytest.mark.asyncio
async def test_captain_api_records_pickup_and_atomic_cash_delivery(cash_db, monkeypatch):
    cashier, other, rider, admin, _, created_at = await seed(cash_db)
    cash = await order(cash_db, "APP-CASH", cashier, created_at, "350.00", OrderType.DELIVERY, rider, "30.00")
    wallet = await order(cash_db, "APP-WALLET", cashier, created_at, "200.00", OrderType.DELIVERY, rider, "30.00")
    wallet.payment_method = PaymentMethod.WALLET
    unassigned = await order(cash_db, "APP-UNASSIGNED", cashier, created_at, "200.00", OrderType.DELIVERY)
    unassigned.order_status = OrderStatus.NEW
    ids = cash.id, wallet.id, unassigned.id
    await cash_db.commit()
    api, service = delivery_api(cash_db, monkeypatch, cashier, other, rider, admin)
    captain = {"X-Actor": rider.username}
    owner = {"X-Actor": cashier.username}
    wrong_owner = {"X-Actor": other.username}
    cash_id, wallet_id, unassigned_id = ids
    rider_id = rider.id
    prefix = f"/delivery/orders/{cash_id}"
    ready = f"/orders/{cash_id}/ready-for-pickup"
    async with AsyncClient(transport=ASGITransport(app=api, raise_app_exceptions=False), base_url="http://test") as client:
        picker = "/user/users/delivery"
        assert [(item["id"], item["on_delivery"]) for item in (await client.get(picker, headers=owner)).json()] == [
            (rider_id, False),
        ]
        availability = "/delivery/me/availability"
        assignment = {"delivery_person_id": rider_id}
        assert (await client.patch(availability, headers=captain, json={"availability": "offline"})).status_code == 200
        assert (await client.get(picker, headers=owner)).json() == []
        stats = (await client.get("/orders/riders/stats", headers=owner)).json()["stats"]
        assert [(item["availability"], item["can_assign"]) for item in stats] == [("offline", False)]
        offline = await client.patch(f"/orders/{unassigned_id}/status", headers=owner, json=assignment)
        assert offline.status_code == 400 and "غير متصل" in offline.json()["detail"]
        assert (await client.patch(availability, headers=captain, json={"availability": "online"})).status_code == 200
        assert [item["id"] for item in (await client.get(picker, headers=owner)).json()] == [rider_id]
        assert (await client.patch(availability, headers=owner, json={"availability": "break"})).status_code == 403
        assert (await client.patch(availability, headers=captain, json={"availability": "break"})).status_code == 200
        assert (await client.get("/delivery/me", headers=captain)).json()["availability"] == "break"
        assert (await client.get(picker, headers=owner)).json() == []
        stats = (await client.get("/orders/riders/stats", headers=owner)).json()["stats"]
        assert [(item["availability"], item["can_assign"]) for item in stats] == [("busy", False)]
        new_order = {**assignment, "order_type": "delivery", "source": "cashier", "items": []}
        blocked = await client.post("/orders/", headers=owner, json=new_order)
        assert blocked.status_code == 400 and "استراحة" in blocked.json()["detail"]
        blocked_online = await client.post("/orders/", headers=owner, json={**new_order, "source": "online"})
        assert blocked_online.status_code == 400 and "إسناد المندوب" in blocked_online.json()["detail"]
        for suffix in ("", "/status"):
            blocked = await client.patch(f"/orders/{unassigned_id}{suffix}", headers=owner, json=assignment)
            assert blocked.status_code == 400, blocked.text
            assert "استراحة" in blocked.json()["detail"]
        orders = (await client.get("/delivery/orders", headers=captain)).json()["orders"]
        assert {(row["order_id"], row["status"]) for row in orders} == {
            (str(cash_id), "pending"), (str(wallet_id), "pending"),
        }
        assert (await client.get(prefix, headers=captain)).json()["status"] == "pending"
        assert (await client.get("/orders/", headers=captain)).status_code == 403
        assert (await client.get(prefix, headers=owner)).status_code == 403
        assert (await client.post(f"/delivery/orders/{unassigned_id}/pickup", headers=captain)).status_code == 404
        assert (await client.post(f"{prefix}/pickup", headers=captain)).status_code == 409
        assert (await client.patch(
            f"/orders/{cash_id}/status", headers=owner, json={"order_status": "out_for_delivery"},
        )).status_code == 400
        assert (await client.post(ready, headers=wrong_owner)).status_code == 403
        assert (await client.post(ready, headers=captain)).status_code == 403
        assert (await client.post(ready, headers=owner)).status_code == 200
        assert (await client.get(prefix, headers=captain)).json()["status"] == "ready"
        address_change = await client.patch(
            f"/orders/{cash_id}", headers=owner, json={"customer_address": "Updated delivery address"},
        )
        assert address_change.status_code == 200, address_change.text
        assert Decimal(address_change.json()["total_amount"]) == Decimal("350.00")
        assert address_change.json()["delivery_ready_at"] is not None
        details = (await client.get(prefix, headers=captain)).json()
        assert (details["customer_address"], details["status"]) == ("Updated delivery address", "ready")
        orders = (await client.get("/delivery/orders", headers=captain)).json()["orders"]
        assert {(row["order_id"], row["status"]) for row in orders} == {
            (str(cash_id), "ready"), (str(wallet_id), "pending"),
        }
        assert (await client.patch(
            f"/orders/{cash_id}/status", headers=owner, json={"order_status": "out_for_delivery"}
        )).status_code == 400
        assert (await client.patch(availability, headers=captain, json={"availability": "online"})).status_code == 200
        for _ in range(2):
            pickup = await client.post(f"{prefix}/pickup", headers=captain)
            assert pickup.status_code == 200, pickup.text
            assert pickup.json()["status"] == "out_for_delivery"
        previous_details = (await client.get(prefix, headers=captain)).json()
        new_address = {"customer_address": "Address after pickup"}
        for unauthorized in (captain, wrong_owner):
            assert (await client.patch(f"/orders/{cash_id}", headers=unauthorized, json=new_address)).status_code == 403
        rejected = await client.patch(
            f"/orders/{cash_id}", headers=owner, json={**new_address, "delivery_fee": "35.00"},
        )
        assert rejected.status_code == 400
        order_events_manager.emit.reset_mock()
        revised = await client.patch(f"/orders/{cash_id}", headers=owner, json=new_address)
        assert revised.status_code == 200, revised.text
        order_events_manager.emit.assert_any_await({"type": "orders_changed"}, f"delivery:{rider_id}")
        assert revised.json()["customer_address"] == new_address["customer_address"]
        assert Decimal(revised.json()["total_amount"]) == Decimal("350.00")
        assert revised.json()["delivery_ready_at"] is not None
        details = (await client.get(prefix, headers=captain)).json()
        assert details["customer_address"] == new_address["customer_address"]
        assert details["address_version"] != previous_details["address_version"]
        assert details["status"] == "out_for_delivery" and details["attempt"] == previous_details["attempt"]
        listed = (await client.get("/delivery/orders", headers=captain)).json()["orders"]
        active_stop = next(row for row in listed if row["order_id"] == str(cash_id))
        assert active_stop["address_version"] == details["address_version"]
        assert active_stop["customer_address"] == details["customer_address"]
        assert [(item["id"], item["on_delivery"]) for item in (await client.get(picker, headers=owner)).json()] == [
            (rider_id, True),
        ]
        stats = (await client.get("/orders/riders/stats", headers=owner)).json()["stats"]
        assert [(item["availability"], item["can_assign"]) for item in stats] == [("busy", True)]
        assert (await client.patch(f"/orders/{unassigned_id}/status", headers=owner, json=assignment)).is_success
        assert (await client.get(f"/delivery/orders/{unassigned_id}", headers=captain)).json()["status"] == "pending"
        assert (await client.post(f"{prefix}/deliver", headers=captain, json={})).status_code == 422
        update = service.update_order_status
        service.update_order_status = AsyncMock(side_effect=RuntimeError("status update failed"))
        confirmation = {"cash_collected": True}
        assert (await client.post(f"{prefix}/deliver", headers=captain, json=confirmation)).status_code == 500
        assert (await client.get(prefix, headers=captain)).json()["status"] == "out_for_delivery"
        assert not (await cash_db.scalars(select(OrderCashMovement).where(OrderCashMovement.order_id == cash_id))).all()
        service.update_order_status = update
        for _ in range(2):
            delivered = await client.post(f"{prefix}/deliver", headers=captain, json=confirmation)
            assert delivered.status_code == 200, delivered.text
            assert delivered.json()["status"] == "delivered"
        stats = (await client.get("/orders/riders/stats", headers=owner)).json()["stats"]
        assert [(item["availability"], item["can_assign"]) for item in stats] == [("available", True)]
        assert (await client.post(f"/orders/{wallet_id}/ready-for-pickup", headers=owner)).status_code == 200
        wallet_prefix = f"/delivery/orders/{wallet_id}"
        assert (await client.post(f"{wallet_prefix}/pickup", headers=captain)).status_code == 200
        assert (await client.post(f"{wallet_prefix}/deliver", headers=captain, json=confirmation)).status_code == 422
        assert (await client.post(f"{wallet_prefix}/deliver", headers=captain, json={})).status_code == 200
        active = (await client.get("/delivery/orders", headers=captain)).json()["orders"]
        assert [(row["order_id"], row["status"]) for row in active] == [(str(unassigned_id), "pending")]
        history = (await client.get("/delivery/orders?view=history", headers=captain)).json()["orders"]
        assert {row["order_id"] for row in history} == {str(cash_id), str(wallet_id)}
        assert all("customer_phone" not in row for row in history)
        assert (await client.patch(availability, headers=captain, json={"availability": "online"})).status_code == 200
        assert [item["id"] for item in (await client.get(picker, headers=owner)).json()] == [rider_id]
        assert (await client.patch(f"/orders/{unassigned_id}/status", headers=owner, json=assignment)).status_code == 200
        assert (await client.get(f"/delivery/orders/{unassigned_id}", headers=captain)).json()["status"] == "pending"
        assert (await client.post(f"/orders/{unassigned_id}/ready-for-pickup", headers=owner)).status_code == 409
        assert (await client.patch(f"/orders/{unassigned_id}/status", headers=owner, json={"order_status": "confirmed"})).is_success
        assert (await client.get(f"/delivery/orders/{unassigned_id}", headers=captain)).json()["status"] == "pending"

    movements = (await cash_db.scalars(select(OrderCashMovement))).all()
    assert [(row.order_id, row.amount) for row in movements] == [(cash_id, Decimal("320.00"))]
    statuses = (await cash_db.scalars(
        select(OrderStatusHistory.status).where(OrderStatusHistory.order_id == cash_id).order_by(OrderStatusHistory.id)
    )).all()
    assert statuses == [OrderStatus.OUT_FOR_DELIVERY, OrderStatus.DELIVERED]


@pytest.mark.asyncio
async def test_cashier_fallback_without_delivery_app_preserves_pending_returns(cash_db, monkeypatch):
    cashier, _, rider, _, _, created_at = await seed(cash_db)
    rider.delivery_availability = "offline"
    inactive = User(username="inactive-rider", full_name="Inactive", role=UserRole.DELIVERY, is_active=False,
                    phone="01000003005", hashed_password="test", delivery_availability="online")
    cash_db.add(inactive)
    legacy = await order(cash_db, "MANUAL-DELIVERY", cashier, created_at, "200.00", OrderType.DELIVERY)
    reported = await order(cash_db, "EXISTING-RETURN", cashier, created_at, "100.00", OrderType.DELIVERY, rider)
    reported.order_status = OrderStatus.OUT_FOR_DELIVERY
    reported.delivery_ready_at = datetime.now(UTC)
    cash_db.add(DeliveryReturn(order_id=reported.id, attempt=1, rider_id=rider.id, reason="Customer unavailable"))
    await cash_db.commit()
    rider_id, inactive_id, legacy_id, reported_id = rider.id, inactive.id, legacy.id, reported.id
    api, _ = delivery_api(cash_db, monkeypatch, cashier, rider, connected=False)
    register_auth(api)
    monkeypatch.setattr(settings, "DELIVERY_SERVICE_URL", "  ")
    owner = {"X-Actor": cashier.username}
    captain = {"X-Actor": rider.username}
    manual = f"/orders/{legacy_id}"
    existing = f"/orders/{reported_id}"
    queue = "/cashier/delivery/orders"
    async with AsyncClient(transport=ASGITransport(app=api, raise_app_exceptions=False), base_url="http://test") as client:
        names = (await client.get("/user/users/delivery", headers=owner)).json()
        assert [item["id"] for item in names] == [rider_id]
        stats = (await client.get("/orders/riders/stats", headers=owner)).json()
        assert stats["delivery_app_enabled"] is False
        assert {item["id"]: item["can_assign"] for item in stats["stats"]} == {rider_id: True, inactive_id: False}
        assert (await client.post("/auth/login?role=delivery", json={"username": rider.username, "password": "test"})).status_code == 404
        assert (await client.get("/delivery/orders", headers=captain)).status_code == 404
        assert (await client.post(f"{manual}/ready-for-pickup", headers=owner)).status_code == 404
        assert (await client.patch(f"{manual}/status", headers=owner, json={"delivery_person_id": inactive_id})).status_code == 400
        assignment = await client.patch(f"{manual}/status", headers=owner, json={"delivery_person_id": rider_id})
        assert assignment.status_code == 200, assignment.text
        assert assignment.json()["delivery_app_enabled"] is False
        for status in ("out_for_delivery", "delivered"):
            result = await client.patch(f"{manual}/status", headers=owner, json={"order_status": status})
            assert result.status_code == 200, result.text
            assert result.json()["order_status"] == status
        assert await cash_db.scalar(select(OrderCashMovement.id).where(OrderCashMovement.order_id == legacy_id)) is None
        historical = (await client.get(queue, headers=owner)).json()
        assert historical["delivery_app_enabled"] is False
        assert [item["id"] for item in historical["orders"]] == [reported_id]
        assert (await client.patch(f"{existing}/status", headers=owner, json={"order_status": "delivered"})).status_code == 400
        returned = await client.post(f"{queue}/{reported_id}/return", headers=owner, json={"attempt": 1})
        assert returned.json()["status"] == "returned"
        retry = await client.post(f"{queue}/{reported_id}/retry", headers=owner, json={"attempt": 1, "captain_id": rider_id})
        assert retry.json() == {"status": "confirmed", "attempt": 2}
        assert (await client.get(queue, headers=owner)).json()["orders"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("suffix", ["", "/status"])
async def test_changing_assignee_before_pickup_requires_new_ready_confirmation(cash_db, monkeypatch, suffix):
    cashier, _, first, _, _, created_at = await seed(cash_db)
    second = User(username="second-captain", full_name="Second", role=UserRole.DELIVERY,
                  phone="01000003005", hashed_password="test", delivery_availability="online")
    cash_db.add(second)
    original = await order(cash_db, "APP-REASSIGN", cashier, created_at, "150.00", OrderType.DELIVERY, first, "20.00")
    await cash_db.commit()
    api, _ = delivery_api(cash_db, monkeypatch, cashier, first, second)
    owner = {"X-Actor": cashier.username}
    original_captain = {"X-Actor": first.username}
    new_captain = {"X-Actor": second.username}
    order_path = f"/orders/{original.id}"
    details = f"/delivery/orders/{original.id}"
    async with AsyncClient(transport=ASGITransport(app=api, raise_app_exceptions=False), base_url="http://test") as client:
        assert (await client.post(f"{order_path}/ready-for-pickup", headers=owner)).is_success
        assert (await client.get(details, headers=original_captain)).json()["status"] == "ready"
        changed = await client.patch(f"{order_path}{suffix}", headers=owner, json={"delivery_person_id": second.id})
        assert changed.status_code == 200, changed.text
        assert (await client.get(details, headers=original_captain)).status_code == 404
        assert (await client.get(details, headers=new_captain)).json()["status"] == "pending"
        assert (await client.post(f"{details}/pickup", headers=new_captain)).status_code == 409
        assert (await client.post(f"{order_path}/ready-for-pickup", headers=owner)).is_success
        assert (await client.post(f"{details}/pickup", headers=new_captain)).json()["status"] == "out_for_delivery"


@pytest.mark.asyncio
async def test_delivery_login_rejects_cashier_before_starting_shift(cash_db, monkeypatch):
    monkeypatch.setattr(settings, "DELIVERY_SERVICE_URL", "https://delivery.test")
    cashier, _, rider, _, _, _ = await seed(cash_db)
    monkeypatch.setattr("app.modules.auth.service.verify_password", lambda *_: True)
    start_shift = AsyncMock()
    monkeypatch.setattr(ShiftsService, "start_shift", start_shift)
    api = FastAPI()
    register_auth(api)
    api.dependency_overrides.update({get_db: lambda: cash_db, get_redis: lambda: None})

    async with AsyncClient(transport=ASGITransport(app=api), base_url="http://test") as client:
        response = await client.post("/auth/login?role=delivery", json={"username": cashier.username, "password": "test"})
        assert response.status_code == 403
        response = await client.post("/auth/login?role=delivery", json={"username": rider.username, "password": "test"})
        assert response.status_code == 200
        assert response.json()["role"] == "delivery"
        assert response.json()["access_token"]
    start_shift.assert_not_awaited()


@pytest.mark.asyncio
async def test_collection_attestation_does_not_change_expected_cash_and_close_is_frozen(cash_db, monkeypatch):
    cashier, _, _, admin, shift, created_at = await seed(cash_db)
    paid = await order(cash_db, "CASH-1", cashier, created_at, "50.00")
    await order(cash_db, "CASH-2", cashier, created_at, "80.00")
    first = await record_customer_collection(cash_db, paid.id, cashier, "checkout-cash-1")
    same = await record_customer_collection(cash_db, paid.id, cashier, "checkout-cash-1")
    assert first.id == same.id
    cash_db.add(ShiftExpense(shift_id=shift.id, user_id=cashier.id, target_date=shift.target_date,
                             title="Supplies", amount=Decimal("20.00"), paid_from="shift_cash", created_at=datetime.now(UTC) - timedelta(minutes=1)))
    cash_db.add(ShiftExpense(shift_id=shift.id, user_id=admin.id, target_date=shift.target_date,
                             title="Admin purchase", amount=Decimal("15.00"), paid_from="admin_cash", created_at=datetime.now(UTC) - timedelta(minutes=1)))
    await cash_db.commit()

    report = next(row for row in await ShiftsService(cash_db).get_shifts_report(shift.target_date)
                  if row["id"] == shift.id)
    assert report["cash_sales"] == 130
    assert report["confirmed_cash"] == 50
    assert report["unconfirmed_cash_sales"] == 80
    assert report["cash_expenses"] == 20
    assert report["expected_cash"] == 410

    shift.actual_closing_cash = Decimal("410.00")
    await cash_db.commit()
    await ShiftsService(cash_db).end_shift(cashier.id)
    snapshot = await cash_db.scalar(select(ShiftCloseSnapshot).where(ShiftCloseSnapshot.shift_id == shift.id))
    assert snapshot.expected_cash == Decimal("410.00")
    assert snapshot.difference == Decimal("0.00")
    confirmation = await confirm_shift_close(
        shift.id, ShiftCloseConfirmation(admin_count=Decimal("410.00")), cash_db, admin
    )
    assert confirmation["count_difference"] == 0
    with pytest.raises(ValidationError):
        await confirm_shift_close(shift.id, ShiftCloseConfirmation(admin_count=Decimal("410.00")), cash_db, admin)

    cash_db.add(ShiftExpense(shift_id=shift.id, user_id=admin.id, target_date=shift.target_date,
                             title="Recorded later", amount=Decimal("9.00"), paid_from="shift_cash",
                             created_at=datetime.now(UTC) + timedelta(seconds=2)))
    await cash_db.commit()
    after = next(row for row in await ShiftsService(cash_db).get_shifts_report(shift.target_date)
                 if row["id"] == shift.id)
    assert after["expected_cash"] == 410
    assert after["cash_difference"] == 0
    assert after["late_cash_expenses"] == 9


@pytest.mark.asyncio
async def test_closed_shift_keeps_its_prechange_expected_cash_snapshot(cash_db):
    cashier, _, _, _, shift, created_at = await seed(cash_db)
    await order(cash_db, "OLD-SNAPSHOT", cashier, created_at, "80.00")
    shift.end_time = datetime.now(UTC).replace(tzinfo=None)
    shift.actual_closing_cash = Decimal("300.00")
    cash_db.add(ShiftCloseSnapshot(
        shift_id=shift.id, opening_cash=Decimal("300.00"),
        confirmed_cash=Decimal("0.00"), unconfirmed_cash_sales=Decimal("80.00"),
        cash_expenses=Decimal("0.00"), expected_cash=Decimal("300.00"),
        cashier_count=Decimal("300.00"), difference=Decimal("0.00"),
    ))
    await cash_db.commit()
    report = next(row for row in await ShiftsService(cash_db).get_shifts_report(shift.target_date)
                  if row["id"] == shift.id)
    assert report["cash_sales"] == 80.0
    assert report["expected_cash"] == 300.0
    assert report["cash_difference"] == 0.0


@pytest.mark.asyncio
async def test_logout_close_handles_timezone_aware_cash_movement(cash_db):
    cashier, _, _, _, shift, created_at = await seed(cash_db)
    cash_order = await order(cash_db, "LOGOUT-TZ", cashier, created_at, "40.00")
    movement = OrderCashMovement(
        order_id=cash_order.id, shift_id=shift.id, actor_id=cashier.id,
        from_holder="customer", to_holder="cashier", amount=Decimal("40.00"),
        idempotency_key="logout-tz-collection", created_at=datetime.now(UTC),
    )
    shift.actual_closing_cash = Decimal("340.00")
    cash_db.add(movement)
    await cash_db.flush()

    await ShiftsService(cash_db).end_shift(cashier.id)

    snapshot = await cash_db.scalar(
        select(ShiftCloseSnapshot).where(ShiftCloseSnapshot.shift_id == shift.id)
    )
    assert shift.end_time is not None and shift.end_time.tzinfo is None
    assert movement.created_at.tzinfo is not None
    assert snapshot is not None
    assert snapshot.expected_cash == Decimal("340.00")
    assert snapshot.difference == Decimal("0.00")


@pytest.mark.asyncio
async def test_rider_collection_cross_shift_handoff_stays_minimal(cash_db):
    cashier, other, rider, admin, _, created_at = await seed(cash_db)
    delivery = await order(cash_db, "DEL-1", cashier, created_at, "110.00",
                           OrderType.DELIVERY, rider, "10.00")
    before = await movement_summary(cash_db, delivery)
    assert before["uncollected"] == Decimal("100.00")
    with pytest.raises(ValidationError):
        await record_rider_handoff(cash_db, delivery.id, cashier, Decimal("100.00"), "handoff-before-cash")
    await record_customer_collection(cash_db, delivery.id, rider, "rider-collected-1")
    with pytest.raises(AuthorizationError):
        await get_order_cash_status(delivery.id, cash_db, other)
    other_handoff = await record_rider_handoff(cash_db, delivery.id, other, Decimal("20.00"), "other-cashier-1")
    handoff = await record_rider_handoff(cash_db, delivery.id, cashier, Decimal("40.00"), "handoff-partial-1")
    assert (await record_rider_handoff(cash_db, delivery.id, cashier, Decimal("40.00"), "handoff-partial-1")).id == handoff.id
    summary = await movement_summary(cash_db, delivery)
    assert summary["customer_paid"] == Decimal("100.00")
    assert summary["rider_holding"] == Decimal("40.00")
    assert summary["cashier_received"] == Decimal("60.00")
    with pytest.raises(ValidationError):
        await assert_financial_change_clear(cash_db, delivery)
    with pytest.raises(ValidationError):
        await reverse_movement(cash_db, summary["movements"][0].id, admin, "reverse-rider-first", "Refund")
    await reverse_movement(cash_db, handoff.id, admin, "reverse-handoff-1", "Cash returned to rider")
    await cash_db.commit()
    assert (await movement_summary(cash_db, delivery))["rider_holding"] == Decimal("80.00")
    assert other_handoff.shift_id != handoff.shift_id


@pytest.mark.asyncio
async def test_rider_remittance_is_pending_until_cashier_confirms_fifo(cash_db, monkeypatch):
    monkeypatch.setattr(settings, "DELIVERY_SERVICE_URL", "https://delivery.test")
    cashier, other, rider, admin, shift, created_at = await seed(cash_db)
    first = await order(cash_db, "FIRST", cashier, created_at, "200.00", OrderType.DELIVERY, rider)
    third = await order(cash_db, "THIRD", cashier, created_at + timedelta(minutes=2), "420.00",
                        OrderType.DELIVERY, rider, "20.00")
    second = await order(cash_db, "SECOND", cashier, created_at + timedelta(minutes=1), "300.00",
                         OrderType.DELIVERY, rider)
    foreign = await order(cash_db, "FOREIGN", cashier, created_at, "150.00", OrderType.DELIVERY, rider)
    for delivery in (third, second, first, foreign):
        await record_customer_collection(cash_db, delivery.id, rider, f"remittance-seed:{delivery.id}")
    for delivery in (first, second, third):
        delivery.order_status = OrderStatus.DELIVERED
    await cash_db.commit()
    shift_id = shift.id
    first_id = first.id
    users = {actor.username: UserResponse.model_validate(actor) for actor in (cashier, other, rider, admin)}
    headers = {user.role: {"X-Actor": user.username} for user in users.values()}
    cashier_headers = {"X-Actor": cashier.username}
    captain_headers = headers[UserRole.DELIVERY]
    api = FastAPI()
    register_shifts(api)

    async def current_user(x_actor: str = Header()):
        return users[x_actor]

    async def db():
        try:
            yield cash_db
            if cash_db.in_transaction():
                await cash_db.commit()
        except Exception:
            await cash_db.rollback()
            raise

    api.dependency_overrides.update({get_db: db, get_current_user: current_user})
    remit = "/delivery/remittances"
    queue = "/shifts/cash/remittances"

    async with AsyncClient(transport=ASGITransport(app=api, raise_app_exceptions=False), base_url="http://test") as client:
        async def balance():
            response = await client.get("/delivery/finances/summary", headers=captain_headers)
            assert response.status_code == 200, response.text
            return response.json()

        assert (await balance())["balance_piastres"] == 90000
        form = {"amount_piastres": 71000, "request_key": str(uuid4())}
        assert (await client.post(remit, headers=cashier_headers, json=form)).status_code == 403
        assert (await client.get(queue, headers=captain_headers)).status_code == 403
        assert (await client.post(remit, headers=captain_headers, json={**form, "amount_piastres": 90001})).status_code == 409
        pending = await client.post(remit, headers=captain_headers, json=form)
        assert pending.status_code == 201, pending.text
        pending = pending.json()
        assert (await client.post(remit, headers=captain_headers, json=form)).json() == pending
        assert (await client.post(remit, headers=captain_headers, json={**form, "request_key": str(uuid4())})).status_code == 409
        assert (await balance())["balance_piastres"] == 90000
        manual = await client.post(f"/shifts/cash/orders/{first_id}/rider-handoff", headers=cashier_headers, json={
            "amount": 20, "idempotency_key": "manual-during-remittance",
        })
        assert manual.status_code == 400 and "توريد مفتوح" in manual.json()["detail"]
        decision = f"{queue}/{pending['id']}/decision"
        monkeypatch.setattr(settings, "DELIVERY_SERVICE_URL", None)
        assert (await client.get("/delivery/finances/summary", headers=captain_headers)).status_code == 404
        recorded = await client.get(queue, headers=cashier_headers)
        assert recorded.json()["delivery_app_enabled"] is False
        assert recorded.json()["requests"][0]["id"] == pending["id"]
        assert (await client.post(decision, headers=cashier_headers, json={
            "version": 1, "action": "confirm", "counted_piastres": 70000,
        })).status_code == 409
        returned = await client.post(decision, headers=cashier_headers, json={
            "version": 1, "action": "return", "counted_piastres": 70000,
        })
        assert returned.json()["status"] == "returned"
        monkeypatch.setattr(settings, "DELIVERY_SERVICE_URL", "https://delivery.test")
        assert (await balance())["balance_piastres"] == 90000
        edit_path = f"{remit}/{pending['id']}"
        corrected = {"amount_piastres": 70000, "version": returned.json()["version"]}
        assert (await client.patch(edit_path, headers=cashier_headers, json=corrected)).status_code == 403
        resent = await client.patch(edit_path, headers=captain_headers, json=corrected)
        assert resent.status_code == 200, resent.text
        assert (await balance())["balance_piastres"] == 90000
        confirmation = {"version": resent.json()["version"], "action": "confirm", "counted_piastres": 70000}
        assert (await client.post(decision, headers=cashier_headers, json={**confirmation, "version": 1})).status_code == 409
        preview = await client.get(f"{queue}/{pending['id']}/preview", headers=cashier_headers)
        assert preview.status_code == 200, preview.text
        assert [(part["order_number"], part["paid_piastres"], part["remaining_piastres"])
                for part in preview.json()["allocations"]] == [("FIRST", 20000, 0), ("SECOND", 30000, 0), ("THIRD", 20000, 20000)]

        recorded_handoff = remittances.record_rider_handoff
        calls = 0

        async def interrupted(*args, **kwargs):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise RuntimeError("test: cash write interrupted")
            return await recorded_handoff(*args, **kwargs)

        monkeypatch.setattr(remittances, "record_rider_handoff", interrupted)
        assert (await client.post(decision, headers=cashier_headers, json=confirmation)).status_code == 500
        assert (await balance())["balance_piastres"] == 90000
        assert (await balance())["requests"][0]["status"] == "pending"
        monkeypatch.setattr(remittances, "record_rider_handoff", recorded_handoff)
        await cash_db.execute(update(CashierShift).where(CashierShift.id == shift_id).values(end_time=datetime.now(UTC)))
        await cash_db.commit()
        closed = await client.post(decision, headers=cashier_headers, json=confirmation)
        assert closed.status_code == 400 and "شيفت مفتوح" in closed.json()["detail"]
        assert (await balance())["balance_piastres"] == 90000
        await cash_db.execute(update(CashierShift).where(CashierShift.id == shift_id).values(end_time=None))
        await cash_db.commit()
        for _ in range(2):
            approved = await client.post(decision, headers=cashier_headers, json=confirmation)
            assert approved.status_code == 200, approved.text
            assert approved.json()["status"] == "confirmed"
        remaining = await balance()
        assert remaining["balance_piastres"] == 20000
        assert [(row["order_number"], row["balance_piastres"]) for row in remaining["orders"]] == [("THIRD", 20000)]

    moves = (await cash_db.scalars(select(OrderCashMovement).where(
        OrderCashMovement.remittance_id == pending["id"],
    ).order_by(OrderCashMovement.id))).all()
    assert [move.amount for move in moves] == [Decimal(200), Decimal(300), Decimal(200)]
    assert all(move.shift_id == shift_id and move.from_holder == "rider" and move.to_holder == "cashier" for move in moves)
    assert (await cash_db.scalar(select(Order.order_status).where(Order.order_number == "THIRD"))) == OrderStatus.DELIVERED


@pytest.mark.asyncio
async def test_admin_cancels_delivered_order_and_reverses_cash_with_history(cash_db, monkeypatch):
    cashier, other, rider, admin, shift, created_at = await seed(cash_db)
    delivery = await order(cash_db, "CANCEL-DELIVERED", cashier, created_at, "110.00",
                           OrderType.DELIVERY, rider, "10.00")
    collection = await record_customer_collection(cash_db, delivery.id, rider, "cancel-collection")
    handoff = await record_rider_handoff(cash_db, delivery.id, other, Decimal("40.00"), "cancel-handoff")
    delivery.order_status = OrderStatus.DELIVERED
    rider.is_active = False
    await cash_db.commit()
    order_id, cashier_id, admin_id, shift_id = delivery.id, cashier.id, admin.id, shift.id
    collection_id, handoff_id = collection.id, handoff.id
    monkeypatch.setattr("app.core.events.order_events_manager.emit", AsyncMock())
    service = OrderService(cash_db, notification_service=AsyncMock())

    with pytest.raises(ValidationError):
        await service.update_order_status(order_id, OrderUpdate(order_status=OrderStatus.CANCELLED), cashier_id)
    delivery = await cash_db.get(Order, order_id)
    assert (await movement_summary(cash_db, delivery))["customer_paid"] == Decimal("100.00")

    result = await service.update_order_status(order_id, OrderUpdate(order_status=OrderStatus.CANCELLED), admin_id)
    assert result.order_status == OrderStatus.CANCELLED
    summary = await movement_summary(cash_db, delivery)
    assert summary["customer_paid"] == summary["rider_holding"] == summary["cashier_received"] == 0
    assert {row.reversal_of_id for row in summary["movements"] if row.reversal_of_id} == {collection_id, handoff_id}
    assert (await cash_db.scalar(select(OrderStatusHistory).where(
        OrderStatusHistory.order_id == delivery.id, OrderStatusHistory.status == OrderStatus.CANCELLED
    ))) is not None
    report = next(row for row in await ShiftsService(cash_db).get_shifts_report(get_current_business_date()) if row["id"] == shift_id)
    assert report["cash_sales"] == 0
    await service.update_order_status(order_id, OrderUpdate(order_status=OrderStatus.CANCELLED), admin_id)
    assert len((await movement_summary(cash_db, delivery))["movements"]) == 4


@pytest.mark.asyncio
async def test_cancelling_delivered_order_preserves_closed_shift_snapshot(cash_db, monkeypatch):
    cashier, _, rider, admin, shift, created_at = await seed(cash_db)
    delivery = await order(cash_db, "CANCEL-CLOSED", cashier, created_at, "110.00",
                           OrderType.DELIVERY, rider, "10.00")
    await record_customer_collection(cash_db, delivery.id, rider, "closed-collection")
    await record_rider_handoff(cash_db, delivery.id, cashier, Decimal("100.00"), "closed-handoff")
    delivery.order_status = OrderStatus.DELIVERED
    shift.end_time = datetime.now(UTC) - timedelta(minutes=1)
    snapshot = ShiftCloseSnapshot(shift_id=shift.id, opening_cash=Decimal(300),
                                  confirmed_cash=Decimal(100), unconfirmed_cash_sales=Decimal(0),
                                  cash_expenses=Decimal(0), expected_cash=Decimal(400),
                                  cashier_count=Decimal(400), difference=Decimal(0))
    cash_db.add(snapshot)
    await cash_db.commit()
    monkeypatch.setattr("app.core.events.order_events_manager.emit", AsyncMock())
    await OrderService(cash_db, notification_service=AsyncMock()).update_order_status(
        delivery.id, OrderUpdate(order_status=OrderStatus.CANCELLED), admin.id,
    )
    report = next(row for row in await ShiftsService(cash_db).get_shifts_report(shift.target_date)
                  if row["id"] == shift.id)
    assert report["expected_cash"] == 400
    assert report["confirmed_cash"] == 100
    assert any(row["order_id"] == delivery.id for row in report["late_order_cash_movements"])


@pytest.mark.asyncio
async def test_shift_difference_accounts_for_cash_order_cancelled_after_close(cash_db, monkeypatch):
    cashier, _, rider, admin, shift, created_at = await seed(cash_db)
    delivery = await order(cash_db, "LATE-CASH", cashier, created_at, "60.00",
                           OrderType.DELIVERY, rider, "10.00")
    early = await order(cash_db, "EARLY-CASH", cashier, created_at, "20.00")
    digital = await order(cash_db, "LATE-DIGITAL", cashier, created_at, "30.00")
    digital.payment_method = PaymentMethod.INSTAPAY
    shift.actual_closing_cash = Decimal("300.00")
    await cash_db.commit()
    monkeypatch.setattr("app.core.events.order_events_manager.emit", AsyncMock())
    clock = import_module("app.modules.orders.models")
    service = OrderService(cash_db, notification_service=AsyncMock())
    cancellation = OrderUpdate(order_status=OrderStatus.CANCELLED)

    with monkeypatch.context() as timing:
        early_at = datetime.now(UTC) - timedelta(minutes=1)
        timing.setattr(clock, "datetime", SimpleNamespace(now=early_at.astimezone))
        await service.update_order_status(early.id, cancellation, admin.id)
    await ShiftsService(cash_db).end_shift(cashier.id)
    with monkeypatch.context() as timing:
        late_at = datetime.now(UTC) + timedelta(minutes=1)
        timing.setattr(clock, "datetime", SimpleNamespace(now=late_at.astimezone))
        await service.update_order_status(delivery.id, cancellation, admin.id)
        await service.update_order_status(digital.id, cancellation, admin.id)

    report = next(row for row in await ShiftsService(cash_db).get_shifts_report(shift.target_date)
                  if row["id"] == shift.id)
    assert report["cash_sales"] == 0
    assert report["expected_cash"] == 350
    assert report["cash_sales_at_close"] == 50
    assert report["cash_difference"] == -50
    assert report["post_close_cancelled_cash_sales"] == 50
    assert report["difference_after_adjustments"] == 0
    assert report["post_close_adjustments"] == []

    # If the early order was already excluded during close, a timestamp that
    # falls just after end_time cannot make the same cancellation count again.
    early_history = await cash_db.scalar(select(OrderStatusHistory).where(
        OrderStatusHistory.order_id == early.id, OrderStatusHistory.status == OrderStatus.CANCELLED,
    ))
    early_history.changed_at += timedelta(minutes=2)
    await cash_db.commit()
    await record_post_close_adjustment(
        shift.id, ShiftCashAdjustmentCreate(amount=Decimal("-5.00"), reason="Separate refund",
                                            idempotency_key="late-cancellation-adjustment"), cash_db, admin,
    )
    adjusted = next(row for row in await ShiftsService(cash_db).get_shifts_report(shift.target_date)
                    if row["id"] == shift.id)
    assert adjusted["post_close_cancelled_cash_sales"] == 50
    assert adjusted["difference_after_adjustments"] == -5


@pytest.mark.asyncio
async def test_direct_rider_settlement_requires_full_physical_handoff_and_is_idempotent(cash_db):
    cashier, _, rider, admin, shift, created_at = await seed(cash_db)
    delivery = await order(cash_db, "DIRECT-RIDER-1", cashier, created_at, "110.00",
                           OrderType.DELIVERY, rider, "10.00")
    pending = await rider_cash_pending_direct_settlement(cash_db, cashier)
    assert [(row["order_id"], row["rider_id"], row["restaurant_cash_due_from_rider"])
            for row in pending] == [(delivery.id, rider.id, 100.0)]
    with pytest.raises(AuthorizationError):
        await record_direct_rider_settlement(cash_db, delivery.id, admin, Decimal("100.00"), "direct-admin-1")
    with pytest.raises(ValidationError, match="كاملة"):
        await record_direct_rider_settlement(cash_db, delivery.id, cashier, Decimal("90.00"), "direct-short-1")
    assert (await movement_summary(cash_db, delivery))["cashier_received"] == 0
    handed = await record_direct_rider_settlement(
        cash_db, delivery.id, cashier, Decimal("100.00"), "direct-cashier-1",
    )
    assert handed.shift_id == shift.id
    assert handed.actor_id == cashier.id
    assert handed.rider_id == rider.id
    assert (await record_direct_rider_settlement(
        cash_db, delivery.id, cashier, Decimal("100.00"), "direct-cashier-1",
    )).id == handed.id
    summary = await movement_summary(cash_db, delivery)
    assert len(summary["movements"]) == 2
    assert all(row.actor_id == cashier.id and "إقرار كاشير" in row.note for row in summary["movements"])
    assert summary["customer_paid"] == Decimal("100.00")
    assert summary["cashier_received"] == Decimal("100.00")
    assert summary["rider_holding"] == Decimal("0.00")
    assert await rider_cash_pending_direct_settlement(cash_db, cashier) == []
    assert await rider_cash_outstanding(cash_db, cashier) == []
    with pytest.raises(ValidationError, match="تحصيل مسجل"):
        await record_direct_rider_settlement(cash_db, delivery.id, cashier, Decimal("100.00"), "direct-second-1")


@pytest.mark.asyncio
async def test_cashier_can_attest_delivered_predeploy_order_without_assigned_rider(cash_db):
    cashier, _, _, admin, shift, created_at = await seed(cash_db)
    shift.cash_tracking_enabled = False
    old_delivery = await order(cash_db, "OLD-UNASSIGNED", cashier, created_at,
                               "210.00", OrderType.DELIVERY, fee="10.00")
    old_delivery.cash_tracking_enabled = False
    old_delivery.order_status = OrderStatus.DELIVERED
    await order(cash_db, "NEW-TRACKED", cashier, created_at + timedelta(minutes=1), "25.00")
    await cash_db.flush()

    pending = await rider_cash_pending_direct_settlement(cash_db, cashier)
    assert [(row["order_id"], row["rider_id"], row["restaurant_cash_due_from_rider"])
            for row in pending] == [(old_delivery.id, None, 200.0)]
    before = next(row for row in await ShiftsService(cash_db).get_shifts_report(shift.target_date)
                  if row["id"] == shift.id)
    assert before["expected_cash"] == 525.0
    assert before["delivery_cash_sales"] == 200.0
    assert before["cash_sales"] == 225.0  # 210 paid minus the rider's 10 delivery fee, plus 25 takeaway.
    assert before["unconfirmed_delivery_cash"] == 200.0
    with pytest.raises(AuthorizationError):
        await record_direct_rider_settlement(cash_db, old_delivery.id, admin, Decimal("200.00"), "old-admin")
    with pytest.raises(ValidationError, match="كاملة"):
        await record_direct_rider_settlement(cash_db, old_delivery.id, cashier, Decimal("190.00"), "old-short")
    handoff = await record_direct_rider_settlement(cash_db, old_delivery.id, cashier,
                                                    Decimal("200.00"), "old-cashier")
    assert handoff.rider_id is None and handoff.actor_id == cashier.id
    assert "غير مسند" in handoff.note
    assert (await record_direct_rider_settlement(cash_db, old_delivery.id, cashier,
                                                  Decimal("200.00"), "old-cashier")).id == handoff.id
    summary = await movement_summary(cash_db, old_delivery)
    assert summary["customer_paid"] == Decimal("200.00")
    assert summary["cashier_received"] == Decimal("200.00")
    assert summary["rider_holding"] == Decimal("0.00")
    assert await rider_cash_pending_direct_settlement(cash_db, cashier) == []
    after = next(row for row in await ShiftsService(cash_db).get_shifts_report(shift.target_date)
                 if row["id"] == shift.id)
    assert after["expected_cash"] == before["expected_cash"]
    assert after["confirmed_cash"] == before["confirmed_cash"] + 200.0
    assert after["unconfirmed_delivery_cash"] == 0.0

    new_unassigned = await order(cash_db, "NEW-UNASSIGNED", cashier, created_at,
                                 "110.00", OrderType.DELIVERY, fee="10.00")
    new_unassigned.order_status = OrderStatus.DELIVERED
    await cash_db.flush()
    with pytest.raises(ValidationError, match="مسندًا"):
        await record_direct_rider_settlement(cash_db, new_unassigned.id, cashier,
                                             Decimal("100.00"), "new-unassigned")


@pytest.mark.asyncio
async def test_shift_order_filters_reach_older_hall_orders_and_payment_methods(cash_db):
    cashier, other, _, _, shift, created_at = await seed(cash_db)
    for index in range(35):
        await order(cash_db, f"HALL-{index}", cashier, created_at + timedelta(minutes=index),
                    "20.00", OrderType.HALL)
    wallet = await order(cash_db, "HALL-WALLET", cashier, created_at + timedelta(hours=1),
                         "30.00", OrderType.HALL)
    wallet.payment_method = PaymentMethod.WALLET
    await order(cash_db, "OTHER-HALL", other, created_at, "40.00", OrderType.HALL)
    await cash_db.flush()
    repository = OrderRepository(cash_db)
    total, rows = await repository.list_orders_paginated(
        source=OrderSource.CASHIER, shift=shift, cashier_id=cashier.id,
        order_type=OrderType.HALL, page=2, page_size=30,
    )
    assert total == 36
    assert len(rows) == 6
    assert "HALL-0" in {row.order_number for row in rows}
    total, rows = await repository.list_orders_paginated(
        source=OrderSource.CASHIER, shift=shift, cashier_id=cashier.id,
        payment_method=PaymentMethod.WALLET, search="HALL-WALLET",
    )
    assert total == 1 and [row.id for row in rows] == [wallet.id]
    with pytest.raises(AuthorizationError):
        await list_orders(source=OrderSource.CASHIER, shift_id=shift.id,
                          service=OrderService(cash_db), current_user=other)


@pytest.mark.asyncio
async def test_shift_order_window_uses_project_cairo_offset(cash_db):
    cashier, _, _, _, shift, _ = await seed(cash_db)
    shift.start_time = datetime(2026, 11, 1, 10, 0, tzinfo=UTC)
    shift.end_time = datetime(2026, 11, 1, 12, 0, tzinfo=UTC)
    inside = await order(cash_db, "WINDOW-IN", cashier,
                         datetime(2026, 11, 1, 13, 30, tzinfo=UTC).replace(tzinfo=None), "20.00")
    await order(cash_db, "WINDOW-OUT", cashier,
                datetime(2026, 11, 1, 12, 30, tzinfo=UTC).replace(tzinfo=None), "20.00")
    total, rows = await OrderRepository(cash_db).list_orders_paginated(
        source=OrderSource.CASHIER, shift=shift, cashier_id=cashier.id,
    )
    assert total == 1 and [row.id for row in rows] == [inside.id]


@pytest.mark.asyncio
async def test_predeploy_cash_orders_in_same_mixed_shift_are_pending_until_received(cash_db):
    cashier, _, rider, _, shift, created_at = await seed(cash_db)
    shift.cash_tracking_enabled = False
    shift.opening_cash = Decimal("0.00")
    shift.opening_confirmed_at = None
    legacy = await order(cash_db, "CUTOVER-OLD", cashier, created_at, "100.00")
    legacy.cash_tracking_enabled = False
    await cash_db.flush()
    assert (await get_order_cash_status(legacy.id, cash_db, cashier))["cash_collection_available"] is False


    tracked = await order(cash_db, "CUTOVER-NEW", cashier, created_at + timedelta(minutes=1), "50.00")
    await cash_db.flush()
    await record_customer_collection(cash_db, tracked.id, cashier, "new-cutover-1")

    status = await get_order_cash_status(legacy.id, cash_db, cashier)
    assert status["cash_tracking_enabled"] is False
    assert status["cash_collection_available"] is True
    assert status["legacy_same_shift"] is True
    assert status["uncollected"] == 100.0
    report = next(row for row in await ShiftsService(cash_db).get_shifts_report(shift.target_date)
                  if row["id"] == shift.id)
    assert report["cash_tracking_enabled"] is True
    assert report["confirmed_cash"] == 50.0
    assert report["unconfirmed_cash_sales"] == 100.0
    assert report["expected_cash"] == 150.0

    first = await record_customer_collection(cash_db, legacy.id, cashier, "old-cutover-1")
    assert (await record_customer_collection(cash_db, legacy.id, cashier, "old-cutover-1")).id == first.id
    report = next(row for row in await ShiftsService(cash_db).get_shifts_report(shift.target_date)
                  if row["id"] == shift.id)
    assert report["confirmed_cash"] == 150.0
    assert report["unconfirmed_cash_sales"] == 0.0
    assert report["expected_cash"] == 150.0

    old_shift_order = await order(cash_db, "PRIOR-SHIFT", cashier, created_at - timedelta(hours=2), "25.00")
    old_shift_order.cash_tracking_enabled = False
    await cash_db.flush()
    assert (await get_order_cash_status(old_shift_order.id, cash_db, cashier))["cash_collection_available"] is False
    with pytest.raises(ValidationError, match="شيفت قديم"):
        await record_customer_collection(cash_db, old_shift_order.id, cashier, "prior-shift-1")

    legacy_delivery = await order(cash_db, "CUTOVER-DELIVERY", cashier, created_at,
                                  "110.00", OrderType.DELIVERY, rider, "10.00")
    legacy_delivery.cash_tracking_enabled = False
    await cash_db.flush()
    pending = await rider_cash_pending_direct_settlement(cash_db, cashier)
    assert legacy_delivery.id in {row["order_id"] for row in pending}
    await record_direct_rider_settlement(cash_db, legacy_delivery.id, cashier, Decimal("100.00"), "old-delivery-1")
    assert (await movement_summary(cash_db, legacy_delivery))["cashier_received"] == Decimal("100.00")

    shift.opening_confirmed_at = datetime.now(UTC)
    shift.actual_closing_cash = Decimal("250.00")
    await cash_db.commit()
    await ShiftsService(cash_db).end_shift(cashier.id)
    assert shift.cash_tracking_enabled is True
    snapshot = await cash_db.scalar(select(ShiftCloseSnapshot).where(ShiftCloseSnapshot.shift_id == shift.id))
    assert snapshot.expected_cash == Decimal("250.00")
    assert snapshot.difference == Decimal("0.00")
    assert (await get_order_cash_status(legacy.id, cash_db, cashier))["cash_collection_available"] is False


@pytest.mark.asyncio
async def test_closed_shift_from_previous_day_keeps_legacy_financial_calculation(cash_db):
    cashier, _, _, _, shift, _ = await seed(cash_db)
    past_date = shift.target_date - timedelta(days=1)
    start_local = business_day_start(past_date)
    shift.target_date = past_date
    shift.start_time = (start_local - timedelta(hours=3)).replace(tzinfo=UTC)
    shift.end_time = None
    shift.cash_tracking_enabled = False
    tracked_order = await order(cash_db, "PAST-TRACKED", cashier,
                                start_local + timedelta(hours=1), "50.00")
    tracked_order.order_date = past_date
    await cash_db.flush()

    assert await ShiftsService(cash_db).shift_uses_cash_ledger(shift) is False
    open_report = next(row for row in await ShiftsService(cash_db).get_shifts_report(past_date)
                       if row["id"] == shift.id)
    assert open_report["cash_tracking_enabled"] is False
    shift.end_time = shift.start_time + timedelta(hours=4)
    report = next(row for row in await ShiftsService(cash_db).get_shifts_report(past_date)
                  if row["id"] == shift.id)
    assert report["cash_tracking_enabled"] is False
    assert report["expected_cash"] == 350.0


@pytest.mark.asyncio
async def test_only_approved_cutover_shift_keeps_ledger_after_day_boundary(cash_db, monkeypatch):
    cashier, _, _, _, _, _ = await seed(cash_db)
    past_date = get_current_business_date()
    monkeypatch.setattr("app.modules.shifts.service.MIXED_CUTOVER_SHIFT_DATE", past_date)
    start_local = business_day_start(past_date)
    cutover = CashierShift(
        id=135, user_id=cashier.id, target_date=past_date,
        start_time=(start_local - timedelta(hours=3)).replace(tzinfo=UTC),
        opening_cash=Decimal("0.00"), cash_tracking_enabled=False,
    )
    cash_db.add(cutover)
    tracked = await order(cash_db, "CUTOVER-OVERNIGHT", cashier,
                          start_local + timedelta(hours=1), "50.00")
    tracked.order_date = past_date
    legacy_delivery = await order(cash_db, "CUTOVER-OVERNIGHT-OLD", cashier,
                                  start_local + timedelta(hours=1), "110.00",
                                  OrderType.DELIVERY, fee="10.00")
    legacy_delivery.cash_tracking_enabled = False
    legacy_delivery.order_status = OrderStatus.DELIVERED
    legacy_delivery.order_date = past_date
    await cash_db.flush()
    monkeypatch.setattr("app.modules.shifts.service.get_current_business_date", lambda: past_date + timedelta(days=1))
    monkeypatch.setattr("app.modules.shifts.cash_custody.get_current_business_date", lambda: past_date + timedelta(days=1))
    monkeypatch.setattr(import_module("app.modules.shifts.router"), "get_business_date",
                        lambda: past_date + timedelta(days=1))
    assert await ShiftsService(cash_db).shift_uses_cash_ledger(cutover) is True
    assert (await get_order_cash_status(legacy_delivery.id, cash_db, cashier))["cash_collection_available"] is True
    assert legacy_delivery.id in {row["order_id"] for row in await rider_cash_pending_direct_settlement(cash_db, cashier)}
    report = next(row for row in await ShiftsService(cash_db).get_shifts_report(past_date)
                  if row["id"] == cutover.id)
    assert report["cash_tracking_enabled"] is True
    assert report["unconfirmed_cash_sales"] == 150.0
    assert report["expected_cash"] == 150.0


@pytest.mark.asyncio
async def test_report_orders_page_from_oldest_and_expose_detail_id(cash_db):
    cashier, _, _, _, _, created_at = await seed(cash_db)
    oldest = await order(cash_db, "REPORT-OLD", cashier, created_at, "20.00")
    middle = await order(cash_db, "REPORT-MID", cashier, created_at + timedelta(minutes=1), "30.00")
    newest = await order(cash_db, "REPORT-NEW", cashier, created_at + timedelta(minutes=2), "40.00")
    target_date = get_current_business_date()
    first_page = await get_report_orders(cash_db, target_date, target_date, limit=2, offset=0)
    second_page = await get_report_orders(cash_db, target_date, target_date, limit=2, offset=2)
    assert [(row.id, row.order_number) for row in first_page] == [
        (oldest.id, oldest.order_number), (middle.id, middle.order_number),
    ]
    assert [(row.id, row.order_number) for row in second_page] == [(newest.id, newest.order_number)]


@pytest.mark.asyncio
async def test_expense_source_and_post_close_edit_are_audited(cash_db, monkeypatch):
    _, _, _, admin, shift, _ = await seed(cash_db)
    async def emit(_event):
        return None
    monkeypatch.setattr("app.core.events.order_events_manager.emit", emit)
    created = await create_admin_expense(
        AdminExpenseCreate(title="Fuel", amount=Decimal("25.00"), target_date=shift.target_date,
                           shift_id=shift.id, paid_from="admin_cash", receipt_reference="INV-5"),
        cash_db, admin,
    )
    audits = (await cash_db.execute(select(ShiftExpenseAudit).where(
        ShiftExpenseAudit.expense_id == created["id"]
    ))).scalars().all()
    assert created["paid_from"] == "admin_cash"
    assert audits[0].after_values["receipt_reference"] == "INV-5"
    shift.end_time = datetime.now(UTC)
    await cash_db.commit()
    with pytest.raises(ValidationError):
        await update_admin_expense(
            created["id"], AdminExpenseUpdate(amount=Decimal("30.00")), cash_db, admin,
        )


@pytest.mark.asyncio
async def test_limited_rider_list_and_post_close_adjustment(cash_db):
    cashier, other, rider, admin, shift, created_at = await seed(cash_db)
    takeaway = await order(cash_db, "TAKE-1", cashier, created_at, "15.00")
    with pytest.raises(AuthorizationError):
        await record_customer_collection(cash_db, takeaway.id, other, "other-takeaway-1")
    await record_customer_collection(cash_db, takeaway.id, cashier, "own-takeaway-1")
    with pytest.raises(ValidationError):
        await record_customer_collection(cash_db, takeaway.id, cashier, "another-collection-1")
    delivery = await order(cash_db, "DEL-2", cashier, created_at, "77.50",
                           OrderType.DELIVERY, rider, "7.50")
    await record_customer_collection(cash_db, delivery.id, rider, "rider-collected-2")
    limited = await rider_cash_outstanding(cash_db, other)
    assert limited == [{"rider_id": rider.id, "order_id": delivery.id,
                        "rider_name": rider.full_name, "order_number": "DEL-2",
                        "restaurant_cash_due_from_rider": 70.0}]
    await record_rider_handoff(cash_db, delivery.id, other, Decimal("20.00"), "other-handoff-2")
    assert (await rider_cash_outstanding(cash_db, other))[0]["restaurant_cash_due_from_rider"] == 50.0
    shift.actual_closing_cash = Decimal("315.00")
    await cash_db.commit()
    await ShiftsService(cash_db).end_shift(cashier.id)
    with pytest.raises(AuthorizationError):
        await record_post_close_adjustment(
            shift.id, ShiftCashAdjustmentCreate(amount=Decimal("5.00"), reason="Recovered",
                                                 idempotency_key="adjust-cashier-1"), cash_db, cashier,
        )
    payload = ShiftCashAdjustmentCreate(amount=Decimal("5.00"), reason="Recovered",
                                         idempotency_key="adjust-admin-1")
    first = await record_post_close_adjustment(shift.id, payload, cash_db, admin)
    second = await record_post_close_adjustment(shift.id, payload, cash_db, admin)
    assert first["id"] == second["id"]
    report = next(row for row in await ShiftsService(cash_db).get_shifts_report(shift.target_date)
                  if row["id"] == shift.id)
    assert report["expected_cash"] == 385
    assert report["cash_difference"] == -70
    assert report["adjusted_closing_cash"] == 320
    assert report["difference_after_adjustments"] == -65
    assert report["post_close_adjustments_total"] == 5
    await record_post_close_adjustment(
        shift.id,
        ShiftCashAdjustmentCreate(amount=Decimal("65.00"), reason="Delivery cash handed over",
                                  idempotency_key="adjust-delivery-1"),
        cash_db, admin,
    )
    settled = next(row for row in await ShiftsService(cash_db).get_shifts_report(shift.target_date)
                   if row["id"] == shift.id)
    assert settled["cash_difference"] == -70  # The cashier's count at close stays frozen.
    assert settled["difference_after_adjustments"] == 0
    assert settled["post_close_adjustments_total"] == 70


@pytest.mark.asyncio
async def test_online_order_counts_in_shift_that_confirmed_it(cash_db):
    cashier, _, _, _, shift, created_at = await seed(cash_db)
    shift.start_time = created_at + timedelta(minutes=5) - timedelta(hours=3)
    online = await order(cash_db, "WEB-BEFORE-SHIFT", cashier, created_at, "80.00")
    online.order_source = OrderSource.ONLINE
    cash_db.add(OrderStatusHistory(
        order_id=online.id, status=OrderStatus.CONFIRMED,
        changed_by_user_id=cashier.id, changed_at=created_at + timedelta(minutes=10),
    ))
    await record_customer_collection(cash_db, online.id, cashier, "web-before-shift-cash")
    await cash_db.commit()
    report = next(row for row in await ShiftsService(cash_db).get_shifts_report(shift.target_date)
                  if row["id"] == shift.id)
    assert report["total_orders"] == 1
    assert report["cash_sales"] == 80
    assert report["confirmed_cash"] == 80
    assert report["expected_cash"] == 380


@pytest.mark.asyncio
async def test_general_report_attributes_prior_day_online_order_to_accepting_shift(cash_db):
    cashier, _, _, _, shift, created_at = await seed(cash_db)
    shift.start_time = created_at + timedelta(minutes=5) - timedelta(hours=3)
    online = await order(cash_db, "WEB-REPORT-PRIOR-DAY", cashier, created_at, "80.00")
    online.order_source = OrderSource.ONLINE
    online.order_date = shift.target_date - timedelta(days=1)
    cash_db.add(OrderStatusHistory(
        order_id=online.id, status=OrderStatus.CONFIRMED,
        changed_by_user_id=cashier.id, changed_at=created_at + timedelta(minutes=10),
    ))
    await cash_db.commit()

    data = await get_report_data(cash_db, shift.target_date, shift.target_date, 50, 0, shift.id)
    assert data["summary"].total_orders == 1
    assert data["summary"].total_revenue == Decimal("80.00")
    assert [row.order_number for row in data["orders"]] == [online.order_number]
    assert data["revenue_trend"][0].period_date == shift.target_date


@pytest.mark.asyncio
async def test_payment_method_correction_records_actor_and_values(cash_db, monkeypatch):
    cashier, _, _, _, _, created_at = await seed(cash_db)
    paid = await order(cash_db, "PAYMENT-AUDIT-1", cashier, created_at, "50.00")
    await cash_db.commit()
    monkeypatch.setattr("app.modules.orders.service.order_events_manager.emit", AsyncMock())
    service = OrderService(
        cash_db, pricing_service=AsyncMock(), offer_service=AsyncMock(),
        notification_service=AsyncMock(),
    )
    await service.update_order(
        paid.id, OrderUpdateFull(payment_method=PaymentMethod.WALLET, digital_payment_verified=True), cashier.id,
    )
    await cash_db.commit()
    changes = (await cash_db.execute(select(OrderModificationHistory).where(
        OrderModificationHistory.order_id == paid.id
    ))).scalars().all()
    assert len(changes) == 1
    assert changes[0].changed_by_user_id == cashier.id
    assert "cash" in changes[0].changes[0]
    assert "wallet" in changes[0].changes[0]
    assert paid.digital_payment_verified_by_user_id == cashier.id
    assert paid.digital_payment_verified_at is not None


@pytest.mark.asyncio
async def test_cashier_order_requires_open_confirmed_current_shift(cash_db):
    cashier, _, _, _, shift, _ = await seed(cash_db)
    cashier_id = cashier.id
    service = OrderService(cash_db, notification_service=AsyncMock())
    payload = OrderCreate(
        source=OrderSource.CASHIER, order_type=OrderType.TAKEAWAY,
        payment_method=PaymentMethod.CASH,
        items=[OrderItemCreate(product_id=999, quantity=1, unit_price=Decimal("10.00"))],
    )
    shift.opening_confirmed_at = None
    await cash_db.commit()
    with pytest.raises(ValidationError, match="عهدة بداية الشيفت"):
        await service.create_order(payload, cashier_id)
    assert await cash_db.scalar(select(Order.id).where(Order.created_by_user_id == cashier_id)) is None


@pytest.mark.asyncio
async def test_cashier_wallet_order_records_verified_actor_and_no_drawer_cash(cash_db, monkeypatch):
    cashier, _, _, _, _, _ = await seed(cash_db)
    product = Product(
        category=Category(cat_name="Digital checkout"), product_name="Meal",
        product_type=ProductType.SIMPLE, is_available=True,
        variants=[Variant(name="Regular", price=Decimal("85.00"))],
    )
    cash_db.add(product)
    await cash_db.commit()
    cashier_id = cashier.id
    pricing = AsyncMock()
    pricing.calculate_price.return_value = SimpleNamespace(
        subtotal=Decimal("85.00"), discount_amount=Decimal("0.00"),
        delivery_fee=Decimal("0.00"), total_amount=Decimal("85.00"),
    )
    monkeypatch.setattr("app.modules.orders.service.order_events_manager.emit", AsyncMock())
    service = OrderService(cash_db, pricing_service=pricing, notification_service=AsyncMock())
    base = {
        "source": OrderSource.CASHIER, "order_type": OrderType.TAKEAWAY,
        "payment_method": PaymentMethod.WALLET,
        "items": [OrderItemCreate(product_id=product.id, quantity=1, unit_price=Decimal("85.00"))],
    }
    with pytest.raises(ValidationError, match="وصول تحويل"):
        await service.create_order(OrderCreate(**base), cashier_id)
    await cash_db.rollback()
    saved = await service.create_order(OrderCreate(**base, digital_payment_verified=True), cashier_id)
    assert saved.payment_method == PaymentMethod.WALLET
    assert saved.digital_payment_verified_by_user_id == cashier_id
    assert saved.digital_payment_verified_at is not None
    assert (await movement_summary(cash_db, saved))["cashier_received"] == Decimal("0.00")


@pytest.mark.asyncio
async def test_online_instapay_needs_cashier_verified_receipt_before_acceptance(cash_db, monkeypatch):
    cashier, _, _, _, _, created_at = await seed(cash_db)
    web = await order(cash_db, "WEB-INSTAPAY-CHECK", cashier, created_at, "85.00")
    web.order_source = OrderSource.ONLINE
    web.order_status = OrderStatus.NEW
    web.payment_method = PaymentMethod.INSTAPAY
    web.created_by_user_id = None
    await cash_db.commit()
    web_id = web.id
    cashier_id = cashier.id
    monkeypatch.setattr("app.modules.orders.service.order_events_manager.emit", AsyncMock())
    service = OrderService(cash_db, notification_service=AsyncMock())
    with pytest.raises(ValidationError, match="التحويل وصل"):
        await service.update_order_status(web_id, OrderUpdate(order_status=OrderStatus.CONFIRMED), cashier_id)
    await cash_db.rollback()
    stored = await cash_db.get(Order, web_id)
    assert stored.order_status == OrderStatus.NEW
    assert stored.digital_payment_verified_at is None
    await service.update_order_status(
        web_id, OrderUpdate(order_status=OrderStatus.CONFIRMED, digital_payment_verified=True), cashier_id,
    )
    await cash_db.commit()
    await cash_db.refresh(stored)
    assert stored.order_status == OrderStatus.CONFIRMED
    assert stored.digital_payment_verified_by_user_id == cashier_id
    assert stored.digital_payment_verified_at is not None


@pytest.mark.asyncio
async def test_cashier_shifts_can_overlap_and_new_shift_ignores_pending_signoffs(cash_db):
    cashier, other, _, _, _, _ = await seed(cash_db)
    next_cashier = User(
        username="next-cashier", full_name="Next", role=UserRole.CASHIER,
        phone="01000003005", hashed_password="test",
    )
    cash_db.add(next_cashier)
    await cash_db.flush()
    service = ShiftsService(cash_db)
    opened = await service.start_shift(next_cashier.id)
    assert opened.user_id == next_cashier.id
    assert opened.end_time is None

    shifts = (await cash_db.execute(select(CashierShift).where(
        CashierShift.user_id.in_([cashier.id, other.id])
    ))).scalars().all()
    for owner in (cashier, other):
        owned = next(row for row in shifts if row.user_id == owner.id)
        owned.actual_closing_cash = Decimal("300.00")
        await cash_db.commit()
        await service.end_shift(owner.id)

    unapproved_cashier = User(
        username="unapproved-cashier", full_name="Unapproved", role=UserRole.CASHIER,
        phone="01000003006", hashed_password="test",
    )
    cash_db.add(unapproved_cashier)
    await cash_db.flush()
    opened_while_signoffs_pending = await service.start_shift(unapproved_cashier.id)
    assert opened_while_signoffs_pending.user_id == unapproved_cashier.id
    assert opened_while_signoffs_pending.end_time is None
    assert opened_while_signoffs_pending.opening_cash == Decimal("0.00")
    assert opened_while_signoffs_pending.cash_tracking_enabled

@pytest.mark.asyncio
async def test_cashier_retry_recovers_same_order_after_day_changes_and_rejects_mismatch(cash_db, monkeypatch):
    from uuid import uuid4

    from app.core.exceptions import IdempotencyError
    from app.modules.orders.models import CashierOrderAttempt

    cashier, other, _, _, _, _ = await seed(cash_db)
    product = Product(
        category=Category(cat_name="retry category"), product_name="Retry meal",
        product_type=ProductType.SIMPLE, is_available=True,
        variants=[Variant(name="regular", price=Decimal("85.00"))],
    )
    cash_db.add(product)
    await cash_db.commit()
    pricing = AsyncMock()
    pricing.calculate_price.return_value = SimpleNamespace(
        subtotal=Decimal("85.00"), discount_amount=Decimal("0.00"),
        delivery_fee=Decimal("0.00"), total_amount=Decimal("85.00"),
    )
    monkeypatch.setattr("app.modules.orders.service.is_weekly_holiday", lambda _: False)
    monkeypatch.setattr("app.modules.orders.service.order_events_manager.emit", AsyncMock())
    service = OrderService(cash_db, pricing_service=pricing, notification_service=AsyncMock())
    payload = OrderCreate(source=OrderSource.CASHIER, order_type=OrderType.TAKEAWAY,
                          payment_method=PaymentMethod.CASH, idempotency_key="retry-after-response-lost", device_id=uuid4(),
                          items=[OrderItemCreate(product_id=product.id, quantity=1, unit_price=Decimal("85.00"))])
    saved = await service.create_order(payload, cashier.id)
    another_payload = payload.model_copy(update={"device_id": uuid4(), "idempotency_key": "second-ordering-device"})
    other_device = await service.create_order(another_payload, cashier.id)
    assert other_device.id != saved.id and other_device.order_number != saved.order_number
    assert other_device.order_number.endswith("-0001") and saved.order_number.endswith("-0001")
    await cash_db.commit()
    monkeypatch.setattr("app.modules.orders.service.is_weekly_holiday", lambda _: True)
    retry = await service.create_order(payload, cashier.id)
    assert retry.id == saved.id
    assert (await service.create_order(payload.model_copy(update={"device_id": uuid4()}), cashier.id)).id == saved.id
    assert (await cash_db.scalar(select(CashierOrderAttempt).where(CashierOrderAttempt.key == payload.idempotency_key))).order_id == saved.id
    altered = payload.model_copy(update={"payment_method": PaymentMethod.WALLET})
    with pytest.raises(IdempotencyError):
        await service.create_order(altered, cashier.id)
    with pytest.raises(IdempotencyError):
        await service.create_order(payload, other.id)
    assert len((await cash_db.execute(select(Order).where(Order.idempotency_key == payload.idempotency_key))).scalars().all()) == 1

@pytest.mark.asyncio
async def test_simultaneous_cashier_retries_create_only_one_order(tmp_path, monkeypatch):
    import asyncio

    engine = create_async_engine(f"sqlite+aiosqlite:///{(tmp_path / 'retry.db').as_posix()}")
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        async with factory() as db:
            cashier = User(username="concurrent", phone="01099999990", hashed_password="x", role=UserRole.CASHIER)
            product = Product(category=Category(cat_name="retry concurrent"), product_name="Meal",
                              product_type=ProductType.SIMPLE, is_available=True,
                              variants=[Variant(name="regular", price=Decimal("85.00"))])
            db.add_all([cashier, product])
            await db.flush()
            db.add(CashierShift(user_id=cashier.id, target_date=get_current_business_date(),
                                start_time=datetime.now(UTC), opening_cash=Decimal(300),
                                cash_tracking_enabled=True, opening_confirmed_at=datetime.now(UTC)))
            await db.commit()
            cashier_id, product_id = cashier.id, product.id
        payload = OrderCreate(source=OrderSource.CASHIER, order_type=OrderType.TAKEAWAY,
                              payment_method=PaymentMethod.CASH, idempotency_key="concurrent-retry-test",
                              items=[OrderItemCreate(product_id=product_id, quantity=1, unit_price=Decimal("85.00"))])
        monkeypatch.setattr("app.modules.orders.service.is_weekly_holiday", lambda _: False)
        monkeypatch.setattr("app.modules.orders.service.order_events_manager.emit", AsyncMock())

        async def submit():
            pricing = AsyncMock()
            pricing.calculate_price.return_value = SimpleNamespace(subtotal=Decimal("85.00"), discount_amount=Decimal("0.00"),
                                                                  delivery_fee=Decimal("0.00"), total_amount=Decimal("85.00"))
            async with factory() as db:
                order = await OrderService(db, pricing_service=pricing, notification_service=AsyncMock()).create_order(payload, cashier_id)
                await db.commit()
                return order.id
        ids = await asyncio.gather(submit(), submit())
        assert ids[0] == ids[1]
        async with factory() as db:
            assert len((await db.execute(select(Order).where(Order.idempotency_key == payload.idempotency_key))).scalars().all()) == 1
    finally:
        await engine.dispose()

@pytest.mark.asyncio
async def test_failed_cashier_submission_rolls_back_reserved_retry_key(cash_db, monkeypatch):
    from app.modules.orders.models import CashierOrderAttempt

    cashier, _, _, _, _, _ = await seed(cash_db)
    await cash_db.commit()
    cashier_id = cashier.id
    payload = OrderCreate(source=OrderSource.CASHIER, order_type=OrderType.TAKEAWAY,
                          payment_method=PaymentMethod.CASH, idempotency_key="failed-request-key",
                          items=[OrderItemCreate(product_id=999, quantity=1, unit_price=Decimal("10.00"))])
    monkeypatch.setattr("app.modules.orders.service.is_weekly_holiday", lambda _: True)
    with pytest.raises(ValidationError):
        await OrderService(cash_db, notification_service=AsyncMock()).create_order(payload, cashier_id)
    await cash_db.rollback()
    assert await cash_db.get(CashierOrderAttempt, payload.idempotency_key) is None
