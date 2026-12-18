import json
from datetime import UTC, datetime

from fastapi import APIRouter, Cookie, Depends, Request, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import desc, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.config import settings
from app.core.database import get_db
from app.core.exceptions import (
    AccountAlreadyActiveError,
    AuthenticationError,
    AuthorizationError,
    NotFoundError,
    RateLimitError,
    ValidationError,
)
from app.core.rate_limit import (
    check_login_lockout,
    clear_login_failures,
    enforce_rate_limit,
    extract_client_ip,
    record_login_failure,
)
from app.core.redis import get_redis
from app.core.security import get_password_hash, verify_password
from app.modules.customer import models
from app.modules.customer.account_schemas import (
    CustomerAccountAvailability,
    CustomerBasicProfile,
    CustomerChallengeRequest,
    CustomerChallengeResponse,
    CustomerChallengeStatus,
    CustomerChallengeVerifyRequest,
    CustomerCompleteRequest,
    CustomerDeviceResponse,
    CustomerLoginRequest,
    CustomerMessageResponse,
    CustomerNotificationResponse,
    CustomerNotificationsReadResponse,
    CustomerNotificationsResponse,
    CustomerOrdersResponse,
    CustomerPointsResponse,
    CustomerProfile,
    CustomerProfileUpdate,
    CustomerRedemptionOption,
    CustomerSessionResponse,
    CustomerTokenResponse,
)
from app.modules.customer.account_security import (
    COOKIE_NAME,
    DEVICE_DAYS,
    create_device_session,
    decode_customer_access,
    inspect_device_session,
    rotate_device_session,
)
from app.modules.customer.email_verification import (
    consume_email_challenge,
    create_email_challenge,
    normalize_email,
    verify_email_challenge,
)
from app.modules.customer.loyalty import customer_points_balance
from app.modules.customer.phone import normalize_egyptian_phone
from app.modules.customer.repository import CustomerRepository
from app.modules.customer.schemas import CustomerAddressCreate, CustomerAddressResponse
from app.modules.menu.models import Product
from app.modules.offer.models import OfferUsage
from app.modules.orders.models import Order, OrderItem
from app.modules.settings.service import SettingsService

router = APIRouter(prefix="/customer-auth", tags=["Customer Account"])
bearer = HTTPBearer(auto_error=False)


def _set_refresh_cookie(response: Response, value: str) -> None:
    response.set_cookie(COOKIE_NAME, value, max_age=DEVICE_DAYS * 86400, httponly=True,
                        secure=True, samesite="none", path="/customer-auth")


def _verify_cookie_origin(request: Request | None) -> None:
    if request is None:
        return
    origin = request.headers.get("origin")
    if not origin:
        return
    normalized_origin = origin.strip().rstrip("/")
    self_origin = f"{request.url.scheme}://{request.url.netloc}".rstrip("/")
    allowed_origins = set(settings.cors_origins) | {self_origin}
    if normalized_origin not in allowed_origins:
        raise AuthorizationError("مصدر الطلب غير مصرح به")


async def current_customer_payload(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: AsyncSession = Depends(get_db),
) -> dict:
    if not credentials:
        raise AuthenticationError("يجب تسجيل الدخول")
    payload = decode_customer_access(credentials.credentials)
    device_id = await db.scalar(select(models.CustomerDevice.id).where(
        models.CustomerDevice.id == payload.get("device_id"),
        models.CustomerDevice.customer_id == payload["customer_id"],
        models.CustomerDevice.revoked_at.is_(None),
        models.CustomerDevice.expires_at > datetime.now(UTC).replace(tzinfo=None),
    ))
    if device_id is None:
        raise AuthenticationError("انتهت جلسة الجهاز")
    return payload


@router.get("/availability", response_model=CustomerAccountAvailability)
async def availability(redis=Depends(get_redis)):
    return CustomerAccountAvailability(available=bool(redis and settings.EMAIL_ENABLED))


