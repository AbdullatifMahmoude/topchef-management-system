from datetime import datetime, time
from decimal import ROUND_HALF_UP, Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import select

from app.core.enums import DiscountType
from app.core.exceptions import ValidationError
from app.core.logging import logger
from app.modules.customer.phone import normalize_egyptian_phone
from app.modules.offer.schemas import ApplyOfferResponse, OfferResponse


def parse_offer_time(value) -> time:
    hours, minutes = str(value).split(":")[:2]
    return time(int(hours), int(minutes))


def validate_offer_configuration(offer) -> None:
    if offer.valid_to <= offer.valid_from:
        raise ValidationError("تاريخ نهاية العرض يجب أن يكون بعد تاريخ البداية")
    if offer.min_quantity and offer.max_quantity and offer.min_quantity > offer.max_quantity:
        raise ValidationError("الحد الأدنى للكمية لا يمكن أن يتجاوز الحد الأقصى")
    if offer.discount_type in (DiscountType.PERCENTAGE, DiscountType.QUANTITY_DISCOUNT, DiscountType.HAPPY_HOUR) and Decimal(str(offer.discount_value)) > 100:
        raise ValidationError("نسبة الخصم لا يمكن أن تتجاوز 100%")
    if offer.usage_limit and int(offer.current_usage or 0) > offer.usage_limit:
        raise ValidationError("حد الاستخدام الجديد أقل من عدد مرات الاستخدام الحالية")
    rules = offer.rules or {}
    dtype = offer.discount_type
    if dtype == DiscountType.COMBO:
        requirements = rules.get("requirements")
        if not isinstance(requirements, list) or not requirements or Decimal(str(rules.get("combo_price", 0))) <= 0:
            raise ValidationError("عرض الكومبو يحتاج أصنافًا وسعر كومبو صحيحًا")
        seen_product_ids = set()
        for requirement in requirements:
            if not isinstance(requirement, dict):
                raise ValidationError("حدد صنفًا وكمية صحيحة لكل مكون في الكومبو")
            product_id = str(requirement.get("product_id"))
            quantity = str(requirement.get("quantity", 1))
            if not product_id.isdecimal() or not quantity.isdecimal() or int(product_id) < 1 or int(quantity) < 1:
                raise ValidationError("حدد صنفًا وكمية صحيحة لكل مكون في الكومبو")
            if int(product_id) in seen_product_ids:
                raise ValidationError("حدد كل صنف مرة واحدة واكتب الكمية المطلوبة")
            seen_product_ids.add(int(product_id))
    elif dtype == DiscountType.BUY_X_GET_Y:
        if not rules.get("buy_product_ids") or not rules.get("get_product_ids"):
            raise ValidationError("حدد أصناف الشراء وأصناف الهدية")
        if int(rules.get("buy_quantity", 0)) <= 0 or int(rules.get("get_quantity", 0)) <= 0:
            raise ValidationError("كميات اشترِ X وخذ Y يجب أن تكون أكبر من صفر")
        reward_percent = Decimal(str(rules.get("reward_percent", 100)))
        if reward_percent <= 0 or reward_percent > 100:
            raise ValidationError("نسبة خصم الهدية يجب أن تكون بين 1% و100%")
    elif dtype == DiscountType.QUANTITY_DISCOUNT:
        if int(rules.get("quantity_required", 0)) <= 0:
            raise ValidationError("حدد الكمية المطلوبة لتفعيل الخصم")
    elif dtype == DiscountType.CATEGORY_DISCOUNT:
        if not rules.get("category_ids"):
            raise ValidationError("اختر تصنيفًا واحدًا على الأقل")
        if rules.get("discount_mode", "percentage") == "percentage" and Decimal(str(offer.discount_value)) > 100:
            raise ValidationError("نسبة الخصم لا يمكن أن تتجاوز 100%")
    elif dtype == DiscountType.HAPPY_HOUR and (
        not rules.get("start_time") or not rules.get("end_time")
    ):
        raise ValidationError("حدد وقت بداية ونهاية العرض")


