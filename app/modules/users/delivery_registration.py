import hashlib
import hmac
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

import httpx
from fastapi import APIRouter, Depends, Header, HTTPException, Query
from pydantic import BaseModel, ConfigDict, EmailStr, Field, StringConstraints
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import get_db
from app.core.email import EmailSender
from app.core.enums import UserRole
from app.core.events import order_events_manager
from app.core.exceptions import AuthenticationServiceUnavailable
from app.core.logging import logger
from app.core.redis import get_redis
from app.modules.infrastructure.delivery import require_delivery_app
from app.modules.infrastructure.dependencies import require_role
from app.modules.users.models import User
from app.modules.users.schemas import UserResponse

router = APIRouter(tags=["Delivery registration"])
Db = Annotated[AsyncSession, Depends(get_db)]
Redis = Annotated[object, Depends(get_redis)]
Admin = Annotated[UserResponse, Depends(require_role(UserRole.ADMIN))]
RegistrationId = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]
Email = Annotated[EmailStr, Field(max_length=200)]
SERVICE_HEADER = "X-Delivery-Registration-Key"


class RegistrationEmail(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: Email
    code: Annotated[str, StringConstraints(pattern=r"^[0-9]{6}$")]


class CaptainAccount(BaseModel):
    model_config = ConfigDict(extra="forbid")
    registration_id: RegistrationId
    email: Email
    full_name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=200)]
    phone: Annotated[str, StringConstraints(pattern=r"^01[0125][0-9]{8}$")]
    password_hash: Annotated[str, StringConstraints(pattern=r"^\$2[aby]\$12\$[./A-Za-z0-9]{53}$")]


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    outcome: Literal["approved", "rejected"]


class RegistrationEmailResponse(BaseModel):
    status: str


class ProvisionAccountResponse(BaseModel):
    user_id: int


class DeliveryProxyResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    items: list[dict[str, Any]] | None = None
    next_offset: int | None = None


def service_key() -> str:
    key = settings.DELIVERY_REGISTRATION_SECRET
    value = key.get_secret_value() if key else ""
    if len(value) < 32:
        raise AuthenticationServiceUnavailable()
    return value


def authorize_delivery(x_delivery_registration_key: Annotated[str, Header(alias=SERVICE_HEADER)] = "") -> None:
    require_delivery_app()
    if not hmac.compare_digest(x_delivery_registration_key.encode(), service_key().encode()):
        raise HTTPException(403, "Delivery service authentication failed")


async def rate_limit(redis, email: str) -> None:
    if redis is None or not settings.EMAIL_ENABLED:
        raise AuthenticationServiceUnavailable()
    try:
        digest = hashlib.sha256(email.encode()).hexdigest()
        allowed = await redis.set(f"delivery-registration:email:{digest}", "1", ex=60, nx=True)
        if not allowed:
            raise HTTPException(429, "انتظر دقيقة قبل طلب كود جديد")
        key = f"delivery-registration:hour:{int(datetime.now(UTC).timestamp()) // 3600}"
        pipe = redis.pipeline(transaction=True)
        pipe.incr(key)
        pipe.expire(key, 3600)
        count, _ = await pipe.execute()
        if count > 60:
            raise HTTPException(429, "تم الوصول للحد المؤقت لرسائل التسجيل")
    except HTTPException:
        raise
    except Exception as exc:
        raise AuthenticationServiceUnavailable() from exc


@router.post("/internal/delivery-registration/email", response_model=RegistrationEmailResponse, dependencies=[Depends(authorize_delivery)], include_in_schema=False)
async def send_code(data: RegistrationEmail, redis: Redis):
    email = data.email.lower()
    await rate_limit(redis, email)
    try:
        await EmailSender().send(
            to_address=email, subject="كود تسجيل كابتن توب شيف",
            text_body=f"كود تأكيد البريد هو {data.code}. صالح لمدة 10 دقايق. ما تشاركوش مع أي حد.",
        )
    except Exception as exc:
        logger.warning("Captain registration email failed: %s", type(exc).__name__)
        raise AuthenticationServiceUnavailable() from exc
    return {"status": "sent"}


@router.post("/internal/delivery-registration/account", response_model=ProvisionAccountResponse, dependencies=[Depends(authorize_delivery)], include_in_schema=False)
async def provision_account(data: CaptainAccount, db: Db):
    user = User(
        username=data.email.lower(), full_name=data.full_name, phone=data.phone, role=UserRole.DELIVERY,
        hashed_password=data.password_hash, delivery_registration_id=data.registration_id,
    )
    db.add(user)
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        existing = (await db.execute(select(User.id, User.username, User.phone).where(
            User.delivery_registration_id == data.registration_id,
        ))).one_or_none()
        if existing is None:
            raise HTTPException(409, "الإيميل أو رقم الهاتف مربوط بحساب موجود") from exc
        if existing.username != data.email.lower() or existing.phone != data.phone:
            raise HTTPException(409, "بيانات الحساب مختلفة عن طلب التسجيل الأصلي") from exc
        return {"user_id": existing.id}
    await order_events_manager.emit({
        "type": "USER_UPDATED", "data": UserResponse.model_validate(user).model_dump(mode="json"),
    })
    return {"user_id": user.id}


async def delivery_request(method: str, path: str, **kwargs):
    require_delivery_app()
    url = httpx.URL((settings.DELIVERY_SERVICE_URL or "").strip())
    local_http = url.scheme == "http" and url.host in {"localhost", "127.0.0.1", "::1"}
    if (not url.host or (url.scheme != "https" and not local_http) or url.userinfo or url.query or url.fragment):
        raise AuthenticationServiceUnavailable()
    try:
        async with httpx.AsyncClient(base_url=str(url).rstrip("/") + "/", timeout=20) as client:
            response = await client.request(method, path, headers={SERVICE_HEADER: service_key()}, **kwargs)
    except httpx.RequestError as exc:
        raise HTTPException(502, "تعذّر الاتصال بتطبيق الدليفري") from exc
    try:
        result = response.json()
    except ValueError as exc:
        raise HTTPException(502, "استجابة تطبيق الدليفري غير صالحة") from exc
    if not isinstance(result, dict):
        raise HTTPException(502, "استجابة تطبيق الدليفري غير صالحة")
    if response.is_success:
        return result
    if response.status_code in {404, 409, 422}:
        detail = result.get("detail")
        raise HTTPException(response.status_code, detail if isinstance(detail, str) else "تعذّر إكمال الطلب")
    raise HTTPException(502, "تعذّر إكمال الطلب مع تطبيق الدليفري")


@router.get("/admin/delivery-registration", response_model=DeliveryProxyResponse, response_model_exclude_unset=True)
async def pending_registrations(
    actor: Admin, db: Db, offset: Annotated[int, Query(ge=0)] = 0, limit: Annotated[int, Query(ge=1, le=100)] = 25,
):
    await db.close()
    return await delivery_request("GET", "internal/registrations", params={"offset": offset, "limit": limit})


@router.post("/admin/delivery-registration/{registration_id}/decision", response_model=DeliveryProxyResponse, response_model_exclude_unset=True)
async def decide(registration_id: RegistrationId, data: Decision, actor: Admin, db: Db):
    admin_id = actor.id
    # Auth may have opened a database transaction, while delivery calls back to provision the account.
    await db.close()
    return await delivery_request("POST", f"internal/registrations/{registration_id}/decision", json={
        "outcome": data.outcome, "admin_id": admin_id,
    })
