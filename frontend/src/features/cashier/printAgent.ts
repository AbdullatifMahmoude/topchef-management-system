import { fetchMenuCheckoutSettings } from "./api";
import type { OrderResponse } from "./types";

const TOPCHEF_PRINT_AGENT_URL = "http://127.0.0.1:8199";

export interface PrintResult {
  ok: boolean;
  errorMessage?: string;
}

export async function printOrderReceipt(orderData: OrderResponse): Promise<PrintResult> {
  let payload: Record<string, unknown> = { ...orderData };

  if (orderData.payment_method === "instapay" || orderData.payment_method === "wallet") {
    let destination = orderData.payment_method === "wallet" ? "01212758001" : "01009515031";
    try {
      const settings = await fetchMenuCheckoutSettings();
      destination =
        orderData.payment_method === "instapay"
          ? settings.instapay_account || destination
          : settings.wallet_number || destination;
    } catch {
      // Keep default destination if refresh fails.
    }
    payload = { ...payload, payment_destination: destination };
  }

  const controller = new AbortController();
  const timeout = window.setTimeout(() => controller.abort(), 1800);

  try {
    const response = await fetch(`${TOPCHEF_PRINT_AGENT_URL}/api/print`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ order: payload, receipt_type: "customer" }),
      signal: controller.signal,
    });
    if (!response.ok) {
      const error = (await response.json().catch(() => ({}))) as { detail?: string };
      return {
        ok: false,
        errorMessage: error.detail || `تعذّرت الطباعة (${response.status})`,
      };
    }
    return { ok: true };
  } catch {
    return {
      ok: false,
      errorMessage: "برنامج Top Chef Print Agent مش شغّال أو مفيش طابعة مختارة",
    };
  } finally {
    window.clearTimeout(timeout);
  }
}
