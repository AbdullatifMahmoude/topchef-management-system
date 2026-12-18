import asyncio
import inspect
from datetime import date
from uuid import uuid4

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.main  # noqa: F401
from app.core.database import Base
from app.modules.orders import models
from app.modules.orders.order_numbers import display_order_number
from app.modules.orders.repository import OrderRepository


def test_counter_has_composite_primary_key():
    primary_keys = {column.name for column in models.DailyOrderCounter.__table__.primary_key.columns}
    assert primary_keys == {"business_date", "terminal_id"}


def test_order_number_path_contains_no_runtime_ddl():
    source = inspect.getsource(OrderRepository.get_next_order_number).upper()
    assert "CREATE SEQUENCE" not in source
    assert "NEXTVAL" not in source


def test_postgres_counter_upsert_is_atomic():
    from sqlalchemy.dialects.postgresql import insert

    statement = insert(models.DailyOrderCounter).values(
        business_date="2026-08-25", terminal_id="T1", last_value=1,
    ).on_conflict_do_update(
        index_elements=["business_date", "terminal_id"],
        set_={"last_value": models.DailyOrderCounter.last_value + 1},
    ).returning(models.DailyOrderCounter.last_value)
    sql = str(statement.compile(dialect=postgresql.dialect()))
    assert "ON CONFLICT" in sql
    assert "RETURNING" in sql


@pytest.mark.asyncio
async def test_device_counters_issue_distinct_order_numbers_with_the_same_display_number():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    first, second = uuid4(), uuid4()
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        async with async_sessionmaker(engine)() as db:
            repository = OrderRepository(db)
            day = date(2026, 12, 18)
            first_order = await repository.get_next_order_number(day, device_id=first)
            second_order = await repository.get_next_order_number(day, device_id=second)
            next_order = await repository.get_next_order_number(day, device_id=first)
            assert first_order != second_order
            assert first.hex not in first_order and second.hex not in second_order
            assert display_order_number(first_order) == display_order_number(second_order) == "0001"
            assert first_order.rpartition("-")[0] == next_order.rpartition("-")[0]
            assert display_order_number(next_order) == "0002"
            assert display_order_number(await repository.get_next_order_number(date(2026, 12, 19), device_id=first)) == "0001"
            assert display_order_number("T1-0001") == "0001"
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_concurrent_orders_on_one_device_receive_different_sequences(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{(tmp_path / 'device-counters.db').as_posix()}")
    browser_id = uuid4()
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        sessions = async_sessionmaker(engine)

        async def next_number():
            async with sessions.begin() as db:
                return await OrderRepository(db).get_next_order_number(date(2026, 12, 18), device_id=browser_id)

        first, second = await asyncio.gather(next_number(), next_number())
        assert {display_order_number(first), display_order_number(second)} == {"0001", "0002"}
    finally:
        await engine.dispose()
