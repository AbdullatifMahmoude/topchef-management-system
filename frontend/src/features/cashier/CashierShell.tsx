import { useState, type ReactNode } from "react";
import {
  Bike,
  Calculator,
  ClipboardList,
  Globe,
  LogOut,
  Moon,
  Receipt,
  Store,
  Sun,
  Volume2,
  VolumeX,
  X,
} from "lucide-react";
import { AnimatePresence, motion } from "motion/react";

import { Button } from "@/components/ui/Button";
import { EASE_SMOOTH, SPRING_SNAPPY } from "@/components/ui/Motion";
import type { Theme } from "@/lib/theme";
import type { CashierTab } from "./types";
import type { SocketStatus } from "./useCashierSocket";

interface CashierShellProps {
  activeTab: CashierTab;
  onTabChange: (tab: CashierTab) => void;
  socketStatus: SocketStatus;
  username: string;
  role: string;
  theme: Theme;
  onToggleTheme: () => void;
  soundEnabled: boolean;
  onToggleSound: () => void;
  needsOpeningConfirm: boolean;
  onOpenShiftCash: () => void;
  onLogout: (closeShift: boolean) => Promise<void>;
  children: ReactNode;
}

const TABS: { id: CashierTab; label: string; icon: typeof Store; cashierOnly?: boolean }[] = [
  { id: "pos", label: "طلبات المحل", icon: Store },
  { id: "online", label: "الأونلاين", icon: Globe },
  { id: "all_orders", label: "كل الطلبات", icon: ClipboardList },
  { id: "riders", label: "الدليفرية", icon: Bike },
  { id: "expenses", label: "المصروفات", icon: Receipt, cashierOnly: true },
];

const SOCKET_META: Record<SocketStatus, { label: string; dot: string }> = {
  connected: { label: "متصل مباشر", dot: "bg-emerald-400" },
  connecting: { label: "جاري الاتصال", dot: "bg-amber-300 animate-pulse" },
  reconnecting: { label: "إعادة اتصال...", dot: "bg-amber-300 animate-pulse" },
  offline: { label: "غير متصل", dot: "bg-white/60" },
};

