import { createContext, useCallback, useContext, useState, type ReactNode } from "react";
import { AlertTriangle, CheckCircle2, Info, X, XCircle } from "lucide-react";
import { AnimatePresence, motion } from "motion/react";

import { EASE_SMOOTH, SPRING_SNAPPY } from "./Motion";

export type ToastTone = "success" | "error" | "warning" | "info";

interface ToastItem {
  id: string;
  tone: ToastTone;
  title: string;
  message?: string;
  durationMs: number;
}

interface ToastContextValue {
  push: (toast: Omit<ToastItem, "id" | "durationMs"> & { durationMs?: number }) => void;
  success: (title: string, message?: string) => void;
  error: (title: string, message?: string) => void;
  warning: (title: string, message?: string) => void;
  info: (title: string, message?: string) => void;
}

const ToastContext = createContext<ToastContextValue | null>(null);

const TONE_META: Record<
  ToastTone,
  { icon: typeof Info; color: string; accent: string; bg: string; border: string }
> = {
  success: {
    icon: CheckCircle2,
    color: "var(--success)",
    accent: "#22c55e",
    bg: "var(--success-soft)",
    border: "var(--success-border)",
  },
  error: {
    icon: XCircle,
    color: "#ffffff",
    accent: "#d62327",
    bg: "linear-gradient(135deg, #d62327 0%, #9f1116 100%)",
    border: "rgba(214, 35, 39, 0.34)",
  },
  warning: {
    icon: AlertTriangle,
    color: "var(--warning)",
    accent: "#ffb800",
    bg: "var(--warning-soft)",
    border: "var(--warning-border)",
  },
  info: {
    icon: Info,
    color: "var(--primary)",
    accent: "#d62327",
    bg: "var(--primary-soft)",
    border: "rgba(214, 35, 39, 0.24)",
  },
};

export function ToastProvider({ children }: { children: ReactNode }) {
  const [toasts, setToasts] = useState<ToastItem[]>([]);

  const dismiss = useCallback((id: string) => {
    setToasts((prev) => prev.filter((item) => item.id !== id));
  }, []);

  const push = useCallback(
    ({ durationMs = 3800, ...rest }: Omit<ToastItem, "id" | "durationMs"> & { durationMs?: number }) => {
      const id = `${Date.now()}-${Math.random().toString(36).slice(2, 7)}`;
      setToasts((prev) => [...prev.slice(-2), { id, durationMs, ...rest }]);
      window.setTimeout(() => dismiss(id), durationMs);
    },
    [dismiss],
  );

  const value: ToastContextValue = {
    push,
    success: (title, message) => push({ tone: "success", title, message }),
    error: (title, message) => push({ tone: "error", title, message, durationMs: 5200 }),
    warning: (title, message) => push({ tone: "warning", title, message, durationMs: 4600 }),
    info: (title, message) => push({ tone: "info", title, message }),
  };

  return (
    <ToastContext.Provider value={value}>
      {children}
      <div
        aria-live="polite"
        aria-atomic="true"
        className="pointer-events-none fixed inset-x-0 top-5 z-[100] mx-auto flex w-[min(430px,calc(100vw-2rem))] flex-col gap-2.5"
      >
        <AnimatePresence initial={false}>
          {toasts.map((toast) => {
            const meta = TONE_META[toast.tone];
            const Icon = meta.icon;
            return (
              <motion.div
                key={toast.id}
                layout
                initial={{ opacity: 0, y: -22, scale: 0.94 }}
                animate={{ opacity: 1, y: 0, scale: 1 }}
                exit={{ opacity: 0, y: -14, scale: 0.95 }}
                transition={SPRING_SNAPPY}
                style={{
                  backgroundColor: "var(--surface-card)",
                  borderColor: meta.border,
                  boxShadow: "0 22px 50px -14px rgba(0, 0, 0, 0.38), 0 4px 16px -4px rgba(214, 35, 39, 0.18)",
                }}
                className="pointer-events-auto relative overflow-hidden rounded-2xl border backdrop-blur-xl"
              >
                <div className="flex items-start gap-3.5 px-4 py-3.5">
                  <span className="mt-0.5 flex h-9 w-9 shrink-0 items-center justify-center rounded-xl border border-[var(--border)] bg-[var(--surface-muted)] text-[var(--text-primary)]">
                    <Icon className="h-[18px] w-[18px]" aria-hidden="true" />
                  </span>

                  <div className="min-w-0 flex-1 pt-0.5">
                    <p className="text-[14px] font-bold leading-snug text-[var(--text-primary)]">
                      {toast.title}
                    </p>
                    {toast.message && (
                      <p className="mt-1 text-[12.5px] leading-relaxed text-[var(--text-muted)]">
                        {toast.message}
                      </p>
                    )}
                  </div>

                  <motion.button
                    type="button"
                    whileTap={{ scale: 0.88 }}
                    transition={{ duration: 0.12, ease: EASE_SMOOTH }}
                    onClick={() => dismiss(toast.id)}
                    aria-label="إغلاق التنبيه"
                    className="flex h-7 w-7 shrink-0 items-center justify-center rounded-lg text-[var(--text-subtle)] transition-colors hover:bg-[var(--surface-muted)] hover:text-[var(--text-primary)]"
                  >
                    <X className="h-4 w-4" />
                  </motion.button>
                </div>

                {/* Smooth GPU scaleX countdown bar */}
                <motion.div
                  aria-hidden="true"
                  initial={{ scaleX: 1 }}
                  animate={{ scaleX: 0 }}
                  transition={{ duration: toast.durationMs / 1000, ease: "linear" }}
                  style={{ backgroundColor: meta.accent, transformOrigin: "right center" }}
                  className="h-[3px] w-full opacity-80"
                />
              </motion.div>
            );
          })}
        </AnimatePresence>
      </div>
    </ToastContext.Provider>
  );
}

export function useToast(): ToastContextValue {
  const ctx = useContext(ToastContext);
  if (!ctx) {
    throw new Error("useToast must be used within ToastProvider");
  }
  return ctx;
}