@router.post("/challenges", response_model=CustomerChallengeResponse)
async def begin_challenge(
    data: CustomerChallengeRequest,
    db: AsyncSession = Depends(get_db),
    redis=Depends(get_redis),
    request: Request = None,
):
    await enforce_rate_limit(
        redis,
        bucket="customer_challenge_ip",
        key=extract_client_ip(request),
        max_requests=10,
        window_seconds=600,
    )
    repo = CustomerRepository(db)
    email = normalize_email(data.email)
    phone = normalize_egyptian_phone(data.phone) if data.phone else None
    if data.purpose == "activate":
        customer = await repo.get_by_phone(phone)
        email_owner = await repo.get_by_email(email)
        if customer and customer.pin_hash:
            raise AccountAlreadyActiveError()
        if email_owner and (not customer or email_owner.id != customer.id):
            raise ValidationError("البريد الإلكتروني مستخدم بالفعل")
        send_email = True
    else:
        customer = await repo.get_by_email(email)
        send_email = bool(customer and customer.pin_hash)
    return await create_email_challenge(
        redis, email=email, phone=phone, actor_type="customer",
        actor_id=customer.id if customer else None, purpose=data.purpose,
        send_email=send_email,
    )


@router.post("/challenges/{challenge_id}/verify", response_model=CustomerChallengeStatus)
async def verify_challenge(
    challenge_id: str,
    data: CustomerChallengeVerifyRequest,
    redis=Depends(get_redis),
    request: Request = None,
):
    await enforce_rate_limit(
        redis,
        bucket="customer_verify_ip",
        key=extract_client_ip(request),
        max_requests=20,
        window_seconds=600,
    )
    return CustomerChallengeStatus(
        verified=await verify_email_challenge(redis, challenge_id, data.code)
    )


@router.post("/login", response_model=CustomerTokenResponse)
async def login_customer(
    data: CustomerLoginRequest,
    response: Response,
    db: AsyncSession = Depends(get_db),
    redis=Depends(get_redis),
    request: Request = None,
):
    await enforce_rate_limit(
        redis,
        bucket="customer_login_ip",
        key=extract_client_ip(request),
        max_requests=20,
        window_seconds=300,
    )
    repo = CustomerRepository(db)
    identifier = data.identifier.strip()
    is_email = "@" in identifier
    normalized_id = (
        normalize_email(identifier)
        if is_email
        else (normalize_egyptian_phone(identifier) or identifier.lower())
    )
    lockout_key = f"customer_login:{normalized_id}"
    remaining = await check_login_lockout(redis, lockout_key)
    if remaining > 0:
        raise RateLimitError(
            f"تم قفل الحساب مؤقتاً بسبب محاولات دخول متكررة. حاول بعد {remaining} ثانية."
        )
    customer = (
        await repo.get_by_email(normalized_id)
        if is_email
        else await repo.get_by_phone(normalized_id)
    )
    if not customer or not customer.pin_hash or not verify_password(data.pin, customer.pin_hash):
        await record_login_failure(redis, lockout_key)
        raise AuthenticationError("رقم الهاتف أو البريد أو PIN غير صحيح")
    await clear_login_failures(redis, lockout_key)
    access, refresh, _device = await create_device_session(db, customer.id, data.device_name)
    await db.commit()
    _set_refresh_cookie(response, refresh)
    return CustomerTokenResponse(access_token=access, customer_id=customer.id)


