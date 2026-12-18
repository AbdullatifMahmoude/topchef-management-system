import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.database import get_db
from app.core.enums import UserRole
from app.core.events import (
    OrderEventsManager,
    order_events_manager,
    queue_delivery_order_change,
)
from app.core.security import create_access_token
from app.main import app
from app.modules.orders.router import (
    authorize_websocket_token,
    router,
    websocket_protocol_token,
)


def token_for(role: UserRole, user_id: int = 1) -> str:
    return create_access_token({"sub": "tester", "user_id": user_id, "role": role.value})


def test_websocket_rejects_missing_invalid_and_unknown_channel():
    assert authorize_websocket_token(None, "admin") is None
    assert authorize_websocket_token("invalid", "admin") is None
    assert authorize_websocket_token(token_for(UserRole.ADMIN), "private") is None


def test_admin_channel_only_accepts_admin():
    assert authorize_websocket_token(token_for(UserRole.ADMIN), "admin") is not None
    assert authorize_websocket_token(token_for(UserRole.CASHIER), "admin") is None
    assert authorize_websocket_token(token_for(UserRole.DELIVERY), "admin") is None


def test_cashier_channel_accepts_cashier_and_admin_only():
    assert authorize_websocket_token(token_for(UserRole.ADMIN), "cashier") is not None
    assert authorize_websocket_token(token_for(UserRole.CASHIER), "cashier") is not None
    assert authorize_websocket_token(token_for(UserRole.DELIVERY), "cashier") is None


def test_delivery_channel_cannot_select_another_captains_room():
    assert authorize_websocket_token(token_for(UserRole.DELIVERY, 42), "delivery")["user_id"] == 42
    assert authorize_websocket_token(token_for(UserRole.DELIVERY, 42), "delivery:99") is None
    assert authorize_websocket_token(token_for(UserRole.CASHIER), "delivery") is None


def test_delivery_websocket_receives_updates_only_for_authenticated_captain(monkeypatch):
    isolated_app = FastAPI()
    isolated_app.include_router(router)
    isolated_app.dependency_overrides[get_db] = lambda: SimpleNamespace(rollback=AsyncMock())

    async def find_active_captain(_, user_id):
        return SimpleNamespace(id=user_id, is_active=True, role=UserRole.DELIVERY)

    async def not_revoked(_, _token):
        return False

    monkeypatch.setattr("app.modules.orders.router.TokenBlacklist.is_revoked", not_revoked)
    monkeypatch.setattr("app.modules.orders.router.AuthRepository.get_user_by_id", find_active_captain)
    with (
        TestClient(isolated_app) as client,
        client.websocket_connect("/orders/ws/delivery", subprotocols=["access_token", token_for(UserRole.DELIVERY, 42)])
        as assigned,
        client.websocket_connect("/orders/ws/delivery", subprotocols=["access_token", token_for(UserRole.DELIVERY, 99)])
        as other,
    ):
        assert assigned.receive_json() == other.receive_json() == {"type": "CONNECTION_READY"}
        client.portal.call(order_events_manager.broadcast, {"type": "orders_changed"}, "delivery:42")
        assert assigned.receive_json() == {"type": "orders_changed"}
        other.send_json({"type": "HEARTBEAT"})
        assert other.receive_json() == {"type": "HEARTBEAT_ACK"}


def test_websocket_token_requires_user_id():
    token = create_access_token({"sub": "tester", "role": UserRole.ADMIN.value})
    assert authorize_websocket_token(token, "admin") is None


def test_websocket_token_is_read_from_protocol_header_not_url():
    token = token_for(UserRole.ADMIN)
    assert websocket_protocol_token(f"access_token, {token}") == token
    assert websocket_protocol_token(token) is None


def test_event_manager_does_not_accept_twice_after_authenticated_handshake():
    class FakeWebSocket:
        accepted = 0

        async def accept(self):
            self.accepted += 1

    async def scenario():
        manager = OrderEventsManager()
        websocket = FakeWebSocket()
        await manager.connect(websocket, "admin", already_accepted=True)
        assert websocket.accepted == 0
        await manager.disconnect(websocket, "admin")

    asyncio.run(scenario())


def test_public_online_channel_connects_without_authentication():
    with TestClient(app).websocket_connect("/orders/ws/online") as websocket:
        websocket.send_json({"type": "HEARTBEAT"})
        assert websocket.receive_json() == {"type": "HEARTBEAT_ACK"}


def test_public_channel_only_receives_sanitized_commerce_events():
    class FakeWebSocket:
        def __init__(self):
            self.messages = []

        async def send_text(self, payload):
            self.messages.append(json.loads(payload))

    async def scenario():
        manager = OrderEventsManager()
        websocket = FakeWebSocket()
        manager.active_connections["online"] = [websocket]

        await manager.broadcast(
            {"type": "PRODUCT_UPDATED", "data": {"internal": "secret"}},
            "online",
        )
        await manager.broadcast(
            {"type": "NEW_ORDER", "data": {"customer_phone": "01000000000"}},
            "online",
        )

        assert websocket.messages == [{"type": "PRODUCT_UPDATED"}]

    asyncio.run(scenario())


@pytest.mark.asyncio
@pytest.mark.parametrize("commit_succeeds", [True, False])
async def test_captain_invalidation_waits_for_successful_commit(monkeypatch, commit_succeeds):
    actions = []

    class Session:
        def __init__(self):
            self.info = {}

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            pass

        def in_transaction(self):
            return True

        async def commit(self):
            actions.append("commit")
            if not commit_succeeds:
                raise ValueError("commit failed")

        async def rollback(self):
            actions.append("rollback")

        async def close(self):
            pass

    async def emit(message, channel):
        actions.append((message, channel))

    monkeypatch.setattr("app.core.database.AsyncSessionLocal", Session)
    monkeypatch.setattr(order_events_manager, "emit", emit)
    dependency = get_db()
    session = await anext(dependency)
    queue_delivery_order_change(session, 42, None, 42)
    assert actions == []

    if commit_succeeds:
        with pytest.raises(StopAsyncIteration):
            await anext(dependency)
        assert actions == ["commit", ({"type": "orders_changed"}, "delivery:42")]
    else:
        with pytest.raises(ValueError, match="commit failed"):
            await anext(dependency)
        assert actions == ["commit", "rollback"]


def test_delivery_socket_gets_only_its_order_invalidation_without_customer_data():
    class FakeWebSocket:
        def __init__(self):
            self.messages = []

        async def send_text(self, payload):
            self.messages.append(json.loads(payload))

    async def scenario():
        manager = OrderEventsManager()
        assigned, other, cashier = FakeWebSocket(), FakeWebSocket(), FakeWebSocket()
        manager.active_connections = {"delivery:42": [assigned], "delivery:99": [other], "cashier": [cashier]}
        private_event = {"type": "ORDER_UPDATED", "data": {"customer_address": "private address"}}
        await manager.broadcast_all(private_event)
        await manager.broadcast(private_event, "delivery:42")
        await manager.broadcast({**private_event, "type": "orders_changed"}, "delivery:42")
        assert assigned.messages == [{"type": "orders_changed"}]
        assert other.messages == []
        assert cashier.messages == [private_event]

    asyncio.run(scenario())
