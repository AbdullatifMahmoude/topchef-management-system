import { ApiError, apiRequest } from "@/lib/api";
import { clearSession, getSession } from "@/lib/session";
import type {
  AssignableDeliveryUser,
  CategoryResponse,
  CurrentExpenseCreateResponse,
  CurrentExpenseListResponse,
  CurrentShiftCashResponse,
  CustomerResponse,
  ExpenseCreate,
  ExpenseDeleteResponse,
  MenuCheckoutSettings,
  OfferResponse,
  OrderCreate,
  OrderResponse,
  PopularProductResponse,
  PricingRequest,
  PricingResult,
  ProductResponse,
  ShiftCashUpdate,
  ShiftReportItemResponse,
} from "./types";

async function authedRequest<T>(path: string, options: Parameters<typeof apiRequest<T>>[1] = {}): Promise<T> {
  const token = getSession()?.token ?? null;
  try {
    return await apiRequest<T>(path, { ...options, token });
  } catch (err) {
    if (err instanceof ApiError && err.status === 401) {
      clearSession();
      window.location.replace("/");
    }
    throw err;
  }
}

export function fetchCategories(): Promise<CategoryResponse[]> {
  return authedRequest<CategoryResponse[]>("/menu/categories");
}

export function fetchProducts(): Promise<ProductResponse[]> {
  return authedRequest<ProductResponse[]>("/menu/products");
}

export function fetchPopularProducts(limit = 8): Promise<PopularProductResponse[]> {
  return authedRequest<PopularProductResponse[]>(`/menu/products/popular?limit=${limit}`);
}

export function fetchOffers(): Promise<OfferResponse[]> {
  return authedRequest<OfferResponse[]>("/offers/");
}

export function toggleProductDailyAvailability(productId: number): Promise<ProductResponse> {
  return authedRequest<ProductResponse>(`/menu/products/${productId}/daily-availability`, {
    method: "PATCH",
  });
}

export function fetchDeliveryRiders(): Promise<AssignableDeliveryUser[]> {
  return authedRequest<AssignableDeliveryUser[]>("/user/users/delivery");
}

export async function lookupCustomerByPhone(phone: string): Promise<CustomerResponse | null> {
  try {
    return await authedRequest<CustomerResponse>(`/customers/by-phone/${encodeURIComponent(phone)}`);
  } catch (err) {
    if (err instanceof ApiError && err.status === 404) {
      return null;
    }
    throw err;
  }
}

export function previewPricing(payload: PricingRequest): Promise<PricingResult> {
  return authedRequest<PricingResult>("/pricing/preview", {
    method: "POST",
    body: payload,
  });
}

export function createOrder(payload: OrderCreate): Promise<OrderResponse> {
  return authedRequest<OrderResponse>("/orders/", {
    method: "POST",
    body: payload,
    timeoutMs: 25_000,
  });
}

export function markOrderPrinted(orderId: number): Promise<OrderResponse> {
  return authedRequest<OrderResponse>(`/orders/${orderId}/mark-printed`, {
    method: "POST",
  });
}

export function fetchMenuCheckoutSettings(): Promise<MenuCheckoutSettings> {
  return apiRequest<MenuCheckoutSettings>("/settings/menu-checkout", { cache: "no-store" });
}

export function fetchCurrentShiftCash(): Promise<CurrentShiftCashResponse> {
  return authedRequest<CurrentShiftCashResponse>("/shifts/current/cash");
}

export function updateCurrentShiftCash(payload: ShiftCashUpdate): Promise<{ message: string; shift_id: number }> {
  return authedRequest<{ message: string; shift_id: number }>("/shifts/current/cash", {
    method: "PATCH",
    body: payload,
  });
}

export function fetchCurrentReconciliation(): Promise<ShiftReportItemResponse> {
  return authedRequest<ShiftReportItemResponse>("/shifts/current/reconciliation");
}

export function fetchCurrentExpenses(): Promise<CurrentExpenseListResponse> {
  return authedRequest<CurrentExpenseListResponse>("/shifts/current/expenses");
}

export function createCurrentExpense(payload: ExpenseCreate): Promise<CurrentExpenseCreateResponse> {
  return authedRequest<CurrentExpenseCreateResponse>("/shifts/current/expenses", {
    method: "POST",
    body: payload,
  });
}

export function deleteCurrentExpense(expenseId: number): Promise<ExpenseDeleteResponse> {
  return authedRequest<ExpenseDeleteResponse>(`/shifts/current/expenses/${expenseId}`, {
    method: "DELETE",
  });
}

export function logoutStaff(closeShift: boolean): Promise<{ message: string }> {
  const query = closeShift ? "" : "?close_shift=false";
  return authedRequest<{ message: string }>(`/auth/logout${query}`, {
    method: "POST",
  });
}

export function formatMoney(value: number | string | null | undefined): string {
  const num = Number(value ?? 0);
  if (!Number.isFinite(num)) return "0.00";
  return num.toLocaleString("en-US", {
    minimumFractionDigits: num % 1 === 0 ? 0 : 2,
    maximumFractionDigits: 2,
  });
}

export function isDailyPaused(product: ProductResponse): boolean {
  const until = product.temporary_unavailable_until;
  if (!until) return false;
  const normalized = /Z$|[+-]\d\d:\d\d$/.test(until) ? until : `${until}Z`;
  return Date.parse(normalized) > Date.now();
}

export function getStartingPrice(product: ProductResponse): number {
  const prices = (product.variants ?? [])
    .map((v) => Number(v.price))
    .filter((p) => Number.isFinite(p) && p >= 0);
  return prices.length > 0 ? Math.min(...prices) : 0;
}
