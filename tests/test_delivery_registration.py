from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI, Header
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.main  # noqa: F401 - register all ORM tables
from app.core.database import Base, get_db
from app.core.enums import UserRole
from app.core.redis import get_redis
from app.core.security import create_access_token, get_password_hash
from app.modules.auth import register_auth
from app.modules.auth.dependencies import get_current_user
from app.modules.infrastructure.middlewares.auth import AuthMiddleware
from app.modules.users import delivery_registration as registration
from app.modules.users import register_user
from app.modules.users.models import User
from app.modules.users.schemas import UserResponse

DETAILS = {"full_name": "Test Captain", "email": "Captain@Example.com", "phone": "01000004003", "password": "TestPass123"}
INTERNAL = "/internal/delivery-registration"
BRIDGE_KEY = "test-registration-key-not-a-production-secret"
BRIDGE = {"X-Delivery-Registration-Key": BRIDGE_KEY}


@pytest.fixture
async def signup(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'registration.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        users = [
            User(username="test-admin", role=UserRole.ADMIN, phone="01000004001", hashed_password="test"),
            User(username="test-cashier", role=UserRole.CASHIER, phone="01000004002", hashed_password="test"),
        ]
        session.add_all(users)
        await session.commit()
        identities = {}
        for user in users:
            token = create_access_token({"sub": user.username, "user_id": user.id, "role": user.role.value})
            identities[f"Bearer {token}"] = UserResponse.model_validate(user)
        admin, cashier = [{"Authorization": key} for key in identities]

    sent = []
    async def send(self, **message):
        sent.append(message)

    async def db():
        async with factory() as session:
            try:
                yield session
                if session.in_transaction():
                    await session.commit()
            except Exception:
                await session.rollback()
                raise

    async def actor(authorization: str = Header()):
        return identities[authorization]

    class RateStore:
        def __init__(self):
            self.count = 0

        async def set(self, key, value, *, ex, nx):
            assert ex == 60 and nx
            return True

        def pipeline(self, *, transaction):
            assert transaction
            return self

        def incr(self, _):
            self.count += 1

        def expire(self, _, seconds):
            assert seconds == 3600

        async def execute(self):
            return self.count, True

        async def delete(self, key):
            assert key == "delivery:users:list"

    redis = RateStore()
    monkeypatch.setattr(registration.settings, "EMAIL_ENABLED", True)
    monkeypatch.setattr(registration.settings, "DELIVERY_SERVICE_URL", "https://delivery.test")
    monkeypatch.setattr(registration.settings, "DELIVERY_REGISTRATION_SECRET", SecretStr(BRIDGE_KEY))
    monkeypatch.setattr(registration.EmailSender, "send", send)
    monkeypatch.setattr(registration.order_events_manager, "emit", AsyncMock())
    api = FastAPI()
    api.add_middleware(AuthMiddleware)
    register_user(api)
    register_auth(api)
    api.dependency_overrides.update({get_db: db, get_current_user: actor, get_redis: lambda: redis})
    try:
        async with AsyncClient(transport=ASGITransport(app=api), base_url="http://test") as client:
            yield client, sent, admin, cashier, factory
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_admin_registration_routes_delegate_only_for_admin(signup, monkeypatch):
    client, _, admin, cashier, _ = signup
    bridge = AsyncMock(return_value={"requests": [], "next_offset": None})
    monkeypatch.setattr(registration, "delivery_request", bridge)
    queue = "/admin/delivery-registration"
    assert (await client.get(queue)).status_code == 401
    assert (await client.get(queue, headers=cashier)).status_code == 403
    bridge.assert_not_awaited()
    assert (await client.get(f"{queue}?offset=2&limit=3", headers=admin)).json()["requests"] == []
    bridge.assert_awaited_once_with("GET", "internal/registrations", params={"offset": 2, "limit": 3})
    registration_id = "a" * 64
    decision = f"{queue}/{registration_id}/decision"
    approved = {"outcome": "approved"}
    assert (await client.post(decision, headers=cashier, json=approved)).status_code == 403
    bridge.reset_mock(return_value=True)
    bridge.return_value = {"status": "approved"}
    assert (await client.post(decision, headers=admin, json=approved)).json() == {"status": "approved"}
    bridge.assert_awaited_once_with("POST", f"internal/registrations/{registration_id}/decision",
                                   json={"outcome": "approved", "admin_id": 1})


@pytest.mark.asyncio
async def test_account_provision_requires_service_credentials_and_is_idempotent(signup):
    client, _, admin, _, factory = signup
    payload = {key: DETAILS[key] for key in ("email", "phone", "full_name")}
    payload.update(password_hash=get_password_hash(DETAILS["password"]), registration_id="a" * 64)
    assert (await client.post(f"{INTERNAL}/account", headers=admin, json=payload)).status_code == 403
    auth = {"username": DETAILS["email"], "password": DETAILS["password"]}
    assert (await client.post("/auth/login?role=delivery", json=auth)).status_code == 401
    provisioned = await client.post(f"{INTERNAL}/account", headers=BRIDGE, json=payload)
    assert provisioned.status_code == 200, provisioned.text
    retry = await client.post(f"{INTERNAL}/account", headers=BRIDGE, json=payload)
    assert retry.json() == provisioned.json()
    assert (await client.post(f"{INTERNAL}/account", headers=BRIDGE,
                              json={**payload, "phone": "01000004004"})).status_code == 409
    assert (await client.post(f"{INTERNAL}/account", headers=BRIDGE,
                              json={**payload, "registration_id": "b" * 64})).status_code == 409
    wrong_password = {**auth, "password": "incorrect"}
    assert (await client.post("/auth/login?role=delivery", json=wrong_password)).status_code == 401
    async with factory() as db:
        user = (await db.scalars(select(User).where(User.role == UserRole.DELIVERY))).one()
        assert user.delivery_availability == "offline"

    response = await client.post("/auth/login?role=delivery", json=auth)
    assert response.status_code == 200, response.text
    assert response.json()["role"] == "delivery"
    async with factory() as db:
        user = (await db.scalars(select(User).where(User.role == UserRole.DELIVERY))).one()
        assert user.id == provisioned.json()["user_id"] and user.delivery_registration_id == "a" * 64
        assert user.delivery_availability == "online"


@pytest.mark.asyncio
async def test_email_endpoint_accepts_only_delivery_service_and_does_not_create_account(signup):
    client, sent, _, _, factory = signup
    payload = {"email": DETAILS["email"], "code": "012345"}
    assert (await client.post(f"{INTERNAL}/email", json=payload)).status_code == 403
    assert not sent
    assert (await client.post(f"{INTERNAL}/email", headers=BRIDGE, json=payload)).json() == {"status": "sent"}
    assert sent[0]["to_address"] == "captain@example.com"
    assert "012345" in sent[0]["text_body"]
    async with factory() as db:
        assert not (await db.scalars(select(User).where(User.role == UserRole.DELIVERY))).all()


@pytest.mark.asyncio
async def test_mail_failure_leaves_no_administrator_request(signup, monkeypatch):
    client, _, _, _, factory = signup

    async def unavailable(*_, **__):
        raise OSError("demo SMTP outage")

    monkeypatch.setattr(registration.EmailSender, "send", unavailable)
    response = await client.post(f"{INTERNAL}/email", headers=BRIDGE, json={"email": DETAILS["email"], "code": "012345"})
    assert response.status_code == 503
    assert "request_token" not in response.json()
    async with factory() as db:
        assert not (await db.scalars(select(User).where(User.role == UserRole.DELIVERY))).all()
