import { useEffect, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";

import { getSession } from "@/lib/session";

export type SocketStatus = "connecting" | "connected" | "reconnecting" | "offline";

export function useCashierSocket(): SocketStatus {
  const queryClient = useQueryClient();
  const [status, setStatus] = useState<SocketStatus>("connecting");

  useEffect(() => {
    const session = getSession();
    if (!session?.token) {
      setStatus("offline");
      return;
    }

    let socket: WebSocket | null = null;
    let heartbeatTimer: number | null = null;
    let reconnectTimer: number | null = null;
    let attempts = 0;
    let disposed = false;

    const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
    const wsUrl = `${protocol}//${window.location.host}/orders/ws/cashier`;

    function clearTimers() {
      if (heartbeatTimer !== null) {
        window.clearInterval(heartbeatTimer);
        heartbeatTimer = null;
      }
      if (reconnectTimer !== null) {
        window.clearTimeout(reconnectTimer);
        reconnectTimer = null;
      }
    }

    function connect() {
      if (disposed) return;
      setStatus(attempts === 0 ? "connecting" : "reconnecting");

      try {
        socket = new WebSocket(wsUrl, ["access_token", session!.token]);
      } catch {
        scheduleReconnect();
        return;
      }

      socket.onopen = () => {
        attempts = 0;
        setStatus("connected");
        heartbeatTimer = window.setInterval(() => {
          if (socket?.readyState === WebSocket.OPEN) {
            socket.send(JSON.stringify({ type: "HEARTBEAT" }));
          }
        }, 25_000);
      };

      socket.onmessage = (event) => {
        try {
          const msg = JSON.parse(event.data) as { type?: string };
          switch (msg.type) {
            case "PRODUCT_UPDATED":
            case "CATEGORY_UPDATED":
              void queryClient.invalidateQueries({ queryKey: ["cashier", "products"] });
              void queryClient.invalidateQueries({ queryKey: ["cashier", "categories"] });
              break;
            case "OFFER_UPDATED":
              void queryClient.invalidateQueries({ queryKey: ["cashier", "offers"] });
              break;
            case "EXPENSE_UPDATED":
              void queryClient.invalidateQueries({ queryKey: ["cashier", "expenses"] });
              void queryClient.invalidateQueries({ queryKey: ["cashier", "shift-cash"] });
              break;
            case "NEW_ORDER":
            case "ORDER_UPDATED":
              void queryClient.invalidateQueries({ queryKey: ["cashier", "shift-reconciliation"] });
              break;
            default:
              break;
          }
        } catch {
          // Ignore malformed payloads.
        }
      };

      socket.onclose = (event) => {
        clearTimers();
        if (disposed) return;
        if (event.code === 4401 || event.code === 4403) {
          setStatus("offline");
          return;
        }
        scheduleReconnect();
      };

      socket.onerror = () => {
        socket?.close();
      };
    }

    function scheduleReconnect() {
      if (disposed) return;
      attempts += 1;
      const delay = Math.min(20_000, 1200 * 2 ** Math.min(attempts, 4));
      setStatus("reconnecting");
      reconnectTimer = window.setTimeout(connect, delay);
    }

    connect();

    return () => {
      disposed = true;
      clearTimers();
      socket?.close();
    };
  }, [queryClient]);

  return status;
}
