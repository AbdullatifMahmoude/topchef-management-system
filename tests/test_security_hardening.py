from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr
from starlette.websockets import WebSocketDisconnect

from app.core.config import Settings, settings
from app.core.database import get_db
from app.core.enums import UserRole
from app.core.exceptions import AuthenticationError
from app.core.rate_limit import clear_in_memory_rate_limits
from app.core.redis import get_redis
from app.core.security import create_access_token, get_password_hash
from app.main import app
from app.modules.auth.schemas import LoginRequest
from app.modules.auth.service import AuthService
from app.modules.customer.account_router import current_customer_payload
from app.modules.customer.account_router import router as customer_router
from app.modules.infrastructure.middlewares.error_handler import register_error_handlers
from app.modules.orders.router import router as orders_router


@pytest.fixture(autouse=True)
def _reset_rate_limits():
    clear_in_memory_rate_limits()
    yield
    clear_in_memory_rate_limits()


def _make_customer_test_app(fake_customer):
    isolated = FastAPI()
    register_error_handlers(isolated)
    isolated.include_router(customer_router)
    isolated.dependency_overrides[get_redis] = lambda: None
    isolated.dependency_overrides[get_db] = lambda: SimpleNamespace(
        commit=AsyncMock(),
        flush=AsyncMock(),
        get=AsyncMock(return_value=None),
    )
    isolated.dependency_overrides[current_customer_payload] = lambda: {
        "customer_id": 1,
        "device_id": "dev-1",
    }
    return isolated


def test_customer_pin_login_locks_after_five_failures_and_clears_on_success(monkeypatch):
    customer = SimpleNamespace(id=1, pin_hash=get_password_hash("1234"))
    isolated = _make_customer_test_app(customer)

    async def get_by_phone(_, phone):
        return customer if phone == "01012345678" else None

    async def fake_session(_db, customer_id, _name):
        return "access-tok", "refresh-tok", SimpleNamespace(customer_id=customer_id)

    monkeypatch.setattr("app.modules.customer.account_router.CustomerRepository.get_by_phone", get_by_phone)
    monkeypatch.setattr("app.modules.customer.account_router.create_device_session", fake_session)

    with TestClient(isolated) as client:
        for _ in range(5):
            res = client.post(
                "/customer-auth/login",
                json={"identifier": "01012345678", "pin": "0000", "device_name": "phone"},
            )
            assert res.status_code == 401

        locked = client.post(
            "/customer-auth/login",
            json={"identifier": "01012345678", "pin": "1234", "device_name": "phone"},
        )
        assert locked.status_code == 429

        clear_in_memory_rate_limits()
        ok = client.post(
            "/customer-auth/login",
            json={"identifier": "01012345678", "pin": "1234", "device_name": "phone"},
        )
        assert ok.status_code == 200
        assert ok.json()["access_token"] == "access-tok"


def test_customer_cookie_endpoints_reject_disallowed_origin_and_allow_cors(monkeypatch):
    isolated = _make_customer_test_app(None)

    async def fake_rotate(_db, _raw):
        return "new-access", "new-refresh", SimpleNamespace(customer_id=1)

    monkeypatch.setattr("app.modules.customer.account_router.rotate_device_session", fake_rotate)
    allowed_origin = settings.cors_origins[0]

    with TestClient(isolated) as client:
        client.cookies.set("topchef_customer_refresh", "tok")
        bad_refresh = client.post(
            "/customer-auth/refresh",
            headers={"Origin": "https://evil.example"},
        )
        assert bad_refresh.status_code == 403

        bad_logout = client.post(
            "/customer-auth/logout",
            headers={"Origin": "https://evil.example"},
        )
        assert bad_logout.status_code == 403

        ok_refresh = client.post(
            "/customer-auth/refresh",
            headers={"Origin": allowed_origin},
        )
        assert ok_refresh.status_code == 200
        assert ok_refresh.json()["access_token"] == "new-access"


