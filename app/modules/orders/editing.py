from datetime import UTC, datetime
from decimal import Decimal
from importlib import import_module

from sqlalchemy import select

from app.core.enums import DiscountType, OrderStatus, OrderType, PaymentMethod, UserRole
from app.core.events import queue_delivery_order_change
from app.core.exceptions import NotFoundError, ValidationError
from app.modules.customer.loyalty import recalculate_order_points
from app.modules.orders import models, schemas
from app.modules.orders.returns import current_return
from app.modules.pricing.schemas import PricingItem, PricingRequest


def _orders_service_module():
    return import_module("app.modules.orders.service")


def apply_resolved_address(order, update_data, address) -> None:
    """Synchronize the address FK and loaded relationship for the PATCH response."""
    update_data.address_id = address.id
    order.address = address


async def update_order_full(
    service,
    order_id: int,
    update_data: schemas.OrderUpdateFull,
    current_user_id: int | None = None,
) -> models.Order:
    """Core transactional full order update flow."""
    service_mod = _orders_service_module()
    async with service._transaction_scope():
        await service.db.scalar(select(models.Order).where(models.Order.id == order_id)
                                .with_for_update().execution_options(populate_existing=True))
        order = await service.get_order(order_id)
        previous_captain = order.delivery_person_id if order.order_type == OrderType.DELIVERY else None
        address_during_delivery = (
            order.order_type == OrderType.DELIVERY
            and order.order_status == OrderStatus.OUT_FOR_DELIVERY
            and order.delivery_ready_at is not None
        )
        if address_during_delivery:
            if update_data.model_fields_set != {"customer_address"}:
                raise ValidationError("يمكن تعديل عنوان التسليم فقط بعد استلام الكابتن")
            new_address = (update_data.customer_address or "").strip()
            if not new_address:
                raise ValidationError("اكتب عنوان التسليم الجديد")
            if await current_return(service.db, order) is not None:
                raise ValidationError("لا يمكن تعديل عنوان محاولة اتسجل فيها تعذّر التسليم")
            if new_address == order.customer_address:
                return order
            update_data.customer_address = new_address
            update_data.address_id = None
        rider_changed = ("delivery_person_id" in update_data.model_fields_set
                         and update_data.delivery_person_id != order.delivery_person_id)
        if update_data.items is not None or rider_changed:
            order.delivery_ready_at = None
        if order.order_status in [models.OrderStatus.COMPLETED, models.OrderStatus.DELIVERED, models.OrderStatus.CANCELLED]:
            raise ValidationError(f"Cannot update an order that is {order.order_status.value}")
        target_type = update_data.order_type or order.order_type
        if rider_changed and update_data.delivery_person_id is not None:
            await service._require_assignable_captain(update_data.delivery_person_id)
        if target_type == OrderType.PHONE_RESERVATION:
            from app.modules.customer.phone import normalize_egyptian_phone
            phone = normalize_egyptian_phone(update_data.customer_phone if "customer_phone" in update_data.model_fields_set else order.customer_phone)
            if phone and (len(phone) != 11 or not phone.startswith("01")):
                raise ValidationError("رقم تليفون العميل يجب أن يكون 11 رقمًا")
            update_data.customer_phone = phone or None

        old_state = {
            "total_amount": order.total_amount,
            "payment_method": order.payment_method,
            "order_type": order.order_type,
            "discount_amount": order.discount_amount,
            "delivery_fee": order.delivery_fee,
            "items_count": sum(i.quantity for i in order.items) if order.items else 0,
            "customer_name": order.customer_name,
            "customer_phone": order.customer_phone,
            "customer_address": order.customer_address,
        }

        if not address_during_delivery and (
            update_data.customer_phone or update_data.customer_name or update_data.customer_address
        ):
            target_phone = update_data.customer_phone if "customer_phone" in update_data.model_fields_set else order.customer_phone
            target_name = update_data.customer_name or order.customer_name
            if update_data.customer_address and not (target_phone and target_name):
                from app.modules.customer.repository import CustomerRepository

                linked_customer_id = update_data.customer_id or order.customer_id
                linked_customer = (await CustomerRepository(service.db).get_by_id(linked_customer_id)
                                   if linked_customer_id else None)
                if linked_customer:
                    target_phone = target_phone or linked_customer.phone_number
                    target_name = target_name or linked_customer.name
                else:
                    update_data.address_id = None
            if target_phone and target_name:
                from app.modules.customer.phone import normalize_egyptian_phone
                from app.modules.customer.schemas import (
                    CustomerAddressCreate,
                    CustomerCreate,
                )
                from app.modules.customer.service import CustomerService
                customer_service = CustomerService(service.db, service.redis)
                try:
                    existing_cust = await customer_service.get_customer_by_phone(target_phone)
                    update_data.customer_id = existing_cust.id
                    if existing_cust.name != target_name:
                        existing_cust.name = target_name
                        service.db.add(existing_cust)
                except NotFoundError:
                    linked_customer = (
                        await customer_service.repository.get_by_id(order.customer_id)
                        if order.customer_id else None
                    )
                    normalized_phone = normalize_egyptian_phone(target_phone) or target_phone.strip()
                    if linked_customer:
                        linked_customer.name = target_name
                        linked_customer.phone_number = normalized_phone
                        service.db.add(linked_customer)
                        update_data.customer_id = linked_customer.id
                    else:
                        new_cust = await customer_service.create_customer(CustomerCreate(
                            name=target_name,
                            phone_number=target_phone,
                        ))
                        update_data.customer_id = new_cust.id
                if getattr(update_data, 'customer_address', None):
                    existing_customer = await customer_service.repository.get_by_id(update_data.customer_id)
                    existing_match = None
                    if existing_customer and existing_customer.addresses:
                        existing_match = next(
                            (a for a in existing_customer.addresses if a.address == update_data.customer_address),
                            None,
                        )
                    if existing_match:
                        apply_resolved_address(order, update_data, existing_match)
                    else:
                        new_addr = await customer_service.add_address(update_data.customer_id, CustomerAddressCreate(address=update_data.customer_address))
                        apply_resolved_address(order, update_data, new_addr)

        needs_reprice = False
        if update_data.delivery_fee is not None and update_data.delivery_fee != order.delivery_fee:
            order.delivery_fee = update_data.delivery_fee
            needs_reprice = True
        if hasattr(update_data, 'order_type') and update_data.order_type is not None and update_data.order_type != order.order_type:
            order.order_type = update_data.order_type
            needs_reprice = True
        if update_data.items is not None:
            needs_reprice = True

        provided_fields = update_data.model_fields_set
        if 'manual_discount_type' in provided_fields or 'manual_discount_value' in provided_fields:
            needs_reprice = True

        if needs_reprice:
            applied_offer = order.applied_offer
            existing_offer_code = applied_offer["code"] if applied_offer else None
            if update_data.items is not None:
                await service._validate_order_items(update_data.items)
                pricing_items = [PricingItem(product_id=it.product_id, quantity=it.quantity, unit_price=it.unit_price) for it in update_data.items]
            else:
                pricing_items = [PricingItem(product_id=it.product_id, quantity=it.quantity, unit_price=it.unit_price) for it in order.items]

            disc_type = update_data.manual_discount_type if 'manual_discount_type' in provided_fields else order.discount_type
            disc_value = update_data.manual_discount_value if 'manual_discount_value' in provided_fields else order.discount_value
            if (disc_type is None) != (disc_value is None):
                raise ValidationError("حدد نوع الخصم اليدوي وقيمته معًا")
            if existing_offer_code and disc_type is not None:
                raise ValidationError("لا يمكن الجمع بين العرض والخصم اليدوي")
            if disc_type == DiscountType.PERCENTAGE and disc_value > 100:
                raise ValidationError("نسبة الخصم لا يمكن أن تتجاوز 100%")

            pricing_req = PricingRequest(
                items=pricing_items, order_type=order.order_type, delivery_fee=order.delivery_fee,
                offer_code=existing_offer_code, customer_phone=order.customer_phone, cashier_id=current_user_id,
                redeemed_order_id=order.id if existing_offer_code else None,
                manual_discount_type=disc_type,
                manual_discount_value=disc_value,
            )
            pricing_res = await service.pricing_service.calculate_price(pricing_req)

            if pricing_res.discount_amount < Decimal("0.00") or pricing_res.discount_amount > pricing_res.subtotal or pricing_res.total_amount < Decimal("0.00"):
                raise ValidationError("Invalid financial state after recalculating.")

            if update_data.items is not None:
                order.items.clear()
                for item_data in update_data.items:
                    item = models.OrderItem(**item_data.model_dump())
                    item.total_price = item.quantity * item.unit_price
                    order.items.append(item)

            order.subtotal = pricing_res.subtotal
            loyalty_discount = Decimal("0.00")
            if order.loyalty_status in ("reserved", "consumed"):
                reward_value = Decimal(order.loyalty_discount_amount)
                gift_present = order.loyalty_reward_type != "free_product" or any(
                    item.product_id == order.loyalty_product_id and Decimal(item.unit_price) == reward_value
                    for item in order.items
                )
                if gift_present and pricing_res.subtotal - pricing_res.discount_amount >= reward_value:
                    loyalty_discount = reward_value
                else:
                    order.loyalty_status = "reversed"
            order.loyalty_discount_amount = loyalty_discount
            order.discount_amount = pricing_res.discount_amount + loyalty_discount
            order.discount_type = disc_type
            order.discount_value = disc_value
            order.delivery_fee = pricing_res.delivery_fee
            order.total_amount = pricing_res.total_amount - loyalty_discount

        if 'discount_reason' in provided_fields:
            order.discount_reason = update_data.discount_reason

        if (old_state["total_amount"] != order.total_amount
                or old_state["payment_method"] != (update_data.payment_method or order.payment_method)
                or old_state["order_type"] != order.order_type
                or rider_changed):
            from app.modules.shifts.cash_custody import assert_financial_change_clear
            await assert_financial_change_clear(service.db, order)
        target_method = update_data.payment_method or order.payment_method
        digital_changed = (
            old_state["payment_method"] != target_method
            or old_state["total_amount"] != order.total_amount
        )
        if update_data.digital_payment_verified and target_method not in (PaymentMethod.INSTAPAY, PaymentMethod.WALLET):
            raise ValidationError("تأكيد التحويل متاح للطلب الرقمي فقط")
        if update_data.digital_payment_verified and order.order_status == OrderStatus.NEW:
            raise ValidationError("أكد وصول التحويل عند قبول الطلب، بعد اكتمال بياناته")
        if digital_changed:
            if target_method in (PaymentMethod.INSTAPAY, PaymentMethod.WALLET) and order.order_status != OrderStatus.NEW:
                if not update_data.digital_payment_verified:
                    raise ValidationError("تأكد من وصول مبلغ التحويل الجديد قبل حفظ التعديل")
                from app.modules.shifts.cash_custody import active_shift
                from app.modules.users.models import User

                actor = await service.db.get(User, current_user_id) if current_user_id else None
                if not actor or actor.role != UserRole.CASHIER:
                    raise ValidationError("الكاشير فقط يؤكد وصول التحويل")
                await active_shift(service.db, actor.id)
                order.digital_payment_verified_at = datetime.now(UTC)
                order.digital_payment_verified_by_user_id = actor.id
            else:
                order.digital_payment_verified_at = None
                order.digital_payment_verified_by_user_id = None
        elif update_data.digital_payment_verified:
            from app.modules.shifts.cash_custody import active_shift
            from app.modules.users.models import User

            actor = await service.db.get(User, current_user_id) if current_user_id else None
            if not actor or actor.role != UserRole.CASHIER:
                raise ValidationError("الكاشير فقط يؤكد وصول التحويل")
            await active_shift(service.db, actor.id)
            order.digital_payment_verified_at = datetime.now(UTC)
            order.digital_payment_verified_by_user_id = actor.id
        if "customer_address" in update_data.model_fields_set:
            order.guest_address = update_data.customer_address if not update_data.address_id else None
            if not update_data.address_id:
                order.address_id = None
                order.address = None

        updated_order = await service.repository.update_order_full(order, update_data, changed_by_user_id=current_user_id)

        changes = []
        if old_state["total_amount"] != updated_order.total_amount:
            changes.append(f"تعديل الإجمالي من {float(old_state['total_amount']):.2f} إلى {float(updated_order.total_amount):.2f}")
        if old_state["discount_amount"] != updated_order.discount_amount:
            changes.append(f"تعديل الخصم من {float(old_state['discount_amount']):.2f} إلى {float(updated_order.discount_amount):.2f}")
        if old_state["delivery_fee"] != updated_order.delivery_fee:
            changes.append(f"تعديل خدمة التوصيل من {float(old_state['delivery_fee']):.2f} إلى {float(updated_order.delivery_fee):.2f}")
        if old_state["payment_method"] != updated_order.payment_method:
            changes.append(
                f"تعديل وسيلة الدفع من {old_state['payment_method'].value} "
                f"إلى {updated_order.payment_method.value}"
            )
        if update_data.digital_payment_verified:
            changes.append("الكاشير أكد وصول مبلغ التحويل بعد تعديل الطلب")
        new_items_count = sum(i.quantity for i in updated_order.items) if updated_order.items else 0
        if old_state["items_count"] != new_items_count:
            changes.append(f"تعديل الأصناف (من {old_state['items_count']} صنف إلى {new_items_count} صنف)")
        if old_state["customer_name"] != updated_order.customer_name:
            changes.append(f"تعديل العميل من '{old_state['customer_name'] or 'نقدي'}' إلى '{updated_order.customer_name or 'نقدي'}'")
        if old_state["customer_address"] != updated_order.customer_address:
            changes.append("تعديل عنوان التسليم")

        if changes:
            mod_history = models.OrderModificationHistory(
                order_id=updated_order.id,
                changed_by_user_id=current_user_id,
                changes=changes,
            )
            service.db.add(mod_history)
            updated_order.modifications.append(mod_history)

        await service.db.flush()
        if not address_during_delivery:
            await recalculate_order_points(service.db, updated_order)

        completed_order = await service.get_order(updated_order.id)
        completed_schema = schemas.OrderResponse.model_validate(completed_order)
        payload_data = completed_schema.model_dump(mode='json')
        await service.notifications.enqueue(payload_data, "updated")
        current_captain = completed_order.delivery_person_id if completed_order.order_type == OrderType.DELIVERY else None
        queue_delivery_order_change(service.db, previous_captain, current_captain)
    await service_mod.order_events_manager.emit({
        "type": "ORDER_UPDATED",
        "event": "order.updated",
        "data": payload_data,
    })
    return completed_order
