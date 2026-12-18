from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import Request
from fastapi.testclient import TestClient
from pydantic import ValidationError as SchemaError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.config import settings
from app.core.database import Base
from app.core.enums import OrderSource, OrderStatus, OrderType, UserRole
from app.core.exceptions import AuthenticationError, RateLimitError, ValidationError
from app.core.rate_limit import extract_client_ip
from app.main import app
from app.modules.orders.models import Order
from app.modules.orders.schemas import OrderCreate, OrderUpdateFull
from app.modules.orders.service import OrderService


def test_disabled_docs_cannot_be_served_by_static_mount(monkeypatch):
    monkeypatch.setattr(settings, "EXPOSE_API_DOCS", False)
    client = TestClient(app)
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert client.get(path).status_code == 404
    assert client.get("/ui/logo.png").status_code == 200


def test_ui_assets_do_not_fall_back_to_html():
    client = TestClient(app)
    assert client.head("/ui/logo.png").status_code == 200
    assert client.get("/ui/assets/missing-chunk.js").status_code == 404
    assert client.get("/ui/cashier").headers["content-type"].startswith("text/html")


def test_rate_limits_use_asgi_client():
    request = Request({"type": "http", "client": ("192.0.2.1", 1234),
                       "headers": [(b"x-forwarded-for", b"192.0.2.2")]})
    assert extract_client_ip(request) == "192.0.2.1"


@pytest.mark.parametrize("role,active,expected", [
    (UserRole.ADMIN, True, 200), (UserRole.ADMIN, False, 403), (UserRole.CASHIER, True, 403),
])
def test_metrics_checks_current_admin(monkeypatch, role, active, expected):
    from app.core.token_blacklist import TokenBlacklist
    from app.modules.auth.repository import AuthRepository

    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    claims = {"role": UserRole.ADMIN.value, "user_id": 12}
    monkeypatch.setattr("app.main.decode_token", lambda _: claims)
    monkeypatch.setattr("app.modules.infrastructure.middlewares.auth.decode_token", lambda _: claims)
    monkeypatch.setattr(TokenBlacklist, "is_revoked", AsyncMock(return_value=False))
    user = SimpleNamespace(role=role, is_active=active)
    monkeypatch.setattr(AuthRepository, "get_user_by_id", AsyncMock(return_value=user))
    response = TestClient(app).get("/metrics", headers={"Authorization": "Bearer test"})
    assert response.status_code == expected


@pytest.mark.parametrize("fields", [
    {"payment_method": None}, {"is_printed": None},
    {"delivery_fee": -1}, {"delivery_fee": "1.001"}, {"customer_phone": "1"*21},
    {"customer_name": "x"*101}, {"discount_reason": "x"*256}, {"customer_address": "x"*501},
    {"items": [{"product_id": 1, "quantity": 1, "unit_price": 10}]*101},
])
def test_edit_rejects_invalid_order_fields(fields):
    with pytest.raises(SchemaError):
        OrderUpdateFull(**fields)


def test_create_rejects_oversized_idempotency_key():
    with pytest.raises(SchemaError):
        OrderCreate(order_type="delivery", items=[], idempotency_key="x"*101)