@pytest.mark.asyncio
async def test_staff_login_lockout_and_clear_on_success(monkeypatch):
    user = SimpleNamespace(
        id=7,
        username="cashier1",
        hashed_password=get_password_hash("secret123"),
        role=UserRole.CASHIER,
        is_active=True,
    )
    service = AuthService(SimpleNamespace(commit=AsyncMock()))

    async def get_user(username):
        return user if username == "cashier1" else None

    monkeypatch.setattr(service.repo, "get_user_by_username", get_user)

    for _ in range(5):
        with pytest.raises(AuthenticationError, match="Invalid username or password"):
            await service.login(LoginRequest(username="cashier1", password="wrong"))

    with pytest.raises(AuthenticationError, match="temporarily locked"):
        await service.login(LoginRequest(username="cashier1", password="secret123"))

    clear_in_memory_rate_limits()
    token_res = await service.login(LoginRequest(username="cashier1", password="secret123"))
    assert token_res.user_id == 7


@pytest.mark.parametrize("revocation_result", [True, None])
def test_websocket_rejects_revoked_or_unavailable_blacklist(monkeypatch, revocation_result):
    isolated = FastAPI()
    isolated.include_router(orders_router)
    isolated.dependency_overrides[get_db] = lambda: SimpleNamespace(rollback=AsyncMock())

    async def fake_is_revoked(_, _token):
        return revocation_result

    monkeypatch.setattr("app.modules.orders.router.TokenBlacklist.is_revoked", fake_is_revoked)
    token = create_access_token({"sub": "admin", "user_id": 1, "role": UserRole.ADMIN.value})

    with (
        TestClient(isolated) as client,
        pytest.raises(WebSocketDisconnect) as exc_info,
        client.websocket_connect("/orders/ws/admin", subprotocols=["access_token", token]) as ws,
    ):
        ws.receive_json()

    assert exc_info.value.code == 4401


def test_security_headers_are_present_on_http_responses():
    with TestClient(app) as client:
        res = client.get("/settings/menu-checkout")
        # Even if DB isn't configured in unit mode, headers must be attached.
        assert res.headers.get("x-content-type-options") == "nosniff"
        assert res.headers.get("x-frame-options") == "DENY"
        assert res.headers.get("referrer-policy") == "strict-origin-when-cross-origin"
        assert res.headers.get("permissions-policy") == "geolocation=(), microphone=(), camera=()"


def test_docs_enabled_respects_environment():
    dev = Settings(
        DATABASE_URL="sqlite+aiosqlite:///:memory:",
        SECRET_KEY="test-secret",
        ENVIRONMENT="development",
    )
    prod = Settings(
        DATABASE_URL="sqlite+aiosqlite:///:memory:",
        SECRET_KEY="test-secret",
        ENVIRONMENT="production",
    )
    prod_override = Settings(
        DATABASE_URL="sqlite+aiosqlite:///:memory:",
        SECRET_KEY="test-secret",
        ENVIRONMENT="production",
        EXPOSE_API_DOCS=True,
    )
    assert dev.docs_enabled is True
    assert prod.docs_enabled is False
    assert prod_override.docs_enabled is True


def test_metrics_requires_token_or_admin_in_production(monkeypatch):
    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    monkeypatch.setattr(settings, "METRICS_TOKEN", SecretStr("super-secret-metrics"))

    with TestClient(app) as client:
        denied = client.get("/metrics")
        assert denied.status_code == 401

        wrong = client.get("/metrics", headers={"X-Metrics-Token": "wrong"})
        assert wrong.status_code == 403

        allowed = client.get("/metrics", headers={"X-Metrics-Token": "super-secret-metrics"})
        assert allowed.status_code == 200


def _make_rbac_test_app(role: UserRole):
    from app.modules.auth.dependencies import get_current_user
    from app.modules.customer.router import router as customers_router
    from app.modules.offer.router import router as offers_router
    from app.modules.report.router import router as reports_router

    isolated = FastAPI()
    register_error_handlers(isolated)
    isolated.include_router(reports_router)
    isolated.include_router(customers_router)
    isolated.include_router(offers_router)
    actor = SimpleNamespace(id=99, username=f"test_{role.value}", role=role, is_active=True)
    isolated.dependency_overrides[get_current_user] = lambda: actor
    isolated.dependency_overrides[get_db] = lambda: SimpleNamespace()
    isolated.dependency_overrides[get_redis] = lambda: None
    return isolated


