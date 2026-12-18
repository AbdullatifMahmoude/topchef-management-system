import { useState, type FormEvent } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Loader2, Plus, Receipt, Trash2 } from "lucide-react";
import { AnimatePresence, motion } from "motion/react";

import { AlertBanner } from "@/components/ui/AlertBanner";
import { Button } from "@/components/ui/Button";
import { EASE_SMOOTH, FadeSlide } from "@/components/ui/Motion";
import { useToast } from "@/components/ui/Toast";
import { toFriendlyArabicError } from "@/lib/errors";
import {
  createCurrentExpense,
  deleteCurrentExpense,
  fetchCurrentExpenses,
  formatMoney,
} from "../api";

export function ExpensesTab() {
  const queryClient = useQueryClient();
  const toast = useToast();

  const [title, setTitle] = useState("");
  const [amount, setAmount] = useState("");
  const [note, setNote] = useState("");
  const [formError, setFormError] = useState<string | null>(null);

  const expensesQuery = useQuery({
    queryKey: ["cashier", "expenses"],
    queryFn: fetchCurrentExpenses,
  });

  const addMutation = useMutation({
    mutationFn: () => {
      const cleanTitle = title.trim();
      const numAmount = Number(amount);
      if (cleanTitle.length < 2) {
        throw new Error("اكتب اسم بند المصروف (حرفين على الأقل).");
      }
      if (!Number.isFinite(numAmount) || numAmount <= 0) {
        throw new Error("اكتب مبلغ المصروف بشكل صحيح.");
      }
      return createCurrentExpense({
        title: cleanTitle,
        amount: numAmount.toFixed(2),
        note: note.trim() || undefined,
      });
    },
    onSuccess: () => {
      setTitle("");
      setAmount("");
      setNote("");
      setFormError(null);
      void queryClient.invalidateQueries({ queryKey: ["cashier", "expenses"] });
      void queryClient.invalidateQueries({ queryKey: ["cashier", "shift-cash"] });
      void queryClient.invalidateQueries({ queryKey: ["cashier", "shift-reconciliation"] });
      toast.success("اتسجل المصروف بنجاح");
    },
    onError: (err) => {
      if (err instanceof Error && err.name !== "ApiError") {
        setFormError(err.message);
        return;
      }
      setFormError(toFriendlyArabicError(err).message);
    },
  });

  const deleteMutation = useMutation({
    mutationFn: deleteCurrentExpense,
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["cashier", "expenses"] });
      void queryClient.invalidateQueries({ queryKey: ["cashier", "shift-cash"] });
      void queryClient.invalidateQueries({ queryKey: ["cashier", "shift-reconciliation"] });
      toast.info("اتمسح المصروف");
    },
    onError: (err) => {
      toast.error("تعذّر حذف المصروف", toFriendlyArabicError(err).message);
    },
  });

  function handleSubmit(event: FormEvent) {
    event.preventDefault();
    setFormError(null);
    addMutation.mutate();
  }

  const total = expensesQuery.data?.total ?? 0;
  const items = expensesQuery.data?.items ?? [];

  return (
    <FadeSlide className="grid gap-5 lg:grid-cols-[380px_1fr]">
      {/* Add Expense Form */}
      <form
        onSubmit={handleSubmit}
        style={{ boxShadow: "var(--shadow-card)" }}
        className="h-fit space-y-4 rounded-[24px] border border-[var(--border)] bg-[var(--surface-card)] p-6"
      >
        <div className="flex items-center gap-2.5">
          <span className="flex h-10 w-10 items-center justify-center rounded-xl bg-[var(--primary-soft)] text-[var(--primary)]">
            <Plus className="h-5 w-5" aria-hidden="true" />
          </span>
          <div>
            <h2 className="text-[16.5px] font-bold text-[var(--text-primary)]">تسجيل مصروف جديد</h2>
            <p className="text-[12px] text-[var(--text-subtle)]">يتخصم مباشرة من درج الشيفت الحالي</p>
          </div>
        </div>

        {formError && <AlertBanner tone="error" title="راجع البيانات" message={formError} />}

        <div className="space-y-1.5">
          <label className="block text-[13px] font-semibold text-[var(--text-primary)]">
            بند المصروف
          </label>
          <input
            type="text"
            value={title}
            onChange={(e) => setTitle(e.target.value)}
            placeholder="مثال: ثلج، مناديل، مواصلات"
            className="h-11 w-full rounded-xl border border-[var(--border)] bg-[var(--surface-muted)] px-3.5 text-[14px] text-[var(--text-primary)] outline-none focus:border-[var(--primary)] focus:bg-[var(--surface-card)]"
          />
        </div>

        <div className="space-y-1.5">
          <label className="block text-[13px] font-semibold text-[var(--text-primary)]">
            المبلغ (ج.م)
          </label>
          <input
            type="number"
            min="0.5"
            step="0.5"
            value={amount}
            onChange={(e) => setAmount(e.target.value)}
            placeholder="0.00"
            className="h-11 w-full rounded-xl border border-[var(--border)] bg-[var(--surface-muted)] px-3.5 text-[15px] font-bold text-[var(--text-primary)] tabular-nums outline-none focus:border-[var(--primary)] focus:bg-[var(--surface-card)]"
          />
        </div>

        <div className="space-y-1.5">
          <label className="block text-[13px] font-semibold text-[var(--text-primary)]">
            ملاحظة (اختياري)
          </label>
          <textarea
            rows={2}
            value={note}
            onChange={(e) => setNote(e.target.value)}
            placeholder="أي تفاصيل إضافية..."
            className="w-full rounded-xl border border-[var(--border)] bg-[var(--surface-muted)] px-3.5 py-2.5 text-[13.5px] text-[var(--text-primary)] outline-none focus:border-[var(--primary)] focus:bg-[var(--surface-card)]"
          />
        </div>

        <Button
          type="submit"
          fullWidth
          isLoading={addMutation.isPending}
          loadingText="بنسجّل المصروف..."
          leftIcon={<Plus className="h-[18px] w-[18px]" aria-hidden="true" />}
        >
          حفظ المصروف
        </Button>
      </form>

      {/* Expenses List */}
      <section
        style={{ boxShadow: "var(--shadow-card)" }}
        className="rounded-[24px] border border-[var(--border)] bg-[var(--surface-card)] p-6"
      >
        <div className="mb-5 flex flex-wrap items-center justify-between gap-3 border-b border-[var(--border)] pb-4">
          <div className="flex items-center gap-2.5">
            <span className="flex h-10 w-10 items-center justify-center rounded-xl bg-[var(--gold-soft)] text-[var(--gold-text)]">
              <Receipt className="h-5 w-5" aria-hidden="true" />
            </span>
            <div>
              <h2 className="text-[16.5px] font-bold text-[var(--text-primary)]">مصروفات الشيفت</h2>
              <p className="text-[12px] text-[var(--text-subtle)]">{items.length} عملية مسجلة</p>
            </div>
          </div>

          <div className="rounded-2xl bg-[var(--primary-soft)] px-4 py-2 text-end">
            <p className="text-[11px] font-medium text-[var(--primary)]">إجمالي المصروفات</p>
            <p className="text-[18px] font-bold text-[var(--primary)] tabular-nums">
              {formatMoney(total)} ج.م
            </p>
          </div>
        </div>

        {expensesQuery.isLoading ? (
          <div className="flex flex-col items-center py-12">
            <Loader2 className="h-7 w-7 animate-spin text-[var(--primary)]" />
            <p className="mt-3 text-[13px] text-[var(--text-muted)]">بنحمل المصروفات...</p>
          </div>
        ) : items.length === 0 ? (
          <div className="flex flex-col items-center justify-center rounded-2xl border border-dashed border-[var(--border)] py-14 text-center">
            <Receipt className="h-8 w-8 text-[var(--text-subtle)]/60" aria-hidden="true" />
            <p className="mt-2.5 text-[14.5px] font-semibold text-[var(--text-primary)]">
              مفيش مصروفات في الشيفت ده
            </p>
            <p className="mt-0.5 text-[12.5px] text-[var(--text-muted)]">
              أي مصروف بتسجله من النموذج هيظهر هنا فوراً
            </p>
          </div>
        ) : (
          <div className="space-y-2.5">
            <AnimatePresence initial={false}>
              {items.map((item) => (
                <motion.div
                  key={item.id}
                  layout
                  initial={{ opacity: 0, y: 10 }}
                  animate={{ opacity: 1, y: 0 }}
                  exit={{ opacity: 0, x: 24, scale: 0.96 }}
                  transition={{ duration: 0.2, ease: EASE_SMOOTH }}
                  className="flex items-center justify-between gap-4 rounded-2xl border border-[var(--border-subtle)] bg-[var(--surface-muted)]/60 px-4 py-3"
                >
                  <div className="min-w-0 flex-1">
                    <p className="text-[14.5px] font-bold text-[var(--text-primary)]">
                      {item.title}
                    </p>
                    {item.note && (
                      <p className="mt-0.5 text-[12.5px] text-[var(--text-muted)]">{item.note}</p>
                    )}
                  </div>

                  <span className="text-[15px] font-bold text-[var(--primary)] tabular-nums">
                    {formatMoney(item.amount)} ج.م
                  </span>

                  {item.can_delete && (
                    <button
                      type="button"
                      disabled={deleteMutation.isPending}
                      onClick={() => deleteMutation.mutate(item.id)}
                      aria-label="حذف المصروف"
                      className="flex h-8 w-8 items-center justify-center rounded-lg text-[var(--text-subtle)] transition-colors hover:bg-[var(--error-soft)] hover:text-[var(--error)] disabled:opacity-50"
                    >
                      <Trash2 className="h-4 w-4" />
                    </button>
                  )}
                </motion.div>
              ))}
            </AnimatePresence>
          </div>
        )}
      </section>
    </FadeSlide>
  );
}
