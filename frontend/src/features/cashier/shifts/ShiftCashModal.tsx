import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Calculator, Loader2, X } from "lucide-react";
import { AnimatePresence, motion } from "motion/react";

import { AlertBanner } from "@/components/ui/AlertBanner";
import { Button } from "@/components/ui/Button";
import { EASE_SMOOTH } from "@/components/ui/Motion";
import { useToast } from "@/components/ui/Toast";
import { toFriendlyArabicError } from "@/lib/errors";
import {
  fetchCurrentReconciliation,
  fetchCurrentShiftCash,
  formatMoney,
  updateCurrentShiftCash,
} from "../api";

interface ShiftCashModalProps {
  open: boolean;
  onClose: () => void;
}

export function ShiftCashModal({ open, onClose }: ShiftCashModalProps) {
  const queryClient = useQueryClient();
  const toast = useToast();

  const shiftQuery = useQuery({
    queryKey: ["cashier", "shift-cash"],
    queryFn: fetchCurrentShiftCash,
    enabled: open,
  });

  const recQuery = useQuery({
    queryKey: ["cashier", "shift-reconciliation"],
    queryFn: fetchCurrentReconciliation,
    enabled: open,
  });

  const [openingCash, setOpeningCash] = useState("");
  const [closingCash, setClosingCash] = useState("");
  const [closingNote, setClosingNote] = useState("");
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  useEffect(() => {
    if (!shiftQuery.data?.active) return;
    setOpeningCash(String(shiftQuery.data.opening_cash ?? 0));
    setClosingCash(
      shiftQuery.data.actual_closing_cash !== null &&
        shiftQuery.data.actual_closing_cash !== undefined
        ? String(shiftQuery.data.actual_closing_cash)
        : "",
    );
    setClosingNote(shiftQuery.data.closing_note ?? "");
  }, [shiftQuery.data]);

  const saveMutation = useMutation({
    mutationFn: () => {
      const openingNum = Number(openingCash);
      if (!Number.isFinite(openingNum) || openingNum < 0) {
        throw new Error("اكتب قيمة عهدة بداية الشيفت بشكل صحيح.");
      }
      const closingNum = closingCash.trim() === "" ? undefined : Number(closingCash);
      if (closingNum !== undefined && (!Number.isFinite(closingNum) || closingNum < 0)) {
        throw new Error("قيمة الجرد الفعلي مش صحيحة.");
      }
      return updateCurrentShiftCash({
        opening_cash: openingNum.toFixed(2),
        actual_closing_cash: closingNum !== undefined ? closingNum.toFixed(2) : undefined,
        closing_note: closingNote.trim() || undefined,
      });
    },
    onSuccess: () => {
      setErrorMsg(null);
      void queryClient.invalidateQueries({ queryKey: ["cashier", "shift-cash"] });
      void queryClient.invalidateQueries({ queryKey: ["cashier", "shift-reconciliation"] });
      toast.success("تم حفظ تسوية الشيفت");
      onClose();
    },
    onError: (err) => {
      if (err instanceof Error && err.name !== "ApiError") {
        setErrorMsg(err.message);
        return;
      }
      setErrorMsg(toFriendlyArabicError(err).message);
    },
  });

  const rec = recQuery.data;

  return (
    <AnimatePresence>
      {open && (
        <motion.div
          initial={{ opacity: 0 }}
          animate={{ opacity: 1 }}
          exit={{ opacity: 0 }}
          transition={{ duration: 0.16 }}
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4 backdrop-blur-xs"
          onClick={onClose}
        >
          <motion.div
            initial={{ opacity: 0, scale: 0.94, y: 14 }}
            animate={{ opacity: 1, scale: 1, y: 0 }}
            exit={{ opacity: 0, scale: 0.95, y: 10 }}
            transition={{ duration: 0.22, ease: EASE_SMOOTH }}
            style={{ boxShadow: "var(--shadow-card)" }}
            className="w-full max-w-[480px] overflow-hidden rounded-[24px] border border-[var(--border)] bg-[var(--surface-card)]"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between border-b border-[var(--border)] px-6 py-4">
              <div className="flex items-center gap-2.5">
                <span className="flex h-9 w-9 items-center justify-center rounded-xl bg-[var(--primary-soft)] text-[var(--primary)]">
                  <Calculator className="h-[18px] w-[18px]" aria-hidden="true" />
                </span>
                <div>
                  <h2 className="text-[16.5px] font-bold text-[var(--text-primary)]">
                    تسوية الشيفت الحالي
                  </h2>
                  <p className="text-[12px] text-[var(--text-subtle)]">
                    راجع عهدة البداية والدرج المتوقع
                  </p>
                </div>
              </div>
              <button
                type="button"
                onClick={onClose}
                className="flex h-8 w-8 items-center justify-center rounded-lg text-[var(--text-subtle)] hover:bg-[var(--surface-muted)]"
              >
                <X className="h-4 w-4" />
              </button>
            </div>

            <div className="space-y-4 p-6">
              {shiftQuery.isLoading ? (
                <div className="flex flex-col items-center py-10">
                  <Loader2 className="h-7 w-7 animate-spin text-[var(--primary)]" />
                  <p className="mt-3 text-[13px] text-[var(--text-muted)]">بنحمل بيانات الشيفت...</p>
                </div>
              ) : !shiftQuery.data?.active ? (
                <AlertBanner
                  tone="info"
                  title="مفيش شيفت مفتوح حالياً"
                  message="أول ما تفتح شيفت كاشير هتظهرلك تفاصيل العهدة هنا."
                />
              ) : (
                <>
                  {rec && (
                    <div className="grid grid-cols-3 gap-2.5">
                      <div className="rounded-2xl bg-[var(--surface-muted)] p-3 text-center">
                        <p className="text-[11px] text-[var(--text-subtle)]">مبيعات نقدي</p>
                        <p className="mt-1 text-[15px] font-bold text-[var(--text-primary)] tabular-nums">
                          {formatMoney(rec.cash_sales)}
                        </p>
                      </div>
                      <div className="rounded-2xl bg-[var(--surface-muted)] p-3 text-center">
                        <p className="text-[11px] text-[var(--text-subtle)]">مصروفات</p>
                        <p className="mt-1 text-[15px] font-bold text-[var(--error)] tabular-nums">
                          {formatMoney(rec.cash_expenses)}
                        </p>
                      </div>
                      <div className="rounded-2xl bg-[var(--primary-soft)] p-3 text-center">
                        <p className="text-[11px] text-[var(--primary)]">المتوقع بالدرج</p>
                        <p className="mt-1 text-[15px] font-bold text-[var(--primary)] tabular-nums">
                          {formatMoney(rec.expected_cash)}
                        </p>
                      </div>
                    </div>
                  )}

                  {errorMsg && (
                    <AlertBanner tone="error" title="تأكد من القيم" message={errorMsg} />
                  )}

                  <div className="space-y-1.5">
                    <label className="block text-[13px] font-semibold text-[var(--text-primary)]">
                      عهدة بداية الشيفت (ج.م)
                    </label>
                    <input
                      type="number"
                      min="0"
                      step="0.5"
                      value={openingCash}
                      onChange={(e) => setOpeningCash(e.target.value)}
                      className="h-11 w-full rounded-xl border border-[var(--border)] bg-[var(--surface-muted)] px-4 text-[15px] font-bold text-[var(--text-primary)] tabular-nums outline-none focus:border-[var(--primary)] focus:bg-[var(--surface-card)]"
                    />
                  </div>

                  <div className="space-y-1.5">
                    <label className="block text-[13px] font-semibold text-[var(--text-primary)]">
                      النقد الفعلي عند الإغلاق (اختياري)
                    </label>
                    <input
                      type="number"
                      min="0"
                      step="0.5"
                      value={closingCash}
                      onChange={(e) => setClosingCash(e.target.value)}
                      placeholder="سيبه فاضي لو لسه شغال"
                      className="h-11 w-full rounded-xl border border-[var(--border)] bg-[var(--surface-muted)] px-4 text-[15px] font-bold text-[var(--text-primary)] tabular-nums outline-none focus:border-[var(--primary)] focus:bg-[var(--surface-card)]"
                    />
                  </div>

                  <div className="space-y-1.5">
                    <label className="block text-[13px] font-semibold text-[var(--text-primary)]">
                      ملاحظات التسوية (اختياري)
                    </label>
                    <textarea
                      rows={2}
                      value={closingNote}
                      onChange={(e) => setClosingNote(e.target.value)}
                      placeholder="مثال: كل حاجة مطابقة"
                      className="w-full rounded-xl border border-[var(--border)] bg-[var(--surface-muted)] px-3.5 py-2.5 text-[13.5px] text-[var(--text-primary)] outline-none focus:border-[var(--primary)] focus:bg-[var(--surface-card)]"
                    />
                  </div>

                  <div className="flex gap-2.5 pt-2">
                    <Button
                      fullWidth
                      isLoading={saveMutation.isPending}
                      onClick={() => {
                        setErrorMsg(null);
                        saveMutation.mutate();
                      }}
                    >
                      حفظ وتأكيد العهدة
                    </Button>
                    <Button variant="secondary" onClick={onClose}>
                      إلغاء
                    </Button>
                  </div>
                </>
              )}
            </div>
          </motion.div>
        </motion.div>
      )}
    </AnimatePresence>
  );
}
