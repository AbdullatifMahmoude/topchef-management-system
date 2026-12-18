import { useEffect, useRef, useState, type FormEvent, type KeyboardEvent } from "react";
import { useMutation } from "@tanstack/react-query";
import {
  ArrowLeft,
  CalendarDays,
  CheckCircle2,
  Clock,
  Eye,
  EyeOff,
  Loader2,
  Lock,
  Moon,
  Sun,
  User,
} from "lucide-react";
import { AnimatePresence, motion } from "motion/react";

import { Button } from "@/components/ui/Button";
import {
  EASE_SMOOTH,
  SPRING_GENTLE,
  SPRING_SNAPPY,
  StaggerGroup,
  StaggerItem,
} from "@/components/ui/Motion";
import { TextField } from "@/components/ui/TextField";
import { useToast } from "@/components/ui/Toast";
import { formatCountdown, toFriendlyArabicError } from "@/lib/errors";
import {
  clearSession,
  getDestinationForRole,
  getSession,
  saveSession,
} from "@/lib/session";
import { applyTheme, getInitialTheme, type Theme } from "@/lib/theme";
import { formatCairoDate, formatCairoTime, getCairoGreeting } from "@/lib/time";
import { loginStaff, type TokenResponse } from "./api";

type Phase = "idle" | "redirecting";

const EASE_CINEMATIC = [0.16, 1, 0.3, 1] as const;

interface FieldErrors {
  username?: string;
  password?: string;
}

