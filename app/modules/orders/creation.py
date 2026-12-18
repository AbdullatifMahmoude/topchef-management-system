import hashlib
import json
from datetime import UTC, datetime
from decimal import Decimal
from importlib import import_module

from sqlalchemy.exc import IntegrityError

from app.core.business_calendar import get_current_business_date
from app.core.enums import OrderSource, OrderStatus, OrderType, PaymentMethod, UserRole
from app.core.events import queue_delivery_order_change
from app.core.exceptions import IdempotencyError, NotFoundError, ValidationError
from app.modules.customer.loyalty import award_order_points, select_redemption
from app.modules.orders import models, schemas
from app.modules.pricing.schemas import PricingItem, PricingRequest


def _orders_service_module():
    return import_module("app.modules.orders.service")


async def create_order_inner(
    service,
    order_data: schemas.OrderCreate,
    current_user_id: int | None = None,
    redeeming_customer: dict | None = None,
) -> models.Order:
    """Core transactional order creation flow."""
    service_mod = _orders_service_module()
    order_data = order_data.model_copy(deep=True)
    async with service._transaction_scope():
        cashier_attempt = None
        if order_data.source == OrderSource.CASHIER and order_data.idempotency_key:
            if not current_user_id:
                raise ValidationError("إنشاء طلب الكاشير يتطلب حساب كاشير أو أدمن")
            canonical = order_data.model_dump(mode="json", exclude={"idempotency_key", "device_id"})
            digest = hashlib.sha256(json.dumps(canonical, sort_keys=True, ensure_ascii=False,
                                               separators=(",", ":")).encode()).hexdigest()
            dialect = service.db.get_bind().dialect.name
            if dialect == "postgresql":
                from sqlalchemy.dialects.postgresql import insert
            elif dialect == "sqlite":
                from sqlalchemy.dialects.sqlite import insert
            else:
                raise RuntimeError("Unsupported database for cashier order idempotency")
            statement = insert(models.CashierOrderAttempt).values(
                key=order_data.idempotency_key, cashier_id=current_user_id, request_hash=digest,
            ).on_conflict_do_nothing(index_elements=["key"]).returning(models.CashierOrderAttempt.key)
            claimed = (await service.db.execute(statement)).scalar_one_or_none()
            if claimed is None:
                cashier_attempt = await service.db.get(models.CashierOrderAttempt, order_data.idempotency_key)
                if (not cashier_attempt or cashier_attempt.cashier_id != current_user_id
                        or cashier_attempt.request_hash != digest or not cashier_attempt.order_id):
                    raise IdempotencyError("مفتاح الطلب مستخدم لبيانات مختلفة أو لم تكتمل مراجعته")
                return await service.get_order(cashier_attempt.order_id)
            if await service.repository.get_by_idempotency_key(order_data.idempotency_key):
                raise IdempotencyError("الطلب قديم ويحتاج مراجعة قبل إعادة المحاولة")
            cashier_attempt = await service.db.get(models.CashierOrderAttempt, order_data.idempotency_key)

        if service_mod.is_weekly_holiday(get_current_business_date()):
            raise ValidationError("المطعم مغلق يوم الجمعة للإجازة الأسبوعية ولا يمكن إنشاء طلبات جديدة")

        if order_data.source == models.OrderSource.ONLINE:
            # Force server-owned operational fields on guest/customer online orders.
            order_data.order_date = None
            order_data.order_number = None
            order_data.internal_notes = None
            order_data.is_printed = False
            order_data.discount_reason = None
            # Menu checkout submits address text. Resolve its ID only through
            # the matching customer below, never through a client-supplied FK.
            if order_data.order_type == OrderType.DELIVERY and order_data.address_id is not None and not (
                order_data.customer_address or ""
            ).strip():
                raise ValidationError("أرسل عنوان التوصيل مع الطلب")
            order_data.address_id = None
            current_user_id = None
            if order_data.order_type == OrderType.PHONE_RESERVATION:
                raise ValidationError("حجز التلفون متاح للكاشير فقط")
            if order_data.delivery_person_id is not None:
                raise ValidationError("إسناد المندوب متاح من السيستم الرئيسي فقط")
            if order_data.manual_discount_type or order_data.manual_discount_value:
                raise ValidationError("الخصم اليدوي غير متاح لطلبات المنيو")
            if order_data.customer_id is not None:
                raise ValidationError("بيانات الحساب يحددها النظام من بيانات العميل المسجل، ولا تقبل من الطلب مباشرة")
            checkout = await service.settings_service.get_menu_checkout_settings()
            if not checkout.ordering_enabled:
                raise ValidationError(checkout.ordering_message)
            if order_data.payment_method == PaymentMethod.INSTAPAY and not checkout.instapay_enabled:
                raise ValidationError("الدفع عن طريق InstaPay غير متاح حاليًا")
            if order_data.payment_method == PaymentMethod.WALLET and not checkout.wallet_enabled:
                raise ValidationError("الدفع عن طريق المحفظة غير متاح حاليًا")

        if order_data.order_type == OrderType.PHONE_RESERVATION:
            from app.modules.customer.phone import normalize_egyptian_phone
            phone = normalize_egyptian_phone(order_data.customer_phone)
            if phone and (len(phone) != 11 or not phone.startswith("01")):
                raise ValidationError("رقم تليفون العميل يجب أن يكون 11 رقمًا")
            order_data.customer_phone = phone or None

        if order_data.order_type == OrderType.DELIVERY and order_data.source == OrderSource.CASHIER:
            if not order_data.delivery_person_id:
                raise ValidationError("يجب اختيار مندوب قبل إنشاء طلب الدليفري")
            await service._require_assignable_captain(order_data.delivery_person_id)

        if order_data.loyalty_rule_id and (order_data.source != OrderSource.ONLINE or not redeeming_customer):
            raise ValidationError("استبدال النقاط متاح لصاحب الحساب من المنيو فقط")

        if order_data.idempotency_key:
            existing = await service.repository.get_by_idempotency_key(order_data.idempotency_key)
            if existing:
                if existing.customer_phone != order_data.customer_phone or existing.order_source != order_data.source \
                        or existing.loyalty_rule_id != (str(order_data.loyalty_rule_id) if order_data.loyalty_rule_id else None) \
                        or (order_data.loyalty_rule_id and existing.customer_id != redeeming_customer["customer_id"]):
                    raise ValidationError("مفتاح تكرار الطلب مستخدم لطلب مختلف")
                return existing

        actor = None
        if order_data.source == OrderSource.CASHIER:
            from app.modules.shifts.cash_custody import active_shift
            from app.modules.users.models import User

            actor = await service.db.get(User, current_user_id) if current_user_id else None
            if not actor or actor.role not in (UserRole.CASHIER, UserRole.ADMIN):
                raise ValidationError("إنشاء طلب الكاشير يتطلب حساب كاشير أو أدمن")
            if actor.role == UserRole.CASHIER:
                await active_shift(service.db, actor.id)
        if order_data.digital_payment_verified:
            if not actor or actor.role != UserRole.CASHIER:
                raise ValidationError("الكاشير فقط يؤكد وصول التحويل")
        elif order_data.source == OrderSource.CASHIER and order_data.payment_method in (PaymentMethod.INSTAPAY, PaymentMethod.WALLET):
            raise ValidationError("تأكد من وصول تحويل إنستا أو المحفظة قبل تسجيل الطلب")

        if order_data.customer_phone and order_data.customer_name:
            from app.modules.customer.schemas import (
                CustomerAddressCreate,
                CustomerCreate,
            )
            from app.modules.customer.service import CustomerService

            customer_service = CustomerService(service.db, service.redis)
            try:
                existing_cust = await customer_service.get_customer_by_phone(order_data.customer_phone)
                order_data.customer_id = existing_cust.id
                if existing_cust.name != order_data.customer_name and order_data.customer_name:
                    existing_cust.name = order_data.customer_name
                    service.db.add(existing_cust)
            except NotFoundError:
                try:
                    async with service.db.begin_nested():
                        new_cust = await customer_service.create_customer(CustomerCreate(
                            name=order_data.customer_name,
                            phone_number=order_data.customer_phone,
                        ))
                    order_data.customer_id = new_cust.id
                except (ValidationError, IntegrityError):
                    fallback = await customer_service.repository.get_by_phone(order_data.customer_phone)
                    if not fallback:
                        raise
                    order_data.customer_id = fallback.id

            if getattr(order_data, 'customer_address', None):
                existing_customer = await customer_service.repository.get_by_id(order_data.customer_id)
                existing_match = None
                if existing_customer and existing_customer.addresses:
                    existing_match = next(
                        (a for a in existing_customer.addresses if a.address == order_data.customer_address),
                        None,
                    )
                if existing_match:
                    order_data.address_id = existing_match.id
                else:
                    new_addr = await customer_service.add_address(order_data.customer_id, CustomerAddressCreate(address=order_data.customer_address))
                    order_data.address_id = new_addr.id

        guest_address = order_data.customer_address if not order_data.address_id else None

        redemption = None
        order_items = list(order_data.items)
        if order_data.loyalty_rule_id:
            redemption = await select_redemption(
                service.db, str(order_data.loyalty_rule_id), redeeming_customer, order_data.customer_phone,
            )
            if (redemption.points_required != order_data.loyalty_expected_points
                    or redemption.reward_value != order_data.loyalty_expected_value):
                raise ValidationError("مكافأة النقاط اتغيرت. حدّث رصيدك واختارها من جديد")
            if order_data.customer_id != redeeming_customer["customer_id"]:
                raise ValidationError("بيانات العميل لا تطابق الحساب المسجل")
            if redemption.product_id:
                order_items.append(schemas.OrderItemCreate(
                    product_id=redemption.product_id, quantity=1, unit_price=redemption.reward_value,
                ))
        await service._validate_order_items(order_items)

        pricing_items = [
            PricingItem(
                product_id=item.product_id,
                quantity=item.quantity,
                unit_price=item.unit_price,
            ) for item in order_items
        ]
        pricing_req = PricingRequest(
            items=pricing_items,
            order_type=order_data.order_type,
            delivery_fee=order_data.delivery_fee,
            offer_code=order_data.offer_code,
            customer_phone=order_data.customer_phone,
            cashier_id=current_user_id if order_data.source == models.OrderSource.CASHIER else None,
            manual_discount_type=getattr(order_data, 'manual_discount_type', None),
            manual_discount_value=getattr(order_data, 'manual_discount_value', None),
        )
        pricing_res = await service.pricing_service.calculate_price(pricing_req)

        order_business_date = getattr(order_data, "order_date", None) or service.repository.get_business_date()
        next_number = await service.repository.get_next_order_number(order_business_date, device_id=order_data.device_id)
        order_dict = order_data.model_dump(exclude={'items', 'offer_code', 'source', 'customer_address', 'order_number', 'order_date', 'device_id', 'manual_discount_type', 'manual_discount_value', 'discount_reason', 'loyalty_rule_id', 'loyalty_expected_points', 'loyalty_expected_value', 'cash_received', 'digital_payment_verified'})
        order_dict["guest_address"] = guest_address
        order = models.Order(**order_dict)
        if order_data.digital_payment_verified:
            order.digital_payment_verified_at = datetime.now(UTC)
            order.digital_payment_verified_by_user_id = current_user_id

        order.order_number = next_number if order_data.device_id else order_data.order_number or next_number
        order.order_date = order_business_date
        order.order_source = order_data.source
        order.cash_tracking_enabled = True
        order.created_by_user_id = current_user_id
        order.order_status = (
            models.OrderStatus.CONFIRMED
            if order_data.source == models.OrderSource.CASHIER
            else models.OrderStatus.NEW
        )

        order.subtotal = pricing_res.subtotal
        loyalty_discount = Decimal("0.00")
        if redemption:
            if pricing_res.subtotal - pricing_res.discount_amount < redemption.reward_value:
                raise ValidationError("قيمة الطلب بعد الخصومات لا تكفي لتطبيق مكافأة النقاط")
            loyalty_discount = redemption.reward_value
            order.loyalty_rule_id = redemption.rule_id
            order.loyalty_reward_type = redemption.reward_type
            order.loyalty_points_spent = redemption.points_required
            order.loyalty_discount_amount = loyalty_discount
            order.loyalty_product_id = redemption.product_id
            order.loyalty_product_name = redemption.product_name
            order.loyalty_variant_name = redemption.variant_name
            order.loyalty_status = "reserved"
            order.loyalty_reserved_at = redemption.selected_at.replace(tzinfo=None)
        order.discount_amount = pricing_res.discount_amount + loyalty_discount
        order.discount_type = getattr(order_data, 'manual_discount_type', None)
        order.discount_value = getattr(order_data, 'manual_discount_value', None)
        order.discount_reason = getattr(order_data, 'discount_reason', None)
        order.delivery_fee = pricing_res.delivery_fee
        order.total_amount = pricing_res.total_amount - loyalty_discount

        for item_data in order_items:
            item = models.OrderItem(**item_data.model_dump())
            item.total_price = item.quantity * item.unit_price
            order.items.append(item)

        if order_data.offer_code:
            service.db.add(order)
            await service.db.flush()
            await service.offer_service.apply_offer(
                code=order_data.offer_code,
                subtotal=pricing_res.subtotal,
                items=pricing_items,
                customer_phone=order_data.customer_phone,
                cashier_id=current_user_id,
                commit_usage=True,
                order_id=order.id,
            )

        order = await service.repository.save_in_transaction(order)
        if cashier_attempt is not None:
            cashier_attempt.order_id = order.id
            await service.db.flush()
        if order_data.cash_received:
            from app.modules.shifts.cash_custody import record_customer_collection
            from app.modules.users.models import User

            actor = await service.db.get(User, current_user_id)
            if not actor:
                raise ValidationError("تعذر تحديد الكاشير الذي استلم النقد")
            await record_customer_collection(
                service.db, order.id, actor, f"order:{order.id}:cash-on-create"
            )
        order = await service.get_order(order.id)
        if order.order_status == OrderStatus.CONFIRMED:
            await award_order_points(service.db, order)

        order_schema = schemas.OrderResponse.model_validate(order)
        payload_data = order_schema.model_dump(mode='json')

        await service_mod.order_events_manager.emit({
            "type": "NEW_ORDER",
            "event": "order.created",
            "data": payload_data,
        })
        await service.notifications.enqueue(payload_data, "created")
        if order.order_type == OrderType.DELIVERY:
            queue_delivery_order_change(service.db, order.delivery_person_id)

        return order
