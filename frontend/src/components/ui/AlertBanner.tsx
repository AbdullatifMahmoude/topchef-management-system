import type { ReactNode } from "react";
import { AlertTriangle, CheckCircle2, Info, XCircle } from "lucide-react";
import { motion } from "motion/react";

import { EASE_SMOOTH } from "./Motion";

export type AlertTone = "error" | "warning" | "success" | "info";

export interface AlertBannerProps {
  tone: AlertTone;
  title: string;
  message: string;
  footer?: ReactNode;
}

const TONE_VARS: Record<AlertTone, { bg: string; border: string; accent: string }> = {
  error: {
    bg: "var(--error-soft)",
    border: "var(--error-border)",
    accent: "var(--error)",
  },
  warning: {
    bg: "var(--warning-soft)",
    border: "var(--warning-border)",
    accent: "var(--warning)",
  },
  success: {
    bg: "var(--success-soft)",
    border: "var(--success-border)",
    accent: "var(--success)",
  },
  info: {
    bg: "var(--surface-muted)",
    border: "var(--border)",
    accent: "var(--text-muted)",
  },
};

const TONE_ICONS: Record<AlertTone, typeof Info> = {
  error: XCircle,
  warning: AlertTriangle,
  success: CheckCircle2,
  info: Info,
};

export function AlertBanner({ tone, title, message, footer }: AlertBannerProps) {
  const vars = TONE_VARS[tone];
  const Icon = TONE_ICONS[tone];

  return (
    <motion.div
      role={tone === "error" ? "alert" : "status"}
      initial={{ opacity: 0, y: -8, scale: 0.985 }}
      animate={{ opacity: 1, y: 0, scale: 1 }}
      exit={{ opacity: 0, y: -6, scale: 0.985 }}
      transition={{ duration: 0.24, ease: EASE_SMOOTH }}
      style={{ backgroundColor: vars.bg, borderColor: vars.border }}
      className="flex items-start gap-3 rounded-[14px] border px-3.5 py-3"
    >
      <Icon
        className="mt-0.5 h-[18px] w-[18px] shrink-0"
        style={{ color: vars.accent }}
        aria-hidden="true"
      />
      <div className="min-w-0 flex-1 space-y-0.5">
        <p
          className="text-[13.5px] font-semibold leading-snug"
          style={{ color: vars.accent }}
        >
          {title}
        </p>
        <p className="text-[12.5px] leading-relaxed text-[var(--text-muted)]">
          {message}
        </p>
        {footer && <div className="pt-1.5">{footer}</div>}
      </div>
    </motion.div>
  );
}
