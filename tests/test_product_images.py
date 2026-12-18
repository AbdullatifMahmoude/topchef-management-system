from io import BytesIO
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI, Header, HTTPException
from httpx import ASGITransport, AsyncClient
from PIL import Image
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.main  # noqa: F401  - register related tables
from app.core.database import Base, get_db
from app.core.enums import ProductType, UserRole
from app.core.redis import get_redis
from app.modules.auth.dependencies import get_current_user, get_optional_user
from app.modules.infrastructure.middlewares.error_handler import register_error_handlers
from app.modules.menu import images, register_menu
from app.modules.menu.models import Category, Product, Variant
from app.modules.users.schemas import UserResponse


@pytest.mark.asyncio
async def test_admin_image_upload_replaces_public_menu_image_after_commit(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'menu.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory.begin() as db:
        product = Product(category=Category(cat_name="Mains"), product_name="Grilled Chicken",
                          product_type=ProductType.SIMPLE, variants=[Variant(name="Single", price=90)])
        db.add(product)
        await db.flush()
        product_id = product.id

    async def database():
        async with factory() as db:
            yield db

    async def actor(x_actor: str | None = Header(default=None)):
        if x_actor is None:
            raise HTTPException(401, "Sign in")
        role = UserRole.ADMIN if x_actor == "admin" else UserRole.CASHIER
        return UserResponse(id=1, username=x_actor, role=role, phone="01000000001", is_active=True)

    cache = AsyncMock()
    cached = {}

    async def set_cache(key, _ttl, value):
        cached[key] = value

    async def delete_cache(key):
        cached.pop(key, None)

    cache.get.side_effect = cached.get
    cache.setex.side_effect = set_cache
    cache.delete.side_effect = delete_cache
    api = FastAPI()
    register_menu(api)
    register_error_handlers(api)
    api.dependency_overrides.update({get_db: database, get_current_user: actor, get_optional_user: lambda: None,
                                     get_redis: lambda: cache})
    uploaded = []
    removed = []
    events = AsyncMock()

    def upload(id, contents, _options):
        with Image.open(images.normalize_image(contents)) as decoded:
            assert decoded.format == "WEBP"
        name = f"top-chef/menu/{id}/{len(uploaded) + 1}"
        asset = images.ProductImage(f"https://res.cloudinary.com/test/image/upload/{name}.webp", name)
        uploaded.append(asset)
        return asset

    monkeypatch.setattr(images, "credentials", lambda: {"cloud_name": "test"})
    monkeypatch.setattr(images, "upload_image", upload)
    monkeypatch.setattr(images, "remove_image", lambda _id, ref, _options: removed.append(ref))
    monkeypatch.setattr("app.core.events.order_events_manager.emit", events)
    original = BytesIO()
    Image.new("RGB", (32, 32), "blue").save(original, "PNG")
    headers = {"Content-Type": "image/png", "X-Actor": "admin"}
    path = f"/menu/products/{product_id}/image"
    try:
        async with AsyncClient(transport=ASGITransport(app=api), base_url="http://test") as client:
            assert (await client.get("/menu/products")).json()[0]["image_url"] is None
            assert (await client.put(path, content=original.getvalue(), headers={"Content-Type": "image/png"})).status_code == 401
            assert (await client.put(path, content=original.getvalue(), headers={**headers, "X-Actor": "cashier"})).status_code == 403
            assert (await client.put(path, content=b"not an image", headers=headers)).status_code == 422
            assert (await client.put(path, content=b"test", headers={**headers, "Content-Type": "image/svg+xml"})).status_code == 415
            assert not uploaded
            for previous in (None, 0):
                response = await client.put(path, content=original.getvalue(), headers=headers)
                assert response.status_code == 200, response.text
                assert response.json()["image_url"] == uploaded[-1].url
                assert "image_public_id" not in response.json()
                public = (await client.get("/menu/products")).json()[0]
                assert public["image_url"] == uploaded[-1].url
                assert public["variants"][0]["name"] == "Single"
                assert removed == ([] if previous is None else [uploaded[previous].public_id])

            def provider_unavailable(*_):
                raise HTTPException(502, "Cloudinary unavailable")

            monkeypatch.setattr(images, "upload_image", provider_unavailable)
            assert (await client.put(path, content=original.getvalue(), headers=headers)).status_code == 502
            assert (await client.get("/menu/products")).json()[0]["image_url"] == uploaded[-1].url
            monkeypatch.setattr(images, "MAX_IMAGE_BYTES", 3)
            assert (await client.put(path, content=b"1234", headers=headers)).status_code == 413
        assert events.await_count == 2
    finally:
        await engine.dispose()
