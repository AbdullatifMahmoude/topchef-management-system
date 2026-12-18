import { useEffect, useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import {
  ChevronDown,
  ChevronUp,
  CreditCard,
  Loader2,
  Minus,
  Plus,
  Printer,
  ShoppingBag,
  Trash2,
  UserCheck,
  Wallet,
} from "lucide-react";
import { AnimatePresence, motion } from "motion/react";

import { AlertBanner } from "@/components/ui/AlertBanner";
import { Button } from "@/components/ui/Button";
import { EASE_SMOOTH, SPRING_SNAPPY } from "@/components/ui/Motion";
import { useToast } from "@/components/ui/Toast";
import { toFriendlyArabicError } from "@/lib/errors";
import {
  createOrder,
  formatMoney,
  lookupCustomerByPhone,
  markOrderPrinted,
  previewPricing,
} from "../api";
import { printOrderReceipt } from "../printAgent";
import type {
  AssignableDeliveryUser,
  CartItem,
  DiscountType,
  OrderType,
  PaymentMethod,
  PricingResult,
} from "../types";

interface CartPanelProps {
  items: CartItem[];
  riders: AssignableDeliveryUser[];
  isCashier: boolean;
  externalOfferCode: string | null;
  onConsumeExternalOffer: () => void;
  onChangeQty: (key: string, delta: number) => void;
  onRemoveItem: (key: string) => void;
  onClearCart: () => void;
  onOrderCreated: () => void;
}

const ORDER_TYPES: { id: OrderType; label: string }[] = [
  { id: "takeaway", label: "تيك أواي" },
  { id: "hall", label: "صالة" },
  { id: "delivery", label: "دليفري" },
  { id: "phone_reservation", label: "حجز تليفون" },
];

const PAYMENT_METHODS: { id: PaymentMethod; label: string; icon: typeof Wallet; cashierOnly?: boolean }[] = [
  { id: "cash", label: "نقدي", icon: Wallet },
  { id: "instapay", label: "InstaPay", icon: CreditCard, cashierOnly: true },
  { id: "wallet", label: "محفظة", icon: CreditCard, cashierOnly: true },
];

function createIdempotencyKey(): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return crypto.randomUUID();
  }
  return `pos-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
}

export function CartPanel({
  items,
  riders,
  isCashier,
  externalOfferCode,
  onConsumeExternalOffer,
  onChangeQty,
  onRemoveItem,
  onClearCart,
  onOrderCreated,
}: CartPanelProps) {
  const toast = useToast();

  const [orderType, setOrderType] = useState<OrderType>("takeaway");
  const [paymentMethod, setPaymentMethod] = useState<PaymentMethod>("cash");
  const [cashReceived, setCashReceived] = useState(false);
  const [digitalVerified, setDigitalVerified] = useState(false);

  const [customerPhone, setCustomerPhone] = useState("");
  const [customerName, setCustomerName] = useState("");
  const [customerAddress, setCustomerAddress] = useState("");
  const [savedAddresses, setSavedAddresses] = useState<string[]>([]);
  const [lookingUpCustomer, setLookingUpCustomer] = useState(false);
  const [deliveryPersonId, setDeliveryPersonId] = useState<string>("");
  const [feeInput, setFeeInput] = useState("0");

  const [extrasOpen, setExtrasOpen] = useState(false);
  const [notes, setNotes] = useState("");
  const [offerCode, setOfferCode] = useState("");
  const [manualDiscountType, setManualDiscountType] = useState<DiscountType | "">("");
  const [manualDiscountValue, setManualDiscountValue] = useState("");
  const [discountReason, setDiscountReason] = useState("");

  const [pricing, setPricing] = useState<PricingResult | null>(null);
  const [pricingError, setPricingError] = useState<string | null>(null);
  const [submitError, setSubmitError] = useState<string | null>(null);
  const [idempotencyKey, setIdempotencyKey] = useState<string>(createIdempotencyKey);

  // Sync offer code clicked from the Offers Strip
  useEffect(() => {
    if (!externalOfferCode) return;
    setOfferCode(externalOfferCode);
    setManualDiscountType("");
    setManualDiscountValue("");
    setExtrasOpen(true);
    onConsumeExternalOffer();
    toast.info(`تم تطبيق كود ${externalOfferCode}`);
  }, [externalOfferCode, onConsumeExternalOffer, toast]);

  // Reset payment confirmation checkboxes when order type / method changes
  useEffect(() => {
    if (paymentMethod !== "cash" || (orderType !== "hall" && orderType !== "takeaway")) {
      setCashReceived(false);
    }
    if (paymentMethod === "cash") {
      setDigitalVerified(false);
    }
  }, [orderType, paymentMethod]);

  const needsCustomer = orderType === "delivery" || orderType === "phone_reservation";
  const needsFee = orderType === "delivery" || orderType === "hall";
  const parsedFee = needsFee ? Math.max(0, Number(feeInput) || 0) : 0;

  // Auto-lookup customer by 11-digit Egyptian phone
  const cleanPhone = customerPhone.replace(/\D/g, "");
  const customerQuery = useQuery({
    queryKey: ["cashier", "customer-lookup", cleanPhone],
    queryFn: () => lookupCustomerByPhone(cleanPhone),
    enabled: needsCustomer && cleanPhone.length === 11,
    staleTime: 30_000,
  });

  useEffect(() => {
    setLookingUpCustomer(customerQuery.isFetching);
    const found = customerQuery.data;
    if (found) {
      if (!customerName.trim()) setCustomerName(found.name);
      const addrs = (found.addresses ?? []).map((a) => a.address);
      setSavedAddresses(addrs);
      if (!customerAddress.trim() && addrs.length > 0) {
        setCustomerAddress(addrs[0]);
      }
    } else if (cleanPhone.length !== 11) {
      setSavedAddresses([]);
    }
  }, [customerQuery.data, customerQuery.isFetching, cleanPhone]);

  // Live debounced pricing preview from backend
  const rawSubtotal = items.reduce((sum, item) => sum + item.unitPrice * item.quantity, 0);
  useEffect(() => {
    if (items.length === 0) {
      setPricing(null);
      setPricingError(null);
      return;
    }

    const timer = window.setTimeout(async () => {
      try {
        const discountNum =
          manualDiscountType && Number(manualDiscountValue) > 0
            ? Number(manualDiscountValue)
            : undefined;
        const result = await previewPricing({
          items: items.map((item) => ({
            product_id: item.productId,
            quantity: item.quantity,
            unit_price: item.unitPrice.toFixed(2),
          })),
          order_type: orderType,
          source: "cashier",
          delivery_fee: parsedFee.toFixed(2),
          offer_code: !discountNum && offerCode.trim() ? offerCode.trim().toUpperCase() : undefined,
          customer_phone: cleanPhone.length === 11 ? cleanPhone : undefined,
          manual_discount_type: discountNum ? manualDiscountType || undefined : undefined,
          manual_discount_value: discountNum ? discountNum.toFixed(2) : undefined,
        });
        setPricing(result);
        setPricingError(null);
      } catch (err) {
        setPricing(null);
        setPricingError(toFriendlyArabicError(err).message);
      }
    }, 250);

    return () => window.clearTimeout(timer);
  }, [items, orderType, parsedFee, offerCode, manualDiscountType, manualDiscountValue, cleanPhone]);

  const submitMutation = useMutation({
    mutationFn: async () => {
      if (items.length === 0) {
        throw new Error("أضف صنف واحد على الأقل الأول.");
      }
      if (orderType === "delivery") {
        if (!deliveryPersonId) throw new Error("اختار مندوب توصيل قبل ما تأكد الطلب.");
        if (!customerName.trim()) throw new Error("اكتب اسم العميل.");
        if (cleanPhone.length !== 11) throw new Error("رقم تليفون العميل لازم يكون 11 رقم.");
        if (!customerAddress.trim()) throw new Error("اكتب عنوان التوصيل.");
      }
      if (
        isCashier &&
        (paymentMethod === "instapay" || paymentMethod === "wallet") &&
        !digitalVerified
      ) {
        throw new Error("أكد الأول إن مبلغ التحويل وصل لحساب المطعم.");
      }

      const discountNum =
        manualDiscountType && Number(manualDiscountValue) > 0
          ? Number(manualDiscountValue)
          : undefined;

      const created = await createOrder({
        order_type: orderType,
        source: "cashier",
        is_printed: false,
        payment_method: paymentMethod,
        cash_received: isCashier && paymentMethod === "cash" && (orderType === "hall" || orderType === "takeaway") && cashReceived,
        digital_payment_verified:
          isCashier && (paymentMethod === "instapay" || paymentMethod === "wallet") && digitalVerified,
        idempotency_key: idempotencyKey,
        delivery_fee: parsedFee.toFixed(2),
        delivery_person_id: orderType === "delivery" ? Number(deliveryPersonId) : undefined,
        customer_phone: cleanPhone || undefined,
        customer_name: customerName.trim() || undefined,
        customer_address: needsCustomer ? customerAddress.trim() || undefined : undefined,
        customer_notes: notes.trim() || undefined,
        offer_code: !discountNum && offerCode.trim() ? offerCode.trim().toUpperCase() : undefined,
        manual_discount_type: discountNum ? manualDiscountType || undefined : undefined,
        manual_discount_value: discountNum ? discountNum.toFixed(2) : undefined,
        discount_reason: discountNum && discountReason.trim() ? discountReason.trim() : undefined,
        items: items.map((item) => ({
          product_id: item.productId,
          quantity: item.quantity,
          unit_price: item.unitPrice.toFixed(2),
        })),
      });

      const printResult = await printOrderReceipt(created);
      if (printResult.ok) {
        await markOrderPrinted(created.id).catch(() => undefined);
      }
      return { order: created, printResult };
    },
    onSuccess: ({ order, printResult }) => {
      setSubmitError(null);
      onOrderCreated();
      onClearCart();
      setCustomerPhone("");
      setCustomerName("");
      setCustomerAddress("");
      setSavedAddresses([]);
      setDeliveryPersonId("");
      setFeeInput("0");
      setNotes("");
      setOfferCode("");
      setManualDiscountType("");
      setManualDiscountValue("");
      setDiscountReason("");
      setCashReceived(false);
      setDigitalVerified(false);
      setPricing(null);
      setIdempotencyKey(createIdempotencyKey());

      if (printResult.ok) {
        toast.success(
          `اتسجل الطلب #${order.order_number} واتطبع!`,
          `الإجمالي: ${formatMoney(order.total_amount)} ج.م`,
        );
      } else {
        toast.warning(
          `اتسجل الطلب #${order.order_number} بس الطباعة فشلت`,
          printResult.errorMessage,
        );
      }
    },
    onError: (err) => {
      if (err instanceof Error && err.name !== "ApiError") {
        setSubmitError(err.message);
        return;
      }
      const friendly = toFriendlyArabicError(err);
      setSubmitError(friendly.message);
    },
  });

  const displaySubtotal = pricing ? Number(pricing.subtotal) : rawSubtotal;
  const displayDiscount = pricing ? Number(pricing.discount_amount) : 0;
  const displayFee = pricing ? Number(pricing.delivery_fee) : parsedFee;
  const displayTotal = pricing ? Number(pricing.total_amount) : Math.max(0, rawSubtotal + parsedFee);
  const visiblePayments = PAYMENT_METHODS.filter((p) => !p.cashierOnly || isCashier);

  return (
    <aside
      style={{ boxShadow: "var(--shadow-card)" }}
      className="flex w-full shrink-0 flex-col overflow-hidden rounded-[24px] border border-[var(--border)] bg-[var(--surface-card)] lg:sticky lg:top-[88px] lg:max-h-[calc(100vh-108px)] lg:w-[410px] xl:w-[435px]"
    >
      {/* Header */}
      <div className="flex items-center justify-between border-b border-[var(--border)] px-5 py-4">
        <div className="flex items-center gap-2.5">
          <span className="flex h-9 w-9 items-center justify-center rounded-xl bg-[var(--primary-soft)] text-[var(--primary)]">
            <ShoppingBag className="h-[18px] w-[18px]" aria-hidden="true" />
          </span>
          <div>
            <h2 className="text-[16px] font-bold text-[var(--text-primary)]">الطلب الحالي</h2>
            <p className="text-[11.5px] text-[var(--text-subtle)] tabular-nums">
              {items.reduce((s, i) => s + i.quantity, 0)} صنف في السلة
            </p>
          </div>
        </div>

        {items.length > 0 && (
          <button
            type="button"
            onClick={() => {
              onClearCart();
              setSubmitError(null);
            }}
            className="inline-flex items-center gap-1 rounded-lg px-2.5 py-1.5 text-[12px] font-semibold text-[var(--error)] transition-colors hover:bg-[var(--error-soft)]"
          >
            <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
            مسح
          </button>
        )}
      </div>

      {/* Scrollable Body */}
      <div className="flex-1 space-y-4 overflow-y-auto px-5 py-4">
        {/* Order Type Pills */}
        <div className="grid grid-cols-4 gap-1.5 rounded-2xl bg-[var(--surface-muted)] p-1">
          {ORDER_TYPES.map((type) => {
            const active = orderType === type.id;
            return (
              <button
                key={type.id}
                type="button"
                onClick={() => setOrderType(type.id)}
                className={[
                  "relative rounded-xl py-2 text-[12px] font-semibold transition-colors",
                  active ? "text-white" : "text-[var(--text-muted)] hover:text-[var(--text-primary)]",
                ].join(" ")}
              >
                {active && (
                  <motion.span
                    layoutId="cart-order-type"
                    transition={SPRING_SNAPPY}
                    className="absolute inset-0 rounded-xl bg-[var(--primary)] shadow-sm"
                  />
                )}
                <span className="relative z-10">{type.label}</span>
              </button>
            );
          })}
        </div>

        {/* Cart Items */}
        {items.length === 0 ? (
          <div className="flex flex-col items-center justify-center rounded-2xl border border-dashed border-[var(--border)] bg-[var(--surface-muted)]/45 py-10 text-center">
            <ShoppingBag className="h-8 w-8 text-[var(--text-subtle)]/60" aria-hidden="true" />
            <p className="mt-2.5 text-[14px] font-semibold text-[var(--text-primary)]">
              السلة فاضية لسه
            </p>
            <p className="mt-0.5 text-[12px] text-[var(--text-muted)]">
              دوس على أي صنف من المنيو عشان يتضاف فوراً
            </p>
          </div>
        ) : (
          <div className="space-y-2">
            <AnimatePresence initial={false}>
              {items.map((item) => (
                <motion.div
                  key={item.key}
                  layout
                  initial={{ opacity: 0, y: 10, scale: 0.98 }}
                  animate={{ opacity: 1, y: 0, scale: 1 }}
                  exit={{ opacity: 0, x: 20, scale: 0.95 }}
                  transition={{ duration: 0.2, ease: EASE_SMOOTH }}
                  className="flex items-center gap-3 rounded-2xl border border-[var(--border-subtle)] bg-[var(--surface-muted)]/60 px-3 py-2.5"
                >
                  <div className="min-w-0 flex-1">
                    <p className="truncate text-[13.5px] font-bold text-[var(--text-primary)]">
                      {item.productName}
                    </p>
                    <p className="text-[11.5px] text-[var(--text-subtle)] tabular-nums">
                      {item.variantName} • {formatMoney(item.unitPrice)} ج.م
                    </p>
                  </div>

                  <div className="flex items-center gap-1 rounded-xl border border-[var(--border)] bg-[var(--surface-card)] p-0.5">
                    <button
                      type="button"
                      onClick={() => onChangeQty(item.key, -1)}
                      aria-label="تقليل الكمية"
                      className="flex h-7 w-7 items-center justify-center rounded-lg text-[var(--text-muted)] hover:bg-[var(--surface-muted)] hover:text-[var(--error)]"
                    >
                      <Minus className="h-3.5 w-3.5" />
                    </button>
                    <span className="min-w-[24px] text-center text-[13px] font-bold text-[var(--text-primary)] tabular-nums">
                      {item.quantity}
                    </span>
                    <button
                      type="button"
                      onClick={() => onChangeQty(item.key, 1)}
                      aria-label="زيادة الكمية"
                      className="flex h-7 w-7 items-center justify-center rounded-lg text-[var(--text-muted)] hover:bg-[var(--surface-muted)] hover:text-[var(--primary)]"
                    >
                      <Plus className="h-3.5 w-3.5" />
                    </button>
                  </div>

                  <span className="min-w-[54px] text-end text-[13px] font-bold text-[var(--text-primary)] tabular-nums">
                    {formatMoney(item.unitPrice * item.quantity)}
                  </span>

                  <button
                    type="button"
                    onClick={() => onRemoveItem(item.key)}
                    aria-label="حذف الصنف"
                    className="rounded-lg p-1 text-[var(--text-subtle)] hover:text-[var(--error)]"
                  >
                    <Trash2 className="h-3.5 w-3.5" />
                  </button>
                </motion.div>
              ))}
            </AnimatePresence>
          </div>
        )}

        {/* Payment Method */}
        <div className="space-y-2.5">
          <p className="text-[12.5px] font-semibold text-[var(--text-muted)]">طريقة الدفع</p>
          <div className="grid grid-cols-3 gap-2">
            {visiblePayments.map((method) => {
              const Icon = method.icon;
              const active = paymentMethod === method.id;
              return (
                <button
                  key={method.id}
                  type="button"
                  onClick={() => setPaymentMethod(method.id)}
                  className={[
                    "flex h-10 items-center justify-center gap-1.5 rounded-xl border text-[12.5px] font-semibold transition-all",
                    active
                      ? "border-[var(--primary)] bg-[var(--primary-soft)] text-[var(--primary)]"
                      : "border-[var(--border)] bg-[var(--surface-muted)] text-[var(--text-muted)] hover:text-[var(--text-primary)]",
                  ].join(" ")}
                >
                  <Icon className="h-3.5 w-3.5" aria-hidden="true" />
                  <span>{method.label}</span>
                </button>
              );
            })}
          </div>

          {isCashier && paymentMethod === "cash" && (orderType === "hall" || orderType === "takeaway") && (
            <label className="flex cursor-pointer items-center gap-2 rounded-xl border border-[var(--border)] bg-[var(--surface-muted)]/60 px-3 py-2 text-[12.5px] text-[var(--text-primary)]">
              <input
                type="checkbox"
                checked={cashReceived}
                onChange={(e) => setCashReceived(e.target.checked)}
                className="h-4 w-4 accent-[var(--primary)]"
              />
              <span>استلمت النقد فعلياً من العميل الآن</span>
            </label>
          )}

          {isCashier && (paymentMethod === "instapay" || paymentMethod === "wallet") && (
            <label className="flex cursor-pointer items-center gap-2 rounded-xl border border-[var(--warning-border)] bg-[var(--warning-soft)] px-3 py-2 text-[12.5px] font-medium text-[var(--warning)]">
              <input
                type="checkbox"
                checked={digitalVerified}
                onChange={(e) => setDigitalVerified(e.target.checked)}
                className="h-4 w-4 accent-[var(--primary)]"
              />
              <span>تأكدت إن مبلغ التحويل وصل لحساب المطعم</span>
            </label>
          )}
        </div>

        {/* Conditional Delivery / Reservation / Fee fields */}
        <AnimatePresence initial={false}>
          {(needsCustomer || needsFee) && (
            <motion.div
              initial={{ opacity: 0, y: -6 }}
              animate={{ opacity: 1, y: 0 }}
              exit={{ opacity: 0, y: -6 }}
              transition={{ duration: 0.2, ease: EASE_SMOOTH }}
              className="space-y-2.5 rounded-2xl border border-[var(--border)] bg-[var(--surface-muted)]/45 p-3.5"
            >
              {needsCustomer && (
                <>
                  <div className="relative">
                    <input
                      type="tel"
                      inputMode="numeric"
                      value={customerPhone}
                      onChange={(e) => setCustomerPhone(e.target.value)}
                      placeholder="رقم موبايل العميل (11 رقم)"
                      className="h-10 w-full rounded-xl border border-[var(--border)] bg-[var(--surface-card)] px-3.5 text-[13.5px] text-[var(--text-primary)] outline-none focus:border-[var(--primary)]"
                    />
                    {lookingUpCustomer && (
                      <Loader2 className="absolute end-3 top-1/2 h-4 w-4 -translate-y-1/2 animate-spin text-[var(--primary)]" />
                    )}
                    {!lookingUpCustomer && customerQuery.data && (
                      <UserCheck className="absolute end-3 top-1/2 h-4 w-4 -translate-y-1/2 text-[var(--success)]" />
                    )}
                  </div>

                  <input
                    type="text"
                    value={customerName}
                    onChange={(e) => setCustomerName(e.target.value)}
                    placeholder="اسم العميل"
                    className="h-10 w-full rounded-xl border border-[var(--border)] bg-[var(--surface-card)] px-3.5 text-[13.5px] text-[var(--text-primary)] outline-none focus:border-[var(--primary)]"
                  />

                  <input
                    type="text"
                    list="saved-customer-addresses"
                    value={customerAddress}
                    onChange={(e) => setCustomerAddress(e.target.value)}
                    placeholder={orderType === "delivery" ? "عنوان التوصيل بالتفصيل" : "عنوان العميل (اختياري)"}
                    className="h-10 w-full rounded-xl border border-[var(--border)] bg-[var(--surface-card)] px-3.5 text-[13.5px] text-[var(--text-primary)] outline-none focus:border-[var(--primary)]"
                  />
                  {savedAddresses.length > 0 && (
                    <datalist id="saved-customer-addresses">
                      {savedAddresses.map((addr) => (
                        <option key={addr} value={addr} />
                      ))}
                    </datalist>
                  )}

                  {orderType === "delivery" && (
                    <select
                      value={deliveryPersonId}
                      onChange={(e) => setDeliveryPersonId(e.target.value)}
                      className="h-10 w-full rounded-xl border border-[var(--border)] bg-[var(--surface-card)] px-3 text-[13.5px] text-[var(--text-primary)] outline-none focus:border-[var(--primary)]"
                    >
                      <option value="">اختار مندوب التوصيل...</option>
                      {riders.map((rider) => (
                        <option key={rider.id} value={rider.id}>
                          {rider.full_name || rider.username}
                          {rider.on_delivery ? " (معاه أوردر)" : ""}
                        </option>
                      ))}
                    </select>
                  )}
                </>
              )}

              {needsFee && (
                <div className="flex items-center justify-between gap-3">
                  <span className="text-[12.5px] font-medium text-[var(--text-muted)]">
                    {orderType === "delivery" ? "رسوم التوصيل (ج.م)" : "خدمة الصالة (ج.م)"}
                  </span>
                  <input
                    type="number"
                    min="0"
                    step="1"
                    value={feeInput}
                    onChange={(e) => setFeeInput(e.target.value)}
                    className="h-9 w-24 rounded-xl border border-[var(--border)] bg-[var(--surface-card)] px-3 text-center text-[13.5px] font-bold text-[var(--text-primary)] tabular-nums outline-none focus:border-[var(--primary)]"
                  />
                </div>
              )}
            </motion.div>
          )}
        </AnimatePresence>

        {/* Collapsible Notes / Offer / Discount */}
        <div className="overflow-hidden rounded-2xl border border-[var(--border)]">
          <button
            type="button"
            onClick={() => setExtrasOpen((prev) => !prev)}
            className="flex w-full items-center justify-between bg-[var(--surface-muted)]/50 px-3.5 py-2.5 text-[12.5px] font-semibold text-[var(--text-muted)] hover:text-[var(--text-primary)]"
          >
            <span>ملاحظات / كود عرض / خصم إضافي</span>
            {extrasOpen ? <ChevronUp className="h-4 w-4" /> : <ChevronDown className="h-4 w-4" />}
          </button>

          <AnimatePresence initial={false}>
            {extrasOpen && (
              <motion.div
                initial={{ opacity: 0, y: -4 }}
                animate={{ opacity: 1, y: 0 }}
                exit={{ opacity: 0, y: -4 }}
                transition={{ duration: 0.18, ease: EASE_SMOOTH }}
                className="space-y-2.5 border-t border-[var(--border)] p-3.5"
              >
                <textarea
                  rows={2}
                  value={notes}
                  onChange={(e) => setNotes(e.target.value)}
                  maxLength={500}
                  placeholder="ملاحظات على الفاتورة (اختياري)..."
                  className="w-full rounded-xl border border-[var(--border)] bg-[var(--surface-muted)] px-3 py-2 text-[13px] text-[var(--text-primary)] outline-none focus:border-[var(--primary)] focus:bg-[var(--surface-card)]"
                />

                <input
                  type="text"
                  dir="ltr"
                  value={offerCode}
                  onChange={(e) => {
                    setOfferCode(e.target.value.toUpperCase());
                    if (e.target.value.trim()) {
                      setManualDiscountType("");
                      setManualDiscountValue("");
                    }
                  }}
                  placeholder="كود العرض (اختياري)"
                  className="h-9 w-full rounded-xl border border-[var(--border)] bg-[var(--surface-muted)] px-3 text-[13px] font-semibold uppercase text-[var(--text-primary)] outline-none focus:border-[var(--primary)] focus:bg-[var(--surface-card)]"
                />

                <div className="grid grid-cols-2 gap-2">
                  <select
                    value={manualDiscountType}
                    onChange={(e) => {
                      const val = e.target.value as DiscountType | "";
                      setManualDiscountType(val);
                      if (val) setOfferCode("");
                    }}
                    className="h-9 rounded-xl border border-[var(--border)] bg-[var(--surface-muted)] px-2.5 text-[12.5px] text-[var(--text-primary)] outline-none focus:border-[var(--primary)]"
                  >
                    <option value="">بدون خصم يدوي</option>
                    <option value="fixed">مبلغ ثابت</option>
                    <option value="percentage">نسبة %</option>
                  </select>
                  <input
                    type="number"
                    min="0"
                    step="0.5"
                    disabled={!manualDiscountType}
                    value={manualDiscountValue}
                    onChange={(e) => setManualDiscountValue(e.target.value)}
                    placeholder="قيمة الخصم"
                    className="h-9 rounded-xl border border-[var(--border)] bg-[var(--surface-muted)] px-3 text-[13px] text-[var(--text-primary)] tabular-nums outline-none focus:border-[var(--primary)] disabled:opacity-50"
                  />
                </div>

                {manualDiscountType && (
                  <input
                    type="text"
                    value={discountReason}
                    onChange={(e) => setDiscountReason(e.target.value)}
                    placeholder="سبب الخصم (اختياري)"
                    className="h-9 w-full rounded-xl border border-[var(--border)] bg-[var(--surface-muted)] px-3 text-[12.5px] text-[var(--text-primary)] outline-none focus:border-[var(--primary)]"
                  />
                )}
              </motion.div>
            )}
          </AnimatePresence>
        </div>

        <AnimatePresence initial={false}>
          {(submitError || pricingError) && (
            <AlertBanner
              key={submitError ?? pricingError}
              tone="error"
              title="راجع الطلب قبل التأكيد"
              message={submitError ?? pricingError ?? ""}
            />
          )}
        </AnimatePresence>
      </div>

      {/* Totals & Submit Footer */}
      <div className="border-t border-[var(--border)] bg-[var(--surface-muted)]/40 px-5 py-4">
        <div className="mb-3 space-y-1.5 text-[13px]">
          <div className="flex justify-between text-[var(--text-muted)]">
            <span>المجموع الفرعي</span>
            <span className="font-semibold tabular-nums">{formatMoney(displaySubtotal)} ج.م</span>
          </div>
          {displayDiscount > 0 && (
            <div className="flex justify-between text-[var(--success)]">
              <span>الخصم</span>
              <span className="font-semibold tabular-nums">- {formatMoney(displayDiscount)} ج.م</span>
            </div>
          )}
          {displayFee > 0 && (
            <div className="flex justify-between text-[var(--text-muted)]">
              <span>{orderType === "delivery" ? "التوصيل" : "خدمة الصالة"}</span>
              <span className="font-semibold tabular-nums">{formatMoney(displayFee)} ج.م</span>
            </div>
          )}
          <div className="flex items-center justify-between border-t border-[var(--border)] pt-2">
            <span className="text-[15px] font-bold text-[var(--text-primary)]">الإجمالي</span>
            <span className="text-[20px] font-bold text-[var(--primary)] tabular-nums">
              {formatMoney(displayTotal)} <span className="text-[13px] font-semibold">ج.م</span>
            </span>
          </div>
        </div>

        <Button
          fullWidth
          isLoading={submitMutation.isPending}
          loadingText="بنسجّل الطلب..."
          disabled={items.length === 0}
          leftIcon={<Printer className="h-[18px] w-[18px]" aria-hidden="true" />}
          onClick={() => {
            setSubmitError(null);
            submitMutation.mutate();
          }}
        >
          تأكيد الطلب وطباعة الفاتورة
        </Button>
      </div>
    </aside>
  );
}
