import { useMemo, useState } from "react";
import {
  ChevronDown,
  ChevronUp,
  Flame,
  PauseCircle,
  PlayCircle,
  Plus,
  Search,
  Sparkles,
  Tag,
  UtensilsCrossed,
} from "lucide-react";
import { AnimatePresence, motion } from "motion/react";

import { EASE_SMOOTH, SPRING_SNAPPY } from "@/components/ui/Motion";
import { formatMoney, getStartingPrice, isDailyPaused } from "../api";
import type {
  CategoryResponse,
  OfferResponse,
  PopularProductResponse,
  ProductResponse,
  VariantResponse,
} from "../types";
import { VariantModal } from "./VariantModal";

interface MenuCatalogProps {
  categories: CategoryResponse[];
  products: ProductResponse[];
  popularProducts: PopularProductResponse[];
  offers: OfferResponse[];
  isLoading: boolean;
  onAddItem: (product: ProductResponse, variant: VariantResponse) => void;
  onApplyOfferCode: (code: string) => void;
  onToggleDailyPause: (product: ProductResponse) => void;
  togglingProductId: number | null;
}

export function MenuCatalog({
  categories,
  products,
  popularProducts,
  offers,
  isLoading,
  onAddItem,
  onApplyOfferCode,
  onToggleDailyPause,
  togglingProductId,
}: MenuCatalogProps) {
  const [selectedCatId, setSelectedCatId] = useState<number | "all">("all");
  const [search, setSearch] = useState("");
  const [offersOpen, setOffersOpen] = useState(false);
  const [pickerProduct, setPickerProduct] = useState<ProductResponse | null>(null);

  const activeCategories = useMemo(
    () => categories.filter((c) => c.is_active),
    [categories],
  );

  const availableProducts = useMemo(
    () => products.filter((p) => p.is_available),
    [products],
  );

  const filteredProducts = useMemo(() => {
    const query = search.trim().toLowerCase();
    return availableProducts.filter((product) => {
      const catMatch = selectedCatId === "all" || product.cat_id === selectedCatId;
      if (!catMatch) return false;
      if (!query) return true;
      return (
        product.product_name.toLowerCase().includes(query) ||
        (product.description ?? "").toLowerCase().includes(query)
      );
    });
  }, [availableProducts, selectedCatId, search]);

  const popularResolved = useMemo(() => {
    const map = new Map(availableProducts.map((p) => [p.id, p]));
    return popularProducts
      .map((item) => map.get(item.product_id))
      .filter((p): p is ProductResponse => Boolean(p && !isDailyPaused(p)))
      .slice(0, 6);
  }, [availableProducts, popularProducts]);

  const activeOffers = useMemo(
    () => offers.filter((o) => o.is_active),
    [offers],
  );

  function handleProductPress(product: ProductResponse) {
    if (isDailyPaused(product)) return;
    const variants = product.variants ?? [];
    if (variants.length === 0) return;
    if (variants.length === 1) {
      onAddItem(product, variants[0]);
      return;
    }
    setPickerProduct(product);
  }

  return (
    <section className="flex min-w-0 flex-1 flex-col gap-4">
      {/* Search + Active Offers Toggle */}
      <div className="flex flex-col gap-3 sm:flex-row sm:items-center">
        <div className="relative flex-1">
          <Search
            className="pointer-events-none absolute start-3.5 top-1/2 h-[18px] w-[18px] -translate-y-1/2 text-[var(--text-subtle)]"
            aria-hidden="true"
          />
          <input
            type="search"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder="دوّر على صنف بالاسم..."
            className="h-12 w-full rounded-2xl border border-[var(--border)] bg-[var(--surface-card)] ps-11 pe-4 text-[14.5px] text-[var(--text-primary)] placeholder:text-[var(--text-subtle)] outline-none transition-all focus:border-[var(--primary)] focus:ring-4 focus:ring-[var(--primary-soft)]"
          />
        </div>

        {activeOffers.length > 0 && (
          <motion.button
            type="button"
            whileTap={{ scale: 0.97 }}
            transition={SPRING_SNAPPY}
            onClick={() => setOffersOpen((prev) => !prev)}
            style={{
              backgroundColor: offersOpen ? "var(--primary)" : "var(--gold-soft)",
              color: offersOpen ? "#fff" : "var(--gold-text)",
            }}
            className="inline-flex h-12 shrink-0 items-center justify-center gap-2 rounded-2xl px-4 text-[13.5px] font-bold transition-colors"
          >
            <Tag className="h-4 w-4" aria-hidden="true" />
            <span>العروض ({activeOffers.length})</span>
            {offersOpen ? <ChevronUp className="h-4 w-4" /> : <ChevronDown className="h-4 w-4" />}
          </motion.button>
        )}
      </div>

      {/* Collapsible Active Offers Strip */}
      <AnimatePresence initial={false}>
        {offersOpen && activeOffers.length > 0 && (
          <motion.div
            initial={{ opacity: 0, y: -8, scale: 0.99 }}
            animate={{ opacity: 1, y: 0, scale: 1 }}
            exit={{ opacity: 0, y: -8, scale: 0.99 }}
            transition={{ duration: 0.22, ease: EASE_SMOOTH }}
            className="flex gap-2.5 overflow-x-auto rounded-2xl border border-[var(--border)] bg-[var(--surface-card)] p-3"
          >
            {activeOffers.map((offer) => (
              <motion.button
                key={offer.offer_id}
                type="button"
                whileTap={{ scale: 0.97 }}
                transition={SPRING_SNAPPY}
                onClick={() => onApplyOfferCode(offer.code)}
                className="flex shrink-0 items-center gap-3 rounded-xl border border-[var(--border)] bg-[var(--surface-muted)] px-3.5 py-2.5 text-start transition-colors hover:border-[var(--primary)]"
              >
                <Sparkles className="h-4 w-4 shrink-0 text-[var(--primary)]" aria-hidden="true" />
                <div>
                  <p className="text-[13px] font-bold text-[var(--text-primary)]">
                    {offer.display_name || offer.code}
                  </p>
                  <p className="text-[11px] font-semibold text-[var(--gold-text)]" dir="ltr">
                    {offer.code}
                  </p>
                </div>
              </motion.button>
            ))}
          </motion.div>
        )}
      </AnimatePresence>

      {/* Popular Quick-Pick Strip */}
      {popularResolved.length > 0 && !search.trim() && (
        <div className="flex items-center gap-2 overflow-x-auto pb-0.5">
          <span className="inline-flex shrink-0 items-center gap-1 text-[12px] font-semibold text-[var(--primary)]">
            <Flame className="h-3.5 w-3.5" aria-hidden="true" />
            الأكثر طلباً:
          </span>
          {popularResolved.map((product) => (
            <motion.button
              key={`pop-${product.id}`}
              type="button"
              whileTap={{ scale: 0.95 }}
              transition={SPRING_SNAPPY}
              onClick={() => handleProductPress(product)}
              className="shrink-0 rounded-full border border-[var(--border)] bg-[var(--surface-card)] px-3 py-1.5 text-[12.5px] font-medium text-[var(--text-primary)] transition-colors hover:border-[var(--primary)] hover:text-[var(--primary)]"
            >
              {product.product_name}
            </motion.button>
          ))}
        </div>
      )}

      {/* Category Filter Pills */}
      <div className="flex gap-2 overflow-x-auto pb-1">
        <button
          type="button"
          onClick={() => setSelectedCatId("all")}
          className={[
            "relative shrink-0 rounded-xl px-4 py-2 text-[13.5px] font-semibold transition-colors",
            selectedCatId === "all"
              ? "text-white"
              : "border border-[var(--border)] bg-[var(--surface-card)] text-[var(--text-muted)] hover:text-[var(--text-primary)]",
          ].join(" ")}
        >
          {selectedCatId === "all" && (
            <motion.span
              layoutId="pos-active-category"
              transition={SPRING_SNAPPY}
              className="absolute inset-0 rounded-xl bg-[var(--primary)] shadow-sm"
            />
          )}
          <span className="relative z-10">الكل</span>
        </button>

        {activeCategories.map((category) => {
          const isActive = selectedCatId === category.id;
          return (
            <button
              key={category.id}
              type="button"
              onClick={() => setSelectedCatId(category.id)}
              className={[
                "relative shrink-0 rounded-xl px-4 py-2 text-[13.5px] font-semibold transition-colors",
                isActive
                  ? "text-white"
                  : "border border-[var(--border)] bg-[var(--surface-card)] text-[var(--text-muted)] hover:text-[var(--text-primary)]",
              ].join(" ")}
            >
              {isActive && (
                <motion.span
                  layoutId="pos-active-category"
                  transition={SPRING_SNAPPY}
                  className="absolute inset-0 rounded-xl bg-[var(--primary)] shadow-sm"
                />
              )}
              <span className="relative z-10">{category.cat_name}</span>
            </button>
          );
        })}
      </div>

      {/* Product Grid */}
      {isLoading ? (
        <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 xl:grid-cols-4">
          {Array.from({ length: 8 }).map((_, i) => (
            <div
              key={i}
              className="h-[196px] animate-pulse rounded-[20px] border border-[var(--border)] bg-[var(--surface-card)] p-3"
            >
              <div className="h-24 rounded-xl bg-[var(--surface-muted)]" />
              <div className="mt-3 h-4 w-3/4 rounded-md bg-[var(--surface-muted)]" />
              <div className="mt-2 h-4 w-1/3 rounded-md bg-[var(--surface-muted)]" />
            </div>
          ))}
        </div>
      ) : filteredProducts.length === 0 ? (
        <div className="flex flex-col items-center justify-center rounded-[22px] border border-dashed border-[var(--border)] bg-[var(--surface-card)] py-16 text-center">
          <UtensilsCrossed className="h-9 w-9 text-[var(--text-subtle)]" aria-hidden="true" />
          <p className="mt-3 text-[15px] font-semibold text-[var(--text-primary)]">
            مفيش أصناف مطابقة للبحث ده
          </p>
          <p className="mt-1 text-[13px] text-[var(--text-muted)]">
            جرّب تمسح البحث أو تختار تصنيف تاني
          </p>
        </div>
      ) : (
        <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 xl:grid-cols-4">
          {filteredProducts.map((product) => {
            const paused = isDailyPaused(product);
            const startingPrice = getStartingPrice(product);
            const hasMultiple = (product.variants?.length ?? 0) > 1;
            const isToggling = togglingProductId === product.id;

            return (
              <motion.article
                key={product.id}
                whileHover={paused ? undefined : { y: -3 }}
                whileTap={paused ? undefined : { scale: 0.985 }}
                transition={SPRING_SNAPPY}
                className={[
                  "group relative flex flex-col overflow-hidden rounded-[20px] border bg-[var(--surface-card)] transition-colors",
                  paused
                    ? "border-[var(--border)] opacity-65"
                    : "border-[var(--border)] hover:border-[var(--primary)]/45",
                ].join(" ")}
              >
                <button
                  type="button"
                  disabled={paused}
                  onClick={() => handleProductPress(product)}
                  className="flex flex-1 flex-col p-3 text-start disabled:cursor-not-allowed"
                >
                  <div className="relative h-24 w-full overflow-hidden rounded-xl bg-[var(--surface-muted)]">
                    {product.image_url ? (
                      <img
                        src={product.image_url}
                        alt={product.product_name}
                        loading="lazy"
                        className="h-full w-full object-cover transition-transform duration-300 group-hover:scale-105"
                      />
                    ) : (
                      <div className="flex h-full w-full items-center justify-center text-[var(--text-subtle)]/55">
                        <UtensilsCrossed className="h-7 w-7" aria-hidden="true" />
                      </div>
                    )}

                    {paused && (
                      <span className="absolute inset-0 flex items-center justify-center bg-black/55 text-[12px] font-bold text-white">
                        متوقف اليوم
                      </span>
                    )}

                    {hasMultiple && !paused && (
                      <span className="absolute top-2 start-2 rounded-lg bg-black/65 px-2 py-0.5 text-[10.5px] font-semibold text-white backdrop-blur-xs">
                        {product.variants?.length} أحجام
                      </span>
                    )}
                  </div>

                  <h3 className="mt-2.5 line-clamp-2 text-[14px] font-bold leading-snug text-[var(--text-primary)]">
                    {product.product_name}
                  </h3>

                  <div className="mt-auto flex items-center justify-between pt-2.5">
                    <span className="text-[14px] font-bold text-[var(--primary)] tabular-nums">
                      {hasMultiple ? "من " : ""}
                      {formatMoney(startingPrice)} ج.م
                    </span>
                    {!paused && (
                      <span className="flex h-7 w-7 items-center justify-center rounded-lg bg-[var(--primary-soft)] text-[var(--primary)] transition-colors group-hover:bg-[var(--primary)] group-hover:text-white">
                        <Plus className="h-4 w-4" aria-hidden="true" />
                      </span>
                    )}
                  </div>
                </button>

                {/* Subtle Cashier Daily Pause Switch */}
                <button
                  type="button"
                  disabled={isToggling}
                  onClick={() => onToggleDailyPause(product)}
                  title={paused ? "إرجاع الصنف لباقي اليوم" : "إيقاف الصنف لباقي يوم العمل"}
                  aria-label={paused ? "إرجاع الصنف" : "إيقاف الصنف اليوم"}
                  className="absolute top-4 end-4 flex h-7 w-7 items-center justify-center rounded-lg bg-[var(--surface-card)]/90 text-[var(--text-subtle)] shadow-sm backdrop-blur-xs transition-colors hover:text-[var(--primary)] disabled:opacity-50"
                >
                  {paused ? (
                    <PlayCircle className="h-4 w-4 text-[var(--success)]" />
                  ) : (
                    <PauseCircle className="h-4 w-4" />
                  )}
                </button>
              </motion.article>
            );
          })}
        </div>
      )}

      <VariantModal
        product={pickerProduct}
        onClose={() => setPickerProduct(null)}
        onPick={(product, variant) => {
          onAddItem(product, variant);
          setPickerProduct(null);
        }}
      />
    </section>
  );
}
