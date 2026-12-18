import { useCallback, useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Navigate } from "react-router-dom";
import { AlertCircle, ArrowUpLeft, Bike, ClipboardList, Globe } from "lucide-react";
import { AnimatePresence, motion } from "motion/react";

import { EASE_SMOOTH, FadeSlide } from "@/components/ui/Motion";
import { useToast } from "@/components/ui/Toast";
import { toFriendlyArabicError } from "@/lib/errors";
import { clearSession, getSession } from "@/lib/session";
import { applyTheme, getInitialTheme, type Theme } from "@/lib/theme";
import {
  fetchCategories,
  fetchCurrentShiftCash,
  fetchDeliveryRiders,
  fetchOffers,
  fetchPopularProducts,
  fetchProducts,
  isDailyPaused,
  logoutStaff,
  toggleProductDailyAvailability,
} from "./api";
import { CashierShell } from "./CashierShell";
import { CartPanel } from "./pos/CartPanel";
import { MenuCatalog } from "./pos/MenuCatalog";
import { ExpensesTab } from "./shifts/ExpensesTab";
import { ShiftCashModal } from "./shifts/ShiftCashModal";
import type { CartItem, CashierTab, ProductResponse, VariantResponse } from "./types";
import { useCashierSocket } from "./useCashierSocket";

const PENDING_TAB_META: Record<Exclude<CashierTab, "pos" | "expenses">, { title: string; icon: typeof Globe; desc: string }> = {
  online: {
    title: "طلبات الأونلاين",
    icon: Globe,
    desc: "بنجهّز شاشة قبول الطلبات الأونلاين بالتصميم الجديد في المرحلة الجاية (POS-2).",
  },
  all_orders: {
    title: "كل الطلبات",
    icon: ClipboardList,
    desc: "شاشة متابعة وتعديل وإلغاء وطباعة كل طلبات الشيفت جاية في المرحلة الجاية (POS-2).",
  },
  riders: {
    title: "الدليفرية وعهدة المندوبين",
    icon: Bike,
    desc: "شاشة متابعة الكباتن والمرتجعات وتأكيد التوريدات جاية في المرحلة الجاية (POS-2).",
  },
};