@pytest.mark.asyncio
async def test_edit_persists_calculated_fee_and_rolls_back_invalid_discount(monkeypatch):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr("app.modules.orders.service.order_events_manager.emit", AsyncMock())
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with sessions.begin() as db:
            order = Order(order_number="FEE-1", order_type=OrderType.DELIVERY,
                          order_source=OrderSource.CASHIER, order_status=OrderStatus.NEW,
                          subtotal=100, total_amount=100, delivery_fee=0)
            db.add(order)
            await db.flush()
            order_id = order.id
        pricing = AsyncMock()
        pricing.calculate_price.return_value = SimpleNamespace(
            subtotal=Decimal(100), discount_amount=Decimal(0), delivery_fee=Decimal(0), total_amount=Decimal(100),
        )
        async with sessions() as db:
            service = OrderService(db, pricing_service=pricing, notification_service=AsyncMock())
            await service.update_order(order_id, OrderUpdateFull(delivery_fee=25))
            assert pricing.calculate_price.await_args.args[0].delivery_fee == 25
        async with sessions() as db:
            service = OrderService(db, pricing_service=pricing, notification_service=AsyncMock())
            with pytest.raises(ValidationError):
                await service.update_order(order_id, OrderUpdateFull(manual_discount_value=10, delivery_fee=12))
        async with sessions() as db:
            stored = await db.get(Order, order_id)
            assert stored.delivery_fee == 0
            assert stored.total_amount == 100
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_services_clean_up_and_restart_after_failed_lifespan(monkeypatch):
    from app import main

    events = SimpleNamespace(start=AsyncMock(), stop=AsyncMock())
    leader = SimpleNamespace(start=AsyncMock(), stop=AsyncMock())
    cache = SimpleNamespace(is_available=True, status_label="test", disconnect=AsyncMock())
    monkeypatch.setattr(main, "_startup_executed", False)
    monkeypatch.setattr(main, "APP_ROLE", "all")
    monkeypatch.setattr(main, "redis_client", cache)
    monkeypatch.setattr(main, "order_events_manager", events)
    monkeypatch.setattr(main, "global_leader_manager", leader)
    with pytest.raises(RuntimeError, match="interrupted"):
        async with main.lifespan(app):
            raise RuntimeError("interrupted")
    async with main.lifespan(app):
        assert main._startup_executed
    assert not main._startup_executed
    for call in (events.start, events.stop, leader.start, leader.stop, cache.disconnect):
        assert call.await_count == 2


@pytest.mark.asyncio
async def test_limiter_keeps_other_counters_at_capacity_and_local_locks_on_reconnect(monkeypatch):
    from app.core import rate_limit

    monkeypatch.setattr(rate_limit, "_MAX_MEMORY_KEYS", 2)
    rate_limit.clear_in_memory_rate_limits()
    try:
        for key in ("one", "two", "three"):
            await rate_limit.enforce_rate_limit(None, bucket="unit", key=key, max_requests=1, window_seconds=60)
        with pytest.raises(RateLimitError):
            await rate_limit.enforce_rate_limit(None, bucket="unit", key="two", max_requests=1, window_seconds=60)
        await rate_limit.record_login_failure(None, "unit", max_attempts=1)
        assert await rate_limit.check_login_lockout(SimpleNamespace(ttl=AsyncMock(return_value=-2)), "unit") > 0
    finally:
        rate_limit.clear_in_memory_rate_limits()


@pytest.mark.asyncio
@pytest.mark.parametrize("remaining", [0, -1, -2])
async def test_expired_challenge_is_not_recreated(remaining):
    from app.modules.customer.email_verification import verify_email_challenge

    cache = SimpleNamespace(get=AsyncMock(return_value="{}"), ttl=AsyncMock(return_value=remaining), setex=AsyncMock())
    with pytest.raises(AuthenticationError, match="انتهت"):
        await verify_email_challenge(cache, "test", "123456")
    cache.setex.assert_not_called()


@pytest.mark.asyncio
async def test_email_verification_retries_with_latest_attempt_count():
    import json

    from app.modules.customer.email_verification import verify_email_challenge

    pipe = SimpleNamespace(get=AsyncMock(side_effect=['{"attempts": 1}', '{"attempts": 2}']), multi=Mock(), set=Mock())

    async def transaction(callback, key, *, value_from_callable):
        assert value_from_callable
        await callback(pipe)
        return await callback(pipe)

    with pytest.raises(AuthenticationError, match="غير صحيح"):
        await verify_email_challenge(SimpleNamespace(transaction=transaction), "test", "123456")
    assert json.loads(pipe.set.call_args.args[1])["attempts"] == 3
    assert pipe.set.call_args.kwargs == {"xx": True, "keepttl": True}