@router.post("/complete", response_model=CustomerTokenResponse)
async def complete_customer_auth(data: CustomerCompleteRequest, response: Response,
                                 db: AsyncSession = Depends(get_db), redis=Depends(get_redis)):
    email = normalize_email(data.email)
    phone = normalize_egyptian_phone(data.phone) if data.phone else None
    repo = CustomerRepository(db)
    record = await consume_email_challenge(
        redis, data.challenge_id, actor_type="customer", purpose=data.purpose
    )
    if record.get("email") != email:
        raise AuthenticationError("البريد الإلكتروني لا يطابق التحقق")
    if data.purpose == "activate":
        if record.get("phone") != phone:
            raise AuthenticationError("رقم الهاتف لا يطابق التحقق")
        customer = await repo.get_by_phone(phone)
        if not customer:
            if not data.name:
                raise ValidationError("الاسم مطلوب لإنشاء الحساب")
            customer = models.Customer(name=data.name.strip(), phone_number=phone)
            db.add(customer)
            await db.flush()
        elif record.get("actor_id") != customer.id or customer.pin_hash:
            raise AccountAlreadyActiveError()
        email_owner = await repo.get_by_email(email)
        if email_owner and email_owner.id != customer.id:
            raise ValidationError("البريد الإلكتروني مستخدم بالفعل")
        customer.email = email
        customer.pin_hash = get_password_hash(data.pin)
        customer.account_activated_at = datetime.now(UTC).replace(tzinfo=None)
        if data.name:
            customer.name = data.name.strip()
    else:
        customer = await repo.get_by_email(email)
        if not customer or not customer.pin_hash or record.get("actor_id") != customer.id:
            raise AuthenticationError("تعذر تأكيد الحساب")
        customer.pin_hash = get_password_hash(data.pin)
    access, refresh, _device = await create_device_session(db, customer.id, data.device_name)
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise ValidationError("البريد الإلكتروني أو رقم الهاتف مستخدم بالفعل") from exc
    if redis:
        await redis.delete(f"customer_profile:{customer.id}")
        await redis.delete(f"customer_at_phone:{customer.phone_number}")
    _set_refresh_cookie(response, refresh)
    return CustomerTokenResponse(access_token=access, customer_id=customer.id)


@router.post("/refresh", response_model=CustomerTokenResponse)
async def refresh_customer_session(
    response: Response,
    db: AsyncSession = Depends(get_db),
    topchef_customer_refresh: str | None = Cookie(default=None),
    request: Request = None,
):
    _verify_cookie_origin(request)
    if not topchef_customer_refresh:
        raise AuthenticationError("انتهت جلسة الجهاز")
    access, refresh, device = await rotate_device_session(db, topchef_customer_refresh)
    await db.commit()
    _set_refresh_cookie(response, refresh)
    return CustomerTokenResponse(access_token=access, customer_id=device.customer_id)


@router.post("/session", response_model=CustomerSessionResponse)
async def customer_session(
    response: Response,
    db: AsyncSession = Depends(get_db),
    topchef_customer_refresh: str | None = Cookie(default=None),
    request: Request = None,
):
    _verify_cookie_origin(request)
    if not topchef_customer_refresh:
        return CustomerSessionResponse(authenticated=False)
    try:
        access, device = await inspect_device_session(db, topchef_customer_refresh)
        customer = await CustomerRepository(db).get_basic_by_id(device.customer_id)
        if not customer:
            response.delete_cookie(COOKIE_NAME, path="/customer-auth", secure=True, samesite="none")
            return CustomerSessionResponse(authenticated=False)
    except AuthenticationError:
        response.delete_cookie(COOKIE_NAME, path="/customer-auth", secure=True, samesite="none")
        return CustomerSessionResponse(authenticated=False)
    return CustomerSessionResponse(
        authenticated=True,
        access_token=access,
        customer=CustomerBasicProfile(
            id=customer.id,
            name=customer.name,
            phone_number=customer.phone_number,
            email=customer.email,
        ),
    )


@router.post("/logout", response_model=CustomerMessageResponse)
async def customer_logout(
    response: Response,
    payload=Depends(current_customer_payload),
    db: AsyncSession = Depends(get_db),
    request: Request = None,
):
    _verify_cookie_origin(request)
    device = await db.get(models.CustomerDevice, payload["device_id"])
    if device:
        device.revoked_at = datetime.now(UTC).replace(tzinfo=None)
        await db.commit()
    response.delete_cookie(COOKIE_NAME, path="/customer-auth", secure=True, samesite="none")
    return {"message": "تم تسجيل الخروج"}


async def _profile(customer_id: int, db, redis):
    key = f"customer_profile:{customer_id}"
    if redis:
        cached = await redis.get(key)
        if cached:
            return json.loads(cached)
    customer = await CustomerRepository(db).get_by_id(customer_id)
    if not customer:
        raise AuthenticationError("الحساب غير متاح")
    data = CustomerProfile(id=customer.id, name=customer.name, phone_number=customer.phone_number,
                           email=customer.email,
                           addresses=customer.addresses).model_dump(mode="json")
    if redis:
        await redis.setex(key, 300, json.dumps(data, ensure_ascii=False))
    return data


