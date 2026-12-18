from types import SimpleNamespace

import pytest
from fastapi import Response
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.main  # noqa: F401
from app.core.database import Base
from app.core.exceptions import AuthenticationError
from app.modules.customer import account_router
from app.modules.customer.account_schemas import CustomerProfileUpdate
from app.modules.customer.account_security import (
    create_device_session,
    decode_customer_access,
    inspect_device_session,
)
from app.modules.customer.models import Customer


class FakeDb:
    def __init__(self):
        self.committed = False

    async def commit(self):
        self.committed = True


@pytest.mark.asyncio
async def test_customer_devices_with_the_same_name_are_revoked_independently():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        async with async_sessionmaker(engine, expire_on_commit=False)() as db:
            customer = Customer(name="عميل", phone_number="01000000013")
            db.add(customer)
            await db.flush()
            first_access, first_refresh, first = await create_device_session(db, customer.id, "Chrome")
            second_access, second_refresh, second = await create_device_session(db, customer.id, "Chrome")
            await db.commit()

            actor = decode_customer_access(first_access)
            devices = await account_router.list_my_devices(actor, db)
            assert first.id != second.id
            assert {item.id: item.current for item in devices} == {first.id: True, second.id: False}
            response = Response()
            await account_router.revoke_my_device(second.id, response, actor, db)
            assert "set-cookie" not in response.headers
            assert (await inspect_device_session(db, first_refresh))[1].id == first.id
            first_credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials=first_access)
            assert (await account_router.current_customer_payload(first_credentials, db))["device_id"] == first.id
            second_credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials=second_access)
            with pytest.raises(AuthenticationError):
                await account_router.current_customer_payload(second_credentials, db)
            with pytest.raises(AuthenticationError):
                await inspect_device_session(db, second_refresh)
    finally:
        await engine.dispose()

@pytest.mark.asyncio
async def test_customer_session_returns_basic_profile_in_one_request(monkeypatch):
    async def inspect(_db, raw_refresh):
        assert raw_refresh == "valid-refresh"
        return "access-token", SimpleNamespace(customer_id=17)

    async def get_basic(_self, customer_id):
        assert customer_id == 17
        return SimpleNamespace(
            id=17,
            name="عميل",
            phone_number="01000000001",
            email="customer@example.com",
        )

    monkeypatch.setattr(account_router, "inspect_device_session", inspect)
    monkeypatch.setattr(account_router.CustomerRepository, "get_basic_by_id", get_basic)
    db = FakeDb()
    response = Response()

    result = await account_router.customer_session(response, db, "valid-refresh")

    assert result.authenticated is True
    assert result.access_token == "access-token"
    assert result.customer.name == "عميل"
    assert db.committed is False
    assert "set-cookie" not in response.headers


@pytest.mark.asyncio
async def test_customer_session_is_quiet_for_guests():
    result = await account_router.customer_session(Response(), FakeDb(), None)

    assert result.authenticated is False
    assert result.access_token is None


@pytest.mark.asyncio
async def test_customer_session_clears_invalid_refresh_cookie(monkeypatch):
    async def inspect(_db, _raw_refresh):
        raise AuthenticationError("انتهت جلسة الجهاز")

    monkeypatch.setattr(account_router, "inspect_device_session", inspect)
    db = FakeDb()
    response = Response()

    result = await account_router.customer_session(response, db, "invalid-refresh")

    assert result.authenticated is False
    assert "topchef_customer_refresh=" in response.headers["set-cookie"]


@pytest.mark.asyncio
async def test_basic_profile_update_changes_only_name(monkeypatch):
    customer = SimpleNamespace(
        id=17,
        name="الاسم القديم",
        phone_number="01000000001",
        email="customer@example.com",
    )

    async def get_basic(_self, customer_id):
        assert customer_id == 17
        return customer

    class FakeRedis:
        def __init__(self):
            self.deleted = []

        async def delete(self, key):
            self.deleted.append(key)

    monkeypatch.setattr(account_router.CustomerRepository, "get_basic_by_id", get_basic)
    db = FakeDb()
    redis = FakeRedis()

    result = await account_router.update_customer_basic_profile(
        CustomerProfileUpdate(name="الاسم الجديد"),
        {"customer_id": 17},
        db,
        redis,
    )

    assert result.name == "الاسم الجديد"
    assert result.phone_number == "01000000001"
    assert db.committed is True
    assert redis.deleted == ["customer_profile:17"]
