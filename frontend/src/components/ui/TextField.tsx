import { forwardRef, type InputHTMLAttributes, type ReactNode } from "react";

export interface TextFieldProps extends InputHTMLAttributes<HTMLInputElement> {
  label: string;
  error?: string;
  isValid?: boolean;
  hint?: string;
  leadingIcon?: ReactNode;
  trailingElement?: ReactNode;
}

export const TextField = forwardRef<HTMLInputElement, TextFieldProps>(function TextField(
  { label, error, isValid = false, hint, leadingIcon, trailingElement, id, className = "", ...props },
  ref,
) {
  const inputId = id ?? props.name;
  const hasError = Boolean(error);
  const iconColor = hasError
    ? "var(--error)"
    : isValid
      ? "var(--success)"
      : "var(--text-subtle)";

  return (
    <div className="space-y-1.5">
      <label
        htmlFor={inputId}
        className="block text-[13px] font-medium text-[var(--text-primary)]"
      >
        {label}
      </label>

      <div className="relative flex items-center">
        {leadingIcon && (
          <span
            className="pointer-events-none absolute start-3.5 flex items-center transition-colors"
            style={{ color: iconColor }}
            aria-hidden="true"
          >
            {leadingIcon}
          </span>
        )}

        <input
          ref={ref}
          id={inputId}
          aria-invalid={hasError}
          aria-describedby={error ? `${inputId}-error` : hint ? `${inputId}-hint` : undefined}
          className={[
            "h-[50px] w-full rounded-[14px] border text-[15px] text-[var(--text-primary)] placeholder:text-[var(--text-subtle)]",
            "transition-all duration-200 outline-none",
            "disabled:cursor-not-allowed disabled:opacity-60",
            leadingIcon ? "ps-11" : "ps-4",
            trailingElement ? "pe-12" : "pe-4",
            hasError
              ? "border-[var(--error)] bg-[var(--error-soft)] focus:ring-4 focus:ring-[var(--error-soft)]"
              : isValid
                ? "border-[var(--success)] bg-[var(--surface-card)] focus:border-[var(--success)] focus:bg-[var(--surface-card)] focus:ring-4 focus:ring-[var(--success-soft)]"
                : "border-[var(--border)] bg-[var(--surface-muted)] hover:border-[var(--text-subtle)]/40 focus:border-[var(--primary)] focus:bg-[var(--surface-card)] focus:ring-4 focus:ring-[var(--primary-soft)]",
            className,
          ]
            .filter(Boolean)
            .join(" ")}
          {...props}
        />

        {trailingElement && (
          <div className="absolute end-2 flex items-center">{trailingElement}</div>
        )}
      </div>

      {error ? (
        <p
          id={`${inputId}-error`}
          role="alert"
          className="text-[12.5px] font-medium text-[var(--error)]"
        >
          {error}
        </p>
      ) : hint ? (
        <p
          id={`${inputId}-hint`}
          className="text-[12.5px] font-medium text-[var(--gold-text)]"
        >
          {hint}
        </p>
      ) : null}
    </div>
  );
});
