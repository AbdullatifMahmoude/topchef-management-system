export interface CairoGreeting {
  badge: string;
  headline: string;
  subline: string;
}

export function getCairoHour(date: Date = new Date()): number {
  const formatted = new Intl.DateTimeFormat("en-GB", {
    timeZone: "Africa/Cairo",
    hour: "2-digit",
    hour12: false,
  }).format(date);
  return Number(formatted) % 24;
}

export function getCairoGreeting(date: Date = new Date()): CairoGreeting {
  const hour = getCairoHour(date);
  if (hour >= 5 && hour < 12) {
    return {
      badge: "بداية شفت الصباح",
      headline: "صباح الفل يا غالي",
      subline: "يوم جديد ورزق واسع بإذن الله. سجّل دخولك ونبدأ الشغل سوا.",
    };
  }
  if (hour >= 12 && hour < 18) {
    return {
      badge: "ذروة الغداء",
      headline: "منوّر يا غالي",
      subline: "كل حاجة جاهزة عشان تمشي الطلبات بسرعة ومن غير أي لخبطة.",
    };
  }
  if (hour >= 18 || hour < 2) {
    return {
      badge: "شفت المساء",
      headline: "مساء الخير يا غالي",
      subline: "الطلبات السخنة شغالة. ادخل نكمّل السهرة مع بعض بسلاسة.",
    };
  }
  return {
    badge: "آخر الشفت",
    headline: "ربنا يقويك يا غالي",
    subline: "سجّل دخولك عشان تراجع الحسابات وتقفل يومك مرتاح البال.",
  };
}

export function formatCairoTime(date: Date = new Date()): string {
  return new Intl.DateTimeFormat("ar-EG", {
    timeZone: "Africa/Cairo",
    hour: "2-digit",
    minute: "2-digit",
    hour12: true,
  }).format(date);
}

export function formatCairoDate(date: Date = new Date()): string {
  return new Intl.DateTimeFormat("ar-EG", {
    timeZone: "Africa/Cairo",
    weekday: "long",
    day: "numeric",
    month: "long",
  }).format(date);
}
