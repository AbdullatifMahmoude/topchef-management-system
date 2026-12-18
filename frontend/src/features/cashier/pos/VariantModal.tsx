import { X } from "lucide-react";
import { AnimatePresence, motion } from "motion/react";

import { EASE_SMOOTH, SPRING_SNAPPY } from "@/components/ui/Motion";
import { formatMoney } from "../api";
import type { ProductResponse, VariantResponse } from "../types";

interface VariantModalProps {
  product: ProductResponse | null;
  onClose: () => void;
  onPick: (product: ProductResponse, variant: VariantResponse) => void;
}

export function VariantModal({ product, onClose, onPick }: VariantModalProps) {
  return (
    <AnimatePresence>
      {product && (
        <motion.div
          initial={{ opacity: 0 }}
          animate={{ opacity: 1 }}
          exit={{ opacity: 0 }}
          transition={{ duration: 0.16 }}
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4 backdrop-blur-xs"
          onClick={onClose}
        >
          <motion.div
            initial={{ opacity: 0, scale: 0.93, y: 16 }}
            animate={{ opacity: 1, scale: 1, y: 0 }}
            exit={{ opacity: 0, scale: 0.95, y: 10 }}
            transition={{ duration: 0.22, ease: EASE_SMOOTH }}
            style={{ boxShadow: "var(--shadow-card)" }}
            className="w-full max-w-[420px] overflow-hidden rounded-[22px] border border-[var(--border)] bg-[var(--surface-card)]"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between border-b border-[var(--border)] px-5 py-4">
              <div>
                <p className="text-[12px] font-medium text-[var(--text-subtle)]">اختار الحجم / النوع</p>
                <h3 className="text-[17px] font-bold text-[var(--text-primary)]">
                  {product.product_name}
                </h3>
              </div>
              <button
                type="button"
                onClick={onClose}
                aria-label="إغلاق"
                className="flex h-8 w-8 items-center justify-center rounded-lg text-[var(--text-subtle)] hover:bg-[var(--surface-muted)] hover:text-[var(--text-primary)]"
              >
                <X className="h-4 w-4" />
              </button>
            </div>

            <div className="grid gap-2.5 p-5">
              {(product.variants ?? []).map((variant) => (
                <motion.button
                  key={variant.id}
                  type="button"
                  whileHover={{ y: -1, scale: 1.01 }}
                  whileTap={{ scale: 0.985 }}
                  transition={SPRING_SNAPPY}
                  onClick={() => onPick(product, variant)}
                  className="flex items-center justify-between rounded-2xl border border-[var(--border)] bg-[var(--surface-muted)] px-4 py-3.5 text-start transition-colors hover:border-[var(--primary)] hover:bg-[var(--primary-soft)]"
                >
                  <span className="text-[15px] font-semibold text-[var(--text-primary)]">
                    {variant.name}
                  </span>
                  <span className="rounded-xl bg-[var(--surface-card)] px-3 py-1 text-[14px] font-bold text-[var(--primary)] tabular-nums">
                    {formatMoney(variant.price)} ج.م
                  </span>
                </motion.button>
              ))}
            </div>
          </motion.div>
        </motion.div>
      )}
    </AnimatePresence>
  );
}
