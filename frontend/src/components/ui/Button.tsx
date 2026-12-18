import type { ReactNode } from "react";
import { Loader2 } from "lucide-react";
import { motion, type HTMLMotionProps } from "motion/react";

import { SPRING_SNAPPY } from "./Motion";

export type ButtonVariant = "primary" | "secondary" | "ghost";

export interface ButtonProps extends Omit<HTMLMotionProps<"button">, "children"> {
  variant?: ButtonVariant;
  isLoading?: boolean;
  loadingText?: string;
  leftIcon?: ReactNode;
  fullWidth?: boolean;
  children?: ReactNode;
}

const VARIANT_CLASSES: Record<ButtonVariant, string> = {
  primary:
    "bg-[var(--primary)] text-white hover:bg-[var(--primary-hover)] shadow-[0_12px_26px_-10px_var(--primary-glow)] focus-visible:ring-[var(--primary)]",
  secondary:
    "bg-[var(--surface-muted)] text-[var(--text-primary)] hover:bg-[var(--surface-alt)] border border-[var(--border)] focus-visible:ring-[var(--primary)]",
  ghost:
    "bg-transparent text-[var(--text-muted)] hover:bg-[var(--surface-muted)] hover:text-[var(--text-primary)] focus-visible:ring-[var(--primary)]",
};

export function Button({
  variant = "primary",
  isLoading = false,
  loadingText,
  leftIcon,
  fullWidth = false,
  className = "",
  disabled,
  children,
  ...props
}: ButtonProps) {
  const isDisabled = Boolean(disabled || isLoading);

  return (
    <motion.button
      disabled={isDisabled}
      whileHover={isDisabled ? undefined : { y: -1 }}
      whileTap={isDisabled ? undefined : { scale: 0.985, y: 0 }}
      transition={SPRING_SNAPPY}
      className={[
        "inline-flex h-12 items-center justify-center gap-2.5 rounded-[14px] px-5 text-[15px] font-semibold transition-colors duration-200",
        "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-offset-2 focus-visible:ring-offset-[var(--surface-card)]",
        "disabled:cursor-not-allowed disabled:opacity-65",
        fullWidth ? "w-full" : "",
        VARIANT_CLASSES[variant],
        className,
      ]
        .filter(Boolean)
        .join(" ")}
      {...props}
    >
      {isLoading ? (
        <>
          <Loader2 className="h-[18px] w-[18px] animate-spin text-white" aria-hidden="true" />
          <span>{loadingText ?? children}</span>
        </>
      ) : (
        <>
          {leftIcon}
          <span>{children}</span>
        </>
      )}
    </motion.button>
  );
}
