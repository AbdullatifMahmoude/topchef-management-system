import { ApiError } from "./api";

export interface FriendlyError {
  title: string;
  message: string;
  tone: "error" | "warning";
  retryAfterSeconds?: number;
  requestId?: string;
}

export function parseLockoutSeconds(detail: unknown): number | null {
  if (typeof detail !== "string") return null;
  const englishMatch = detail.match(/try again in\s+(\d+)\s*second/i);
  if (englishMatch) return Number(englishMatch[1]);
  const arabicMatch = detail.match(/بعد\s+(\d+)\s*ثاني/);
  if (arabicMatch) return Number(arabicMatch[1]);
  return null;
}

function firstValidationMessage(detail: unknown): string | null {
  if (!Array.isArray(detail) || detail.length === 0) return null;
  const first = detail[0] as { field?: string; message?: string } | undefined;
  if (!first) return null;
  if (first.field === "username") {
    return "اسم المستخدم لازم يكون 3 حروف على الأقل يا بطل.";
  }
  if (first.field === "password") {
    return "اكتب كلمة المرور الأول عشان ندخلك.";
  }
  return first.message ?? null;
}

export function formatCountdown(totalSeconds: number): string {
  const safe = Math.max(0, Math.floor(totalSeconds));
  const mins = Math.floor(safe / 60);
  const secs = safe % 60;
  return `${mins}:${secs.toString().padStart(2, "0")}`;
}

export function toFriendlyArabicError(err: unknown): FriendlyError {
  if (!(err instanceof ApiError)) {
    return {
      title: "حصلت حاجة غير متوقعة",
      message: "معلش، جرّب تاني كمان لحظة. لو اتكررت بلّغ الإدارة.",
      tone: "error",
    };
  }

  if (err.isTimeout) {
    return {
      title: "السيرفر طول في الرد",
      message: "الاتصال أبطأ من العادي دلوقتي — اتأكد من النت وجرّب تدخل تاني.",
      tone: "warning",
    };
  }

  if (err.isNetworkError) {
    return {
      title: "مفيش اتصال بالسيرفر",
      message: "اتأكد إن الإنترنت شغال عندك، وأول ما يرجع جرّب تدخل تاني.",
      tone: "warning",
    };
  }

  const lockoutSeconds = parseLockoutSeconds(err.detail);
  if (lockoutSeconds !== null && lockoutSeconds > 0) {
    return {
      title: "ريح شوية — الحساب اتقفل مؤقتاً",
      message: "حصلت محاولات دخول غلط متكررة لحماية حسابك. تقدر تحاول تاني أول ما العداد يخلص.",
      tone: "warning",
      retryAfterSeconds: lockoutSeconds,
    };
  }

  if (err.status === 429 || err.errorCode === "RATE_LIMITED") {
    return {
      title: "محاولات كتير في وقت قصير",
      message: "استنى لحظة بسيطة وجرّب تاني عشان نحافظ على أمان السيستم.",
      tone: "warning",
      retryAfterSeconds: 30,
    };
  }

  const detailText = typeof err.detail === "string" ? err.detail.toLowerCase() : "";

  if (err.status === 401) {
    if (detailText.includes("deactivated") || detailText.includes("inactive")) {
      return {
        title: "الحساب ده موقوف حالياً",
        message: "لو فاكر إن ده غلطة، كلم الأدمن يفعّل حسابك وتدخل على طول.",
        tone: "warning",
      };
    }
    if (detailText.includes("locked") || detailText.includes("مقفل")) {
      return {
        title: "الحساب مقفول مؤقتاً",
        message: "استنى شوية وجرّب تاني بعد ما تهدى المحاولات.",
        tone: "warning",
      };
    }
    return {
      title: "اسم المستخدم أو كلمة المرور مش صح",
      message: "راجع بياناتك تاني (واتأكد إن اللغة والـ Caps Lock مظبوطين) وجرّب.",
      tone: "error",
    };
  }

  if (err.status === 403) {
    return {
      title: "ملكش صلاحية تدخل من هنا",
      message: "الحساب ده مش مخصص للشاشة دي — لو محتاج مساعدة كلم الإدارة.",
      tone: "warning",
    };
  }

  if (err.status === 422 || err.errorCode === "VALIDATION_ERROR") {
    return {
      title: "فيه بيانات ناقصة أو مش مظبوطة",
      message: firstValidationMessage(err.detail) ?? "راجع اسم المستخدم وكلمة المرور وجرّب تاني.",
      tone: "warning",
    };
  }

  if (err.status === 503 || err.errorCode === "AUTH_SERVICE_UNAVAILABLE") {
    return {
      title: "السيستم بيعمل صيانة لحظية",
      message: "خدمة الدخول مش متاحة حالياً — جرّب تاني بعد دقيقة بسيطة.",
      tone: "warning",
      requestId: err.requestId,
    };
  }

  if (err.status >= 500) {
    return {
      title: "في عطل بسيط عندنا في السيرفر",
      message: "المشكلة مش منك خالص! جرّب تاني بعد شوية، ولو استمرت ابعت رقم المتابعة للدعم.",
      tone: "error",
      requestId: err.requestId,
    };
  }

  return {
    title: "تعذّر تسجيل الدخول",
    message: typeof err.detail === "string" ? err.detail : "راجع بياناتك وجرّب تاني.",
    tone: "error",
    requestId: err.requestId,
  };
}