export function CashierPage() {
  const session = getSession();
  const allowed = Boolean(session && (session.role === "cashier" || session.role === "admin"));

  const [theme, setTheme] = useState<Theme>(() => getInitialTheme());
  const [activeTab, setActiveTab] = useState<CashierTab>("pos");
  const [soundEnabled, setSoundEnabled] = useState<boolean>(() => {
    try {
      return localStorage.getItem("sound_enabled") !== "false";
    } catch {
      return true;
    }
  });
  const [cart, setCart] = useState<CartItem[]>([]);
  const [externalOfferCode, setExternalOfferCode] = useState<string | null>(null);
  const [shiftModalOpen, setShiftModalOpen] = useState(false);

  const queryClient = useQueryClient();
  const toast = useToast();
  const socketStatus = useCashierSocket();

  useEffect(() => {
    applyTheme(theme);
  }, [theme]);

  const isCashier = session?.role === "cashier";

  const categoriesQuery = useQuery({
    queryKey: ["cashier", "categories"],
    queryFn: fetchCategories,
    enabled: allowed,
  });

  const productsQuery = useQuery({
    queryKey: ["cashier", "products"],
    queryFn: fetchProducts,
    enabled: allowed,
  });

  const popularQuery = useQuery({
    queryKey: ["cashier", "popular"],
    queryFn: () => fetchPopularProducts(8),
    enabled: allowed,
    staleTime: 60_000,
  });

  const offersQuery = useQuery({
    queryKey: ["cashier", "offers"],
    queryFn: fetchOffers,
    enabled: allowed,
  });

  const ridersQuery = useQuery({
    queryKey: ["cashier", "riders"],
    queryFn: fetchDeliveryRiders,
    enabled: allowed,
    staleTime: 30_000,
  });

  const shiftCashQuery = useQuery({
    queryKey: ["cashier", "shift-cash"],
    queryFn: fetchCurrentShiftCash,
    enabled: allowed && isCashier,
  });

  const togglePauseMutation = useMutation({
    mutationFn: (product: ProductResponse) => toggleProductDailyAvailability(product.id),
    onSuccess: (updated) => {
      void queryClient.invalidateQueries({ queryKey: ["cashier", "products"] });
      const paused = isDailyPaused(updated);
      toast.info(
        paused
          ? `تم إيقاف «${updated.product_name}» لباقي اليوم`
          : `رجّعنا «${updated.product_name}» للمنيو`,
      );
    },
    onError: (err) => {
      toast.error("تعذّر تحديث حالة الصنف", toFriendlyArabicError(err).message);
    },
  });

  const handleAddItem = useCallback((product: ProductResponse, variant: VariantResponse) => {
    const key = `${product.id}:${variant.id}`;
    const price = Number(variant.price);
    setCart((prev) => {
      const existing = prev.find((item) => item.key === key);
      if (existing) {
        return prev.map((item) =>
          item.key === key ? { ...item, quantity: item.quantity + 1 } : item,
        );
      }
      return [
        ...prev,
        {
          key,
          productId: product.id,
          productName: product.product_name,
          variantName: variant.name,
          unitPrice: price,
          quantity: 1,
        },
      ];
    });
  }, []);

  const handleChangeQty = useCallback((key: string, delta: number) => {
    setCart((prev) =>
      prev
        .map((item) =>
          item.key === key ? { ...item, quantity: item.quantity + delta } : item,
        )
        .filter((item) => item.quantity > 0),
    );
  }, []);

  const handleRemoveItem = useCallback((key: string) => {
    setCart((prev) => prev.filter((item) => item.key !== key));
  }, []);

  const handleClearCart = useCallback(() => {
    setCart([]);
  }, []);

  const handleLogout = useCallback(
    async (closeShift: boolean) => {
      try {
        await logoutStaff(closeShift);
      } catch (err) {
        const friendly = toFriendlyArabicError(err);
        toast.warning("ملاحظة عند الخروج", friendly.message);
        if (closeShift) {
          return;
        }
      }
      clearSession();
      window.location.replace("/");
    },
    [toast],
  );

  if (!allowed || !session) {
    return <Navigate to="/" replace />;
  }

  const needsOpeningConfirm = Boolean(
    isCashier &&
      shiftCashQuery.data?.active &&
      shiftCashQuery.data.cash_tracking_enabled &&
      !shiftCashQuery.data.opening_confirmed,
  );

  return (
    <CashierShell
      activeTab={activeTab}
      onTabChange={setActiveTab}
      socketStatus={socketStatus}
      username={session.fullName || session.username}
      role={session.role}
      theme={theme}
      onToggleTheme={() => setTheme((prev) => (prev === "dark" ? "light" : "dark"))}
      soundEnabled={soundEnabled}
      onToggleSound={() => {
        setSoundEnabled((prev) => {
          const next = !prev;
          try {
            localStorage.setItem("sound_enabled", String(next));
          } catch {
            // ignore
          }
          return next;
        });
      }}
      needsOpeningConfirm={needsOpeningConfirm}
      onOpenShiftCash={() => setShiftModalOpen(true)}
      onLogout={handleLogout}
    >
      {/* Opening Cash Reminder Banner */}
      <AnimatePresence initial={false}>
        {needsOpeningConfirm && (
          <motion.div
            initial={{ opacity: 0, y: -10 }}
            animate={{ opacity: 1, y: 0 }}
            exit={{ opacity: 0, y: -10 }}
            transition={{ duration: 0.22, ease: EASE_SMOOTH }}
            style={{
              backgroundColor: "var(--warning-soft)",
              borderColor: "var(--warning-border)",
            }}
            className="mb-4 flex flex-wrap items-center justify-between gap-3 rounded-2xl border px-4 py-3"
          >
            <div className="flex items-center gap-2.5 text-[13.5px] font-medium text-[var(--warning)]">
              <AlertCircle className="h-[18px] w-[18px] shrink-0" aria-hidden="true" />
              <span>
                قبل ما تسجل أول طلب، أكد عهدة بداية الشيفت عشان حساب الدرج يطلع مظبوط.
              </span>
            </div>
            <button
              type="button"
              onClick={() => setShiftModalOpen(true)}
              className="rounded-xl bg-[var(--warning)] px-3.5 py-1.5 text-[12.5px] font-bold text-white transition-opacity hover:opacity-90"
            >
              تأكيد العهدة الآن
            </button>
          </motion.div>
        )}
      </AnimatePresence>

      <AnimatePresence mode="wait">
        {activeTab === "pos" ? (
          <FadeSlide key="tab-pos" className="flex flex-1 flex-col gap-5 lg:flex-row lg:items-start">
            <MenuCatalog
              categories={categoriesQuery.data ?? []}
              products={productsQuery.data ?? []}
              popularProducts={popularQuery.data ?? []}
              offers={offersQuery.data ?? []}
              isLoading={categoriesQuery.isLoading || productsQuery.isLoading}
              onAddItem={handleAddItem}
              onApplyOfferCode={(code) => setExternalOfferCode(code)}
              onToggleDailyPause={(product) => togglePauseMutation.mutate(product)}
              togglingProductId={togglePauseMutation.isPending ? togglePauseMutation.variables?.id ?? null : null}
            />

            <CartPanel
              items={cart}
              riders={ridersQuery.data ?? []}
              isCashier={isCashier}
              externalOfferCode={externalOfferCode}
              onConsumeExternalOffer={() => setExternalOfferCode(null)}
              onChangeQty={handleChangeQty}
              onRemoveItem={handleRemoveItem}
              onClearCart={handleClearCart}
              onOrderCreated={() => {
                void queryClient.invalidateQueries({ queryKey: ["cashier", "shift-reconciliation"] });
                void queryClient.invalidateQueries({ queryKey: ["cashier", "shift-cash"] });
              }}
            />
          </FadeSlide>
        ) : activeTab === "expenses" && isCashier ? (
          <ExpensesTab key="tab-expenses" />
        ) : (
          <FadeSlide key={`tab-${activeTab}`} className="flex flex-1 items-center justify-center py-12">
            {(() => {
              const meta = PENDING_TAB_META[activeTab as Exclude<CashierTab, "pos" | "expenses">];
              const Icon = meta.icon;
              return (
                <div
                  style={{ boxShadow: "var(--shadow-card)" }}
                  className="max-w-md rounded-[24px] border border-[var(--border)] bg-[var(--surface-card)] p-8 text-center"
                >
                  <span className="mx-auto flex h-14 w-14 items-center justify-center rounded-2xl bg-[var(--primary-soft)] text-[var(--primary)]">
                    <Icon className="h-7 w-7" aria-hidden="true" />
                  </span>
                  <h2 className="mt-4 text-[19px] font-bold text-[var(--text-primary)]">
                    {meta.title} — قريباً
                  </h2>
                  <p className="mt-2 text-[13.5px] leading-relaxed text-[var(--text-muted)]">
                    {meta.desc}
                  </p>
                  <a
                    href="/cashier/cashier.html"
                    className="mt-6 inline-flex h-11 items-center justify-center gap-2 rounded-xl bg-[var(--primary)] px-5 text-[14px] font-semibold text-white transition-colors hover:bg-[var(--primary-hover)]"
                  >
                    <span>افتح الشاشة الحالية مؤقتاً</span>
                    <ArrowUpLeft className="h-4 w-4" aria-hidden="true" />
                  </a>
                </div>
              );
            })()}
          </FadeSlide>
        )}
      </AnimatePresence>

      {isCashier && (
        <ShiftCashModal open={shiftModalOpen} onClose={() => setShiftModalOpen(false)} />
      )}
    </CashierShell>
  );
}