@pytest.mark.parametrize("role", [UserRole.DELIVERY, UserRole.CASHIER])
def test_non_admin_cannot_access_financial_reports(role):
    with TestClient(_make_rbac_test_app(role)) as client:
        assert client.get("/reports/daily").status_code == 403
        assert client.get("/reports/monthly?year=2026&month=12").status_code == 403
        assert client.get("/reports/orders?start_date=2026-12-01&end_date=2026-12-02").status_code == 403
        assert client.get("/reports/shifts?start_date=2026-12-01&end_date=2026-12-02").status_code == 403


def test_delivery_cannot_access_customer_directory_or_records():
    with TestClient(_make_rbac_test_app(UserRole.DELIVERY)) as client:
        assert client.get("/customers/").status_code == 403
        assert client.get("/customers/1").status_code == 403
        assert client.get("/customers/by-phone/01012345678").status_code == 403
        assert client.post("/customers/", json={"name": "A", "phone_number": "01012345678"}).status_code == 403
        assert client.post("/customers/1/addresses", json={"address": "Cairo"}).status_code == 403


def test_cashier_cannot_dump_customers_or_read_offer_analytics():
    with TestClient(_make_rbac_test_app(UserRole.CASHIER)) as client:
        assert client.get("/customers/").status_code == 403
        assert client.get("/offers/analytics/summary").status_code == 403


@pytest.mark.asyncio
async def test_customer_service_get_customer_does_not_poison_profile_cache(monkeypatch):
    from app.modules.customer.service import CustomerService

    fake_redis = SimpleNamespace(setex=AsyncMock())
    fake_customer = SimpleNamespace(id=42, name="Ali", phone_number="01012345678", addresses=[])
    service = CustomerService(SimpleNamespace(), redis=fake_redis)

    async def get_by_id(_id):
        return fake_customer

    monkeypatch.setattr(service.repository, "get_by_id", get_by_id)
    result = await service.get_customer(42)
    assert result.id == 42
    fake_redis.setex.assert_not_awaited()


def test_security_headers_wrap_unhandled_500_responses():
    from app.modules.infrastructure.middlewares.error_handler import (
        ErrorHandlerMiddleware,
    )
    from app.modules.infrastructure.middlewares.security_headers import (
        SecurityHeadersMiddleware,
    )

    isolated = FastAPI()
    isolated.add_middleware(ErrorHandlerMiddleware)
    isolated.add_middleware(SecurityHeadersMiddleware)

    @isolated.get("/boom")
    async def boom():
        raise RuntimeError("unexpected failure")

    with TestClient(isolated, raise_server_exceptions=False) as client:
        res = client.get("/boom")
        assert res.status_code == 500
        assert res.json()["error_code"] == "INTERNAL_ERROR"
        assert res.headers.get("x-content-type-options") == "nosniff"
        assert res.headers.get("x-frame-options") == "DENY"


def test_app_middleware_order_puts_security_headers_outside_error_handler():
    names = [m.cls.__name__ for m in app.user_middleware]
    assert names.index("SecurityHeadersMiddleware") < names.index("ErrorHandlerMiddleware")


@pytest.mark.asyncio
async def test_get_current_user_rejects_deactivated_cached_user(monkeypatch):
    import json

    from fastapi.security import HTTPAuthorizationCredentials

    from app.modules.auth.dependencies import get_current_user

    token = create_access_token({"sub": "inactive", "user_id": 55, "role": UserRole.CASHIER.value})
    cached_payload = json.dumps({
        "id": 55,
        "username": "inactive",
        "full_name": "Old Staff",
        "phone": "01012345678",
        "role": "cashier",
        "is_active": False,
        "delivery_availability": "offline",
        "created_at": "2026-01-01T00:00:00",
        "updated_at": "2026-01-01T00:00:00",
    })
    fake_redis = SimpleNamespace(get=AsyncMock(return_value=cached_payload))

    async def not_revoked(_, _tok):
        return False

    monkeypatch.setattr("app.core.token_blacklist.TokenBlacklist.is_revoked", not_revoked)
    with pytest.raises(AuthenticationError, match="deactivated"):
        await get_current_user(
            credentials=HTTPAuthorizationCredentials(scheme="Bearer", credentials=token),
            db=SimpleNamespace(),
            redis=fake_redis,
        )