@router.get("/me", response_model=CustomerProfile)
async def customer_me(payload=Depends(current_customer_payload), db: AsyncSession = Depends(get_db), redis=Depends(get_redis)):
    return await _profile(payload["customer_id"], db, redis)


@router.get("/me/basic", response_model=CustomerBasicProfile)
async def customer_basic_profile(payload=Depends(current_customer_payload), db: AsyncSession = Depends(get_db)):
    customer = await CustomerRepository(db).get_basic_by_id(payload["customer_id"])
    if not customer:
        raise AuthenticationError("الحساب غير متاح")
    return CustomerBasicProfile(
        id=customer.id,
        name=customer.name,
        phone_number=customer.phone_number,
        email=customer.email,
    )


@router.patch("/me/basic", response_model=CustomerBasicProfile)
async def update_customer_basic_profile(data: CustomerProfileUpdate, payload=Depends(current_customer_payload),
                                        db: AsyncSession = Depends(get_db), redis=Depends(get_redis)):
    customer = await CustomerRepository(db).get_basic_by_id(payload["customer_id"])
    if not customer:
        raise AuthenticationError("الحساب غير متاح")
    customer.name = data.name.strip()
    await db.commit()
    if redis:
        await redis.delete(f"customer_profile:{customer.id}")
    return CustomerBasicProfile(
        id=customer.id,
        name=customer.name,
        phone_number=customer.phone_number,
        email=customer.email,
    )


@router.get("/me/notifications", response_model=CustomerNotificationsResponse)
async def customer_notifications(payload=Depends(current_customer_payload), db: AsyncSession = Depends(get_db)):
    customer_id = payload["customer_id"]
    rows = list((await db.scalars(
        select(models.CustomerNotification)
        .where(
            models.CustomerNotification.customer_id == customer_id,
            models.CustomerNotification.dismissed_at.is_(None),
        )
        .order_by(desc(models.CustomerNotification.created_at))
        .limit(50)
    )).all())
    return CustomerNotificationsResponse(
        notifications=[CustomerNotificationResponse.model_validate(row, from_attributes=True) for row in rows],
        unread_count=sum(not row.is_read for row in rows),
    )


@router.post("/me/notifications/read", response_model=CustomerNotificationsReadResponse)
async def read_customer_notifications(payload=Depends(current_customer_payload), db: AsyncSession = Depends(get_db)):
    rows = list((await db.scalars(
        select(models.CustomerNotification).where(
            models.CustomerNotification.customer_id == payload["customer_id"],
            models.CustomerNotification.is_read.is_(False),
            models.CustomerNotification.dismissed_at.is_(None),
        )
    )).all())
    read_at = datetime.now(UTC).replace(tzinfo=None)
    for row in rows:
        row.is_read = True
        row.read_at = read_at
    await db.commit()
    return {"updated": len(rows)}


@router.delete("/me/notifications/{notification_id}", response_model=CustomerMessageResponse)
async def dismiss_customer_notification(notification_id: int, payload=Depends(current_customer_payload),
                                        db: AsyncSession = Depends(get_db)):
    notification = await db.scalar(select(models.CustomerNotification).where(
        models.CustomerNotification.id == notification_id,
        models.CustomerNotification.customer_id == payload["customer_id"],
        models.CustomerNotification.dismissed_at.is_(None),
    ))
    if notification is None:
        raise NotFoundError("Notification")
    notification.dismissed_at = datetime.now(UTC).replace(tzinfo=None)
    await db.commit()
    return {"message": "تم حذف الإشعار"}


@router.patch("/me", response_model=CustomerProfile)
async def update_customer_me(data: CustomerProfileUpdate, payload=Depends(current_customer_payload),
                             db: AsyncSession = Depends(get_db), redis=Depends(get_redis)):
    customer = await CustomerRepository(db).get_by_id(payload["customer_id"])
    customer.name = data.name.strip()
    await db.commit()
    if redis:
        await redis.delete(f"customer_profile:{customer.id}")
    return await _profile(customer.id, db, redis)


@router.post("/me/addresses", response_model=CustomerAddressResponse)
async def add_my_address(data: CustomerAddressCreate, payload=Depends(current_customer_payload),
                         db: AsyncSession = Depends(get_db), redis=Depends(get_redis)):
    from app.modules.customer.service import CustomerService
    address = await CustomerService(db, redis).add_address(payload["customer_id"], data)
    await db.commit()
    return address