export function CashierShell({
  activeTab,
  onTabChange,
  socketStatus,
  username,
  role,
  theme,
  onToggleTheme,
  soundEnabled,
  onToggleSound,
  needsOpeningConfirm,
  onOpenShiftCash,
  onLogout,
  children,
}: CashierShellProps) {
  const [logoutOpen, setLogoutOpen] = useState(false);
  const [loggingOut, setLoggingOut] = useState(false);

  const isCashier = role === "cashier";
  const visibleTabs = TABS.filter((tab) => !tab.cashierOnly || isCashier);
  const socketInfo = SOCKET_META[socketStatus];

  async function handleConfirmLogout(closeShift: boolean) {
    setLoggingOut(true);
    try {
      await onLogout(closeShift);
    } finally {
      setLoggingOut(false);
      setLogoutOpen(false);
    }
  }

  return (
    <div className="flex min-h-screen flex-col bg-[var(--surface)] transition-colors duration-250">
      {/* Bold Top Chef Crimson Header */}
      <header className="topchef-hero-band sticky top-0 z-40 shadow-[0_10px_30px_-18px_rgba(143,13,18,0.55)]">
        <div className="mx-auto flex h-[68px] w-full max-w-[1680px] items-center justify-between gap-3 px-4 sm:px-6">
          {/* Right (RTL): Brand + Live Socket Status */}
          <div className="flex items-center gap-3">
            <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-white p-1 shadow-md shadow-black/15">
              <img src="/ui/logo.png" alt="توب شيف" className="h-full w-full object-contain" />
            </div>
            <div className="leading-tight text-white">
              <p className="text-[15px] font-bold tracking-tight">توب شيف</p>
              <div className="mt-0.5 flex items-center gap-1.5 text-[11px] font-medium text-white/85">
                <span className={`h-2 w-2 rounded-full ${socketInfo.dot}`} aria-hidden="true" />
                <span>{socketInfo.label}</span>
              </div>
            </div>
          </div>

          {/* Center: Animated Tab Pills (Desktop) */}
          <nav
            aria-label="أقسام الكاشير"
            className="hidden items-center gap-1 rounded-2xl border border-white/15 bg-black/15 p-1 backdrop-blur-md lg:flex"
          >
            {visibleTabs.map((tab) => {
              const Icon = tab.icon;
              const isActive = activeTab === tab.id;
              return (
                <button
                  key={tab.id}
                  type="button"
                  onClick={() => onTabChange(tab.id)}
                  className={[
                    "relative flex h-9 items-center gap-2 rounded-xl px-4 text-[13.5px] font-semibold transition-colors",
                    isActive ? "text-[#b8151a]" : "text-white/90 hover:text-white",
                  ].join(" ")}
                >
                  {isActive && (
                    <motion.span
                      layoutId="cashier-active-tab"
                      transition={SPRING_SNAPPY}
                      className="absolute inset-0 rounded-xl bg-white shadow-sm"
                    />
                  )}
                  <Icon className="relative z-10 h-4 w-4" aria-hidden="true" />
                  <span className="relative z-10">{tab.label}</span>
                </button>
              );
            })}
          </nav>

          {/* Left (RTL): Shift Cash, Sound, Theme, User, Logout */}
          <div className="flex items-center gap-2">
            {isCashier && (
              <motion.button
                type="button"
                whileTap={{ scale: 0.96 }}
                transition={SPRING_SNAPPY}
                onClick={onOpenShiftCash}
                className="relative inline-flex h-9 items-center gap-1.5 rounded-xl border border-white/25 bg-white/15 px-3 text-[12.5px] font-semibold text-white backdrop-blur-md transition-colors hover:bg-white/25"
              >
                <Calculator className="h-4 w-4 text-[#ffd566]" aria-hidden="true" />
                <span className="hidden sm:inline">تسوية الشيفت</span>
                {needsOpeningConfirm && (
                  <span
                    className="absolute -top-1 -end-1 h-2.5 w-2.5 rounded-full bg-[#ffd566] ring-2 ring-[#b8151a]"
                    title="أكد عهدة بداية الشيفت"
                  />
                )}
              </motion.button>
            )}

            <div className="hidden items-center gap-1.5 rounded-xl border border-white/15 bg-white/10 px-2.5 py-1.5 text-[12px] text-white sm:flex">
              <span className="text-white/70">{isCashier ? "كاشير:" : "أدمن:"}</span>
              <span className="font-semibold">{username}</span>
            </div>

            <motion.button
              type="button"
              whileTap={{ scale: 0.9 }}
              transition={SPRING_SNAPPY}
              onClick={onToggleSound}
              aria-label={soundEnabled ? "كتم صوت التنبيهات" : "تفعيل صوت التنبيهات"}
              title={soundEnabled ? "الصوت شغال" : "الصوت مكتوم"}
              className="flex h-9 w-9 items-center justify-center rounded-xl border border-white/20 bg-white/12 text-white transition-colors hover:bg-white/22"
            >
              {soundEnabled ? <Volume2 className="h-[17px] w-[17px]" /> : <VolumeX className="h-[17px] w-[17px]" />}
            </motion.button>

            <motion.button
              type="button"
              whileTap={{ scale: 0.9 }}
              transition={SPRING_SNAPPY}
              onClick={onToggleTheme}
              aria-label={theme === "dark" ? "الوضع الفاتح" : "الوضع الليلي"}
              title={theme === "dark" ? "الوضع الفاتح" : "الوضع الليلي"}
              className="flex h-9 w-9 items-center justify-center rounded-xl border border-white/20 bg-white/12 text-white transition-colors hover:bg-white/22"
            >
              {theme === "dark" ? (
                <Sun className="h-[17px] w-[17px] text-[#ffd566]" />
              ) : (
                <Moon className="h-[17px] w-[17px]" />
              )}
            </motion.button>

            <motion.button
              type="button"
              whileTap={{ scale: 0.94 }}
              transition={SPRING_SNAPPY}
              onClick={() => setLogoutOpen(true)}
              aria-label="تسجيل الخروج"
              className="inline-flex h-9 items-center gap-1.5 rounded-xl border border-white/25 bg-black/20 px-3 text-[12.5px] font-semibold text-white transition-colors hover:bg-black/35"
            >
              <LogOut className="h-4 w-4" aria-hidden="true" />
              <span className="hidden sm:inline">خروج</span>
            </motion.button>
          </div>
        </div>

        {/* Mobile/Tablet scrollable tabs */}
        <div className="flex gap-1.5 overflow-x-auto border-t border-white/10 px-4 py-2 lg:hidden">
          {visibleTabs.map((tab) => {
            const Icon = tab.icon;
            const isActive = activeTab === tab.id;
            return (
              <button
                key={tab.id}
                type="button"
                onClick={() => onTabChange(tab.id)}
                className={[
                  "flex shrink-0 items-center gap-1.5 rounded-xl px-3.5 py-2 text-[12.5px] font-semibold transition-colors",
                  isActive ? "bg-white text-[#b8151a]" : "bg-white/10 text-white",
                ].join(" ")}
              >
                <Icon className="h-3.5 w-3.5" aria-hidden="true" />
                <span>{tab.label}</span>
              </button>
            );
          })}
        </div>
      </header>

      {/* Main Content */}
      <main className="mx-auto flex w-full max-w-[1680px] flex-1 flex-col px-4 py-4 sm:px-6 sm:py-5">
        {children}
      </main>

      {/* Logout Confirmation Modal */}
      <AnimatePresence>
        {logoutOpen && (
          <motion.div
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            transition={{ duration: 0.18 }}
            className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4 backdrop-blur-xs"
            onClick={() => !loggingOut && setLogoutOpen(false)}
          >
            <motion.div
              initial={{ opacity: 0, scale: 0.94, y: 14 }}
              animate={{ opacity: 1, scale: 1, y: 0 }}
              exit={{ opacity: 0, scale: 0.95, y: 10 }}
              transition={{ duration: 0.22, ease: EASE_SMOOTH }}
              style={{ boxShadow: "var(--shadow-card)" }}
              className="w-full max-w-[400px] rounded-[22px] border border-[var(--border)] bg-[var(--surface-card)] p-6"
              onClick={(e) => e.stopPropagation()}
            >
              <div className="flex items-start justify-between gap-3">
                <div>
                  <h2 className="text-[18px] font-bold text-[var(--text-primary)]">
                    هتقفل دلوقتي يا {username}؟
                  </h2>
                  <p className="mt-1 text-[13px] text-[var(--text-muted)]">
                    {isCashier
                      ? "اختار تقفل الشيفت مع الخروج ولا تسيبه مفتوح وترجعله تاني."
                      : "متأكد إنك عاوز تسجّل خروج من حسابك؟"}
                  </p>
                </div>
                <button
                  type="button"
                  onClick={() => setLogoutOpen(false)}
                  className="rounded-lg p-1.5 text-[var(--text-subtle)] hover:bg-[var(--surface-muted)]"
                >
                  <X className="h-4 w-4" />
                </button>
              </div>

              <div className="mt-6 flex flex-col gap-2.5">
                {isCashier ? (
                  <>
                    <Button
                      fullWidth
                      isLoading={loggingOut}
                      onClick={() => handleConfirmLogout(true)}
                    >
                      إغلاق الشيفت وتسجيل الخروج
                    </Button>
                    <Button
                      variant="secondary"
                      fullWidth
                      disabled={loggingOut}
                      onClick={() => handleConfirmLogout(false)}
                    >
                      خروج مع إبقاء الشيفت مفتوح
                    </Button>
                  </>
                ) : (
                  <Button
                    fullWidth
                    isLoading={loggingOut}
                    onClick={() => handleConfirmLogout(false)}
                  >
                    تأكيد الخروج
                  </Button>
                )}
              </div>
            </motion.div>
          </motion.div>
        )}
      </AnimatePresence>
    </div>
  );
}
