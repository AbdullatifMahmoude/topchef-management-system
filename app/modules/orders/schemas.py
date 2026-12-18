from datetime import date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from pydantic import (
    UUID4,
    AliasChoices,
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from app.core.business_calendar import order_time_in_cairo
from app.core.config import settings
from app.core.enums import (
    DiscountType,
    OrderSource,
    OrderStatus,
    OrderType,
    PaymentMethod,
)
from app.modules.customer.schemas import CustomerAddressResponse


class DeliveryAttemptAction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    attempt: int = Field(default=1, strict=True, ge=1)


class OrderItemBase(BaseModel):
    product_id: int
    quantity: int = Field(default=1, ge=1, le=200)
    unit_price: Decimal = Field(ge=0, max_digits=10, decimal_places=2)

class OrderItemCreate(OrderItemBase):
    pass

class OrderItemResponse(OrderItemBase):
    model_config = ConfigDict(from_attributes=True)
    id: int
    total_price: Decimal
    product_name: str | None = None

class AppliedOfferResponse(BaseModel):
    code: str
    display_name: str | None = None
    discount_type: DiscountType
    discount_value: Decimal
    discount_amount: Decimal
    rules: dict[str, Any] = Field(default_factory=dict)

class OrderBase(BaseModel):
    customer_id: int | None = None
    customer_phone: str | None = None
    customer_name: str | None = None
    order_type: OrderType
    source: OrderSource = Field(OrderSource.ONLINE, validation_alias=AliasChoices("source", "order_source"))
    customer_notes: str | None = Field(default=None, max_length=1000)
    internal_notes: str | None = Field(default=None, max_length=1000)
    payment_method: PaymentMethod = PaymentMethod.CASH
    is_printed: bool = False

class OrderCreate(OrderBase):
    customer_phone: str | None = Field(default=None, max_length=20)
    customer_name: str | None = Field(default=None, max_length=100)
    items: list[OrderItemCreate] = Field(max_length=100)
    cash_received: bool = False
    digital_payment_verified: bool = False
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=100)
    device_id: UUID4 | None = None
    address_id: int | None = None
    customer_address: str | None = Field(default=None, max_length=500)
    delivery_person_id: int | None = None
    delivery_fee: Decimal = Field(default=Decimal("0.00"), ge=0, max_digits=10, decimal_places=2)
    offer_code: str | None = None
    loyalty_rule_id: UUID | None = None
    loyalty_expected_points: int | None = Field(default=None, ge=1)
    loyalty_expected_value: Decimal | None = Field(default=None, gt=0, max_digits=10, decimal_places=2)
    manual_discount_type: DiscountType | None = None
    manual_discount_value: Decimal | None = Field(default=None, gt=0, max_digits=10, decimal_places=2)
    discount_reason: str | None = Field(default=None, max_length=255)
    order_number: str | None = Field(default=None, max_length=48)
    order_date: date | None = None
    
    @field_validator('customer_id', 'address_id', 'delivery_person_id', mode='before')
    @classmethod
    def convert_zero_to_none(cls, v):
        if v == 0:
            return None
        return v

    @model_validator(mode='after')
    def validate_discount_rules(self):
        if self.cash_received and (
            self.source != OrderSource.CASHIER
            or self.payment_method != PaymentMethod.CASH
            or self.order_type not in (OrderType.HALL, OrderType.TAKEAWAY)
        ):
            raise ValueError("تأكيد النقد عند إنشاء الطلب متاح للصالة والتيك أواي النقدي فقط")
        if self.digital_payment_verified and (
            self.source != OrderSource.CASHIER
            or self.payment_method not in (PaymentMethod.INSTAPAY, PaymentMethod.WALLET)
        ):
            raise ValueError("تأكيد التحويل متاح لطلب الكاشير الرقمي فقط")
        if (self.manual_discount_type is None) != (self.manual_discount_value is None):
            raise ValueError("Manual discount type and value must be provided together")
        if self.manual_discount_type == DiscountType.PERCENTAGE and self.manual_discount_value > Decimal(100):
            raise ValueError("Manual percentage discount cannot exceed 100%")
        if self.offer_code and self.manual_discount_type:
            raise ValueError("An offer and a manual discount cannot be combined")
        if self.loyalty_rule_id and (self.loyalty_expected_points is None or self.loyalty_expected_value is None):
            raise ValueError("اختر مكافأة النقاط بعد تحديث رصيدك")
        if not self.loyalty_rule_id and (self.loyalty_expected_points is not None or self.loyalty_expected_value is not None):
            raise ValueError("حدد قاعدة النقاط قبل إرسال قيمتها")
        return self