async def evaluate_and_apply_offer(
    service,
    code: str,
    subtotal: Decimal,
    items: list | None = None,
    customer_phone: str | None = None,
    cashier_id: int | None = None,
    commit_usage: bool = False,
    order_id: int | None = None,
    existing_order_id: int | None = None,
) -> ApplyOfferResponse:
    """Validate eligibility, calculate discount, and atomically record offer usage."""
    async with service._transaction_scope():
        # 1. Fetch the offer with row-level locking to prevent race conditions
        code = code.strip().upper()
        customer_phone = normalize_egyptian_phone(customer_phone)
        offer = await service.repository.get_by_code(code, lock=True)
        if not offer:
            logger.warning(f"ApplyOffer failure: Invalid code '{code}'")
            raise ValidationError(f"Invalid offer code: {code}")

        existing_redemption = False
        if existing_order_id:
            from app.modules.offer.models import OfferUsage
            existing_redemption = bool(await service.db.scalar(select(OfferUsage.usage_id).where(
                OfferUsage.offer_id == offer.offer_id,
                OfferUsage.order_id == existing_order_id,
            )))

        # --- 1. Timing & Status ---
        if existing_redemption:
            pass
        elif commit_usage:
            offer.deactivate_if_expired()
            offer.deactivate_if_usage_full()
        else:
            if offer.is_expired() or offer.is_usage_limit_reached():
                raise ValidationError("Offer is no longer active or has expired")

        if not existing_redemption and not offer.is_active:
            raise ValidationError("Offer is no longer active or has expired")

        if not existing_redemption and not offer.is_started():
            start_time_str = offer.valid_from.strftime('%Y-%m-%d %H:%M')
            raise ValidationError(f"Offer is not yet valid. Starts at {start_time_str}")

        # --- 2. Global Usage Check ---
        if not existing_redemption and offer.is_usage_limit_reached():
            if commit_usage:
                offer.is_active = False  # Safe-guard deactivation
            raise ValidationError("Offer global usage limit reached")

        # --- 3. Per-Customer Usage Check ---
        has_customer_identity = bool(customer_phone and len(customer_phone) == 11)
        if not existing_redemption and offer.usage_per_user and not has_customer_identity:
            raise ValidationError("يجب إدخال رقم هاتف العميل الصحيح لاستخدام هذا العرض")
        enforce_customer_limit = bool(not existing_redemption and offer.usage_per_user and has_customer_identity)
        if enforce_customer_limit:
            identity_count = await service.repository.get_customer_usage_count(
                offer.offer_id, customer_phone=customer_phone
            )
            if identity_count >= offer.usage_per_user:
                raise ValidationError("هذا العميل استنفد عدد مرات استخدام العرض")

        # --- 4. Eligible products and thresholds ---
        rules = offer.rules or {}
        selected_product_ids = {product.id for product in offer.products}
        category_ids = {int(value) for value in rules.get("category_ids", [])}
        has_product_scope = bool(selected_product_ids or category_ids)
        if category_ids:
            from app.modules.menu.models import Product
            category_product_ids = set((await service.db.execute(
                select(Product.id).where(Product.cat_id.in_(category_ids), Product.is_available == True)
            )).scalars().all())
            selected_product_ids.update(category_product_ids)
        eligible_items = [item for item in (items or []) if not has_product_scope or item.product_id in selected_product_ids]
        eligible_subtotal = sum(
            (Decimal(str(item.unit_price)) * item.quantity for item in eligible_items),
            Decimal("0.00"),
        )
        if has_product_scope and not eligible_items:
            raise ValidationError("العرض لا ينطبق على أي صنف موجود في الطلب")

        # A) Basket Value
        if offer.min_order_amount and eligible_subtotal < Decimal(str(offer.min_order_amount)):
            raise ValidationError(
                f"Order must be at least {offer.min_order_amount} to use this offer."
            )

        # B) Basket Quantity
        total_qty = sum(item.quantity for item in eligible_items)
        if offer.min_quantity and total_qty < offer.min_quantity:
            raise ValidationError(f"Requires at least {offer.min_quantity} items.")
        if offer.max_quantity and total_qty > offer.max_quantity:
            raise ValidationError(f"Offer limited to {offer.max_quantity} items per order.")

        # --- 5. Calculation Logic ---
        calculated_discount = Decimal("0.00")
        dtype = offer.discount_type
        dval = Decimal(str(offer.discount_value))
        waive_delivery_fee = False

        if dtype == DiscountType.PERCENTAGE:
            calculated_discount = eligible_subtotal * (dval / Decimal("100.0"))

        elif dtype == DiscountType.FIXED:
            calculated_discount = min(dval, eligible_subtotal)

        elif dtype == DiscountType.BUY_ONE_GET_ONE:
            if eligible_items:
                sorted_items = sorted(eligible_items, key=lambda x: x.unit_price)
                total_quantity = sum(item.quantity for item in sorted_items)
                free_units = total_quantity // 2
                for item in sorted_items:
                    if free_units <= 0:
                        break
                    units_to_discount = min(item.quantity, free_units)
                    calculated_discount += Decimal(str(units_to_discount)) * Decimal(str(item.unit_price))
                    free_units -= units_to_discount
            else:
                logger.warning(f"BOGO offer '{code}' applied to empty basket context.")

        elif dtype == DiscountType.COMBO:
            requirements = rules.get("requirements", [])
            item_quantities = {}
            item_prices = {}
            for item in items or []:
                pid = int(item.product_id)
                item_quantities[pid] = item_quantities.get(pid, 0) + int(item.quantity)
                price = Decimal(str(item.unit_price))
                item_prices[pid] = min(item_prices.get(pid, price), price)
            bundle_counts = []
            regular_bundle_price = Decimal("0.00")
            for requirement in requirements:
                pid = int(requirement["product_id"])
                qty = max(1, int(requirement.get("quantity", 1)))
                bundle_counts.append(item_quantities.get(pid, 0) // qty)
                regular_bundle_price += item_prices.get(pid, Decimal("0.00")) * qty
            bundles = min(bundle_counts) if bundle_counts else 0
            if bundles < 1:
                raise ValidationError("أضف كل أصناف الكومبو بالكميات المطلوبة")
            combo_price = Decimal(str(rules.get("combo_price")))
            calculated_discount = max(Decimal("0.00"), regular_bundle_price - combo_price) * bundles

        elif dtype == DiscountType.BUY_X_GET_Y:
            buy_ids = {int(value) for value in rules.get("buy_product_ids", [])}
            get_ids = {int(value) for value in rules.get("get_product_ids", [])}
            buy_qty = max(1, int(rules.get("buy_quantity", 1)))
            get_qty = max(1, int(rules.get("get_quantity", 1)))
            bought = sum(int(item.quantity) for item in (items or []) if int(item.product_id) in buy_ids)
            reward_units = (bought // buy_qty) * get_qty
            reward_items = sorted(
                (item for item in (items or []) if int(item.product_id) in get_ids),
                key=lambda item: Decimal(str(item.unit_price)),
            )
            available_rewards = sum(int(item.quantity) for item in reward_items)
            if reward_units < 1 or available_rewards < 1:
                raise ValidationError("شروط اشترِ X وخذ Y غير مكتملة في الطلب")
            reward_units = min(reward_units, available_rewards)
            reward_percent = Decimal(str(rules.get("reward_percent", 100))) / Decimal(100)
            for item in reward_items:
                units = min(int(item.quantity), reward_units)
                calculated_discount += Decimal(str(item.unit_price)) * units * reward_percent
                reward_units -= units
                if reward_units <= 0:
                    break

        elif dtype == DiscountType.QUANTITY_DISCOUNT:
            required = max(1, int(rules.get("quantity_required", 1)))
            if total_qty < required:
                raise ValidationError(f"العرض يحتاج شراء {required} وحدات على الأقل")
            calculated_discount = eligible_subtotal * (dval / Decimal(100))

        elif dtype == DiscountType.FREE_DELIVERY:
            waive_delivery_fee = True

        elif dtype == DiscountType.CATEGORY_DISCOUNT:
            mode = rules.get("discount_mode", "percentage")
            calculated_discount = (
                eligible_subtotal * (dval / Decimal(100))
                if mode == "percentage" else min(dval, eligible_subtotal)
            )

        elif dtype == DiscountType.HAPPY_HOUR:
            # Happy-hour windows follow the normal wall clock; they are not
            # shifted by the restaurant's business-day/shift cutoff.
            cairo_tz = ZoneInfo("Africa/Cairo")
            now_time = datetime.now(cairo_tz).time().replace(second=0, microsecond=0, tzinfo=None)
            start_time = parse_offer_time(rules["start_time"])
            end_time = parse_offer_time(rules["end_time"])
            in_window = start_time <= now_time <= end_time if start_time <= end_time else (now_time >= start_time or now_time <= end_time)
            if not in_window:
                raise ValidationError("العرض غير متاح في الساعة الحالية")
            calculated_discount = eligible_subtotal * (dval / Decimal(100))

        # --- 6. Caps and Safeties ---
        if offer.max_discount_amount:
            max_bound = Decimal(str(offer.max_discount_amount))
            calculated_discount = min(calculated_discount, max_bound)

        # Absolute Floor: Can't discount more than the subtotal
        discount_amount = min(calculated_discount, eligible_subtotal, subtotal).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

        # --- 7. Atomic usage tracking ---
        if commit_usage:
            offer.current_usage = int(offer.current_usage or 0) + 1
            await service.repository.record_usage({
                "offer_id": offer.offer_id,
                "customer_phone": customer_phone if has_customer_identity else None,
                "cashier_id": cashier_id,
                "discount_amount": discount_amount,
                "order_id": order_id
            })
            logger.info("Offer redeemed code=%s id=%s", code, offer.offer_id)
            await service._invalidate_cache(offer)
        else:
            logger.info(f"Offer '{code}' VALIDATED (id:{offer.offer_id}) preview discount: {discount_amount}")

        return ApplyOfferResponse(
            items=items or [],
            subtotal=subtotal,
            discount_amount=discount_amount,
            total_after_discount=subtotal - discount_amount,
            offer_metadata=OfferResponse.model_validate(offer),
            applied_successfully=True,
            message="Offer applied successfully",
            waive_delivery_fee=waive_delivery_fee,
        )