export function LoginPage() {
  const [initialSession] = useState(() => {
    const existing = getSession();
    const destination = existing ? getDestinationForRole(existing.role) : null;
    return existing && destination ? { session: existing, destination } : null;
  });

  const [theme, setTheme] = useState<Theme>(() => getInitialTheme());
  const [phase, setPhase] = useState<Phase>(() => (initialSession ? "redirecting" : "idle"));
  const [redirectName, setRedirectName] = useState(
    () => initialSession?.session.fullName || initialSession?.session.username || "",
  );
  const [redirectRole, setRedirectRole] = useState<string>(
    () => initialSession?.session.role || "",
  );

  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [capsLockOn, setCapsLockOn] = useState(false);
  const [fieldErrors, setFieldErrors] = useState<FieldErrors>({});
  const [loginVerified, setLoginVerified] = useState(false);
  const [lockoutSeconds, setLockoutSeconds] = useState(0);
  const [shakeCount, setShakeCount] = useState(0);
  const [now, setNow] = useState(() => new Date());

  const toast = useToast();
  const usernameRef = useRef<HTMLInputElement>(null);
  const passwordRef = useRef<HTMLInputElement>(null);
  const timersRef = useRef<number[]>([]);

  useEffect(() => {
    applyTheme(theme);
  }, [theme]);

  useEffect(() => {
    if (initialSession) {
      const timer = window.setTimeout(() => {
        window.location.replace(initialSession.destination);
      }, 650);
      return () => window.clearTimeout(timer);
    }
    const focusTimer = window.setTimeout(() => usernameRef.current?.focus(), 680);
    return () => window.clearTimeout(focusTimer);
  }, [initialSession]);

  useEffect(() => {
    const interval = window.setInterval(() => setNow(new Date()), 30_000);
    return () => window.clearInterval(interval);
  }, []);

  useEffect(() => {
    return () => {
      timersRef.current.forEach((id) => window.clearTimeout(id));
    };
  }, []);

  useEffect(() => {
    if (lockoutSeconds <= 0) return;
    const timer = window.setInterval(() => {
      setLockoutSeconds((prev) => (prev <= 1 ? 0 : prev - 1));
    }, 1000);
    return () => window.clearInterval(timer);
  }, [lockoutSeconds]);

  function triggerShake() {
    setShakeCount((prev) => prev + 1);
  }

  function toggleTheme() {
    setTheme((prev) => (prev === "dark" ? "light" : "dark"));
  }

  const loginMutation = useMutation({
    mutationFn: loginStaff,
    onSuccess: (data: TokenResponse) => {
      const destination = getDestinationForRole(data.role);
      if (!destination) {
        clearSession();
        toast.warning(
          "الحساب ده مخصص لتطبيق التوصيل",
          "الدخول هنا للكاشير والإدارة فقط. لو إنت كابتن دليفري افتح تطبيق التوصيل الخاص بيك.",
        );
        triggerShake();
        return;
      }

      saveSession(data);
      setLockoutSeconds(0);
      setRedirectName(data.username);
      setRedirectRole(data.role);
      setLoginVerified(true);

      const welcomeTimer = window.setTimeout(() => {
        setPhase("redirecting");
      }, 480);
      const navTimer = window.setTimeout(() => {
        window.location.assign(destination);
      }, 1150);
      timersRef.current.push(welcomeTimer, navTimer);
    },
    onError: (err) => {
      setLoginVerified(false);
      const friendly = toFriendlyArabicError(err);
      const messageWithRef = friendly.requestId
        ? `${friendly.message} (مرجع: ${friendly.requestId})`
        : friendly.message;
      toast.push({
        tone: friendly.tone,
        title: friendly.title,
        message: messageWithRef,
        durationMs: friendly.tone === "error" ? 4800 : 4500,
      });
      triggerShake();
      if (friendly.retryAfterSeconds && friendly.retryAfterSeconds > 0) {
        setLockoutSeconds(friendly.retryAfterSeconds);
      }
      if (friendly.tone === "error") {
        passwordRef.current?.select();
      }
    },
  });

  function validate(): boolean {
    const next: FieldErrors = {};
    const trimmed = username.trim();
    if (!trimmed) {
      next.username = "اكتب اسم المستخدم بتاعك الأول.";
    } else if (trimmed.length < 3) {
      next.username = "اسم المستخدم لازم يكون 3 حروف على الأقل.";
    }
    if (!password) {
      next.password = "اكتب كلمة المرور عشان نفتحلك حسابك.";
    }
    setFieldErrors(next);
    if (next.username) {
      usernameRef.current?.focus();
    } else if (next.password) {
      passwordRef.current?.focus();
    }
    return Object.keys(next).length === 0;
  }

  function handleSubmit(event: FormEvent) {
    event.preventDefault();
    if (loginMutation.isPending || lockoutSeconds > 0) return;
    if (!validate()) {
      triggerShake();
      return;
    }

    loginMutation.mutate({
      username: username.trim(),
      password,
    });
  }

  function handlePasswordKeyState(event: KeyboardEvent<HTMLInputElement>) {
    setCapsLockOn(event.getModifierState("CapsLock"));
  }

  const greeting = getCairoGreeting(now);
  const cairoTime = formatCairoTime(now);
  const cairoDate = formatCairoDate(now);
  const isBusy = loginMutation.isPending || loginVerified || phase === "redirecting";
  const isLocked = lockoutSeconds > 0;

  const roleWelcomeLine =
    redirectRole === "cashier"
      ? "بنفتحلك شاشة الكاشير دلوقتي..."
      : redirectRole === "admin"
        ? "بنجهّزلك لوحة الإدارة دلوقتي..."
        : "ثواني وبنرجّعلك شغلك...";

  return (
    <div className="flex min-h-screen w-full flex-col overflow-x-clip bg-[var(--surface)] transition-colors duration-250">
      {/* Bold Top Chef Crimson Hero Header — Cinematic Beat 1 */}
      <motion.header
        initial={{ opacity: 0, y: -22 }}
        animate={{ opacity: 1, y: 0 }}
        transition={{ duration: 0.65, ease: EASE_CINEMATIC }}
        className="topchef-hero-band relative overflow-hidden rounded-b-[36px] pb-28 text-white shadow-[0_18px_45px_-22px_rgba(143,13,18,0.55)] sm:rounded-b-[48px] sm:pb-32"
      >
        {/* Subtle floating warm highlight orb (GPU transform only) */}
        <div
          aria-hidden="true"
          className="hero-orb absolute -top-24 start-12 h-72 w-72 rounded-full bg-[#ffb800]/30 blur-3xl"
        />

        {/* Subtle Top Utility Row: Date/Time + Theme Toggle */}
        <motion.div
          initial={{ opacity: 0, y: -12 }}
          animate={{ opacity: 1, y: 0 }}
          transition={{ duration: 0.55, delay: 0.16, ease: EASE_CINEMATIC }}
          className="relative z-10 mx-auto flex w-full max-w-5xl items-center justify-between gap-3 px-5 pt-5 sm:px-8 sm:pt-6"
        >
          <div className="inline-flex h-9 items-center gap-2 rounded-full border border-white/20 bg-white/12 px-3.5 text-[12px] font-medium text-white backdrop-blur-md">
            <CalendarDays className="h-3.5 w-3.5 text-[#ffd566]" aria-hidden="true" />
            <span>{cairoDate}</span>
            <span className="text-white/45" aria-hidden="true">•</span>
            <Clock className="h-3.5 w-3.5 text-[#ffd566]" aria-hidden="true" />
            <span className="tabular-nums">{cairoTime}</span>
          </div>

          <motion.button
            type="button"
            onClick={toggleTheme}
            whileHover={{ scale: 1.06 }}
            whileTap={{ scale: 0.92 }}
            transition={SPRING_SNAPPY}
            aria-label={theme === "dark" ? "التبديل إلى الوضع الفاتح" : "التبديل إلى الوضع الليلي"}
            title={theme === "dark" ? "الوضع الفاتح" : "الوضع الليلي"}
            className="flex h-9 w-9 items-center justify-center rounded-full border border-white/20 bg-white/12 text-white backdrop-blur-md transition-colors hover:bg-white/20"
          >
            <AnimatePresence mode="wait" initial={false}>
              <motion.span
                key={theme}
                initial={{ rotate: -60, opacity: 0, scale: 0.6 }}
                animate={{ rotate: 0, opacity: 1, scale: 1 }}
                exit={{ rotate: 60, opacity: 0, scale: 0.6 }}
                transition={{ duration: 0.2, ease: EASE_SMOOTH }}
                className="flex items-center justify-center"
              >
                {theme === "dark" ? (
                  <Sun className="h-[17px] w-[17px] text-[#ffd566]" />
                ) : (
                  <Moon className="h-[17px] w-[17px]" />
                )}
              </motion.span>
            </AnimatePresence>
          </motion.button>
        </motion.div>

        {/* Centered Brand Emblem & Short Companion Greeting — Cinematic Beat 2 */}
        <div className="relative z-10 mx-auto mt-7 flex max-w-lg flex-col items-center px-6 text-center sm:mt-8">
          <motion.div
            initial={{ opacity: 0, y: 22, scale: 0.82 }}
            animate={{ opacity: 1, y: 0, scale: 1 }}
            transition={{ duration: 0.62, delay: 0.18, ease: EASE_CINEMATIC }}
          >
            <motion.div
              whileHover={{ scale: 1.06, rotate: -3 }}
              transition={SPRING_SNAPPY}
              className="mb-4 flex h-[72px] w-[72px] items-center justify-center rounded-[22px] bg-white p-1.5 shadow-xl shadow-black/20 ring-4 ring-white/20"
            >
              <img
                src="/ui/logo.png"
                alt="شعار مطعم توب شيف"
                className="h-full w-full -translate-x-[1px] -translate-y-[3px] object-contain"
              />
            </motion.div>
          </motion.div>

          <motion.h1
            initial={{ opacity: 0, y: 18 }}
            animate={{ opacity: 1, y: 0 }}
            transition={{ duration: 0.58, delay: 0.3, ease: EASE_CINEMATIC }}
            className="text-[26px] font-bold leading-snug tracking-tight text-white sm:text-[31px]"
          >
            {greeting.headline}
          </motion.h1>
        </div>
      </motion.header>

      {/* Overlapping Elevated Login Card — Cinematic Beat 3 */}
      <main className="relative z-20 -mt-20 flex flex-1 flex-col items-center overflow-y-clip px-5 pb-10 sm:-mt-24 sm:px-6">
        <motion.div
          initial={{ opacity: 0, y: 24, scale: 0.96 }}
          animate={{ opacity: 1, y: 0, scale: 1 }}
          transition={{ duration: 0.65, delay: 0.3, ease: EASE_CINEMATIC }}
          className="w-full max-w-[436px]"
        >
          <motion.div
            key={shakeCount}
            animate={shakeCount > 0 ? { x: [0, -7, 7, -5, 5, -2, 2, 0] } : { x: 0 }}
            transition={{ duration: 0.42, ease: "easeInOut" }}
            style={{ boxShadow: "var(--shadow-card)" }}
            className="relative overflow-hidden rounded-[24px] border border-[var(--border)] bg-[var(--surface-card)] transition-colors duration-250"
          >
            {/* Top Crimson Shimmer Loading Bar */}
            <div className="h-[3px] w-full bg-transparent">
              <AnimatePresence>
                {(loginMutation.isPending || phase !== "idle") && (
                  <motion.div
                    key="shimmer"
                    initial={{ opacity: 0 }}
                    animate={{ opacity: 1 }}
                    exit={{ opacity: 0 }}
                    transition={{ duration: 0.2 }}
                    className="loading-shimmer-track h-full w-full"
                  >
                    <div className="loading-shimmer-bar" />
                  </motion.div>
                )}
              </AnimatePresence>
            </div>

            <div className="px-6 py-7 sm:px-9 sm:py-8">
              <AnimatePresence mode="wait">
                {phase === "redirecting" ? (
                  <motion.div
                    key="redirecting"
                    initial={{ opacity: 0, y: 12, scale: 0.96 }}
                    animate={{ opacity: 1, y: 0, scale: 1 }}
                    exit={{ opacity: 0, scale: 0.97 }}
                    transition={SPRING_GENTLE}
                    className="flex flex-col items-center justify-center py-10 text-center"
                  >
                    <motion.div
                      initial={{ scale: 0.4, rotate: -18 }}
                      animate={{ scale: 1, rotate: 0 }}
                      transition={SPRING_SNAPPY}
                      style={{
                        backgroundColor: "var(--success-soft)",
                        color: "var(--success)",
                      }}
                      className="flex h-16 w-16 items-center justify-center rounded-2xl"
                    >
                      <CheckCircle2 className="h-8 w-8" aria-hidden="true" />
                    </motion.div>
                    <h2 className="mt-5 text-[21px] font-bold text-[var(--text-primary)]">
                      أهلاً يا {redirectName}!
                    </h2>
                    <p className="mt-1.5 text-[14px] text-[var(--text-muted)]">
                      {roleWelcomeLine}
                    </p>
                    <div className="mt-6 flex items-center gap-2 text-[12.5px] font-medium text-[var(--primary)]">
                      <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
                      <span>جاري التحويل...</span>
                    </div>
                  </motion.div>
                ) : (
                  <motion.div
                    key="idle"
                    initial={{ opacity: 0, y: 8 }}
                    animate={{ opacity: 1, y: 0 }}
                    exit={{ opacity: 0, y: -8 }}
                    transition={{ duration: 0.26, ease: EASE_SMOOTH }}
                  >
                    <div className="mb-5 text-center">
                      <h2 className="text-[20px] font-bold text-[var(--text-primary)]">
                        سجّل دخولك
                      </h2>
                    </div>

                    <form onSubmit={handleSubmit} noValidate>
                      <StaggerGroup
                        delayChildren={0.44}
                        staggerChildren={0.09}
                        className="space-y-4"
                      >
                        <StaggerItem y={14}>
                          <TextField
                            ref={usernameRef}
                            id="username"
                            name="username"
                            label="اسم المستخدم"
                            placeholder="مثال: ahmed"
                            autoComplete="username"
                            autoCapitalize="none"
                            autoCorrect="off"
                            spellCheck={false}
                            value={username}
                            disabled={isBusy}
                            error={fieldErrors.username}
                            isValid={loginVerified}
                            leadingIcon={<User className="h-[18px] w-[18px]" />}
                            onChange={(e) => {
                              setUsername(e.target.value);
                              if (fieldErrors.username) {
                                setFieldErrors((prev) => ({ ...prev, username: undefined }));
                              }
                            }}
                          />
                        </StaggerItem>

                        <StaggerItem y={14}>
                          <TextField
                            ref={passwordRef}
                            id="password"
                            name="password"
                            type={showPassword ? "text" : "password"}
                            label="كلمة المرور"
                            placeholder="••••••••"
                            autoComplete="current-password"
                            value={password}
                            disabled={isBusy}
                            error={fieldErrors.password}
                            isValid={loginVerified}
                            hint={
                              !fieldErrors.password && capsLockOn
                                ? "خلي بالك: زر الحروف الكبيرة (Caps Lock) شغال."
                                : undefined
                            }
                            leadingIcon={<Lock className="h-[18px] w-[18px]" />}
                            trailingElement={
                              <motion.button
                                type="button"
                                whileTap={{ scale: 0.9 }}
                                transition={SPRING_SNAPPY}
                                onClick={() => setShowPassword((prev) => !prev)}
                                disabled={isBusy}
                                aria-label={showPassword ? "إخفاء كلمة المرور" : "إظهار كلمة المرور"}
                                className="flex h-9 w-9 items-center justify-center rounded-lg text-[var(--text-subtle)] transition-colors hover:bg-[var(--surface-card)] hover:text-[var(--text-primary)] disabled:opacity-50"
                              >
                                {showPassword ? (
                                  <EyeOff className="h-[18px] w-[18px]" />
                                ) : (
                                  <Eye className="h-[18px] w-[18px]" />
                                )}
                              </motion.button>
                            }
                            onKeyUp={handlePasswordKeyState}
                            onKeyDown={handlePasswordKeyState}
                            onBlur={() => setCapsLockOn(false)}
                            onChange={(e) => {
                              setPassword(e.target.value);
                              if (fieldErrors.password) {
                                setFieldErrors((prev) => ({ ...prev, password: undefined }));
                              }
                            }}
                          />
                        </StaggerItem>

                        <StaggerItem y={14} className="pt-2">
                          <Button
                            type="submit"
                            fullWidth
                            isLoading={loginMutation.isPending}
                            loadingText="بنتأكد من بياناتك..."
                            disabled={isLocked}
                            leftIcon={
                              !isLocked ? (
                                <ArrowLeft className="h-[18px] w-[18px]" aria-hidden="true" />
                              ) : undefined
                            }
                          >
                            {isLocked
                              ? `انتظر ${formatCountdown(lockoutSeconds)}`
                              : "ادخل على السيستم"}
                          </Button>
                        </StaggerItem>
                      </StaggerGroup>
                    </form>
                  </motion.div>
                )}
              </AnimatePresence>
            </div>
          </motion.div>

          <motion.p
            initial={{ opacity: 0, y: 10 }}
            animate={{ opacity: 1, y: 0 }}
            transition={{ duration: 0.5, delay: 0.72, ease: EASE_CINEMATIC }}
            className="mt-6 text-center text-[12.5px] text-[var(--text-subtle)]"
          >
            واجهتك مشكلة في الدخول؟{" "}
            <span className="font-semibold text-[var(--text-primary)]">كلّم الأدمن يساعدك فوراً</span>
          </motion.p>
        </motion.div>
      </main>
    </div>
  );
}
