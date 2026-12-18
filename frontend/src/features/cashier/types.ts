import type { components } from "@/lib/api-schema";

export type CategoryResponse = components["schemas"]["CategoryResponse"];
export type ProductResponse = components["schemas"]["ProductResponse"];
export type VariantResponse = components["schemas"]["VariantResponse"];
export type PopularProductResponse = components["schemas"]["PopularProductResponse"];
export type OfferResponse = components["schemas"]["OfferResponse"];
export type AssignableDeliveryUser = components["schemas"]["AssignableDeliveryUser"];
export type CustomerResponse = components["schemas"]["CustomerResponse"];
export type OrderCreate = components["schemas"]["OrderCreate"];
export type OrderResponse = components["schemas"]["OrderResponse"];
export type OrderType = components["schemas"]["OrderType"];
export type PaymentMethod = components["schemas"]["PaymentMethod"];
export type DiscountType = components["schemas"]["DiscountType"];
export type PricingRequest = components["schemas"]["PricingRequest"];
export type PricingResult = components["schemas"]["PricingResult"];
export type CurrentShiftCashResponse = components["schemas"]["CurrentShiftCashResponse"];
export type ShiftCashUpdate = components["schemas"]["ShiftCashUpdate"];
export type ShiftReportItemResponse = components["schemas"]["ShiftReportItemResponse"];
export type CurrentExpenseListResponse = components["schemas"]["CurrentExpenseListResponse"];
export type CurrentExpenseCreateResponse = components["schemas"]["CurrentExpenseCreateResponse"];
export type ExpenseCreate = components["schemas"]["ExpenseCreate"];
export type ExpenseDeleteResponse = components["schemas"]["ExpenseDeleteResponse"];
export type MenuCheckoutSettings = components["schemas"]["MenuCheckoutSettings"];

export type CashierTab = "pos" | "online" | "all_orders" | "riders" | "expenses";

export interface CartItem {
  key: string;
  productId: number;
  productName: string;
  variantName: string;
  unitPrice: number;
  quantity: number;
}