def test_order_create_enforces_item_and_quantity_bounds():
    from decimal import Decimal

    from pydantic import ValidationError as PydanticValidationError

    from app.core.enums import OrderType
    from app.modules.orders.schemas import OrderCreate

    with pytest.raises(PydanticValidationError):
        OrderCreate(
            order_type=OrderType.TAKEAWAY,
            items=[{"product_id": 1, "quantity": 201, "unit_price": Decimal("10.00")}],
        )

    with pytest.raises(PydanticValidationError):
        OrderCreate(
            order_type=OrderType.TAKEAWAY,
            items=[{"product_id": i, "quantity": 1, "unit_price": Decimal("10.00")} for i in range(1, 102)],
        )


@pytest.mark.asyncio
async def test_online_order_creation_strips_spoofed_server_owned_fields(monkeypatch):
    import contextlib
    from datetime import date
    from decimal import Decimal

    from app.core.enums import OrderSource, OrderType
    from app.modules.orders import creation, schemas

    captured = {}

    async def fake_checkout():
        return SimpleNamespace(
            ordering_enabled=False,
            ordering_message="stop_after_sanitize",
        )

    @contextlib.asynccontextmanager
    async def noop_tx():
        yield

    service = SimpleNamespace(
        db=SimpleNamespace(in_transaction=lambda: True),
        _transaction_scope=noop_tx,
        settings_service=SimpleNamespace(get_menu_checkout_settings=fake_checkout),
        repository=SimpleNamespace(),
    )
    monkeypatch.setattr(creation, "_orders_service_module", lambda: SimpleNamespace(is_weekly_holiday=lambda _d: False))

    payload = schemas.OrderCreate(
        order_type=OrderType.DELIVERY,
        source=OrderSource.ONLINE,
        order_date=date(2020, 1, 1),
        order_number="FAKE-999",
        address_id=55,
        customer_address="Test street",
        discount_reason="staff only",
        internal_notes="spoofed note",
        is_printed=True,
        items=[{"product_id": 1, "quantity": 1, "unit_price": Decimal("50.00")}],
    )
    orig_copy = schemas.OrderCreate.model_copy

    def capture_copy(self, *args, **kwargs):
        copied = orig_copy(self, *args, **kwargs)
        captured["data"] = copied
        return copied

    monkeypatch.setattr(schemas.OrderCreate, "model_copy", capture_copy)
    with pytest.raises(Exception, match="stop_after_sanitize"):
        await creation.create_order_inner(service, payload)

    sanitized = captured["data"]
    assert sanitized.order_date is None
    assert sanitized.order_number is None
    assert sanitized.address_id is None
    assert sanitized.customer_address == "Test street"
    assert sanitized.discount_reason is None
    assert sanitized.internal_notes is None
    assert sanitized.is_printed is False


@pytest.mark.asyncio
async def test_verify_email_challenge_preserves_remaining_ttl():
    import hashlib
    import json

    from app.modules.customer.email_verification import verify_email_challenge

    stored_record = json.dumps({
        "email": "u@example.com",
        "code_digest": hashlib.sha256(b"123456").hexdigest(),
        "attempts": 0,
        "verified": False,
    })
    setex_mock = AsyncMock()
    fake_redis = SimpleNamespace(
        get=AsyncMock(return_value=stored_record),
        ttl=AsyncMock(return_value=142),
        setex=setex_mock,
    )
    with pytest.raises(AuthenticationError, match="غير صحيح"):
        await verify_email_challenge(fake_redis, "challenge-1", "000000")

    assert setex_mock.await_args.args[1] == 142