class OrderUpdate(BaseModel):
    order_status: OrderStatus | None = None
    digital_payment_verified: bool = False
    delivery_person_id: int | None = None
    internal_notes: str | None = None
    is_printed: bool | None = None

    @field_validator('delivery_person_id', mode='before')
    @classmethod
    def convert_zero_to_none(cls, v):
        if v == 0:
            return None
        return v


class CancellationDecision(BaseModel):
    approve: bool


class CancellationRequestResponse(BaseModel):
    id: int
    order_id: int
    order_number: str
    requester_name: str
    status: str
    requested_at: datetime

    @field_validator("requested_at", mode="before")
    @classmethod
    def display_requested_time(cls, value):
        return order_time_in_cairo(value) if isinstance(value, datetime) and value.tzinfo is None else value

class OrderUpdateFull(BaseModel):
    """Comprehensive order update schema for patch endpoint."""
    order_type: OrderType | None = None
    delivery_person_id: int | None = None
    customer_name: str | None = Field(default=None, max_length=100)
    customer_phone: str | None = Field(default=None, max_length=20)
    customer_notes: str | None = Field(default=None, max_length=1000)
    internal_notes: str | None = Field(default=None, max_length=1000)
    address_id: int | None = None
    customer_address: str | None = Field(default=None, max_length=500)
    customer_id: int | None = None
    delivery_fee: Decimal | None = Field(default=None, ge=0, max_digits=10, decimal_places=2)
    items: list[OrderItemCreate] | None = Field(default=None, max_length=100)
    manual_discount_type: DiscountType | None = None
    manual_discount_value: Decimal | None = Field(default=None, gt=0, max_digits=10, decimal_places=2)
    discount_reason: str | None = Field(default=None, max_length=255)
    payment_method: PaymentMethod | None = None
    digital_payment_verified: bool = False
    is_printed: bool | None = None

    @field_validator('delivery_person_id', 'address_id', mode='before')
    @classmethod
    def convert_zero_to_none(cls, v):
        if v == 0:
            return None
        return v

    @model_validator(mode='after')
    def validate_percentage_discount(self):
        for name in ("payment_method", "is_printed"):
            if name in self.model_fields_set and getattr(self, name) is None:
                raise ValueError(f"{name} cannot be null")
        if self.manual_discount_type == DiscountType.PERCENTAGE and self.manual_discount_value is not None and self.manual_discount_value > Decimal(100):
            raise ValueError("Manual percentage discount cannot exceed 100%")
        return self

class OrderResponse(OrderBase):
    model_config = ConfigDict(from_attributes=True)
    id: int
    order_number: str
    order_date: date
    created_at: datetime
    updated_at: datetime | None = None
    order_status: OrderStatus
    digital_payment_verified_at: datetime | None = None
    digital_payment_verified_by_user_id: int | None = None
    subtotal: Decimal
    discount_amount: Decimal
    discount_type: DiscountType | None = None
    discount_value: Decimal | None = None
    discount_reason: str | None = None
    applied_offer: AppliedOfferResponse | None = None
    delivery_fee: Decimal
    total_amount: Decimal
    loyalty_reward_type: str | None = None
    loyalty_points_spent: int = 0
    loyalty_discount_amount: Decimal = Decimal("0.00")
    loyalty_product_id: int | None = None
    loyalty_product_name: str | None = None
    loyalty_variant_name: str | None = None
    loyalty_status: str | None = None
    items: list[OrderItemResponse]
    creator_name: str | None = None
    delivery_person_name: str | None = None
    delivery_ready_at: datetime | None = None
    delivery_app_enabled: bool = Field(default_factory=lambda: settings.delivery_app_enabled)
    delivery_person_id: int | None = None
    address_id: int | None = None
    customer_address: str | None = None
    address: CustomerAddressResponse | None = None
    modifications: list["OrderModificationResponse"] = []

    @field_validator("created_at", "updated_at", mode="before")
    @classmethod
    def display_order_time(cls, value):
        return order_time_in_cairo(value) if isinstance(value, datetime) and value.tzinfo is None else value

    @model_validator(mode='after')
    def validate_financial_integrity(self):
        if self.discount_amount < Decimal("0.00"):
            raise ValueError("Discount cannot be negative")
        if self.discount_amount > self.subtotal:
            raise ValueError("Discount cannot exceed subtotal")
        if self.total_amount < Decimal("0.00"):
            raise ValueError("Total cannot be negative")
        return self


class OrderModificationResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    changed_by_user_id: int | None = None
    changed_at: datetime
    changes: list[str]  # We will store a list of string messages

    @field_validator("changed_at", mode="before")
    @classmethod
    def display_change_time(cls, value):
        return order_time_in_cairo(value) if isinstance(value, datetime) and value.tzinfo is None else value

# Resolve forward reference for OrderResponse.modifications
OrderResponse.model_rebuild()

class OrderDetailResponse(OrderResponse):
    created_by_user_id: int | None = None
    delivery_person_id: int | None = None
    updated_at: datetime
    internal_notes: str | None = None
    modifications: list[OrderModificationResponse] = []


class OrderListResponse(BaseModel):
    total: int
    page: int
    page_size: int
    orders: list[OrderResponse]


class DashboardOrderResponse(BaseModel):
    """Lean order shape used by the operational dashboard."""

    model_config = ConfigDict(from_attributes=True)
    id: int
    order_number: str
    customer_name: str | None = None
    order_type: OrderType
    order_status: OrderStatus
    total_amount: Decimal
    loyalty_reward_type: str | None = None
    loyalty_points_spent: int = 0
    loyalty_discount_amount: Decimal = Decimal("0.00")
    loyalty_product_id: int | None = None
    loyalty_product_name: str | None = None
    loyalty_variant_name: str | None = None
    loyalty_status: str | None = None
    created_at: datetime
    updated_at: datetime | None = None
    items: list[OrderItemResponse]

    @field_validator("created_at", "updated_at", mode="before")
    @classmethod
    def display_order_time(cls, value):
        return order_time_in_cairo(value) if isinstance(value, datetime) and value.tzinfo is None else value


class DashboardOrderListResponse(BaseModel):
    total: int
    page: int
    page_size: int
    orders: list[DashboardOrderResponse]


class CancellationDecisionResponse(BaseModel):
    status: str
    order_id: int | None = None


class CancellationRequestCreatedResponse(BaseModel):
    request_id: int
    status: str


class DashboardStatsResponse(BaseModel):
    total_count: int
    total_sales: float
    total_expenses: float
    net_profit: float
    yesterday_sales: float
    sales_change_percent: float | None = None
    comparison_date: str
    comparison_label: str
    completed_count: int
    cancelled_count: int
    active_count: int
    is_holiday: bool
    holiday_name: str | None = None


class RiderStatItem(BaseModel):
    id: int
    name: str
    username: str
    phone: str
    availability: str
    can_assign: bool
    active_orders: int
    delivered_orders: int
    total_orders: int
    total_amount: float
    order_value: float
    cash_amount: float
    digital_amount: float
    delivery_fees: float
    order_numbers: list[str]


class OperationalDeliveryOrder(BaseModel):
    id: int
    order_number: str
    customer_name: str
    customer_phone: str | None = None
    customer_address: str | None = None
    status: str
    payment_method: str
    total_amount: float
    delivery_fee: float
    rider_id: int | None = None
    rider_name: str | None = None
    delivery_ready_at: datetime | None = None
    created_at: str
    age_minutes: int


class RiderStatsSummary(BaseModel):
    active_riders: int
    available_riders: int
    unassigned_orders: int
    assigned_orders: int
    total_delivery_orders: int
    cancelled_delivery_orders: int
    orders_value: float
    out_for_delivery: int
    delivered_orders: int
    cash_to_collect: float


class RiderStatsResponse(BaseModel):
    delivery_app_enabled: bool
    business_day_start: str
    business_date: str
    stats: list[RiderStatItem]
    orders: list[OperationalDeliveryOrder]
    summary: RiderStatsSummary