@router.delete("/me/addresses/{address_id}", response_model=CustomerMessageResponse)
async def delete_my_address(address_id: int, payload=Depends(current_customer_payload),
                            db: AsyncSession = Depends(get_db), redis=Depends(get_redis)):
    address = await db.get(models.CustomerAddress, address_id)
    if not address or address.customer_id != payload["customer_id"] or address.is_deleted:
        raise ValidationError("العنوان غير موجود")
    address.is_deleted = True
    await db.commit()
    if redis:
        await redis.delete(f"customer_profile:{payload['customer_id']}")
    return {"message": "تم حذف العنوان"}


@router.get("/me/devices", response_model=list[CustomerDeviceResponse])
async def list_my_devices(payload=Depends(current_customer_payload), db: AsyncSession = Depends(get_db)):
    result = await db.execute(
        select(models.CustomerDevice).where(
            models.CustomerDevice.customer_id == payload["customer_id"],
            models.CustomerDevice.revoked_at.is_(None),
        ).order_by(desc(models.CustomerDevice.last_used_at))
    )
    return [CustomerDeviceResponse(
        id=device.id, device_name=device.device_name, last_used_at=device.last_used_at,
        expires_at=device.expires_at, current=device.id == payload["device_id"],
    ) for device in result.scalars().all()]


@router.delete("/me/devices/{device_id}", response_model=CustomerMessageResponse)
async def revoke_my_device(device_id: str, response: Response, payload=Depends(current_customer_payload),
                           db: AsyncSession = Depends(get_db)):
    device = await db.get(models.CustomerDevice, device_id)
    if not device or device.customer_id != payload["customer_id"]:
        raise ValidationError("الجهاز غير موجود")
    device.revoked_at = datetime.now(UTC).replace(tzinfo=None)
    await db.commit()
    if device.id == payload["device_id"]:
        response.delete_cookie(COOKIE_NAME, path="/customer-auth", secure=True, samesite="none")
    return {"message": "تم تسجيل خروج الجهاز"}


@router.get("/me/orders", response_model=CustomerOrdersResponse)
async def my_orders(payload=Depends(current_customer_payload), db: AsyncSession = Depends(get_db)):
    result = await db.execute(
        select(Order).where(Order.customer_id == payload["customer_id"], Order.is_deleted == False)
        .options(selectinload(Order.items).selectinload(OrderItem.product), selectinload(Order.address),
                 selectinload(Order.creator), selectinload(Order.delivery_person), selectinload(Order.modifications),
                 selectinload(Order.offer_usage).selectinload(OfferUsage.offer))
        .order_by(desc(Order.created_at)).limit(50)
    )
    return CustomerOrdersResponse(orders=list(result.scalars().all()))


@router.get("/me/points", response_model=CustomerPointsResponse)
async def my_points(payload=Depends(current_customer_payload), db: AsyncSession = Depends(get_db)):
    config = await SettingsService(db).get_loyalty_settings()
    options = []
    if config.redemption_active:
        for rule in config.redemption_rules:
            if rule.reward_type == "fixed_discount":
                options.append(CustomerRedemptionOption.model_validate(rule.model_dump()))
                continue
            product = await db.scalar(select(Product).where(Product.id == rule.product_id).options(
                selectinload(Product.variants), selectinload(Product.category),
            ))
            if not product or product.is_deleted or not product.is_available or not product.category \
                    or not product.category.is_active or product.category.is_deleted:
                continue
            variant = next((item for item in product.variants if item.id == rule.variant_id and not item.is_deleted), None)
            if not variant or variant.price <= 0:
                continue
            options.append(CustomerRedemptionOption(
                id=rule.id, reward_type=rule.reward_type, points_required=rule.points_required,
                product_id=product.id, variant_id=variant.id, product_name=product.product_name,
                variant_name=variant.name, variant_price=variant.price,
            ))
    return CustomerPointsResponse(
        balance=await customer_points_balance(db, payload["customer_id"]),
        program_active=config.active,
        redemption_options=options,
    )
