const API_BASE = window.location.origin;
const adminCashierView = document.body.dataset.cashierRole === "admin";
const TOPCHEF_PRINT_AGENT_URL = "http://127.0.0.1:8199";

// Print Agent bridge: sends invoice data to the native local service only.
async function printReceipt(orderData) {
  let printOrder = orderData;
  if (["instapay", "wallet"].includes(orderData.payment_method)) {
    let destination = orderData.payment_method === "wallet" ? "01212758001" : "01009515031";
    try {
      const response = await fetch(`${API_BASE}/settings/menu-checkout`, { cache: "no-store" });
      if (response.ok) {
        const settings = await response.json();
        destination = orderData.payment_method === "instapay"
          ? settings.instapay_account || destination
          : settings.wallet_number || destination;
      }
    } catch (error) {
      console.warn("Could not refresh payment destination for receipt", error);
    }
    printOrder = { ...orderData, payment_destination: destination };
  }

  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 1800);

  try {
    const response = await fetch(`${TOPCHEF_PRINT_AGENT_URL}/api/print`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ order: printOrder, receipt_type: "customer" }),
      targetAddressSpace: "loopback",
      signal: controller.signal,
    });
    if (!response.ok) {
      const error = await response.json().catch(() => ({}));
      throw new Error(error.detail || `Print Agent returned ${response.status}`);
    }
    return true;
  } catch (error) {
    console.error("Top Chef Print Agent is unavailable.", error);
    const message = "تطبيق Top Chef Print Agent غير مُشغّل أو لم يتم اختيار طابعة";
    if (typeof showToast === "function") showToast(message, "error");
    else alert(message);
    return false;
  } finally {
    clearTimeout(timeout);
  }
}
// End Print Agent bridge.

// Show the human-friendly sequence part of the order number.
// ===================================================
//  Global API Fetch Wrapper
// ===================================================
async function apiFetch(path, options = {}) {
  const token = localStorage.getItem("token");
  const url = path.startsWith("http") ? path : `${API_BASE}${path}`;

  const headers = {
    "Content-Type": "application/json",
    ...(token ? { Authorization: "Bearer " + token } : {}),
    ...(options.headers || {}),
  };

  try {
    const response = await fetch(url, { ...options, headers });

    // إذا انتهت الجلسة أو الـ Token غير صالح (401)
    // ومسموح لنا بالتحويل التلقائي (الوضع الافتراضي)
    if (response.status === 401 && !options.suppress401) {
      console.warn(
        "Session expired or unauthorized (401). Redirecting to login...",
      );
      ["token", "token_type", "user_id", "username", "role", "user"].forEach((key) => localStorage.removeItem(key));
      window.location.replace("../index.html");
      return response;
    }

    return response;
  } catch (error) {
    console.error(`Fetch error for ${url}:`, error);
    throw error;
  }
}

// ===================================================
//  State
// ===================================================
let categories = [];
let products = [];
let popularProducts = [];
let activeOffers = [];
let offersRefreshTimer = null;
let selectedOfferCode = null;
let activeCatId = null;
let cart = [];

// Online Orders State
let onlineOrdersList = [];
let onlineOrdersFilter = "all"; // 'all', 'new', 'ready', 'cancelled'
let onlineOrdersSearchTerm = "";
let onlineOrdersCurrentPage = 1;
let onlineOrdersTotal = 0;
let totalNewOrdersGlobalCount = 0; // New orders only
const ordersPageSize = 30;
let lastNewOrdersCount = 0;
let isNotificationSoundEnabled = true;
let cashierLiveSocket = null;
let ordersSnapshotLoaded = false;
let lastSocketOrderUpdate = Date.now();

// نوع الطلب: null | 'dine_in' | 'takeaway' | 'delivery'
let orderType = null;
// بيانات الديليفري المختار
let selectedDelivery = null; // { id, name }
let selectedDeliveryFee = null; // number
let selectedDineInFee = null; // number (رسوم الصالة)

// بيانات عميل الديليفري
let deliveryCustomerInfo = {
  phone: "",
  name: "",
  customerId: null,
  addresses: [],
  selectedAddressId: null,
  newAddress: "",
};
let _phoneSearchTimeout = null;

function normalizePhoneDigits(phone) {
  const arabicMap = {
    "٠": "0", "١": "1", "٢": "2", "٣": "3", "٤": "4",
    "٥": "5", "٦": "6", "٧": "7", "٨": "8", "٩": "9",
    "۰": "0", "۱": "1", "۲": "2", "۳": "3", "۴": "4",
    "۵": "5", "۶": "6", "۷": "7", "۸": "8", "۹": "9",
  };
  let digits = String(phone || "")
    .replace(/[٠-٩۰-۹]/g, (d) => arabicMap[d] || d)
    .replace(/\D/g, "");

  // +20 / 20 country code → local 01xxxxxxxxx
  if (digits.startsWith("20") && digits.length >= 12) {
    digits = "0" + digits.slice(2);
  }
  if (digits.length === 10 && digits.startsWith("1")) {
    digits = "0" + digits;
  }
  return digits.slice(0, 11);
}

function hasFeeValue(value) {
  return value !== null && value !== undefined && value !== "";
}

function formatFeeValue(value) {
  const numericValue = Number(value);
  return Number.isFinite(numericValue) ? `${numericValue.toFixed(0)} ج.م` : "0 ج.م";
}

function isValidEgyptianPhone(phone) {
  return /^\d{11}$/.test(normalizePhoneDigits(phone));
}


function getOrderAddressText(order) {
  if (!order) return "";
  const raw = order.customer_address || order.address || "";
  if (raw && typeof raw === "object") {
    return raw.address || raw.address_line || raw.full_address || raw.street || raw.name || "";
  }
  return raw || "";
}

// ===================================================
//  Init
// ===================================================
async function init() {
  // Start WebSocket connection early
  setupWebSocket();

  showGlobalLoader(true);

  try {
    const [catsRes, prodsRes, popularRes, offersRes] = await Promise.all([
      apiFetch("/menu/categories"),
      apiFetch("/menu/products"),
      apiFetch("/menu/products/popular?limit=8", { hideLoader: true }).catch(() => null),
      apiFetch("/offers/", { hideLoader: true }).catch(() => null),
    ]);

    if (!catsRes.ok || !prodsRes.ok) throw new Error("API error loading menu");

    categories = await catsRes.json();
    products = await prodsRes.json();
    popularProducts = popularRes && popularRes.ok ? await popularRes.json() : [];
    activeOffers = offersRes && offersRes.ok ? await offersRes.json() : [];

    categories = Array.isArray(categories)
      ? categories.filter((c) => c.is_active)
      : [];

    if (categories.length > 0) {
      activeCatId = categories[0].id;
    }

    renderTabs();
    renderPopularProducts();
    renderItems();
    renderCashierOffersBoard();
    initWebOrdersToggle();

    // Initial badge refresh
    refreshNewOrdersBadge();
  } catch (err) {
    console.error("API error:", err);
    document.getElementById("items_grid").innerHTML =
      `<p style="color:#e40411;text-align:center;grid-column:1/-1">حدث خطأ في تحميل البيانات</p>`;
  } finally {
    showGlobalLoader(false);
    try {
      const pending = readPendingCashierOrder();
      if (pending) showConfirmModal({ grandTotal: pending.grandTotal, orderType: pending.payload.order_type });
    } catch (error) { showToast(error.message, "error"); }
  }
}

// ===================================================
//  Tabs
// ===================================================
function renderTabs() {
  const container = document.getElementById("category_tabs");
  container.innerHTML = "";

  categories.forEach((cat) => {
    const btn = document.createElement("button");
    btn.className = "tab_btn" + (cat.id === activeCatId ? " active" : "");
    btn.textContent = cat.cat_name;
    btn.onclick = () => {
      activeCatId = cat.id;
      renderTabs();
      renderItems();
    };
    container.appendChild(btn);
  });
}

// ===================================================
//  Items Grid
// ===================================================
let dailyAvailabilityRefreshTimer = null;
function isDailyUnavailable(product) {
  const until = product?.temporary_unavailable_until;
  return Boolean(until && Date.parse(`${until.replace(/Z$|[+-]\d\d:\d\d$/, "")}Z`) > Date.now());
}

async function toggleDailyProduct(productId, button) {
  button.disabled = true;
  try {
    const response = await apiFetch(`/menu/products/${productId}/daily-availability`, { method: "PATCH" });
    if (!response.ok) throw new Error((await response.json().catch(() => ({}))).detail || "تعذر تحديث الصنف");
    const updated = await response.json();
    products = products.map((product) => product.id === updated.id ? updated : product);
    renderItems();
    renderPopularProducts();
    showToast(isDailyUnavailable(updated) ? "الصنف غير متاح لباقي يوم العمل" : "الصنف متاح الآن", "success");
  } catch (error) {
    showToast(error.message || "تعذر تحديث الصنف", "error");
    button.disabled = false;
  }
}

function renderItems() {
  const grid = document.getElementById("items_grid");
  grid.innerHTML = "";
  clearTimeout(dailyAvailabilityRefreshTimer);
  const nextExpiry = products.map((product) => product.temporary_unavailable_until)
    .filter(Boolean).map((value) => Date.parse(`${value.replace(/Z$|[+-]\d\d:\d\d$/, "")}Z`))
    .filter((value) => value > Date.now()).sort((a, b) => a - b)[0];
  if (nextExpiry) dailyAvailabilityRefreshTimer = setTimeout(() => {
    renderItems();
    renderPopularProducts();
    renderEditModalItems();
  }, Math.max(0, nextExpiry - Date.now() + 50));

  const searchTerm = String(window.localProductSearchTerm || "").trim().toLowerCase();
  const catProducts = products.filter(
    (p) => p.cat_id === activeCatId && p.is_available && (!searchTerm || String(p.product_name || "").toLowerCase().includes(searchTerm) || String(p.description || p.desc || "").toLowerCase().includes(searchTerm)),
  );

  if (catProducts.length === 0) {
    grid.innerHTML = `<p style="color:var(--color-subtext);grid-column:1/-1;text-align:center;padding:30px">لا توجد أصناف في هذا التصنيف</p>`;
    return;
  }

  catProducts.forEach((product) => {
    const variants = product.variants || [];
    const prices = variants
      .map((v) => parseFloat(v.price))
      .filter((p) => !isNaN(p) && p > 0);

    const price = prices.length > 0 ? Math.min(...prices) : 0;

    const priceLabel =
      variants.length > 1
        ? ` ${price} ج.م`
        : price > 0
          ? `${price} ج.م`
          : "السعر غير محدد";

    const description =
      product.description || product.desc || product.product_desc || "";
    const descriptionHtml = description
      ? `<p style="font-size: 11px; color: var(--color-subtext);  line-height: 1.4; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; text-overflow: ellipsis;margin:0">${description}</p>`
      : "";

    const card = document.createElement("div");
    const unavailable = isDailyUnavailable(product);
    card.className = `item_card${unavailable ? " daily_unavailable" : ""}`;
    const productOffers = getActiveOffersForProduct(product.id);
    const offerBadge = productOffers.length
      ? `<div class="product_offer_badge" title="${productOffers.map((offer) => offer.display_name || offer.code).join("، ")}">
          <span>${formatProductOffer(productOffers[0])}</span>
          ${productOffers.length > 1 ? `<small>+${productOffers.length - 1}</small>` : ""}
        </div>`
      : "";
    card.innerHTML = `
      ${offerBadge}
      <button type="button" class="daily_availability_toggle" aria-label="${unavailable ? "إتاحة المنتج" : "إيقاف المنتج اليوم"}" title="${unavailable ? "إتاحة المنتج" : "إيقاف المنتج اليوم"}" aria-pressed="${unavailable}"><span class="daily_availability_dot" aria-hidden="true"></span></button>
      ${unavailable ? '<span class="daily_unavailable_badge">غير متاح</span>' : ""}
      <h1>${product.product_name}</h1>
      ${descriptionHtml}
      <h2>${priceLabel}</h2>
    `;
    card.querySelector(".daily_availability_toggle").onclick = (event) => {
      event.stopPropagation();
      toggleDailyProduct(product.id, event.currentTarget);
    };
    card.onclick = () => {
      if (isDailyUnavailable(product)) return showToast("الصنف غير متاح لباقي يوم العمل", "error");
      handleProductClick(product, price);
    };
    grid.appendChild(card);
  });
}

// ===================================================
//  Variant Picker
// ===================================================
function handleProductClick(product, defaultPrice) {
  const variants = product.variants || [];
  if (variants.length <= 1) {
    addToCart({
      id: product.id,
      name: product.product_name,
      price: defaultPrice,
    });
    return;
  }
  showVariantPicker(product);
}

function showVariantPicker(product) {
  const old = document.getElementById("variant_picker");
  if (old) old.remove();

  const overlay = document.createElement("div");
  overlay.id = "variant_picker";
  overlay.style.cssText = `
    position:fixed;inset:0;background:rgba(0,0,0,0.75);
    display:flex;align-items:center;justify-content:center;z-index:9999;
  `;

  const box = document.createElement("div");
  box.style.cssText = `
    background:rgba(15,12,6,0.97);border:1px solid var(--color-primary-border);
    border-radius:16px;padding:24px;min-width:280px;display:flex;
    flex-direction:column;gap:12px;direction:rtl;
  `;

  box.innerHTML = `
    <h2 style="color:var(--color-primary);font-size:16px;margin:0;text-align:center">${product.product_name}</h2>
    <p style="color:var(--color-subtext);font-size:13px;text-align:center;margin:0">اختر الحجم</p>
  `;

  product.variants.forEach((v) => {
    const btn = document.createElement("button");
    btn.style.cssText = `
      background:var(--color-primary-light);border:1px solid var(--color-primary-border);
      border-radius:10px;padding:10px 16px;color:var(--color-text);font-family:Cairo,sans-serif;
      font-size:14px;font-weight:700;cursor:pointer;display:flex;
      justify-content:space-between;align-items:center;
    `;
    btn.innerHTML = `<span>${v.name}</span><span style="color:var(--color-primary)">${parseFloat(v.price)} ج.م</span>`;
    btn.onclick = () => {
      addToCart({
        id: `${product.id}_${v.id}`,
        name: `${product.product_name} (${v.name})`,
        price: parseFloat(v.price),
      });
      overlay.remove();
    };
    box.appendChild(btn);
  });

  const cancelBtn = document.createElement("button");
  cancelBtn.textContent = "إلغاء";
  cancelBtn.style.cssText = `
    background:transparent;border:1px solid var(--color-subtext);border-radius:10px;
    padding:8px;color:var(--color-subtext);font-family:Cairo,sans-serif;
    font-size:14px;cursor:pointer;margin-top:4px;
  `;
  cancelBtn.onclick = () => overlay.remove();
  box.appendChild(cancelBtn);

  overlay.appendChild(box);
  overlay.onclick = (e) => {
    if (e.target === overlay) overlay.remove();
  };
  document.body.appendChild(overlay);
}

// ===================================================
//  Cart Logic
// ===================================================
function addToCart(item) {
  const existing = cart.find((c) => String(c.item.id) === String(item.id));
  if (existing) {
    existing.qty++;
  } else {
    cart.push({ item, qty: 1 });
  }
  renderCart();
}

function removeFromCart(itemId) {
  cart = cart.filter((c) => String(c.item.id) !== String(itemId));
  renderCart();
}

function changeQty(itemId, delta) {
  const entry = cart.find((c) => String(c.item.id) === String(itemId));
  if (!entry) return;
  entry.qty += delta;
  if (entry.qty <= 0) {
    cart = cart.filter((c) => String(c.item.id) !== String(itemId));
  }
  renderCart();
}

function renderCart() {
  const list = document.getElementById("cart_list");
  const empty = document.getElementById("cart_empty");
  const totalEl = document.getElementById("total_price");

  totalEl.textContent = cart.length ? "جاري الحساب..." : "0.00 ج.م";

  // استدعاء معاينة الأسعار من الباك إند
  updatePricingPreview();

  if (cart.length === 0) {
    list.innerHTML = "";
    list.appendChild(empty);
    empty.style.display = "flex";
    return;
  }

  if (empty) empty.style.display = "none";

  const existingCards = {};
  list.querySelectorAll(".total_card[data-id]").forEach((el) => {
    existingCards[el.dataset.id] = el;
  });

  const newIds = new Set(cart.map((c) => String(c.item.id)));

  Object.keys(existingCards).forEach((id) => {
    if (!newIds.has(id)) existingCards[id].remove();
  });

  cart.forEach(({ item, qty }) => {
    const idStr = String(item.id);

    if (existingCards[idStr]) {
      existingCards[idStr].querySelector(".qty_num").textContent = qty;
      existingCards[idStr].querySelector(".card_price").textContent =
        (item.price * qty).toFixed(2) + " ج.م";
    } else {
      const card = document.createElement("div");
      card.className = "total_card";
      card.dataset.id = idStr;
      card.innerHTML = `
        <div class="card_info">
          <h1>${item.name}</h1>
          <h2 class="card_price">${(item.price * qty).toFixed(2)} ج.م</h2>
        </div>
        <div class="card_controls">
          <div class="qty_controls">
            <button class="btn_qty" onclick="changeQty('${idStr}', -1)">−</button>
            <span class="qty_num">${qty}</span>
            <button class="btn_qty" onclick="changeQty('${idStr}', 1)">+</button>
          </div>
          <button class="btn_delete" onclick="removeFromCart('${idStr}')">
            <svg fill="none" viewBox="0 0 24 24" stroke-width="2">
              <path stroke-linecap="round" stroke-linejoin="round" d="M6 18L18 6M6 6l12 12"/>
            </svg>
          </button>
        </div>
      `;
      list.appendChild(card);
    }
  });
}

let selectedPaymentMethod = "cash";

function refreshCashReceiptControl() {
  const label = document.getElementById("cashReceivedAtCheckoutLabel");
  const checkbox = document.getElementById("cashReceivedAtCheckout");
  const eligible = !adminCashierView && selectedPaymentMethod === "cash" && ["takeaway", "dine_in"].includes(orderType);
  if (label) label.style.display = eligible ? "block" : "none";
  if (!eligible && checkbox) checkbox.checked = false;
  const digitalLabel = document.getElementById("digitalPaymentVerifiedLabel");
  const digitalCheckbox = document.getElementById("digitalPaymentVerified");
  const digital = ["instapay", "wallet"].includes(selectedPaymentMethod);
  if (digitalLabel) digitalLabel.style.display = digital ? "block" : "none";
  if (!digital && digitalCheckbox) digitalCheckbox.checked = false;
}

document.addEventListener("DOMContentLoaded", () => {
  document.querySelectorAll(".payment_method_btn").forEach((button) => {
    button.addEventListener("click", () => {
      selectedPaymentMethod = button.dataset.paymentMethod || "cash";
      document.querySelectorAll(".payment_method_btn").forEach((item) => item.classList.toggle("active", item === button));
      refreshCashReceiptControl();
    });
  });
});

async function openShiftCashModal() {
  document.getElementById("shift_cash_modal")?.remove();
  let saved = { opening_cash: 0, actual_closing_cash: null, closing_note: "", expenses_total: 0 };
  try {
    const savedResponse = await apiFetch("/shifts/current/cash", { hideLoader: true });
    if (savedResponse.ok) saved = { ...saved, ...(await savedResponse.json()) };
  } catch (error) {
    console.warn("Could not load saved shift cash data", error);
  }
  let reconciliation = null;
  try {
    const response = await apiFetch("/shifts/current/reconciliation", { hideLoader: true });
    if (response.ok) reconciliation = await response.json();
  } catch (error) {
    console.warn("Could not load current reconciliation", error);
  }
  const modal = document.createElement("div");
  modal.id = "shift_cash_modal";
  modal.className = "shift_cash_modal";
  const currentCashSummary = reconciliation?.cash_tracking_enabled
    ? `<div class="shift_saved_expenses"><span>سجل استلام النقد (للمراجعة فقط)</span><strong>${Number(reconciliation.confirmed_cash || 0).toLocaleString("ar-EG", { maximumFractionDigits: 2 })} ج.م</strong><small>نقد دليفري لم يثبت وصوله: ${Number(reconciliation.unconfirmed_delivery_cash || 0).toLocaleString("ar-EG", { maximumFractionDigits: 2 })} ج.م • التأكيد لا يغيّر النقد المتوقع أو فرق الشيفت${Number(reconciliation.legacy_expenses_unverified || 0) > 0 ? ` • مصروفات قبل النشر مصدرها يحتاج مراجعة: ${Number(reconciliation.legacy_expenses_unverified).toLocaleString("ar-EG", { maximumFractionDigits: 2 })} ج.م` : ""}</small></div>`
    : "";
  modal.innerHTML = `<form id="shift_cash_form"><h2>تسوية الشيفت</h2><p>${saved.stale_shift ? `شيفت يوم ${escapeExpenseText(saved.target_date)} ما زال مفتوحًا. سجّل العدّ الفعلي وأغلق الشيفت، ثم تعتمد الإدارة التسليم قبل بدء شيفت جديد.` : saved.cash_tracking_enabled && !saved.opening_confirmed ? `راجع عهدة البداية المسجلة (${Number(saved.opening_cash || 0).toLocaleString("ar-EG")} جنيه) وأكد مبلغها الفعلي بالحفظ قبل إغلاق الشيفت.` : "القيم المحفوظة تظهر تلقائيًا، ويمكنك تعديل عهدة البداية والنقد الفعلي قبل إغلاق الشيفت."}</p>${currentCashSummary}<div class="shift_saved_expenses"><span>مصروفات الشيفت المسجلة من الدرج</span><strong id="shift_cash_expenses_total">${Number(saved.expenses_total || 0).toLocaleString("ar-EG", { maximumFractionDigits: 2 })} ج.م</strong><small>تُدار من تابة المصروفات</small></div><div class="shift_cash_fields"><label>عهدة بداية الشيفت من الإدارة<input name="opening_cash" type="number" min="0" step="0.01" value="${Number(saved.opening_cash || 0)}" placeholder="0.00" ${saved.opening_cash_editable ?? !saved.opening_confirmed ? "" : "readonly"}></label><label>النقد الفعلي عند التسليم<input name="actual_closing_cash" type="number" min="0" step="0.01" value="${saved.actual_closing_cash == null ? "" : Number(saved.actual_closing_cash)}" placeholder="اتركه فارغًا قبل التسليم"></label><label>ملاحظة التسليم<textarea name="closing_note" rows="2" placeholder="اختياري">${escapeExpenseText(saved.closing_note || "")}</textarea></label></div><div class="shift_cash_actions"><button class="shift_cash_save" type="submit">حفظ التسوية</button><button class="shift_cash_cancel" type="button">إلغاء</button></div></form>`;
  document.body.appendChild(modal);
  modal.querySelector(".shift_cash_cancel").onclick = () => modal.remove();
  modal.addEventListener("click", (event) => { if (event.target === modal) modal.remove(); });
  modal.querySelector("form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const payload = {};
    ["opening_cash", "actual_closing_cash"].forEach((key) => {
      const value = form.get(key);
      if (value !== "") payload[key] = Number(value);
    });
    const note = String(form.get("closing_note") || "").trim();
    if (note) payload.closing_note = note;
    const response = await apiFetch("/shifts/current/cash", { method: "PATCH", body: JSON.stringify(payload) });
    if (!response.ok) {
      const data = await response.json().catch(() => ({}));
      return showToast(typeof data.detail === "string" ? data.detail : "تعذر حفظ تسوية الشيفت", "error");
    }
    modal.remove();
    showToast("تم حفظ تسوية الشيفت", "success");
  });
}

function escapeOrderText(value) {
  return String(value ?? "").replace(/[&<>"']/g, (char) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  })[char]);
}

function appliedOfferCardHtml(order) {
  const offer = order.applied_offer;
  if (!offer) return "";
  const name = escapeOrderText(offer.display_name || offer.code);
  const code = escapeOrderText(offer.code);
  const discount = Number(offer.discount_amount || order.discount_amount || 0).toFixed(2);
  return `<div class="detail_row" style="color:#f1c75b;font-weight:800;border:1px solid rgba(241,199,91,.25);border-radius:7px;padding:7px 9px;">
    <span>عرض: ${name} (${code}) • خصم ${discount} ج.م</span>
  </div>`;
}

function cairoWallTimeNow() {
  const parts = new Intl.DateTimeFormat("en-CA", {
    timeZone: "Africa/Cairo", year: "numeric", month: "2-digit", day: "2-digit",
    hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23",
  }).formatToParts(new Date());
  const values = Object.fromEntries(parts.map(({ type, value }) => [type, value]));
  return `${values.year}-${values.month}-${values.day}T${values.hour}:${values.minute}:${values.second}`;
}

function getActiveOffersForProduct(productId) {
  const now = cairoWallTimeNow();
  const product = products.find((item) => Number(item.id) === Number(productId));
  return activeOffers.filter((offer) => {
    if (!offer || !offer.is_active) return false;
    const starts = offer.valid_from ? offer.valid_from.slice(0, 19) : "";
    const ends = offer.valid_to ? offer.valid_to.slice(0, 19) : "\uffff";
    if (now < starts || now > ends) return false;
    if (offer.usage_limit && Number(offer.current_usage || 0) >= Number(offer.usage_limit)) return false;
    const rules = offer.rules || {};
    if (offer.discount_type === "free_delivery") return false;
    if (offer.discount_type === "category_discount") {
      return (rules.category_ids || []).map(Number).includes(Number(product?.cat_id));
    }
    if (offer.discount_type === "happy_hour" && rules.start_time && rules.end_time) {
      const current = new Date().toLocaleTimeString("en-GB", { timeZone: "Africa/Cairo", hour: "2-digit", minute: "2-digit" });
      const start = String(rules.start_time).slice(0, 5), end = String(rules.end_time).slice(0, 5);
      if (!(start <= end ? current >= start && current <= end : current >= start || current <= end)) return false;
    }
    const ids = Array.isArray(offer.product_ids) ? offer.product_ids.map(Number) : [];
    return ids.length === 0 || ids.includes(Number(productId));
  });
}

function formatProductOffer(offer) {
  if (["percentage", "quantity_discount", "happy_hour"].includes(offer.discount_type)) return `خصم ${Number(offer.discount_value)}%`;
  if (offer.discount_type === "fixed") return `خصم ${Number(offer.discount_value)} ج.م`;
  if (offer.discount_type === "buy_one_get_one") return "عرض 1 + 1";
  if (offer.discount_type === "combo") return `كومبو ${Number(offer.rules?.combo_price || 0)} ج.م`;
  if (offer.discount_type === "buy_x_get_y") return `عرض ${offer.rules?.buy_quantity || 1} + ${offer.rules?.get_quantity || 1}`;
  if (offer.discount_type === "category_discount") return offer.rules?.discount_mode === "fixed" ? `خصم ${Number(offer.discount_value)} ج.م` : `خصم ${Number(offer.discount_value)}%`;
  return "عليه عرض";
}

function currentlyAvailableOffers() {
  const now = cairoWallTimeNow();
  return activeOffers.filter((offer) => {
    if (!offer?.is_active) return false;
    if (offer.valid_from && now < offer.valid_from.slice(0, 19)) return false;
    if (offer.valid_to && now > offer.valid_to.slice(0, 19)) return false;
    if (offer.usage_limit && Number(offer.current_usage || 0) >= Number(offer.usage_limit)) return false;
    if (offer.discount_type === "happy_hour") {
      const rules = offer.rules || {}, start = String(rules.start_time || "").slice(0, 5), end = String(rules.end_time || "").slice(0, 5);
      if (start && end) {
        const current = new Date().toLocaleTimeString("en-GB", {timeZone:"Africa/Cairo", hour:"2-digit", minute:"2-digit"});
        if (!(start <= end ? current >= start && current <= end : current >= start || current <= end)) return false;
      }
    }
    return true;
  });
}

function offerDetailsText(offer) {
  const rules = offer.rules || {}, parts = [];
  if (offer.discount_type === "combo") parts.push(`الكومبو بسعر ${Number(rules.combo_price || 0)} ج.م`);
  else if (offer.discount_type === "buy_x_get_y") parts.push(`اشترِ ${rules.buy_quantity || 1} وخذ ${rules.get_quantity || 1} بخصم ${rules.reward_percent || 100}%`);
  else if (offer.discount_type === "quantity_discount") parts.push(`اشترِ ${rules.quantity_required || 1} وحدات وخذ خصم ${Number(offer.discount_value)}%`);
  else if (offer.discount_type === "free_delivery") parts.push("رسوم التوصيل مجانًا");
  else if (offer.discount_type === "category_discount") parts.push(rules.discount_mode === "fixed" ? `خصم ${Number(offer.discount_value)} ج.م على التصنيف` : `خصم ${Number(offer.discount_value)}% على التصنيف`);
  else parts.push(formatProductOffer(offer));
  if (offer.min_order_amount) parts.push(`حد أدنى ${Number(offer.min_order_amount)} ج.م`);
  if (offer.usage_per_user) parts.push(`${offer.usage_per_user} استخدام لكل عميل`);
  return parts.join(" • ");
}

function renderCashierOffersBoard() {
  const board = document.getElementById("cashier_offers_board"), list = document.getElementById("cashier_offers_list"), count = document.getElementById("cashier_offers_count");
  if (!board || !list || !count) return;
  const available = currentlyAvailableOffers();
  if (selectedOfferCode && !available.some((offer) => offer.code === selectedOfferCode)) selectedOfferCode = null;
  board.hidden = available.length === 0;
  count.textContent = `${available.length.toLocaleString("ar-EG")} عرض`;
  list.innerHTML = available.map((offer) => `<article class="cashier_offer_ad ${selectedOfferCode === offer.code ? "selected" : ""}"><div><span>${offer.display_name || offer.code}</span><strong>${offerDetailsText(offer)}</strong><small>الكود: ${offer.code}</small></div><button type="button" data-apply-offer="${offer.code}">${selectedOfferCode === offer.code ? "إلغاء التطبيق" : "تطبيق العرض"}</button></article>`).join("");
  ["discount_type", "discount_value", "discount_reason"].forEach((id) => { const input=document.getElementById(id); if(input) input.disabled=Boolean(selectedOfferCode); });
}

async function refreshActiveOffers() {
  try {
    const response = await apiFetch("/offers/", { hideLoader: true });
    if (!response.ok) return;
    const freshOffers = await response.json();
    activeOffers = Array.isArray(freshOffers) ? freshOffers : [];
    renderItems();
    renderPopularProducts();
    renderCashierOffersBoard();
  } catch (error) {
    console.warn("Could not refresh active offers", error);
  }
}

function scheduleOffersRefresh(delay = 120) {
  clearTimeout(offersRefreshTimer);
  offersRefreshTimer = setTimeout(refreshActiveOffers, delay);
}

function addCashierOfferProducts(offer) {
  const rules = offer.rules || {};
  let requirements;
  if (offer.discount_type === "combo") {
    requirements = rules.requirements || [];
    if (!requirements.length) return false;
  } else if (offer.discount_type === "buy_x_get_y") {
    requirements = [
      ...(rules.buy_product_ids || []).slice(0, 1).map(product_id => ({ product_id, quantity: rules.buy_quantity })),
      ...(rules.get_product_ids || []).slice(0, 1).map(product_id => ({ product_id, quantity: rules.get_quantity })),
    ];
  } else {
    const quantity = offer.discount_type === "buy_one_get_one" ? 2 : rules.quantity_required || offer.min_quantity || 1;
    requirements = (offer.product_ids || []).map(product_id => ({ product_id, quantity }));
  }

  const quantities = new Map();
  for (const requirement of requirements) {
    const id = Number(requirement.product_id);
    const quantity = Number(requirement.quantity ?? 1);
    if (!Number.isSafeInteger(quantity) || quantity < 1) return false;
    quantities.set(id, Math.max(quantities.get(id) || 0, quantity));
  }

  const additions = [];
  for (const [id, quantity] of quantities) {
    const product = products.find(item => Number(item.id) === id);
    if (!product?.is_available || isDailyUnavailable(product)) return false;
    const variants = (product.variants || [])
      .filter(variant => Number.isFinite(Number(variant.price)) && Number(variant.price) > 0)
      .sort((a, b) => Number(a.price) - Number(b.price));
    const variant = variants[0];
    if (!variant) return false;
    const productQty = cart.reduce((sum, entry) => Number(String(entry.item.id).split("_")[0]) === id ? sum + entry.qty : sum, 0);
    if (productQty >= quantity) continue;
    const hasSizes = product.variants.length > 1;
    const item = {
      id: hasSizes ? `${id}_${variant.id}` : product.id,
      name: hasSizes ? `${product.product_name} (${variant.name})` : product.product_name,
      price: Number(variant.price),
    };
    additions.push({ item, qty: quantity - productQty });
  }

  for (const addition of additions) {
    const existing = cart.find(entry => String(entry.item.id) === String(addition.item.id));
    if (existing) existing.qty += addition.qty;
    else cart.push(addition);
  }
  return true;
}

document.getElementById("cashier_offers_list")?.addEventListener("click", (event) => {
  const button = event.target.closest("[data-apply-offer]");
  if (!button) return;
  const code = button.dataset.applyOffer, offer = activeOffers.find((item) => item.code === code);
  if (!offer) return;
  if (selectedOfferCode === code) selectedOfferCode = null;
  else {
    if (offer.usage_per_user && !isValidEgyptianPhone(deliveryCustomerInfo.phone)) {
      showToast("أدخل بيانات العميل ورقم هاتفه أولًا لتطبيق هذا العرض", "error");
      return;
    }
    if (!addCashierOfferProducts(offer)) {
      showToast("بعض مكونات العرض غير متاحة", "error");
      return;
    }
    selectedOfferCode = code;
    const typeInput = document.getElementById("discount_type"), valueInput = document.getElementById("discount_value"), reasonInput = document.getElementById("discount_reason");
    if (typeInput) typeInput.value = "";
    if (valueInput) valueInput.value = "";
    if (reasonInput) reasonInput.value = "";
  }
  renderCashierOffersBoard();
  renderCart();
});
document.getElementById("cashier_offers_toggle")?.addEventListener("click", (event) => {
  const board = document.getElementById("cashier_offers_board"), collapsed = board.classList.toggle("collapsed");
  event.currentTarget.textContent = collapsed ? "عرض" : "إخفاء";
});

function getProductStartingPrice(product) {
  const prices = (product?.variants || [])
    .map((variant) => Number.parseFloat(variant.price))
    .filter((price) => Number.isFinite(price) && price > 0);
  return prices.length ? Math.min(...prices) : 0;
}

function renderPopularProducts() {
  const section = document.getElementById("popular_products_section");
  const list = document.getElementById("popular_products_list");
  if (!section || !list) return;

  const ranked = (Array.isArray(popularProducts) ? popularProducts : [])
    .map((entry) => ({
      product: products.find((product) => Number(product.id) === Number(entry.product_id)),
    }))
    .filter(({ product }) => product && product.is_available && !isDailyUnavailable(product))
    .slice(0, 8);

  section.hidden = ranked.length === 0;
  list.innerHTML = "";
  ranked.forEach(({ product }, index) => {
    const price = getProductStartingPrice(product);
    const productOffers = getActiveOffersForProduct(product.id);
    const button = document.createElement("button");
    button.type = "button";
    button.className = "popular_product_btn";
    button.innerHTML = `
      <b>${index + 1}</b>
      <span class="popular_product_details">
        <strong>${product.product_name}</strong>
        <small>${(product.variants || []).length > 1 ? "يبدأ من " : ""}${price ? `${price} ج.م` : "اختر السعر"}</small>
        ${productOffers.length ? `<em class="popular_offer_badge">${formatProductOffer(productOffers[0])}</em>` : ""}
      </span>
      <i aria-hidden="true">+</i>
    `;
    button.onclick = () => handleProductClick(product, price);
    list.appendChild(button);
  });
}

function filterLocalProducts(term) {
  window.localProductSearchTerm = term || "";
  renderItems();
}

// Keep the exact submitted payload until the server confirms the result.
function pendingCashierOrderStorageKey() {
  const userId = localStorage.getItem("user_id");
  if (!userId) throw new Error("تعذر تحديد حساب الكاشير لاستعادة الطلب");
  return `cashier_pending_order:${userId}`;
}

function readPendingCashierOrder() {
  const raw = localStorage.getItem(pendingCashierOrderStorageKey());
  if (!raw) return null;
  try {
    const pending = JSON.parse(raw);
    if (pending?.payload?.idempotency_key && Array.isArray(pending.payload.items)
        && Number.isFinite(pending.grandTotal)) return pending;
  } catch (_) { /* Never silently discard an uncertain order. */ }
  throw new Error("تعذر قراءة الطلب المعلق؛ راجع الإدارة قبل تسجيل طلب جديد");
}

function writePendingCashierOrder(pending) {
  localStorage.setItem(pendingCashierOrderStorageKey(), JSON.stringify(pending));
}

function clearPendingCashierOrder() {
  localStorage.removeItem(pendingCashierOrderStorageKey());
}

let _confirmOrderInFlight = false;

async function confirmOrder() {
  if (_confirmOrderInFlight) return;
  try {
    const pending = readPendingCashierOrder();
    if (pending) {
      showConfirmModal({ grandTotal: pending.grandTotal, orderType: pending.payload.order_type });
      return;
    }
  } catch (error) {
    showToast(error.message, "error");
    return;
  }
  if (cart.length === 0) return;

  if (!orderType) {
    showToast("يرجى اختيار نوع الطلب أولاً", "error");
    return;
  }

  const phoneDigits = normalizePhoneDigits(deliveryCustomerInfo.phone);
  deliveryCustomerInfo.phone = phoneDigits;

  if (phoneDigits && !isValidEgyptianPhone(phoneDigits)) {
    showToast("رقم التليفون يجب أن يكون 11 رقم", "error");
    return;
  }

  const itemsTotal = cart.reduce((sum, c) => sum + c.item.price * c.qty, 0);
  let fee = 0;
  if (orderType === "delivery" && hasFeeValue(selectedDeliveryFee))
    fee = selectedDeliveryFee;
  else if (orderType === "dine_in" && hasFeeValue(selectedDineInFee))
    fee = selectedDineInFee;

  const pricingItems = cart.map((entry) => {
    const rawId = String(entry.item.id);
    return {
      product_id: parseInt(rawId.includes("_") ? rawId.split("_")[0] : rawId, 10),
      quantity: entry.qty,
      unit_price: entry.item.price,
    };
  });
  const mappedOrderType = orderType === "dine_in" ? "hall" : orderType;
  const discountType = document.getElementById("discount_type")?.value || null;
  const discountValue = parseFloat(document.getElementById("discount_value")?.value) || null;
  let pricing;
  const confirmButton = document.querySelector(".btn_confirm");
  _confirmOrderInFlight = true;
  if (confirmButton) {
    confirmButton.disabled = true;
    confirmButton.setAttribute("aria-busy", "true");
  }
  try {
    const pricingResponse = await apiFetch("/pricing/preview", {
      method: "POST",
      body: JSON.stringify({
        items: pricingItems,
        order_type: mappedOrderType,
        source: "cashier",
        delivery_fee: fee,
        offer_code: selectedOfferCode,
        customer_phone: deliveryCustomerInfo.phone || null,
        cashier_id: parseInt(localStorage.getItem("user_id"), 10) || null,
        manual_discount_type: selectedOfferCode ? null : discountType,
        manual_discount_value: selectedOfferCode ? null : discountValue,
      }),
    });
    if (!pricingResponse.ok) {
      const detail = await pricingResponse.json().catch(() => ({}));
      throw new Error(typeof detail.detail === "string" ? detail.detail : "تعذر حساب إجمالي الطلب");
    }
    pricing = await pricingResponse.json();
  } catch (error) {
    showToast(error.message || "تعذر حساب إجمالي الطلب", "error");
    return;
  } finally {
    _confirmOrderInFlight = false;
    if (confirmButton) {
      confirmButton.disabled = false;
      confirmButton.removeAttribute("aria-busy");
    }
  }

  const grandTotal = Number(pricing.total_amount || 0);

  const orderData = {
    cart,
    orderType,
    selectedDelivery,
    selectedDeliveryFee,
    itemsTotal: Number(pricing.subtotal || itemsTotal),
    grandTotal,
    customerPhone: deliveryCustomerInfo.phone || null,
    customerName: deliveryCustomerInfo.name || null,
    customerAddress:
      deliveryCustomerInfo.addresses.length > 0 &&
      deliveryCustomerInfo.selectedAddressId
        ? getAddressText(
            deliveryCustomerInfo.addresses.find(
              (a) => a.id === deliveryCustomerInfo.selectedAddressId,
            ) || {},
          )
        : deliveryCustomerInfo.newAddress || null,
  };

  showConfirmModal(orderData);
}

function showConfirmModal(orderData) {
  let pending;
  try { pending = readPendingCashierOrder(); }
  catch (error) { showToast(error.message, "error"); return; }
  const recoveringPrior = Boolean(pending);
  const old = document.getElementById("confirm_modal");
  if (old) old.remove();

  const overlay = document.createElement("div");
  overlay.id = "confirm_modal";
  overlay.style.cssText = `
    position:fixed;inset:0;background:rgba(0,0,0,0.75);
    display:flex;align-items:center;justify-content:center;z-index:9999;
  `;

  const box = document.createElement("div");
  box.style.cssText = `
    background:rgba(15,12,6,0.97);border:1px solid var(--color-primary-border);
    border-radius:16px;padding:24px;width:min(540px,calc(100vw - 32px));min-width:0;display:flex;
    flex-direction:column;gap:16px;direction:rtl;text-align:center;box-shadow:0 8px 32px rgba(0,0,0,0.5);
  `;

  box.innerHTML = `
    <h2 style="color:var(--color-primary);font-size:18px;margin:0;">حفظ الطلب</h2>
    <p style="color:var(--color-text);font-size:14px;margin:0;">${pending ? "طلب سابق لم تتأكد نتيجته؛ ستُعاد المحاولة بنفس بياناته. راجع الطلب قبل أي بيع جديد." : "اختر حفظ الطلب مع الطباعة أو الحفظ فقط."}</p>
    ${pending ? `<p>الأصناف: ${pending.payload.items.map(item => `${Number(item.quantity)} × ${escapeOrderText(products.find(p => Number(p.id) === Number(item.product_id))?.product_name || `صنف #${Number(item.product_id)}`)}`).join("، ")}</p>` : ""}
    <div style="font-size:24px;font-weight:900;color:var(--color-primary);padding:10px 0;border-top:1px dashed var(--color-primary-border);border-bottom:1px dashed var(--color-primary-border);">
      ${orderData.grandTotal.toFixed(2)} ج.م
    </div>
    <div style="display:flex;gap:10px;margin-top:8px;">
      <button id="btn_confirm_yes" style="
        flex:1;background:var(--color-primary);color:#000;border:none;border-radius:10px;
        padding:12px 8px;font-family:Cairo,sans-serif;font-size:13px;font-weight:900;cursor:pointer;
        transition:opacity 0.2s;
      " onmouseover="this.style.opacity='0.8'" onmouseout="this.style.opacity='1'">حفظ وطباعة</button>
      <button id="btn_confirm_save" style="
        flex:1;background:#26231d;color:var(--color-primary);border:1px solid var(--color-primary-border);border-radius:10px;
        padding:12px 8px;font-family:Cairo,sans-serif;font-size:13px;font-weight:800;cursor:pointer;
        transition:opacity 0.2s;
      " onmouseover="this.style.opacity='0.8'" onmouseout="this.style.opacity='1'">حفظ فقط</button>
      <button id="btn_confirm_no" style="
        flex:1;background:transparent;border:1px solid rgba(255,255,255,0.2);color:var(--color-subtext);
        border-radius:10px;padding:12px 8px;font-family:Cairo,sans-serif;font-size:13px;font-weight:600;cursor:pointer;
        transition:background 0.2s;
      " onmouseover="this.style.background='rgba(255,255,255,0.05)'" onmouseout="this.style.background='transparent'">إلغاء</button>
    </div>
  `;

  overlay.appendChild(box);
  document.body.appendChild(overlay);

  const submitOrder = async (shouldPrint) => {
    if (!pending && ["instapay", "wallet"].includes(selectedPaymentMethod) && !document.getElementById("digitalPaymentVerified")?.checked) {
      showToast("تأكد إن التحويل وصل لحساب المطعم وحدد خانة التأكيد", "error");
      return;
    }
    const btn = document.getElementById(shouldPrint ? "btn_confirm_yes" : "btn_confirm_save");
    const originalText = btn.textContent;
    const actionButtons = ["btn_confirm_yes", "btn_confirm_save", "btn_confirm_no"]
      .map((id) => document.getElementById(id));
    actionButtons.forEach((button) => {
      button.disabled = true;
      button.style.opacity = "0.7";
      button.style.cursor = "not-allowed";
    });
    btn.textContent = shouldPrint ? "جاري الحفظ والطباعة..." : "جاري الحفظ...";

    let firstAttempt = false;
    try {
      let payload;
      if (pending) {
        payload = pending.payload;
      } else {
      const items = cart.map((c) => {
        let prodId = c.item.id;
        if (typeof prodId === "string" && prodId.includes("_")) {
          prodId = parseInt(prodId.split("_")[0], 10);
        } else {
          prodId = parseInt(prodId, 10);
        }
        return {
          product_id: prodId,
          quantity: c.qty,
          unit_price: c.item.price,
        };
      });

      let mappedOrderType = "hall";
      if (orderType === "takeaway") mappedOrderType = "takeaway";
      else if (orderType === "delivery") mappedOrderType = "delivery";
      else if (orderType === "phone_reservation") mappedOrderType = "phone_reservation";

      // معالجة بيانات العميل لجميع أنواع الطلبات
      const dcfNameInput = document.getElementById("dcf_name");
      const dcfAddrInput = document.getElementById("dcf_address_input");
      if (dcfNameInput) deliveryCustomerInfo.name = dcfNameInput.value;
      if (dcfAddrInput) deliveryCustomerInfo.newAddress = dcfAddrInput.value;

      let resolvedCustomerId = deliveryCustomerInfo.customerId;

      if (deliveryCustomerInfo.phone) {
        // 1. لو العميل جديد تماماً، نقوم بإنشائه أولاً
        if (!resolvedCustomerId) {
          try {
            const custRes = await apiFetch("/customers/", {
              method: "POST",
              body: JSON.stringify({
                name: deliveryCustomerInfo.name || "عميل",
                phone_number: deliveryCustomerInfo.phone,
              }),
            });
            if (custRes.ok) {
              const newCust = await custRes.json();
              resolvedCustomerId = newCust.id;
              deliveryCustomerInfo.customerId = resolvedCustomerId;
              // تحديث بيانات الطباعة أيضاً
              orderData.customerName = newCust.name;
            }
          } catch (custErr) {
            console.warn("لم يتم إنشاء العميل:", custErr);
          }
        }

        // 2. لو في عنوان جديد مكتوب يدوياً، نحفظه في قاعدة البيانات
        if (resolvedCustomerId && deliveryCustomerInfo.newAddress) {
          try {
            const addrRes = await apiFetch(
              `/customers/${resolvedCustomerId}/addresses`,
              {
                method: "POST",
                body: JSON.stringify({
                  address: deliveryCustomerInfo.newAddress,
                }),
              },
            );
            if (addrRes.ok) {
              const addrData = await addrRes.json();
              // نحدث الـ ID بتاع العنوان المختار عشان يتبعت مع الطلب
              deliveryCustomerInfo.selectedAddressId = addrData.id;
              // تحديث بيانات الطباعة لتظهر العنوان الصحيح في الفاتورة
              orderData.customerAddress = getAddressText(addrData);
            }
          } catch (addrErr) {
            console.warn("لم يتم حفظ العنوان:", addrErr);
          }
        }
      }

      const customerNotes = document.getElementById("order_customer_notes")?.value.trim() || null;

      const discountType = document.getElementById("discount_type")?.value || null;
      const discountValue = parseFloat(document.getElementById("discount_value")?.value) || null;
      const discountReason = document.getElementById("discount_reason")?.value || null;

      payload = {
        customer_id: resolvedCustomerId || null,
        customer_phone: deliveryCustomerInfo.phone || null,
        customer_name: deliveryCustomerInfo.name || null,
        order_type: mappedOrderType,
        source: "cashier",
        payment_method: selectedPaymentMethod,
        cash_received: selectedPaymentMethod === "cash" && ["hall", "takeaway"].includes(mappedOrderType) && Boolean(document.getElementById("cashReceivedAtCheckout")?.checked),
        digital_payment_verified: ["instapay", "wallet"].includes(selectedPaymentMethod) && Boolean(document.getElementById("digitalPaymentVerified")?.checked),
        customer_notes: customerNotes,
        internal_notes: null,
        items: items,
        idempotency_key: crypto.randomUUID(),
        device_id: await getOrderDeviceId(),
        address_id: deliveryCustomerInfo.selectedAddressId || null,
        customer_address: deliveryCustomerInfo.newAddress || null, // ✅ Fix: Send address string so backend can create a record
        delivery_person_id: selectedDelivery ? selectedDelivery.id : null,
        delivery_fee:
          (orderType === "delivery"
            ? selectedDeliveryFee
            : selectedDineInFee) || 0,
        offer_code: selectedOfferCode,
        manual_discount_type: selectedOfferCode ? null : discountType,
        manual_discount_value: selectedOfferCode ? null : discountValue,
        discount_reason: discountReason,
        is_printed: false,
      };
      pending = { payload, grandTotal: Number(orderData.grandTotal) };
      writePendingCashierOrder(pending);
      firstAttempt = true;
      }

      const res = await apiFetch("/orders/", {
        method: "POST",
        body: JSON.stringify(payload),
      });

      if (!res.ok) {
        if (firstAttempt && res.status >= 400 && res.status < 500 && res.status !== 409) {
          clearPendingCashierOrder();
          pending = null;
        }
        const errData = await res.json().catch(() => ({}));
        console.error("API Error:", errData);
        let errMsg = "حدث خطأ أثناء إرسال الطلب";
        if (Array.isArray(errData.detail)) {
          errMsg = errData.detail
            .map((d) => `${d.loc ? d.loc.join(".") : "Error"}: ${d.msg}`)
            .join(", ");
        } else if (errData.detail) {
          errMsg =
            typeof errData.detail === "string"
              ? errData.detail
              : JSON.stringify(errData.detail);
        }
        throw new Error(errMsg);
      }

      const createdOrder = await res.json();
      let printQueued = false;
      if (!recoveringPrior) {
      selectedPaymentMethod = "cash";
      const cashReceivedCheckbox = document.getElementById("cashReceivedAtCheckout");
      if (cashReceivedCheckbox) cashReceivedCheckbox.checked = false;
      const digitalPaymentCheckbox = document.getElementById("digitalPaymentVerified");
      if (digitalPaymentCheckbox) digitalPaymentCheckbox.checked = false;
      document.querySelectorAll(".payment_method_btn").forEach((item) => item.classList.toggle("active", item.dataset.paymentMethod === "cash"));
      }

      overlay.remove();

      // الطباعة باستخدام بيانات السيرفر لضمان مطابقة رقم الطلب والوقت
      if (shouldPrint && typeof printReceipt === "function") {
        // نقوم بتجهيز قائمة الأصناف بالأسماء بناءً على الـ IDS قبل الطباعة
        const cartMapped = (createdOrder.items || []).map((item) => {
          let prod = products.find((p) => p.id === item.product_id);
          let variantName = "";
          if (prod && prod.variants) {
            let v = prod.variants.find(
              (v) => parseFloat(v.price) === parseFloat(item.unit_price),
            );
            if (v && v.name !== prod.product_name)
              variantName = v.name + " - ";
          }
          let name = prod
            ? variantName + prod.product_name
            : `صنف #${item.product_id}`;

          return {
            qty: item.quantity,
            item: {
              name: name,
              price: parseFloat(item.unit_price),
            },
          };
        });

        // ندمج البيانات الأصلية من السيرفر مع قائمة الأصناف المجهزة بالأسماء
        // نضيف بيانات العميل يدوياً كاحتياط لو السيرفر لم يعيدها
        const printData = {
          ...createdOrder,
          order_type: createdOrder.order_type || orderData.orderType,
          orderType: createdOrder.order_type || orderData.orderType,
          cart: cartMapped,
          customerPhone:
            createdOrder.customer_phone || deliveryCustomerInfo.phone || null,
          customerName:
            createdOrder.customer_name || deliveryCustomerInfo.name || null,
          customerAddress:
            createdOrder.customer_address ||
            orderData.customerAddress ||
            deliveryCustomerInfo.newAddress ||
            null,
        };

        printQueued = await printReceipt(printData);
        if (printQueued) {
          createdOrder.is_printed = await markOrderAsPrinted(createdOrder.id);
        }
      } else if (shouldPrint) {
        console.error("Print Agent bridge is unavailable.");
      }

      // A recovered earlier order must not erase a new unsent cart.
      if (!recoveringPrior) {
      cart = [];
      selectedOfferCode = null;
      orderType = null;
      selectedDelivery = null;
      selectedDeliveryFee = null;
      selectedDineInFee = null;
      resetDeliveryCustomerInfo();
      const dcFormOk = document.getElementById("delivery_customer_form");
      if (dcFormOk) {
        dcFormOk.style.display = "none";
        dcFormOk.innerHTML = "";
      }
      
      const discType = document.getElementById("discount_type");
      const discValue = document.getElementById("discount_value");
      const discReason = document.getElementById("discount_reason");
      if (discType) discType.value = "";
      if (discValue) discValue.value = "";
      if (discReason) discReason.value = "";
      const orderNotes = document.getElementById("order_customer_notes");
      if (orderNotes) orderNotes.value = "";
      renderCart();
      renderOrderTypeBadge();
      renderOrderTypeButtons();
      renderCashierOffersBoard();
      }

      showToast(recoveringPrior ? "تمت استعادة الطلب السابق؛ راجع السلة قبل تسجيل طلب جديد" : (printQueued ? "تم حفظ الطلب وإرساله للطباعة" : "تم حفظ الطلب بنجاح"), "success");

      // ✅ NEW: Update local memory lists immediately so the order appears without refresh
      if (isOnlineOrder(createdOrder)) {
        if (typeof onlineOrdersList !== "undefined") {
          const exists = onlineOrdersList.find(
            (o) => String(o.id) === String(createdOrder.id),
          );
          if (!exists) onlineOrdersList.unshift(createdOrder);
        }
      } else {
        if (typeof allOrdersList !== "undefined") {
          const exists = allOrdersList.find(
            (o) => String(o.id) === String(createdOrder.id),
          );
          if (!exists) allOrdersList.unshift(createdOrder);
        }
      }

      // Always re-render order tabs so the new order shows up
      renderAllOrders();
      renderOnlineOrders();
      updateOnlineStats();
      clearPendingCashierOrder();
      pending = null;

      // Delayed server fetch to get the synced version from cloud
      setTimeout(() => {
        fetchAllOrdersServer(1, true);
        fetchOnlineOrdersServer(1, true);
      }, 2000);
    } catch (err) {
      console.error(err);
      showToast(err.message, "error");
      btn.textContent = originalText;
      actionButtons.forEach((button) => {
        button.disabled = false;
        button.style.opacity = "1";
        button.style.cursor = "pointer";
      });
    }
  };

  document.getElementById("btn_confirm_yes").onclick = () => submitOrder(true);
  document.getElementById("btn_confirm_save").onclick = () => submitOrder(false);

  document.getElementById("btn_confirm_no").onclick = () => {
    overlay.remove();
  };

  overlay.onclick = (e) => {
    if (e.target === overlay) overlay.remove();
  };
}

function cancelOrder() {
  if (cart.length === 0) return;
  showCancelModal();
}

function showCancelModal() {
  const old = document.getElementById("cancel_modal");
  if (old) old.remove();

  const overlay = document.createElement("div");
  overlay.id = "cancel_modal";
  overlay.style.cssText = `
    position:fixed;inset:0;background:rgba(0,0,0,0.75);
    display:flex;align-items:center;justify-content:center;z-index:9999;
  `;

  const box = document.createElement("div");
  box.style.cssText = `
    background:rgba(15,12,6,0.97);border:1px solid var(--color-primary-border);
    border-radius:16px;padding:24px;min-width:320px;display:flex;
    flex-direction:column;gap:16px;direction:rtl;text-align:center;box-shadow:0 8px 32px rgba(0,0,0,0.5);
  `;

  box.innerHTML = `
    <h2 style="color:#e40411;font-size:18px;margin:0;">إلغاء الطلب</h2>
    <p style="color:var(--color-text);font-size:14px;margin:0;">هل أنت متأكد من إلغاء الطلب الحالي ومسح السلة؟</p>
    <div style="display:flex;gap:12px;margin-top:8px;">
      <button id="btn_cancel_yes" style="
        flex:1;background:#e40411;color:#fff;border:none;border-radius:10px;
        padding:12px;font-family:Cairo,sans-serif;font-size:14px;font-weight:900;cursor:pointer;
        transition:opacity 0.2s;
      " onmouseover="this.style.opacity='0.8'" onmouseout="this.style.opacity='1'">نعم، إلغاء</button>
      
      <button id="btn_cancel_no" style="
        flex:1;background:transparent;border:1px solid rgba(255,255,255,0.2);color:var(--color-subtext);
        border-radius:10px;padding:12px;font-family:Cairo,sans-serif;font-size:14px;font-weight:600;cursor:pointer;
        transition:background 0.2s;
      " onmouseover="this.style.background='rgba(255,255,255,0.05)'" onmouseout="this.style.background='transparent'">تراجع</button>
    </div>
  `;

  overlay.appendChild(box);
  document.body.appendChild(overlay);

  document.getElementById("btn_cancel_yes").onclick = () => {
    overlay.remove();
    cart = [];
    selectedOfferCode = null;
    orderType = null;
    selectedDelivery = null;
    selectedDeliveryFee = null;
    selectedDineInFee = null;
    resetDeliveryCustomerInfo();
    const orderNotes = document.getElementById("order_customer_notes");
    if (orderNotes) orderNotes.value = "";
    const dcFormCancel = document.getElementById("delivery_customer_form");
    if (dcFormCancel) {
      dcFormCancel.style.display = "none";
      dcFormCancel.innerHTML = "";
    }
    renderCart();
    renderOrderTypeBadge();
    renderOrderTypeButtons();
    renderCashierOffersBoard();
    showToast("تم إلغاء الطلب", "error");
  };

  document.getElementById("btn_cancel_no").onclick = () => {
    overlay.remove();
  };

  overlay.onclick = (e) => {
    if (e.target === overlay) overlay.remove();
  };
}

function showToast(message, type) {
  const container =
    document.querySelector(".total_cards") ||
    document.getElementById("cart_list");
  if (!container) return;

  const existing = document.querySelector(".toast_msg");
  if (existing) existing.remove();

  const toast = document.createElement("div");
  toast.className = "toast_msg toast_" + type;
  const toastMessage = String(message || "حدث خطأ غير متوقع");
  toast.textContent = toastMessage;

  toast.style.cssText = `
    position: absolute;
    top: 50%;
    left: 50%;
    transform: translate(-50%, -50%);
    color: #fff;
    box-sizing: border-box;
    width: max-content;
    max-width: calc(100% - 24px);
    padding: 14px 22px;
    border-radius: 16px;
    font-family: Cairo, sans-serif;
    font-size: 16px;
    font-weight: 700;
    line-height: 1.75;
    text-align: center;
    z-index: 100;
    white-space: normal;
    overflow-wrap: anywhere;
    word-break: break-word;
    animation: fadeInOutToast var(--toast-duration) ease-in-out forwards;
  `;

  const toastDuration = Math.min(6500, Math.max(2800, toastMessage.length * 55));
  toast.style.setProperty("--toast-duration", `${toastDuration}ms`);

  if (type === "success") {
    toast.style.backgroundColor = "#1d5c2b";
    toast.style.border = "2px solid #238038";
    toast.style.boxShadow = "0 0 40px rgba(35, 128, 56, 0.6)";
    toast.style.textShadow = "0 0 10px rgba(0,0,0,0.5)";
  } else {
    toast.style.backgroundColor = "#b00b16";
    toast.style.border = "2px solid #e40411";
    toast.style.boxShadow = "0 0 40px rgba(228, 4, 17, 0.6)";
    toast.style.textShadow = "0 0 10px rgba(0,0,0,0.5)";
  }

  if (!document.getElementById("toast_keyframes")) {
    const style = document.createElement("style");
    style.id = "toast_keyframes";
    style.innerHTML =
      "@keyframes fadeInOutToast { 0% { opacity: 0; transform: translate(-50%, -30%); } 15% { opacity: 1; transform: translate(-50%, -50%); } 85% { opacity: 1; transform: translate(-50%, -50%); } 100% { opacity: 0; transform: translate(-50%, -70%); } }";
    document.head.appendChild(style);
  }

  container.style.position = "relative";
  container.appendChild(toast);

  setTimeout(() => {
    if (toast.parentElement) toast.remove();
  }, toastDuration);
}

// ===================================================
//  Order Type - الزراير 3 وال badge
// ===================================================
const ORDER_TYPES = [
  { key: "delivery", label: "دليفري" },
  { key: "takeaway", label: "تيك اواي" },
  { key: "phone_reservation", label: "حجز تلفون" },
  { key: "dine_in", label: "صالة" },
];

function renderOrderTypeButtons() {
  refreshCashReceiptControl();
  const container = document.getElementById("order_type_btns");
  if (!container) return;
  container.innerHTML = "";

  ORDER_TYPES.forEach((t) => {
    const btn = document.createElement("button");
    const isActive = orderType === t.key;
    btn.className = "order_type_btn" + (isActive ? " active" : "");
    btn.textContent = t.label;
    btn.onclick = () => selectOrderType(t.key);
    container.appendChild(btn);
  });
}

function renderOrderTypeBadge() {
  const badge = document.getElementById("order_type_badge");
  if (!badge) return;

  if (!orderType) {
    badge.style.display = "none";
    badge.innerHTML = "";
    return;
  }

  badge.style.display = "flex";

  if (
    orderType === "delivery" &&
    selectedDelivery &&
    hasFeeValue(selectedDeliveryFee)
  ) {
    badge.innerHTML = `
      <span class="badge_icon"></span>
      <span class="badge_name" style="cursor:pointer" onclick="renderDeliveryCustomerForm()">${selectedDelivery.name}</span>
      <span class="badge_fee">رسوم توصيل: ${formatFeeValue(selectedDeliveryFee)}</span>
      <button class="badge_clear" onclick="clearOrderType()">✕</button>
    `;
  } else if (orderType === "takeaway") {
    badge.innerHTML = `
      <span class="badge_icon"></span>
      <span class="badge_name" style="cursor:pointer" onclick="renderDeliveryCustomerForm()">تيك اواي</span>
      <button class="badge_clear" onclick="clearOrderType()">✕</button>
    `;
  } else if (orderType === "phone_reservation") {
    badge.innerHTML = `<span class="badge_icon"></span><span class="badge_name" style="cursor:pointer" onclick="renderDeliveryCustomerForm()">حجز تلفون</span><button class="badge_clear" onclick="clearOrderType()">✕</button>`;
  } else if (orderType === "dine_in") {
    badge.innerHTML = `
      <span class="badge_icon"></span>
      <span class="badge_name" style="cursor:pointer" onclick="renderDeliveryCustomerForm()">صالة</span>
      ${hasFeeValue(selectedDineInFee) ? `<span class="badge_fee">رسوم خدمة: ${formatFeeValue(selectedDineInFee)}</span>` : ""}
      <button class="badge_clear" onclick="clearOrderType()">✕</button>
    `;
  } else if (orderType === "delivery") {
    badge.innerHTML = `
      <span class="badge_icon"></span>
      <span class="badge_name" style="color:var(--color-subtext);font-size:12px;cursor:pointer" onclick="renderDeliveryCustomerForm()">لم يتم اختيار الدليفري بعد (اضغط للإكمال)</span>
      <button class="badge_clear" onclick="clearOrderType()">✕</button>
    `;
  }
}

function clearOrderType() {
  selectedDelivery = null;
  selectedDeliveryFee = null;
  selectedDineInFee = null;
  orderType = null;
  const dcFormClear = document.getElementById("delivery_customer_form");
  if (dcFormClear) {
    dcFormClear.style.display = "none";
    dcFormClear.innerHTML = "";
  }
  renderOrderTypeBadge();
  renderOrderTypeButtons();
  renderCart();
}

function selectOrderType(type) {
  if (type === "delivery") {
    showDeliveryModal();
  } else if (type === "dine_in") {
    showDineInFeeSelector();
  } else {
    orderType = type;
    selectedDelivery = null;
    selectedDeliveryFee = null;
    selectedDineInFee = null;
    renderOrderTypeBadge();
    renderOrderTypeButtons();
    renderCart(); // سيستدعي updatePricingPreview داخلياً
    renderDeliveryCustomerForm();
  }
}

// ===================================================
//  Pricing Preview API
// ===================================================
let _pricingTimeout = null;
let _pricingAbortController = null;
let _pricingInFlightBody = null;
let _lastSuccessfulPricingBody = null;
let _lastSuccessfulPricingAt = 0;
let _lastSuccessfulPricingData = null;
let _pricingGeneration = 0;

function displayCashierPricing(pricing) {
  const offerDiscount = document.getElementById("cart_offer_discount");
  const discount = Number(pricing?.discount_amount || 0);
  if (offerDiscount) {
    offerDiscount.hidden = !selectedOfferCode || discount <= 0;
    offerDiscount.textContent = `خصم العرض: ${discount.toFixed(2)} ج.م`;
  }
  const totalEl = document.getElementById("total_price");
  if (totalEl && pricing?.total_amount != null) {
    totalEl.textContent = parseFloat(pricing.total_amount).toFixed(2) + " ج.م";
  }
}

async function updatePricingPreview() {
  const generation = ++_pricingGeneration;
  const offerDiscount = document.getElementById("cart_offer_discount");
  if (offerDiscount) offerDiscount.hidden = true;
  if (_pricingAbortController) _pricingAbortController.abort();
  _pricingAbortController = null;
  _pricingInFlightBody = null;

  if (cart.length === 0) {
    if (_pricingTimeout) clearTimeout(_pricingTimeout);
    _pricingTimeout = null;
    const totalEl = document.getElementById("total_price");
    if (totalEl) totalEl.textContent = "0.00 ج.م";
    return;
  }

  // Debounce لمنع كثرة الطلبات أثناء تعديل الكميات
  if (_pricingTimeout) clearTimeout(_pricingTimeout);

  _pricingTimeout = setTimeout(async () => {
    _pricingTimeout = null;
    let controller = null;
    try {
      const items = cart.map((c) => {
        let prodId = c.item.id;
        if (typeof prodId === "string" && prodId.includes("_")) {
          prodId = parseInt(prodId.split("_")[0], 10);
        } else {
          prodId = parseInt(prodId, 10);
        }
        return {
          product_id: prodId,
          quantity: c.qty,
          unit_price: c.item.price,
        };
      });

      let mappedOrderType = "hall";
      if (orderType === "takeaway") mappedOrderType = "takeaway";
      else if (orderType === "delivery") mappedOrderType = "delivery";
      else if (orderType === "phone_reservation") mappedOrderType = "phone_reservation";

      const currentFee =
        (orderType === "delivery" ? selectedDeliveryFee : orderType === "dine_in" ? selectedDineInFee : 0) ||
        0;

      const discountType = document.getElementById("discount_type")?.value || null;
      const discountValue = parseFloat(document.getElementById("discount_value")?.value) || null;

      const payload = {
        items: items,
        order_type: mappedOrderType,
        source: "cashier",
        delivery_fee: currentFee,
        offer_code: selectedOfferCode,
        customer_phone: deliveryCustomerInfo.phone || null,
        cashier_id: parseInt(localStorage.getItem("user_id"), 10) || null,
        manual_discount_type: selectedOfferCode ? null : discountType,
        manual_discount_value: selectedOfferCode ? null : discountValue,
      };

      const requestBody = JSON.stringify(payload);
      if (
        _lastSuccessfulPricingBody === requestBody &&
        Date.now() - _lastSuccessfulPricingAt < 2000 &&
        _lastSuccessfulPricingData
      ) {
        if (generation === _pricingGeneration) {
          displayCashierPricing(_lastSuccessfulPricingData);
        }
        return;
      }

      controller = new AbortController();
      _pricingAbortController = controller;
      _pricingInFlightBody = requestBody;
      const res = await apiFetch("/pricing/preview", {
        method: "POST",
        body: requestBody,
        hideLoader: true, // لا نريد إيقاف الواجهة في المعاينة
        signal: controller.signal,
      });

      if (res.ok) {
        const data = await res.json();
        if (generation !== _pricingGeneration) return;
        _lastSuccessfulPricingBody = requestBody;
        _lastSuccessfulPricingAt = Date.now();
        _lastSuccessfulPricingData = data;
        displayCashierPricing(data);
      } else if (generation === _pricingGeneration) {
        const errorPayload = await res.json().catch(() => ({}));
        const message = typeof errorPayload.detail === "string"
          ? errorPayload.detail
          : "تعذر حساب إجمالي الطلب";
        const totalEl = document.getElementById("total_price");
        if (totalEl) totalEl.textContent = "تعذر الحساب";
        showToast(message, "error");
      }
    } catch (err) {
      if (err.name !== "AbortError" && generation === _pricingGeneration) {
        const totalEl = document.getElementById("total_price");
        if (totalEl) totalEl.textContent = "تعذر الحساب";
        console.warn("Pricing preview failed:", err);
      }
    } finally {
      if (controller && _pricingAbortController === controller) {
        _pricingAbortController = null;
        _pricingInFlightBody = null;
      }
    }
  }, 400);
}

// ===================================================
//  Dine-in Fee Selector
// ===================================================
function showDineInFeeSelector() {
  const container = document.getElementById("delivery_modal_container");
  if (!container) return;

  const fees = [
    5, 10, 15, 20, 25, 30, 35, 40, 45, 50, 55, 60, 65, 70, 75, 80, 85, 90, 95,
    100,
  ];

  container.style.display = "flex";
  container.innerHTML = `
    <div class="delivery_modal">
      <div class="delivery_modal_header">
        <h2>رسوم الصالة</h2>
        <button class="delivery_modal_close" onclick="closeDeliveryModal()">✕</button>
      </div>
      <div class="delivery_modal_body">
        <p style="color:var(--color-subtext);font-size:13px;text-align:center;margin-bottom:16px">اختر قيمة رسوم الخدمة</p>
        <div style="display:grid;grid-template-columns:repeat(4,1fr);gap:8px;">
          ${fees
            .map(
              (fee) => `
            <button class="delivery_fee_btn" onclick="selectDineInFee(${fee})">${fee} ج.م</button>
          `,
            )
            .join("")}
          <button class="delivery_fee_btn" onclick="selectDineInFee(0)" style="background:rgba(255,255,255,0.05);color:var(--color-subtext)">بدون</button>
        </div>
      </div>
    </div>
  `;
}

function selectDineInFee(fee) {
  selectedDineInFee = Number(fee);
  selectedDeliveryFee = null;
  selectedDelivery = null;
  orderType = "dine_in";
  closeDeliveryModal();
  renderOrderTypeBadge();
  renderOrderTypeButtons();
  renderCart();
  renderDeliveryCustomerForm();
}

// ===================================================
//  Delivery Modal - داخل الكارت مش على الصفحة
// ===================================================
async function showDeliveryModal() {
  const container = document.getElementById("delivery_modal_container");
  if (!container) return;

  container.style.display = "flex";
  container.innerHTML = `
    <div class="delivery_modal">
      <div class="delivery_modal_header">
        <h2>اختر الدليفري</h2>
        <button class="delivery_modal_close" onclick="closeDeliveryModal()">✕</button>
      </div>
      <div class="delivery_modal_body" id="delivery_names_list">
        <p style="color:var(--color-subtext);text-align:center;font-size:13px">جاري التحميل...</p>
      </div>
    </div>
  `;

  // جلب الدليفري من API
  try {
    renderDeliveryNames(await loadAssignableRiders());
  } catch (err) {
    if (err.message.includes("401")) {
      const list = document.getElementById("delivery_names_list");
      if (list)
        list.innerHTML = `<p style="color:#e40411;text-align:center;font-size:12px;padding:10px">عفواً، لا يملك حسابك صلاحية الوصول لقائمة المناديب</p>`;
    } else {
      console.error("خطأ في جلب الدليفري:", err);
      renderDeliveryNames([]);
    }
  }
}

function deliveryRiderOptionLabel(rider) {
  const name = rider.display_name || rider.full_name || rider.username;
  return rider.on_delivery ? `${name} — مشغول` : name;
}

function renderDeliveryNames(riders) {
  const list = document.getElementById("delivery_names_list");
  if (!list) return;

  if (!riders || riders.length === 0) {
    list.innerHTML = `<p style="color:var(--color-subtext);text-align:center;font-size:13px">لا يوجد دليفري متاح</p>`;
    return;
  }

  list.innerHTML = "";
  riders.forEach((r) => {
    const btn = document.createElement("button");
    btn.className = "delivery_name_btn";
    btn.textContent = deliveryRiderOptionLabel(r);
    btn.onclick = () =>
      showDeliveryFeeSelector({ id: r.id, name: r.full_name || r.username });
    list.appendChild(btn);
  });
}

function showDeliveryFeeSelector(rider) {
  const list = document.getElementById("delivery_names_list");
  if (!list) return;

  const fees = [
    0, 5, 10, 15, 20, 25, 30, 35, 40, 45, 50, 55, 60, 65, 70, 75, 80, 85, 90, 95,
    100,
  ];

  list.innerHTML = `
    <button onclick="backToDeliveryNames()" style="
      background:transparent;border:none;color:var(--color-subtext);
      font-family:Cairo,sans-serif;font-size:13px;cursor:pointer;
      display:flex;align-items:center;gap:4px;margin-bottom:8px;padding:0;
    ">← رجوع</button>
    <p style="color:var(--color-primary);font-size:14px;font-weight:700;text-align:center;margin-bottom:12px">${rider.name}</p>
    <p style="color:var(--color-subtext);font-size:12px;text-align:center;margin-bottom:10px">اختر رسوم التوصيل</p>
  `;

  const grid = document.createElement("div");
  grid.style.cssText =
    "display:grid;grid-template-columns:repeat(4,1fr);gap:8px;";

  fees.forEach((fee) => {
    const btn = document.createElement("button");
    btn.className = "delivery_fee_btn";
    btn.textContent = `${fee} ج.م`;
    btn.onclick = () => {
      selectedDelivery = { id: rider.id, name: rider.name };
      selectedDeliveryFee = Number(fee);
      orderType = "delivery";
      closeDeliveryModal();
      renderOrderTypeBadge();
      renderOrderTypeButtons();
      renderCart();
      renderDeliveryCustomerForm();
    };
    grid.appendChild(btn);
  });

  list.appendChild(grid);
}

let _deliveryRidersCache = null;

function loadAssignableRiders() {
  if (!_deliveryRidersCache) {
    _deliveryRidersCache = apiFetch("/user/users/delivery", {
      suppress401: true,
      cache: "no-store",
    }).then(async (response) => {
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      const riders = await response.json();
      return Array.isArray(riders) ? riders : [];
    }).finally(() => { _deliveryRidersCache = null; });
  }
  return _deliveryRidersCache;
}

async function backToDeliveryNames() {
  const list = document.getElementById("delivery_names_list");
  if (!list) return;
  list.innerHTML = `<p style="color:var(--color-subtext);text-align:center;font-size:13px">جاري التحميل...</p>`;

  try {
    renderDeliveryNames(await loadAssignableRiders());
  } catch (err) {
    if (err.message.includes("401")) {
      list.innerHTML = `<p style="color:#e40411;text-align:center;font-size:12px;padding:10px">عفواً، لا يملك حسابك صلاحية الوصول لقائمة المناديب</p>`;
    } else {
      renderDeliveryNames([]);
    }
  }
}

function closeDeliveryModal() {
  const container = document.getElementById("delivery_modal_container");
  if (container) {
    container.style.display = "none";
    container.innerHTML = "";
  }
}

// ===================================================
//  Delivery Customer Form
// ===================================================
let customerPhoneLookupVersion = 0;

function resetDeliveryCustomerInfo() {
  customerPhoneLookupVersion++;
  clearTimeout(_phoneSearchTimeout);
  deliveryCustomerInfo = {
    phone: "",
    name: "",
    customerId: null,
    addresses: [],
    selectedAddressId: null,
    newAddress: "",
    manualAddressMode: false, // لحفظ هل بنكتب عنوان جديد لعميل موجود؟
  };
}

function getAddressText(addr) {
  return (
    addr.address ||
    addr.address_line ||
    addr.full_address ||
    addr.street ||
    "عنوان محفوظ"
  );
}

function escapeCashierAddress(value) {
  return String(value || "").replace(/[&<>'"]/g, char => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", "'": "&#39;", '"': "&quot;"})[char]);
}

function renderAddressFieldHTML() {
  const label = `<span class="dcf_label">📍 العنوان</span>`;

  // لو العميل موجود (عنده ID)
  if (deliveryCustomerInfo.customerId) {
    const addresses = deliveryCustomerInfo.addresses || [];

    // عرض القائمة المنسدلة
    const options = addresses
      .map((a) => {
        const text = getAddressText(a);
        const sel =
          deliveryCustomerInfo.selectedAddressId === a.id ? "selected" : "";
        return `<option value="${a.id}" ${sel}>${escapeCashierAddress(text)}</option>`;
      })
      .join("");

    return `
      ${label}
      <select id="dcf_address_select" class="dcf_select"
        onchange="handleAddressSelect(this.value)">
        ${addresses.length === 0 ? '<option value="">-- لا توجد عناوين محفوظة --</option>' : '<option value="">-- اختر العنوان --</option>'}
        ${options}
        <option value="NEW_ADDRESS" ${deliveryCustomerInfo.manualAddressMode ? "selected" : ""}>➕ إضافة عنوان جديد...</option>
      </select>
      ${deliveryCustomerInfo.manualAddressMode ? `<input type="text" id="dcf_address_input" class="dcf_input"
        placeholder="أدخل العنوان الجديد" value="${escapeCashierAddress(deliveryCustomerInfo.newAddress)}"
        oninput="deliveryCustomerInfo.newAddress = this.value" />` : ""}
    `;
  } else {
    // عميل جديد تماماً → text input فقط
    return `
      ${label}
      <input type="text" id="dcf_address_input" class="dcf_input"
        placeholder="أدخل العنوان"
        value="${escapeCashierAddress(deliveryCustomerInfo.newAddress)}"
        oninput="deliveryCustomerInfo.newAddress = this.value" />
    `;
  }
}

function handleAddressSelect(val) {
  if (val === "NEW_ADDRESS") {
    deliveryCustomerInfo.manualAddressMode = true;
    deliveryCustomerInfo.selectedAddressId = null;
  } else {
    deliveryCustomerInfo.manualAddressMode = false;
    deliveryCustomerInfo.selectedAddressId = parseInt(val) || null;
    deliveryCustomerInfo.newAddress = "";
  }
  renderDeliveryCustomerForm();
}

function renderDeliveryCustomerForm() {
  const container = document.getElementById("delivery_customer_form");
  if (!container) return;

  if (!orderType) {
    container.style.display = "none";
    container.innerHTML = "";
    return;
  }

  container.style.display = "block";
  container.innerHTML = `
    <div class="delivery_customer_card">
      <div class="dcf_title">
        <div style="display:flex; align-items:center; gap:6px;">
          <svg width="13" height="13" fill="none" stroke="currentColor" stroke-width="2" viewBox="0 0 24 24">
            <path d="M20 21v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2"/><circle cx="12" cy="7" r="4"/>
          </svg>
          ${orderType === "delivery" ? "بيانات عميل الديليفري" : orderType === "phone_reservation" ? "بيانات الحجز (اختياري)" : "بيانات العميل (اختياري)"}
        </div>
        <button class="dcf_close_btn" onclick="hideDeliveryCustomerForm()" title="إغلاق البيانات مؤقتاً">✕</button>
      </div>

      <div class="dcf_field">
        <span class="dcf_label">📞 رقم التليفون</span>
        <div class="dcf_phone_row">
          <input type="tel" id="dcf_phone" class="dcf_input"
            placeholder="01xxxxxxxxx" maxlength="11" inputmode="numeric"
            value="${deliveryCustomerInfo.phone}"
            oninput="this.value = normalizePhoneDigits(this.value); handlePhoneInput(this.value)" />
          <span class="dcf_status" id="dcf_phone_status"></span>
        </div>
      </div>

      <div class="dcf_field">
        <span class="dcf_label">👤 اسم العميل</span>
        <input type="text" id="dcf_name" class="dcf_input"
          placeholder="اسم العميل"
          value="${escapeOrderText(deliveryCustomerInfo.name)}"
          oninput="deliveryCustomerInfo.name = this.value" />
      </div>

      <div class="dcf_field" id="dcf_address_field">
        ${renderAddressFieldHTML()}
      </div>
    </div>
  `;

  // إذا كان في بيانات محفوظة، اعمل restore للحالة
  if (deliveryCustomerInfo.customerId) {
    const nameInput = document.getElementById("dcf_name");
    if (nameInput) {
      nameInput.readOnly = true;
      nameInput.style.opacity = "0.75";
      nameInput.classList.add("filled");
    }
  }
}

function hideDeliveryCustomerForm() {
  const container = document.getElementById("delivery_customer_form");
  if (container) container.style.display = "none";
}

function handlePhoneInput(phone) {
  customerPhoneLookupVersion++;
  deliveryCustomerInfo.phone = normalizePhoneDigits(phone);
  if (deliveryCustomerInfo.customerId !== null) {
    deliveryCustomerInfo.name = "";
  }
  deliveryCustomerInfo.customerId = null;
  deliveryCustomerInfo.addresses = [];
  deliveryCustomerInfo.selectedAddressId = null;
  deliveryCustomerInfo.manualAddressMode = Boolean(deliveryCustomerInfo.newAddress.trim());

  const nameInput = document.getElementById("dcf_name");
  if (nameInput) {
    nameInput.value = deliveryCustomerInfo.name;
    nameInput.readOnly = false;
    nameInput.style.opacity = "1";
    nameInput.classList.remove("filled");
  }

  const addrField = document.getElementById("dcf_address_field");
  if (addrField) addrField.innerHTML = renderAddressFieldHTML();

  clearTimeout(_phoneSearchTimeout);
  const status = document.getElementById("dcf_phone_status");

  const digits = normalizePhoneDigits(phone);
  if (digits.length >= 11) {
    if (status)
      status.innerHTML =
        '<span style="color:var(--color-subtext)">جاري البحث...</span>';
    _phoneSearchTimeout = setTimeout(() => lookupCustomerByPhone(phone), 700);
  } else {
    if (status) status.innerHTML = "";
  }
}

async function lookupCustomerByPhone(phone) {
  const lookupVersion = ++customerPhoneLookupVersion;
  const isCurrentLookup = () => lookupVersion === customerPhoneLookupVersion &&
    normalizePhoneDigits(deliveryCustomerInfo.phone) === normalizePhoneDigits(phone);
  const status = document.getElementById("dcf_phone_status");

  const applyFound = (found) => {
    deliveryCustomerInfo.customerId = found.id;
    deliveryCustomerInfo.name = found.name || "";
    deliveryCustomerInfo.addresses = Array.isArray(found.addresses)
      ? found.addresses
      : [];

    if (!String(deliveryCustomerInfo.newAddress || "").trim() && deliveryCustomerInfo.addresses.length === 1) {
      deliveryCustomerInfo.selectedAddressId =
        deliveryCustomerInfo.addresses[0].id;
    } else {
      deliveryCustomerInfo.selectedAddressId = null;
    }

    const nameInput = document.getElementById("dcf_name");
    if (nameInput) {
      nameInput.value = deliveryCustomerInfo.name;
      nameInput.readOnly = true;
      nameInput.style.opacity = "0.75";
      nameInput.classList.add("filled");
    }
    if (status) status.innerHTML = '<span style="color:#3d9e6b">✓ موجود</span>';
    const addrField = document.getElementById("dcf_address_field");
    if (addrField) addrField.innerHTML = renderAddressFieldHTML();
  };

  const applyNew = () => {
    deliveryCustomerInfo.customerId = null;
    deliveryCustomerInfo.addresses = [];
    deliveryCustomerInfo.selectedAddressId = null;

    const nameInput = document.getElementById("dcf_name");
    if (nameInput) {
      nameInput.readOnly = false;
      nameInput.style.opacity = "1";
      nameInput.classList.remove("filled");
    }
    if (status)
      status.innerHTML =
        '<span style="color:var(--color-primary)">✦ جديد</span>';
    const addrField = document.getElementById("dcf_address_field");
    if (addrField) addrField.innerHTML = renderAddressFieldHTML();
  };

  try {
    const response = await apiFetch(
      `/customers/by-phone/${encodeURIComponent(phone)}`,
    );
    if (!isCurrentLookup()) return;
    if (response.status === 404) {
      applyNew();
    } else if (response.ok) {
      const customer = await response.json();
      if (isCurrentLookup()) applyFound(customer);
    } else {
      throw new Error(`Customer lookup failed: ${response.status}`);
    }
  } catch (error) {
    if (!isCurrentLookup()) return;
    console.warn("Customer lookup failed", error);
    if (status) status.textContent = "تعذر البحث عن العميل؛ تحقق من الاتصال وحاول مجددًا";
  }
}

// ===================================================
//  Loaders
// ===================================================
function showGlobalLoader(show) {
  let loader = document.getElementById("global_page_loader");
  if (!show) {
    if (loader) loader.remove();
    return;
  }

  if (!loader) {
    loader = document.createElement("div");
    loader.id = "global_page_loader";
    loader.style.cssText = `
      position: fixed; inset: 0; background: rgba(15,12,6,0.95);
      display: flex; flex-direction: column; align-items: center; justify-content: center; z-index: 100000;
    `;
    loader.innerHTML = `
      <div style="position: relative; display: flex; align-items: center; justify-content: center;">
        <div style="width: 100px; height: 100px; border: 4px solid var(--color-primary-border); border-top-color: var(--color-primary); border-radius: 50%; animation: spinLoader 1s linear infinite;"></div>
        <img src="../assets/توب شيف 1@2x.png" style="position: absolute; width: 60px; max-height: 60px; object-fit: contain;" alt="loader">
      </div>
      <p style="color: var(--color-primary); font-family: Cairo, sans-serif; font-size: 16px; font-weight: 700; margin-top: 16px;">جاري التحميل...</p>
    `;

    if (!document.getElementById("loader_spin_style")) {
      const style = document.createElement("style");
      style.id = "loader_spin_style";
      style.innerHTML =
        "@keyframes spinLoader { to { transform: rotate(360deg); } }";
      document.head.appendChild(style);
    }

    document.body.appendChild(loader);
  }
}

// ===================================================
//  Start
// ===================================================
if (document.body.dataset.cashierRole) {
  init();
  renderOrderTypeButtons();
  renderOrderTypeBadge();
}

// ===================================================
//  Delivery Riders Tab Logic
// ===================================================
let riderOutstandingCash = [];
let riderPendingDirectCash = [];

async function renderRidersTab() {
  const body = document.getElementById("riders_table_body");
  if (!body) return;
  window.refreshRiderRemittances?.();
  window.refreshDeliveryDesk?.();

  body.innerHTML = `<tr><td colspan="10" style="padding:40px; text-align:center; color:var(--color-primary);">جاري تحميل بيانات الدليفري...</td></tr>`;
  try {
    const response = await apiFetch("/orders/riders/stats", { suppress401: true });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const data = await response.json();
    const riders = Array.isArray(data.stats) ? data.stats : [];
    const outstandingResponse = await apiFetch("/shifts/cash/riders/outstanding", { hideLoader: true });
    const pendingResponse = await apiFetch("/shifts/cash/riders/pending-direct-settlement", { hideLoader: true });
    const outstandingAvailable = outstandingResponse.ok;
    const outstanding = outstandingResponse.ok ? await outstandingResponse.json() : [];
    const pendingAvailable = pendingResponse.ok;
    const pending = pendingAvailable ? await pendingResponse.json() : [];
    riderOutstandingCash = Array.isArray(outstanding) ? outstanding : [];
    riderPendingDirectCash = Array.isArray(pending) ? pending : [];
    const riderCash = new Map();
    const riderPending = new Map();
    outstanding.forEach((row) => riderCash.set(Number(row.rider_id), (riderCash.get(Number(row.rider_id)) || 0) + Number(row.restaurant_cash_due_from_rider || 0)));
    pending.forEach((row) => riderPending.set(Number(row.rider_id), (riderPending.get(Number(row.rider_id)) || 0) + Number(row.restaurant_cash_due_from_rider || 0)));
    const summary = data.summary || {};
    const setRiderText = (id, value) => { const el = document.getElementById(id); if (el) el.textContent = value; };
    setRiderText("cashierRidersTotal", Number(summary.total_delivery_orders || 0).toLocaleString("ar-EG"));
    setRiderText("cashierRidersAssigned", Number(summary.assigned_orders || 0).toLocaleString("ar-EG"));
    setRiderText("cashierRidersUnassigned", Number(summary.unassigned_orders || 0).toLocaleString("ar-EG"));
    setRiderText("cashierRidersOnRoad", Number(summary.out_for_delivery || 0).toLocaleString("ar-EG"));
    setRiderText("cashierRidersDelivered", Number(summary.delivered_orders || 0).toLocaleString("ar-EG"));
    setRiderText("cashierRidersValue", `${Number(summary.orders_value || 0).toLocaleString("ar-EG", { maximumFractionDigits: 2 })} ج.م`);

    const riderRows = [...riders];
    [...riderOutstandingCash, ...riderPendingDirectCash].forEach((row) => {
      if (!riderRows.some((rider) => Number(rider.id) === Number(row.rider_id))) {
        riderRows.push({ id: row.rider_id, name: row.rider_name || `مندوب #${row.rider_id}`, availability: "unknown", active_orders: 0, delivered_orders: 0, cash_amount: 0, digital_amount: 0, delivery_fees: 0, order_value: 0, total_orders: 0, order_numbers: [] });
      }
    });
    if (!riderRows.length) {
      body.innerHTML = `<tr><td colspan="10" style="padding:40px; text-align:center; color:var(--color-subtext);">لا توجد بيانات دليفري متاحة حالياً</td></tr>`;
      return;
    }

    riderRows.sort((a, b) => b.total_orders - a.total_orders);
    body.innerHTML = riderRows.map((r) => `
      <tr style="border-bottom:1px solid rgba(255,255,255,0.05)">
        <td style="padding:15px; font-weight:700; color:#fff;">${escapeOrderText(r.name)}</td>
        <td style="padding:15px;"><span class="cashier_rider_state ${r.availability}">${({ busy: "مشغول", available: "متاح" })[r.availability] || "غير متصل"}</span></td>
        <td style="padding:15px; font-weight:800;">${r.active_orders || 0}</td>
        <td style="padding:15px; color:var(--color-accent); font-weight:800;">${r.delivered_orders || 0}</td>
        <td style="padding:15px; font-weight:800;">${Number(r.cash_amount || 0).toFixed(2)} ج.م</td>
        <td style="padding:15px; font-weight:800;">${outstandingAvailable && pendingAvailable ? `<span>مؤكد: ${Number(riderCash.get(Number(r.id)) || 0).toFixed(2)} ج.م</span><small class="rider_cash_pending">بانتظار تسليم مباشر: ${Number(riderPending.get(Number(r.id)) || 0).toFixed(2)} ج.م</small>${Number(riderCash.get(Number(r.id)) || 0) + Number(riderPending.get(Number(r.id)) || 0) > 0 ? `<button type="button" class="cash_custody_button" data-cashier-only onclick="showRiderCashOutstanding(${Number(r.id)})">تسوية النقد</button>` : ""}` : "تعذر تحميل عهدة المندوب"}</td>
        <td style="padding:15px; font-weight:800;">${Number(r.digital_amount || 0).toFixed(2)} ج.م</td>
        <td style="padding:15px; font-weight:900; color:var(--color-primary);">${Number(r.delivery_fees || 0).toFixed(2)} ج.م</td>
        <td style="padding:15px; font-weight:900; color:#fff0d0;">${Number(r.order_value || 0).toFixed(2)} ج.م</td>
        <td style="padding:15px;">
          <button type="button" data-rider-orders-id="${Number(r.id)}"
            style="background:rgba(61,158,107,.15); color:#3d9e6b; border:1px solid rgba(61,158,107,.3); padding:4px 12px; border-radius:6px; cursor:pointer; font-family:Cairo,sans-serif; font-weight:700;">
            ${r.total_orders} طلب
          </button>
        </td>
      </tr>`).join("");
    body.querySelectorAll("[data-rider-orders-id]").forEach((button) => {
      button.addEventListener("click", () => {
        const rider = riderRows.find((row) => Number(row.id) === Number(button.dataset.riderOrdersId));
        if (rider) showRiderOrdersPopup(rider.name, rider.order_numbers || []);
      });
    });
    return;
  } catch (error) {
    console.error("Could not load rider statistics:", error);
    body.innerHTML = `<tr><td colspan="3" style="padding:40px; text-align:center; color:var(--color-subtext);">تعذر تحميل بيانات الدليفري</td></tr>`;
    return;
  }

  if (
    allOrdersList.length === 0 &&
    onlineOrdersList.length === 0 &&
    !ordersSnapshotLoaded
  ) {
    body.innerHTML = `<tr><td colspan="3" style="padding:40px; text-align:center; color:var(--color-primary);">جاري تحميل البيانات...</td></tr>`;
    return;
  }

  // حساب بداية يوم العمل (الساعة 5 صباحاً)
  const now = new Date();
  const businessDayStart = new Date(now);
  businessDayStart.setHours(5, 0, 0, 0);
  if (now.getHours() < 5)
    businessDayStart.setDate(businessDayStart.getDate() - 1);

  // تجميع كل الطلبات
  const combinedOrders = [...allOrdersList, ...onlineOrdersList];

  // فلترة طلبات الدليفري ضمن يوم العمل الحالي (من الساعة 5 صباحاً)
  const deliveryOrders = combinedOrders.filter((o) => {
    if (!o.delivery_person_id || o.order_status === "cancelled") return false;
    const t = o.created_at ? new Date(o.created_at) : null;
    return t && t >= businessDayStart;
  });

  // تجميع البيانات لكل مندوب
  const riderStats = {};

  deliveryOrders.forEach((order) => {
    const rid = order.delivery_person_id;
    const rname = order.delivery_person_name || "مندوب غير معروف";

    if (!riderStats[rid]) {
      riderStats[rid] = {
        id: rid,
        name: rname,
        count: 0,
        total: 0,
        orderNumbers: [],
      };
    }

    riderStats[rid].count++;
    riderStats[rid].total += parseFloat(order.total_amount || 0);
    riderStats[rid].orderNumbers.push(displayOrderNumber(order.order_number, order.id));
  });

  const ridersArr = Object.values(riderStats);

  if (ridersArr.length === 0) {
    body.innerHTML = `<tr><td colspan="3" style="padding:40px; text-align:center; color:var(--color-subtext);">لا توجد بيانات دليفري متاحة حالياً</td></tr>`;
    return;
  }

  // ترتيب حسب عدد الطلبات تنازلياً
  ridersArr.sort((a, b) => b.count - a.count);

  body.innerHTML = ridersArr
    .map(
      (r) => `
    <tr style="border-bottom: 1px solid rgba(255,255,255,0.05); transition: background 0.2s;" onmouseover="this.style.background='rgba(255,255,255,0.02)'" onmouseout="this.style.background='transparent'">
      <td style="padding: 15px; font-weight: 700; color: #fff;">${r.name}</td>
      <td style="padding: 15px;">
        <button onclick='showRiderOrdersPopup("${r.name.replace(/'/g, "\\'")}", ${JSON.stringify(r.orderNumbers)})' 
          style="background: rgba(61, 158, 107, 0.15); color: #3d9e6b; border: 1px solid rgba(61, 158, 107, 0.3); padding: 4px 12px; border-radius: 6px; cursor: pointer; font-family: Cairo, sans-serif; font-weight: 700;">
          ${r.count} طلبات
        </button>
      </td>
      <td style="padding: 15px; font-weight: 900; color: var(--color-primary);">${r.total.toFixed(2)} ج.م</td>
    </tr>
  `,
    )
    .join("");
}

function showRiderCashOutstanding(riderId) {
  document.getElementById("riderCashHandoffOverlay")?.remove();
  const rows = [
    ...riderOutstandingCash.filter((row) => Number(row.rider_id) === Number(riderId)).map((row) => ({ ...row, mode: "confirmed" })),
    ...riderPendingDirectCash.filter((row) => Number(row.rider_id) === Number(riderId)).map((row) => ({ ...row, mode: "direct" })),
  ];
  const overlay = document.createElement("div");
  overlay.id = "riderCashHandoffOverlay";
  overlay.className = "rider_cash_overlay";
  overlay.innerHTML = `<section class="rider_cash_dialog" role="dialog" aria-modal="true" aria-label="تسوية نقد المندوب"><div class="rider_cash_dialog_header"><div><small>عهدة الدليفري</small><h2>تسوية نقد المندوب</h2></div><button type="button" id="closeRiderCashHandoff" aria-label="إغلاق">×</button></div><p>تظهر حصة المطعم لكل طلب. سجّل الاستلام بعد عدّ النقد الذي سلّمه المندوب فعليًا.</p><div class="rider_cash_orders">${rows.map((row) => `<div class="rider_cash_order"><div><strong>طلب #${escapeOrderText(displayOrderNumber(row.order_number, row.order_id))}</strong><small>${row.mode === "direct" ? (row.rider_id == null ? "مندوب غير مسند في النظام — إقرار استلام من الكاشير" : "المندوب لم يؤكد التحصيل بالتطبيق — إقرار مباشر من الكاشير") : "تحصيل المندوب مؤكد"}</small></div><label>حصة المطعم<input type="number" min="0.01" max="${Number(row.restaurant_cash_due_from_rider)}" step="0.01" value="${Number(row.restaurant_cash_due_from_rider).toFixed(2)}" ${row.mode === "direct" ? "readonly" : ""}></label><button type="button" class="cash_custody_button" data-handoff-order="${Number(row.order_id)}" data-mode="${row.mode}">${row.mode === "direct" ? "استلام مباشر" : "استلام"}</button></div>`).join("")}</div></section>`;
  document.body.appendChild(overlay);
  overlay.querySelector("#closeRiderCashHandoff").onclick = () => overlay.remove();
  overlay.addEventListener("click", (event) => { if (event.target === overlay) overlay.remove(); });
  overlay.querySelectorAll("[data-handoff-order]").forEach((button) => button.addEventListener("click", async () => {
    const row = rows.find((item) => Number(item.order_id) === Number(button.dataset.handoffOrder) && item.mode === button.dataset.mode);
    if (!row || button.disabled) return;
    const amount = Number(button.closest(".rider_cash_order")?.querySelector("input")?.value);
    if (!Number.isFinite(amount) || amount <= 0 || amount > Number(row.restaurant_cash_due_from_rider)) return showToast("راجع المبلغ المستلم", "error");
    const direct = row.mode === "direct";
    const approved = await showCustomActionConfirm(direct
      ? `هل عديت واستلمت من المندوب كامل حصة المطعم، ${amount.toFixed(2)} جنيه؟ هيُسجل إقرارك بدل تأكيد المندوب.`
      : `هل عديت واستلمت من المندوب ${amount.toFixed(2)} جنيه فعلًا؟`);
    if (!approved) return;
    button.disabled = true;
    const originalLabel = button.textContent;
    button.textContent = "جاري التسجيل...";
    try {
      const key = globalThis.crypto?.randomUUID?.() || `${Date.now()}-${Math.random().toString(36).slice(2)}`;
      const route = direct ? "direct-rider-settlement" : "rider-handoff";
      const response = await apiFetch(`/shifts/cash/orders/${row.order_id}/${route}`, {
        method: "POST", body: JSON.stringify({ amount, idempotency_key: key }),
        signal: AbortSignal.timeout(15000),
      });
      if (!response.ok) {
        const data = await response.json().catch(() => ({}));
        throw new Error(typeof data.detail === "string" ? data.detail : "تعذر تسجيل التسوية");
      }
      overlay.remove();
      await renderRidersTab();
      showToast("تم تسجيل استلام النقد من المندوب", "success");
    } catch (error) {
      showToast(error.name === "TimeoutError" ? "تأخر الرد؛ حدّث التسوية قبل إعادة التسجيل" : error.message, "error");
      button.disabled = false;
      button.textContent = originalLabel;
    }
  }));
}

function showRiderOrdersPopup(riderName, orderNumbers) {
  const old = document.getElementById("rider_orders_popup");
  if (old) old.remove();

  const overlay = document.createElement("div");
  overlay.id = "rider_orders_popup";
  overlay.style.cssText = `
    position:fixed; inset:0; background:rgba(0,0,0,0.8);
    display:flex; align-items:center; justify-content:center; z-index:20000; direction:rtl;
  `;

  overlay.innerHTML = `
    <div style="background: var(--color-bg); border: 1px solid var(--color-primary); border-radius: 16px; padding: 24px; width: 400px; max-width: 90vw; max-height: 80vh; display: flex; flex-direction: column; gap: 16px; box-shadow: 0 20px 60px rgba(0,0,0,0.5);">
      <div style="display: flex; justify-content: space-between; align-items: center; border-bottom: 1px solid rgba(201, 168, 76, 0.2); padding-bottom: 12px;">
        <h3 style="margin: 0; color: var(--color-primary); font-size: 18px;">طلبات المندوب: ${escapeOrderText(riderName)}</h3>
        <button onclick="document.getElementById('rider_orders_popup').remove()" style="background: none; border: none; color: var(--color-subtext); font-size: 24px; cursor: pointer;">&times;</button>
      </div>
      
      <div style="flex: 1; overflow-y: auto; padding-left: 8px;">
        <p style="color: var(--color-subtext); font-size: 13px; margin-bottom: 12px;">قائمة بأرقام الطلبات التي قام بتوصيلها:</p>
        <div style="display: grid; grid-template-columns: repeat(2, 1fr); gap: 8px;">
          ${orderNumbers
            .map(
              (num) => `
            <div style="background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.1); border-radius: 8px; padding: 8px; text-align: center; color: #fff; font-weight: 700;">#${escapeOrderText(displayOrderNumber(num))}</div>
          `,
            )
            .join("")}
        </div>
      </div>
      
      <button onclick="document.getElementById('rider_orders_popup').remove()" style="background: var(--color-primary); color: #000; border: none; border-radius: 8px; padding: 10px; font-family: Cairo, sans-serif; font-weight: 900; cursor: pointer;">إغلاق</button>
    </div>
  `;

  document.body.appendChild(overlay);
  overlay.onclick = (e) => {
    if (e.target === overlay) overlay.remove();
  };
}

// ===================================================
//  Tabs Navigation (Local vs Online)
// ===================================================
function switchMainTab(tab) {
  const tabLocal = document.getElementById("tab_local");
  const tabOnline = document.getElementById("tab_online");
  const tabAllOrders = document.getElementById("tab_all_orders");
  const tabRiders = document.getElementById("tab_riders");
  const tabExpenses = document.getElementById("tab_expenses");
  const layoutLocal = document.getElementById("local_orders_layout");
  const layoutOnline = document.getElementById("online_orders_layout");
  const layoutAllOrders = document.getElementById("all_orders_layout");
  const layoutRiders = document.getElementById("riders_layout");
  const layoutExpenses = document.getElementById("expenses_layout");

  if (!tabLocal || !tabOnline) return;

  // Reset tabs
  tabLocal.classList.remove("active");
  tabOnline.classList.remove("active");
  if (tabAllOrders) tabAllOrders.classList.remove("active");
  if (tabRiders) tabRiders.classList.remove("active");
  if (tabExpenses) tabExpenses.classList.remove("active");

  // Reset layouts
  if (layoutLocal) layoutLocal.style.display = "none";
  if (layoutOnline) layoutOnline.style.display = "none";
  if (layoutAllOrders) layoutAllOrders.style.display = "none";
  if (layoutRiders) layoutRiders.style.display = "none";
  if (layoutExpenses) layoutExpenses.style.display = "none";

  if (tab === "local") {
    tabLocal.classList.add("active");
    if (layoutLocal) layoutLocal.style.display = ""; // Returns to CSS defined layout (grid)
  } else if (tab === "online") {
    tabOnline.classList.add("active");
    if (layoutOnline) layoutOnline.style.display = "block";
    updateOnlineStats();
    renderOnlineOrders();
  } else if (tab === "all_orders") {
    if (tabAllOrders) tabAllOrders.classList.add("active");
    if (layoutAllOrders) layoutAllOrders.style.display = "block";
    renderAllOrders();
  } else if (tab === "riders") {
    const tabRiders = document.getElementById("tab_riders");
    const layoutRiders = document.getElementById("riders_layout");
    if (tabRiders) tabRiders.classList.add("active");
    if (layoutRiders) layoutRiders.style.display = "block";
    renderRidersTab();
  } else if (tab === "expenses") {
    if (tabExpenses) tabExpenses.classList.add("active");
    if (layoutExpenses) layoutExpenses.style.display = "block";
    loadShiftExpenses();
  }

  if (orderType === "delivery" && !selectedDelivery) {
    showToast("لا يمكن إنشاء طلب دليفري بدون اختيار مندوب", "error");
    renderDeliveryCustomerForm();
    return;
  }
}

function expenseMoney(value) {
  return `${Number(value || 0).toLocaleString("ar-EG", { minimumFractionDigits: 2, maximumFractionDigits: 2 })} ج.م`;
}

function escapeExpenseText(value) {
  return String(value ?? "").replace(/[&<>'"]/g, (char) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", "'": "&#39;", '"': "&quot;" })[char]);
}

let expensesLoadController = null;
let expensesRequestSequence = 0;
let currentShiftExpenses = [];
let currentShiftExpensesTotal = 0;

function renderShiftExpenses() {
  const list = document.getElementById("expenses_list");
  if (!list) return;
  const total = document.getElementById("expenses_total_value");
  const count = document.getElementById("expenses_count");
  if (total) {
    total.textContent = expenseMoney(currentShiftExpensesTotal);
    total.classList.remove("is_updating");
    void total.offsetWidth;
    total.classList.add("is_updating");
  }
  if (count) count.textContent = `${currentShiftExpenses.length.toLocaleString("ar-EG")} عملية`;
  list.innerHTML = currentShiftExpenses.length ? currentShiftExpenses.map((item) => `
    <article class="expense_row${item._pending ? " is_pending" : ""}">
      <div><strong>${escapeExpenseText(item.title)}</strong><span>${escapeExpenseText(item.note || "بدون ملاحظة")}</span></div>
      <div><b>${expenseMoney(item.amount)}</b><small>${item._pending ? "جاري الحفظ..." : new Date(item.created_at).toLocaleTimeString("ar-EG", { hour: "2-digit", minute: "2-digit" })}</small></div>
      ${item.can_delete === false ? '<span class="expense_admin_label" title="مصروف أضافته الإدارة">الإدارة</span>' : `<button type="button" ${item._pending ? "disabled" : `onclick="deleteShiftExpense(${item.id})"`} title="${item._pending ? "جاري الحفظ" : "حذف المصروف"}">${item._pending ? "…" : "×"}</button>`}
    </article>`).join("") : '<div class="expenses_empty">لا توجد مصروفات مسجلة في الشيفت الحالي</div>';
}

async function loadShiftExpenses() {
  const list = document.getElementById("expenses_list");
  if (!list) return;
  const requestSequence = ++expensesRequestSequence;
  expensesLoadController?.abort();
  expensesLoadController = new AbortController();
  list.innerHTML = '<div class="expenses_empty">جاري تحميل المصروفات...</div>';
  try {
    const response = await apiFetch("/shifts/current/expenses", { hideLoader: true, signal: expensesLoadController.signal });
    if (!response.ok) throw new Error(`expenses ${response.status}`);
    const data = await response.json();
    if (requestSequence !== expensesRequestSequence) return;
    currentShiftExpenses = data.items || [];
    currentShiftExpensesTotal = Number(data.total || 0);
    renderShiftExpenses();
    const modalTotal = document.getElementById("shift_cash_expenses_total");
    if (modalTotal) modalTotal.textContent = expenseMoney(currentShiftExpensesTotal);
  } catch (error) {
    if (error?.name === "AbortError" || requestSequence !== expensesRequestSequence) return;
    console.error(error);
    list.innerHTML = '<div class="expenses_empty is_error">تعذر تحميل المصروفات</div>';
  }
}

async function deleteShiftExpense(expenseId) {
  expensesLoadController?.abort();
  expensesRequestSequence += 1;
  const itemIndex = currentShiftExpenses.findIndex((item) => Number(item.id) === Number(expenseId));
  if (itemIndex < 0) return;
  const removedItem = currentShiftExpenses[itemIndex];
  if (removedItem.can_delete === false) return;
  currentShiftExpenses.splice(itemIndex, 1);
  currentShiftExpensesTotal = Math.max(0, currentShiftExpensesTotal - Number(removedItem.amount || 0));
  renderShiftExpenses();
  try {
    const response = await apiFetch(`/shifts/current/expenses/${expenseId}`, { method: "DELETE" });
    if (!response.ok) throw new Error("تعذر حذف المصروف");
    const result = await response.json();
    if (Number.isFinite(Number(result.shift_total))) {
      currentShiftExpensesTotal = Number(result.shift_total);
      renderShiftExpenses();
    }
    showToast("تم حذف المصروف", "success");
  } catch (error) {
    console.error(error);
    currentShiftExpenses.splice(itemIndex, 0, removedItem);
    currentShiftExpensesTotal += Number(removedItem.amount || 0);
    renderShiftExpenses();
    showToast("تعذر الاتصال أثناء حذف المصروف", "error");
  }
}

document.addEventListener("DOMContentLoaded", () => {
  document.getElementById("expense_form")?.addEventListener("submit", async (event) => {
    event.preventDefault();
    const expenseForm = event.currentTarget;
    const submitButton = expenseForm.querySelector('button[type="submit"]');
    if (submitButton?.disabled) return;
    const form = new FormData(expenseForm);
    const payload = { title: String(form.get("title") || "").trim(), amount: Number(form.get("amount")), note: String(form.get("note") || "").trim() || null, receipt_reference: String(form.get("receipt_reference") || "").trim() || null };
    if (payload.title.length < 2 || !Number.isFinite(payload.amount) || payload.amount <= 0) {
      return showToast("راجع بند المصروف والمبلغ", "error");
    }
    const originalText = submitButton?.textContent;
    if (submitButton) {
      submitButton.disabled = true;
      submitButton.textContent = "جاري الحفظ...";
    }
    expensesLoadController?.abort();
    expensesRequestSequence += 1;
    try {
      const response = await apiFetch("/shifts/current/expenses", { method: "POST", body: JSON.stringify(payload) });
      if (!response.ok) {
        const error = await response.json().catch(() => ({}));
        throw new Error(error.detail || "تعذر حفظ المصروف");
      }
      const savedExpense = await response.json();
      currentShiftExpenses = currentShiftExpenses.filter((item) => Number(item.id) !== Number(savedExpense.id));
      currentShiftExpenses.unshift(savedExpense);
      if (Number.isFinite(Number(savedExpense.shift_total))) currentShiftExpensesTotal = Number(savedExpense.shift_total);
      expenseForm.reset();
      renderShiftExpenses();
      showToast("تم تسجيل المصروف", "success");
    } catch (error) {
      console.error(error);
      showToast(error.message || "تعذر الاتصال أثناء حفظ المصروف", "error");
    } finally {
      if (submitButton) {
        submitButton.disabled = false;
        submitButton.textContent = originalText;
      }
    }
  });
});

// ===================================================
//  Online Orders (Website Orders)
// ===================================================
function renderOnlineOrdersState() {
  updateOnlineStats();
  renderOnlineOrders();
}

/**
 * Manually fetch all orders from the API (used by Refresh buttons)
 */
async function fetchOnlineOrdersServer(page = 1, silent = false) {
  onlineOrdersCurrentPage = page;
  if (!silent) showGlobalLoader(true);
  try {
    const url = `/orders/?page=${page}&page_size=${ordersPageSize}&source=online`;
    const res = await apiFetch(url);
    if (!res.ok) throw new Error("Failed to fetch online orders");
    const data = await res.json();
    onlineOrdersList = data.orders || [];
    onlineOrdersTotal = data.total || 0;

    if (!silent) {
      const container =
        document.getElementById("online_orders_grid")?.parentElement;
      if (container) container.scrollTop = 0;
    }

    renderOnlineOrders();
  } catch (err) {
    console.error(err);
    if (!silent) showToast("فشل تحميل طلبات الأونلاين", "error");
  } finally {
    if (!silent) showGlobalLoader(false);
  }
}

async function fetchAllOrdersServer(page = 1, silent = false) {
  const requestId = ++allOrdersRequestId;
  allOrdersCurrentPage = page;
  if (!silent) showGlobalLoader(true);
  try {
    let url = `/orders/?page=${page}&page_size=${ordersPageSize}&source=cashier`;
    if (!adminCashierView) {
      const shiftResponse = await apiFetch("/shifts/current/cash", { hideLoader: true });
      if (!shiftResponse.ok) {
        const error = await shiftResponse.json().catch(() => ({}));
        throw new Error(error.detail || "تعذر تحديد الشيفت الحالي");
      }
      const shift = await shiftResponse.json();
      if (!shift.active || !shift.shift_id) throw new Error("لا يوجد شيفت مفتوح لهذا الكاشير");
      url += `&shift_id=${shift.shift_id}`;
    }
    if (allOrdersFilter === "unprinted") {
      url += "&is_printed=false";
    } else if (allOrdersFilter !== "all") {
      url += `&order_type=${encodeURIComponent(allOrdersFilter)}`;
    }
    if (allOrdersPaymentFilter) url += `&payment_method=${encodeURIComponent(allOrdersPaymentFilter)}`;
    if (allOrdersSearchTerm) url += `&search=${encodeURIComponent(allOrdersSearchTerm)}`;
    const res = await apiFetch(url);
    if (!res.ok) throw new Error("Failed to fetch all orders");
    const data = await res.json();
    if (requestId !== allOrdersRequestId) return;
    allOrdersList = data.orders || [];
    allOrdersTotal = data.total || 0;

    if (!silent) {
      const container =
        document.getElementById("all_orders_grid")?.parentElement;
      if (container) container.scrollTop = 0;
    }

    renderAllOrders();
  } catch (err) {
    if (requestId !== allOrdersRequestId) return;
    console.error(err);
    if (!silent) showToast(err.message || "فشل تحميل طلبات الكاشير", "error");
  } finally {
    if (!silent) showGlobalLoader(false);
  }
}

async function fetchAllOrders(skipSync = false) {
  showGlobalLoader(true);
  try {
    // Fetch first page of both and the badge count
    await Promise.all([
      fetchOnlineOrdersServer(1),
      fetchAllOrdersServer(1),
      refreshNewOrdersBadge(),
    ]);

    ordersSnapshotLoaded = true;
    updateOnlineStats();
    renderAllOrders();
    renderRidersTab();

    showToast("تم تحديث البيانات بنجاح", "success");
  } catch (err) {
    console.error("Error refreshing orders:", err);
    showToast("فشل تحديث البيانات", "error");
  } finally {
    showGlobalLoader(false);
  }
}

/**
 * Alias for fetchAllOrders to satisfy the online orders refresh button
 */
async function fetchOnlineOrders() {
  await fetchAllOrders();
}

function updateOnlineStats() {
  const newCount = onlineOrdersList.filter(
    (o) => o.order_status === "new",
  ).length;
  const activeCount = onlineOrdersList.filter(
    (o) => o.order_status === "confirmed",
  ).length;
  const onRoadCount = onlineOrdersList.filter(
    (o) => o.order_status === "out_for_delivery",
  ).length;
  const cancelledCount = onlineOrdersList.filter(
    (o) => o.order_status === "cancelled",
  ).length;

  const values = { onlineNewCount: newCount, onlineActiveCount: activeCount, onlineOnRoadCount: onRoadCount, onlineCancelledCount: cancelledCount };
  Object.entries(values).forEach(([id, value]) => { const el = document.getElementById(id); if (el) el.textContent = value.toLocaleString("ar-EG"); });
}

async function refreshNewOrdersBadge() {
  try {
    // Fetch count of new online orders specifically
    const res = await apiFetch(
      "/orders/?status=new&page=1&page_size=1&source=online",
    );
    if (res.ok) {
      const data = await res.json();
      totalNewOrdersGlobalCount = data.total || 0;
      updateOnlineTabBadge(totalNewOrdersGlobalCount);
    }
  } catch (e) {
    console.error("Error refreshing badge count:", e);
  }
}

// Sound reminder loop: if there are new orders, play sound every 2 minutes
setInterval(
  () => {
    if (totalNewOrdersGlobalCount > 0 && isNotificationSoundEnabled) {
      console.debug(
        "Sound reminder: Still have",
        totalNewOrdersGlobalCount,
        "new orders.",
      );
      playNotificationSound();
    }
  },
  2 * 60 * 1000,
);

function setOnlineOrdersFilter(filter, btn) {
  onlineOrdersFilter = filter;
  const btns = document.querySelectorAll("#online_orders_layout .filter_btn");
  btns.forEach((b) => b.classList.remove("active"));
  if (btn) btn.classList.add("active");
  onlineOrdersCurrentPage = 1;
  fetchOnlineOrdersServer(1);
}

function handleOnlineSearch(term) {
  onlineOrdersSearchTerm = term.trim().toLowerCase();
  onlineOrdersCurrentPage = 1;
  renderOnlineOrders();
}

function renderOnlineOrders() {
  const grid = document.getElementById("online_orders_grid");
  if (!grid) return;

  if (!ordersSnapshotLoaded) {
    grid.innerHTML = `<p style="color:var(--color-primary);text-align:center;grid-column:1/-1;padding:40px;">جاري الاتصال بالتحديثات المباشرة...</p>`;
    return;
  }

  const term = (onlineOrdersSearchTerm || "").toLowerCase();
  const filteredList = onlineOrdersList.filter(o => {
    const matchesStatus = onlineOrdersFilter === "all" ||
      (onlineOrdersFilter === "active" && ["confirmed", "out_for_delivery"].includes(o.order_status)) ||
      o.order_status === onlineOrdersFilter;
    if (!matchesStatus) return false;
    if (!term) return true;
    const oNum = String(o.order_number || o.id || "").toLowerCase();
    const phone = String(o.customer_phone || "").toLowerCase();
    const name = String(o.customer_name || "").toLowerCase();
    return oNum.includes(term) || phone.includes(term) || name.includes(term);
  });

  if (filteredList.length === 0) {
    grid.innerHTML = `<p style="color:var(--color-subtext);text-align:center;grid-column:1/-1;padding:40px;">لا توجد طلبات أون لاين</p>`;
    return;
  }

  grid.innerHTML = "";

  const statusMap = {
    new: { label: "جديد", cls: "badge_new" },
    confirmed: { label: "مؤكد", cls: "badge_ready" },
    out_for_delivery: { label: "خرج للتوصيل", cls: "badge_ready" },
    completed: { label: "مكتمل", cls: "badge_ready" },
    cancelled: { label: "ملغي", cls: "badge_canceled" },
    delivered: { label: "تم التسليم", cls: "badge_ready" },
  };

  window.createOnlineOrderCardElement = function(order) {
    let statusObj = statusMap[order.order_status] || {
      label: order.order_status,
      cls: "",
    };

    let timeStr = "";
    const orderTime = order.created_at || order.order_date;
    if (orderTime) {
      const d = new Date(orderTime);
      if (!isNaN(d)) {
        if (String(orderTime).length > 10) {
          timeStr = d.toLocaleTimeString("ar-EG", {
            hour: "2-digit",
            minute: "2-digit",
          });
        } else {
          timeStr = d.toLocaleDateString("ar-EG");
        }
      } else {
        timeStr = orderTime;
      }
    }

    let updatedTimeStr = "";
    if (order.updated_at && order.created_at && Math.abs(new Date(order.updated_at).getTime() - new Date(order.created_at).getTime()) > 2000) {
        let du = new Date(order.updated_at);
        if (!isNaN(du)) {
            updatedTimeStr = `<span style="font-size:10px; color:#f39c12; margin-top:2px;">عدل في: ${du.toLocaleTimeString("ar-EG", {hour: "2-digit", minute: "2-digit"})} - ${du.toLocaleDateString("ar-EG")}</span>`;
        }
    }

    const card = document.createElement("div");
    card.className = "online_order_card";
    card.id = `online_order_card_${order.id}`;
    card.onclick = () => openOrderDetails(order.id, "online");
    card.innerHTML = `
      <div class="card_header">
        <span class="order_status ${statusObj.cls}">${statusObj.label}</span>
        <div style="display:flex; flex-direction:column; align-items:flex-end;">
          <span class="order_id" style="margin-bottom:2px;">طلب #${escapeOrderText(displayOrderNumber(order.order_number, order.id))}</span>
          <span style="font-size:11px; opacity:0.7;">${timeStr}</span>
          ${updatedTimeStr}
        </div>
      </div>
      <div class="card_details">
        <div class="detail_row">
          <span>${order.customer_phone || "بدون رقم"}</span>
          <svg xmlns="http://www.w3.org/2000/svg" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M22 16.92v3a2 2 0 0 1-2.18 2 19.79 19.79 0 0 1-8.63-3.07 19.5 19.5 0 0 1-6-6 19.79 19.79 0 0 1-3.07-8.67A2 2 0 0 1 4.11 2h3a2 2 0 0 1 2 1.72 12.84 12.84 0 0 0 .7 2.81 2 2 0 0 1-.45 2.11L8.09 9.91a16 16 0 0 0 6 6l1.27-1.27a2 2 0 0 1 2.11-.45 12.84 12.84 0 0 0 2.81.7A2 2 0 0 1 22 16.92z"></path></svg>
        </div>
        <div class="detail_row">
          <span>${order.customer_name || "عميل أونلاين"}</span>
          <svg xmlns="http://www.w3.org/2000/svg" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M20 21v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2"></path><circle cx="12" cy="7" r="4"></circle></svg>
        </div>
        <div class="detail_row">
          <span style="font-size:12px">
            ${
              typeof order.address === "object" && order.address !== null
                ? order.address.address
                : order.customer_address ||
                  order.address ||
                  "لا يوجد عنوان"
            }
          </span>
          <svg xmlns="http://www.w3.org/2000/svg" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 9l9-7 9 7v11a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"></path><polyline points="9 22 9 12 15 12 15 22"></polyline></svg>
        </div>
        ${
          order.customer_notes
            ? `
        <div class="detail_row">
          <span style="font-size:12px">ملاحظات: ${escapeOrderText(order.customer_notes)}</span>
          <svg xmlns="http://www.w3.org/2000/svg" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 10c0 7-9 13-9 13s-9-6-9-13a9 9 0 0 1 18 0z"></path><circle cx="12" cy="10" r="3"></circle></svg>
        </div>`
            : ""
        }
        ${
          order.order_type === "delivery" &&
          (order.delivery_person_id || order.delivery_person_name)
            ? `
        <div class="detail_row" style="color:var(--color-primary); font-weight:bold;">
          <span>المندوب: ${order.delivery_person_name || "..."}</span>
          <svg xmlns="http://www.w3.org/2000/svg" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="var(--color-primary)" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="1" y="3" width="15" height="13" rx="2"/><path d="M16 8h4l3 3v5h-7V8z"/><circle cx="5.5" cy="18.5" r="2.5"/><circle cx="18.5" cy="18.5" r="2.5"/></svg>
        </div>`
            : ""
        }
        ${appliedOfferCardHtml(order)}
        </div>
      </div>
      
      <div style="margin-top:auto; padding-top:12px; border-top:1px solid rgba(255,255,255,0.05); display:flex; flex-wrap:wrap; gap:8px; justify-content:center;">
        ${
          order.order_status === "new"
            ? `
          <button onclick="event.stopPropagation(); updateOnlineStatus(${order.id}, 'confirmed')" style="background:var(--color-primary); color:#000; border:none; padding:6px 12px; border-radius:6px; font-weight:bold; font-size:12px; cursor:pointer;">مؤكد</button>
        `
            : ""
        }
        ${
          order.order_status === "confirmed" || order.order_status === "out_for_delivery"
            ? `
          ${
            order.order_type === "delivery"
              ? `
            ${deliveryOrderAction(order)}
          `
              : `
            <button onclick="event.stopPropagation(); updateOnlineStatus(${order.id}, 'completed')" style="background:#1d5c2b; color:#fff; border:none; padding:6px 12px; border-radius:6px; font-weight:bold; font-size:12px; cursor:pointer;">تم التجهيز</button>
          `
          }
        `
            : ""
        }
        ${
          order.order_status === "new" || order.order_status === "confirmed" || order.order_status === "out_for_delivery"
            ? `
          <button onclick="event.stopPropagation(); updateOnlineStatus(${order.id}, 'cancelled')" style="background:#e40411; color:#fff; border:none; padding:6px 12px; border-radius:6px; font-weight:bold; font-size:12px; cursor:pointer;">إلغاء</button>
          <button onclick="event.stopPropagation(); openEditOrderModal(${order.id}, 'online')" style="background:var(--color-secondary, #2980b9); color:#fff; border:none; padding:6px 12px; border-radius:6px; font-weight:bold; font-size:12px; cursor:pointer;">تعديل</button>
        `
            : ""
        }
        ${
          order.order_status !== "cancelled"
            ? `
          <button onclick="event.stopPropagation(); printOrderFromOnline(${order.id})" style="background:#5c5c5c; color:#fff; border:none; padding:6px 12px; border-radius:6px; font-weight:bold; font-size:12px; cursor:pointer;">طباعة</button>
        `
            : ""
        }
      </div>
    `;
    return card;
  };

  window.updateOrAddOnlineOrderDOM = function(order) {
    const grid = document.getElementById("online_orders_grid");
    if (!grid) return;

    // Check if empty message is present and remove it
    if (grid.innerHTML.includes("لا توجد طلبات أون لاين") || grid.innerHTML.includes("جاري الاتصال")) {
        grid.innerHTML = "";
    }

    const newCard = createOnlineOrderCardElement(order);
    const existingCard = document.getElementById(`online_order_card_${order.id}`);

    if (existingCard) {
      existingCard.replaceWith(newCard);
    } else {
      // Prepend before pagination if exists
      const firstCard = grid.querySelector('.online_order_card');
      if (firstCard) {
        grid.insertBefore(newCard, firstCard);
      } else {
        grid.prepend(newCard);
      }
    }
  };

  filteredList.forEach((order) => {
    grid.appendChild(createOnlineOrderCardElement(order));
  });

  const pagination = renderPagination(
    onlineOrdersTotal,
    onlineOrdersCurrentPage,
    ordersPageSize,
    "changeOnlinePage",
  );
  if (pagination) grid.appendChild(pagination);
}

async function requestOrderCancellation(orderId) {
  try {
    const response = await apiFetch(`/orders/${orderId}/cancellation-request`, { method: "POST" });
    if (!response.ok) {
      const error = await response.json().catch(() => ({}));
      throw new Error(typeof error.detail === "string" ? error.detail : "تعذر إرسال طلب الإلغاء");
    }
    showToast("اترسل طلب الإلغاء للأدمن، والطلب لسه فعال لحد الموافقة", "success");
  } catch (error) {
    showToast(error.message || "تعذر إرسال طلب الإلغاء", "error");
  }
}

async function updateOnlineStatus(orderId, newStatus) {
  const order = onlineOrdersList.find((o) => o.id === orderId);
  let msg = "هل أنت متأكد؟";
  if (newStatus === "confirmed") msg = "تأكيد واستلام الطلب؟";
  else if (newStatus === "completed") msg = "هل تم تجهيز الطلب؟";
  else if (newStatus === "delivered") msg = "هل تم توصيل الطلب؟";
  else if (newStatus === "cancelled") msg = "إلغاء هذا الطلب؟";

  if (newStatus === "cancelled") {
    await requestOrderCancellation(orderId);
    return;
  }
  const confirmed = await showCustomActionConfirm(msg);
  if (!confirmed) return;

  try {
    const digitalPaymentVerified = newStatus === "confirmed" ? await confirmDigitalPaymentForOrder(orderId) : false;
    if (digitalPaymentVerified === null) return;
    const res = await apiFetch(`/orders/${orderId}/status`, {
      method: "PATCH",
      body: JSON.stringify({ order_status: newStatus, digital_payment_verified: digitalPaymentVerified }),
    });

    if (res.ok) {
      // ✅ Update local memory state
      const updateInList = (list) => {
        const idx = list.findIndex((o) => String(o.id) === String(orderId));
        if (idx !== -1) {
          list[idx] = { ...list[idx], order_status: newStatus };
        }
      };
      updateInList(onlineOrdersList);
      if (typeof allOrdersList !== "undefined") updateInList(allOrdersList);

      updateOnlineStats();
      refreshNewOrdersBadge();
      
      const oIdx = onlineOrdersList.findIndex((o) => o.id === orderId);
      if (oIdx !== -1) {
        window.updateOrAddOnlineOrderDOM(onlineOrdersList[oIdx]);
      }
      
      if (typeof allOrdersList !== "undefined") {
        const aIdx = allOrdersList.findIndex((o) => o.id === orderId);
        if (aIdx !== -1) {
          window.updateOrAddAllOrderDOM(allOrdersList[aIdx]);
        }
      }

      showToast("تم تحديث الحالة بنجاح", "success");
    } else {
      showToast("فشل تحديث الحالة", "error");
    }
  } catch (err) {
    console.error(err);
    showToast("خطأ في الاتصال", "error");
  }
}

// ===================================================
//  Toggle Web Orders Availability
// ===================================================
let webOrdersEnabled = true;

async function initWebOrdersToggle() {
  try {
    const res = await apiFetch("/settings/web-orders");
    if (res.ok) {
      const data = await res.json();
      // Robust parsing: handle raw boolean or object with value_bool/value
      webOrdersEnabled =
        typeof data === "boolean"
          ? data
          : data.value_bool === true || data.value === true;
      updateWebOrdersToggleUI();
    }
  } catch (err) {
    console.warn(
      "Failed to fetch web-orders setting, defaulting to enabled",
      err,
    );
    updateWebOrdersToggleUI();
  }
}

async function toggleWebOrders() {
  const btn = document.getElementById("toggle_online_btn");
  if (!btn) return;

  const newValue = !webOrdersEnabled;
  const span = btn.querySelector("span");
  const originalText = span ? span.textContent : "تشغيل الطلبات";

  btn.style.opacity = "0.7";
  btn.style.pointerEvents = "none";
  if (span) span.textContent = "جاري الحفظ...";

  try {
    const res = await apiFetch("/settings/web-orders", {
      method: "PATCH",
      body: JSON.stringify({ value_bool: newValue }),
    });

    if (res.ok) {
      const data = await res.json();
      webOrdersEnabled =
        typeof data === "boolean"
          ? data
          : data.value_bool === true || data.value === true;
      showToast(
        webOrdersEnabled ? "تم تشغيل الطلبات بنجاح" : "تم إيقاف الطلبات بنجاح",
        "success",
      );
    } else {
      throw new Error("Failed to update setting");
    }
  } catch (err) {
    console.error("toggleWebOrders error", err);
    showToast("حدث خطأ أثناء الاتصال بالسيرفر", "error");
  } finally {
    btn.style.opacity = "1";
    btn.style.pointerEvents = "auto";
    if (span) span.textContent = originalText;
    updateWebOrdersToggleUI();
  }
}

function updateWebOrdersToggleUI() {
  const btn = document.getElementById("toggle_online_btn");
  if (!btn) return;

  const span = btn.querySelector("span");

  if (webOrdersEnabled) {
    btn.classList.add("active");
    if (span) span.textContent = "تشغيل الطلبات";
  } else {
    btn.classList.remove("active");
    if (span) span.textContent = "إيقاف الطلبات";
  }
}

// ===================================================
//  Online Orders Notifications
// ===================================================
// ===================================================
//  WebSocket - Real-time updates
// ===================================================

function getCashierLiveSocket() {
  if (!cashierLiveSocket) {
    cashierLiveSocket = window.createCashierLiveSocket({
      path: "/orders/ws/cashier",
      onMessage: (payload) => handleSocketEvent(payload),
      onOpen: (ws) => {
        refreshVisibleShiftExpenses();
        setTimeout(() => {
          if (ws.readyState !== WebSocket.OPEN) return;
          Promise.all([
            fetchOnlineOrdersServer(1, true),
            fetchAllOrdersServer(1, true),
            refreshNewOrdersBadge(),
          ]).then(() => {
            ordersSnapshotLoaded = true;
            updateOnlineStats();
            const onlineLayout = document.getElementById("online_orders_layout");
            const allLayout = document.getElementById("all_orders_layout");
            if (onlineLayout && onlineLayout.style.display !== "none") renderOnlineOrders();
            if (allLayout && allLayout.style.display !== "none") renderAllOrders();
          }).catch((error) => console.warn("Post-reconnect order sync failed:", error));
        }, 700);
      },
      onVisible: () => {
        scheduleOffersRefresh(0);
        refreshVisibleShiftExpenses();
      },
    });
  }
  return cashierLiveSocket;
}

function setupWebSocket() {
  getCashierLiveSocket().connect();
}

function updateConnectionStatus(status) {
  getCashierLiveSocket().updateStatus(status);
}

function refreshVisibleShiftExpenses() {
  if (document.getElementById("tab_expenses")?.classList.contains("active") ||
      document.getElementById("shift_cash_expenses_total")) {
    loadShiftExpenses();
  }
}

function handleSocketEvent(payload) {
  if (
    !payload ||
    payload.type === "HEARTBEAT" ||
    payload.type === "HEARTBEAT_ACK" ||
    payload.type === "heartbeat_ack"
  ) {
    return;
  }

  if (payload.type === "EXPENSE_UPDATED") {
    refreshVisibleShiftExpenses();
    return;
  }

  if (payload.type === "SETTING_UPDATED") {
    if (payload.data?.key === "web_orders_enabled") {
      webOrdersEnabled = payload.data.value_bool === true;
      updateWebOrdersToggleUI();
      showToast(
        webOrdersEnabled
          ? "تم تفعيل الطلبات من الإدارة"
          : "تم إيقاف الطلبات من الإدارة",
        "info",
      );
    }
    return;
  }

  if (payload.type === "OFFER_UPDATED") {
    scheduleOffersRefresh(250);
    return;
  }

  if (normalizeOrderEventName(payload.type || payload.event) === "NEW_ORDER") {
    // A newly committed order may consume the final global offer use.
    scheduleOffersRefresh(450);
  }

  if (payload.type === "SYNC_COMPLETE") {
    console.debug("Desktop master data sync complete, refreshing data safely...");
    // Safe targeted refresh: reload menu and orders without resetting UI state (cart, modals, etc.)
    _safeSyncRefresh();
    return;
  }

  // Customer/Address real-time sync from cloud/other device
  if (
    payload.type === "CUSTOMER_CREATED" ||
    payload.type === "ADDRESS_CREATED"
  ) {
    console.debug("Customer data synced:", payload.type);
    // No UI action needed - customer data will be fetched fresh when next order is placed
    // But if delivery customer form is open with same phone, we could refresh it
    if (
      payload.type === "ADDRESS_CREATED" &&
      deliveryCustomerInfo.phone &&
      payload.data
    ) {
      const eventPhone = payload.data.customer_phone;
      if (eventPhone && eventPhone === deliveryCustomerInfo.phone) {
        // Refresh the customer addresses in memory
        _refreshCustomerAddresses(deliveryCustomerInfo.phone);
      }
    }
    return;
  }

  const { event, data } = payload;
  if (!data || !data.id) return;

  ordersSnapshotLoaded = true;
  const eventName = normalizeOrderEventName(payload.type || event);
  console.debug("Real-time event:", eventName, data.id);

  // 1. Update internal state
  let hasChanged = false;

  // Handle Order Created
  if (eventName === "NEW_ORDER") {
    // Deduplication by Order Number + Date (Essential for Hybrid mode)
    const isDuplicateNumber = (list, newItem) => {
      return list.find(
        (o) =>
          o.id === newItem.id ||
          (o.order_number === newItem.order_number &&
            o.order_date === newItem.order_date),
      );
    };

    if (isOnlineOrder(data)) {
      if (!isDuplicateNumber(onlineOrdersList, data)) {
        onlineOrdersList.unshift(data);
        // Trim to page size to keep pagination consistent
        if (onlineOrdersList.length > ordersPageSize) {
          onlineOrdersList = onlineOrdersList.slice(0, ordersPageSize);
        }
        onlineOrdersTotal++;
        hasChanged = true;
        playNotificationSound();
        showToast(
          "طلب أونلاين جديد! #" + displayOrderNumber(data.order_number, data.id),
          "success",
        );
      }
    }
    // Also track in all orders if loaded
    if (typeof allOrdersList !== "undefined") {
      if (!isDuplicateNumber(allOrdersList, data)) {
        if (!isOnlineOrder(data)) {
          allOrdersList.unshift(data);
          // Trim to page size to keep pagination consistent
          if (allOrdersList.length > ordersPageSize) {
            allOrdersList = allOrdersList.slice(0, ordersPageSize);
          }
          allOrdersTotal++;
          hasChanged = true;
        }
      }
    }
  }
  // Handle Order Updated / Status Changed
  else if (eventName === "ORDER_UPDATED") {
    console.debug(
      "Processing update for order:",
      data.order_number,
      "Status:",
      data.order_status,
    );

    const findIdx = (list) =>
      list.findIndex(
        (o) =>
          String(o.id) === String(data.id) ||
          (o.order_number === data.order_number &&
            o.order_date === data.order_date),
      );

    const oIdx = findIdx(onlineOrdersList);
    if (oIdx !== -1) {
      const localId = onlineOrdersList[oIdx].id;
      // Merge but preserve local ID to avoid 404s on local actions
      onlineOrdersList[oIdx] = {
        ...onlineOrdersList[oIdx],
        ...data,
        id: localId,
      };
      hasChanged = true;
      console.debug("Updated online orders state");
    }

    if (typeof allOrdersList !== "undefined") {
      const aIdx = findIdx(allOrdersList);
      if (aIdx !== -1) {
        const localId = allOrdersList[aIdx].id;
        allOrdersList[aIdx] = { ...allOrdersList[aIdx], ...data, id: localId };
        hasChanged = true;
        console.debug("Updated all orders state");
      }
    }

    if (hasChanged) {
      showToast(
        `تحديث طلب #${displayOrderNumber(data.order_number, data.id)}: ${data.order_status}`,
        "success",
      );
    } else {
      console.warn(
        "Order update received but could not find order in local lists. Triggering full refresh...",
      );
      setTimeout(fetchAllOrders, 500); // Fallback for safety, delayed to allow DB commit
    }
  }

  // Real-time Menu Updates
  if (payload.type === "PRODUCT_UPDATED") {
    apiFetch("/menu/products")
      .then((res) => res.json())
      .then((prods) => {
        products = Array.isArray(prods) ? prods : prods.data || [];
        renderItems();
      });
  } else if (payload.type === "CATEGORY_UPDATED") {
    apiFetch("/menu/categories")
      .then((res) => res.json())
      .then((cats) => {
        categories = Array.isArray(cats) ? cats.filter((c) => c.is_active) : [];
        renderTabs();
        renderItems();
      });
  }

  // 2. Trigger UI Refresh if we are on a relevant tab
  if (hasChanged) {
    const onlineLayout = document.getElementById("online_orders_layout");
    const allLayout = document.getElementById("all_orders_layout");
    const ridersLayout = document.getElementById("riders_layout");

    if (onlineLayout && onlineLayout.style.display !== "none") {
      updateOnlineStats();
      const oIdx = onlineOrdersList.findIndex(o => String(o.id) === String(data.id) || (o.order_number === data.order_number && o.order_date === data.order_date));
      if (oIdx !== -1) {
        window.updateOrAddOnlineOrderDOM(onlineOrdersList[oIdx]);
      } else {
        renderOnlineOrders();
      }
    }
    if (allLayout && allLayout.style.display !== "none") {
      const aIdx = allOrdersList.findIndex(o => String(o.id) === String(data.id) || (o.order_number === data.order_number && o.order_date === data.order_date));
      if (aIdx !== -1) {
        window.updateOrAddAllOrderDOM(allOrdersList[aIdx]);
      } else {
        renderAllOrders();
      }
    }
    if (ridersLayout && ridersLayout.style.display !== "none") {
      renderRidersTab();
    }

    // Update count badge from server
    refreshNewOrdersBadge();
    lastNewOrdersCount = totalNewOrdersGlobalCount; // for legacy sync if any
    
    // Refresh order details modal if it's open for the updated order
    const detailOverlay = document.getElementById("order_detail_overlay");
    if (detailOverlay && detailOverlay.dataset.orderId === String(data.id)) {
      const source = detailOverlay.dataset.source;
      detailOverlay.remove();
      openOrderDetails(data.id, source);
    }
  }
}

function normalizeOrderEventName(eventName) {
  if (eventName === "order.created" || eventName === "ORDER_CREATED")
    return "NEW_ORDER";
  if (eventName === "order.updated" || eventName === "order.status_changed")
    return "ORDER_UPDATED";
  return eventName || "";
}

/**
 * Safe background refresh triggered by SYNC_COMPLETE.
 * Unlike init(), this does NOT reset cart, order type, modals, or any other UI state.
 * It only silently refreshes the underlying data (menu + orders) in the background.
 */
let _safeSyncDebounceTimer = null;
async function _safeSyncRefresh() {
  // Debounce: multiple SYNC_COMPLETE events can arrive in quick succession
  if (_safeSyncDebounceTimer) clearTimeout(_safeSyncDebounceTimer);
  _safeSyncDebounceTimer = setTimeout(async () => {
    try {
      // 1. Refresh menu data (products + categories) silently
      const [catsRes, prodsRes] = await Promise.all([
        apiFetch("/menu/categories"),
        apiFetch("/menu/products"),
      ]);
      if (catsRes.ok) {
        const catsData = await catsRes.json();
        categories = Array.isArray(catsData)
          ? catsData.filter((c) => c.is_active)
          : [];
        renderTabs();
      }
      if (prodsRes.ok) {
        const prodsData = await prodsRes.json();
        products = Array.isArray(prodsData) ? prodsData : prodsData.data || [];
        renderItems();
      }

      // 2. Refresh orders silently (no loader, no toast)
      await Promise.all([
        fetchOnlineOrdersServer(onlineOrdersCurrentPage || 1, true),
        fetchAllOrdersServer(allOrdersCurrentPage || 1, true),
        refreshNewOrdersBadge(),
      ]);

      ordersSnapshotLoaded = true;
      updateOnlineStats();

      // 3. Re-render visible tabs
      const onlineLayout = document.getElementById("online_orders_layout");
      const allLayout = document.getElementById("all_orders_layout");
      const ridersLayout = document.getElementById("riders_layout");
      if (onlineLayout && onlineLayout.style.display !== "none")
        renderOnlineOrders();
      if (allLayout && allLayout.style.display !== "none") renderAllOrders();
      if (ridersLayout && ridersLayout.style.display !== "none")
        renderRidersTab();

      console.debug("Safe sync refresh completed");
    } catch (err) {
      console.warn("Safe sync refresh failed (non-critical):", err);
    }
  }, 500); // 500ms debounce
}

/**
 * Refresh customer addresses in memory when a new address is synced from another device.
 * Only updates if the delivery form is currently showing this customer's data.
 */
async function _refreshCustomerAddresses(phone) {
  if (!phone) return;
  try {
    const res = await apiFetch(
      `/customers/by-phone/${encodeURIComponent(phone)}`,
    );
    if (res.ok) {
      const data = await res.json();
      if (data && Array.isArray(data.addresses) && normalizePhoneDigits(deliveryCustomerInfo.phone) === normalizePhoneDigits(phone)) {
        deliveryCustomerInfo.addresses = data.addresses;
        // If we had a selected address, keep it; otherwise auto-select if only one
        if (data.addresses.length === 1 && !deliveryCustomerInfo.manualAddressMode && !deliveryCustomerInfo.selectedAddressId && !deliveryCustomerInfo.newAddress) {
          deliveryCustomerInfo.selectedAddressId = data.addresses[0].id;
        }
        // Re-render the address field if visible
        const addrField = document.getElementById("dcf_address_field");
        if (addrField && typeof renderAddressFieldHTML === "function") {
          addrField.innerHTML = renderAddressFieldHTML();
        }
        console.debug(
          "✅ Customer addresses refreshed from sync:",
          data.addresses.length,
          "addresses",
        );
      }
    }
  } catch (err) {
    console.warn("Could not refresh customer addresses:", err);
  }
}

function isOnlineOrder(order) {
  const source = String(
    order?.source || order?.order_source || "",
  ).toLowerCase();
  return source === "online" || source === "ordersource.online";
}

function updateOnlineTabBadge(count) {
  const badge = document.getElementById("online_orders_badge");
  if (!badge) return;

  if (count > 0) {
    badge.textContent = count;
    badge.style.display = "flex";
  } else {
    badge.style.display = "none";
  }
}

function playNotificationSound() {
  if (!isNotificationSoundEnabled) return;

  try {
    // صوت تنبيه مميز (Bell)
    const audio = new Audio(
      "https://assets.mixkit.co/active_storage/sfx/2869/2869-preview.mp3",
    );
    audio.play().catch((e) => {
      // المتصفح قد يمنع الـ Autoplay إذا لم يحدث تفاعل
      console.warn(
        "Notification sound blocked by browser. Interaction needed.",
        e,
      );
    });
  } catch (e) {
    console.error("Error playing notification sound:", e);
  }
}

function toggleSound() {
  isNotificationSoundEnabled = !isNotificationSoundEnabled;

  const iconOn = document.getElementById("sound_icon_on");
  const iconOff = document.getElementById("sound_icon_off");
  const btn = document.getElementById("sound_toggle_btn");

  if (isNotificationSoundEnabled) {
    if (iconOn) iconOn.style.display = "block";
    if (iconOff) iconOff.style.display = "none";
    if (btn) {
      btn.style.background = "rgba(61, 158, 107, 0.2)";
      btn.style.borderColor = "var(--color-accent, #3d9e6b)";
      btn.style.color = "var(--color-accent, #3d9e6b)";
    }
    playNotificationSound();
    showToast("تم تفعيل صوت التنبيهات", "success");
  } else {
    if (iconOn) iconOn.style.display = "none";
    if (iconOff) iconOff.style.display = "block";
    if (btn) {
      btn.style.background = "rgba(201, 168, 76, 0.12)";
      btn.style.borderColor = "rgba(201, 168, 76, 0.4)";
      btn.style.color = "var(--color-primary)";
    }
    showToast("تم كتم صوت التنبيهات", "info");
  }
}

async function printOrderFromOnline(orderId) {
  const order = onlineOrdersList.find((o) => o.id === orderId);
  if (!order) return;

  const cartMapped = (order.items || []).map((item) => {
    let prod = products.find((p) => p.id === item.product_id);
    let variantName = "";
    if (prod && prod.variants) {
      let v = prod.variants.find(
        (v) => parseFloat(v.price) === parseFloat(item.unit_price),
      );
      if (v && v.name !== prod.product_name) variantName = v.name + " - ";
    }
    let name = prod
      ? variantName + prod.product_name
      : `صنف #${item.product_id}`;
    return {
      qty: item.quantity,
      item: {
        name: name,
        price: parseFloat(item.unit_price),
      },
    };
  });

  const printData = {
    ...order,
    order_type: order.order_type || order.orderType,
    orderType: order.order_type || order.orderType,
    cart: cartMapped,
    customerAddress: getOrderAddressText(order),
  };
  if (typeof printReceipt === "function") {
    if (await printReceipt(printData)) await markOrderAsPrinted(order.id);
  }
}

async function markOrderAsPrinted(orderId) {
  try {
    const response = await apiFetch(`/orders/${orderId}/mark-printed`, { method: "POST" });
    if (!response.ok) throw new Error("Could not mark order as printed");
    const order = allOrdersList.find((o) => o.id === orderId);
    if (order) {
      order.is_printed = true;
      if (allOrdersFilter === "unprinted") {
        renderAllOrders();
      } else if (typeof window.updateOrAddAllOrderDOM === "function") {
        window.updateOrAddAllOrderDOM(order);
      }
    }
    const onlineOrder = onlineOrdersList.find((o) => o.id === orderId);
    if (onlineOrder) {
      onlineOrder.is_printed = true;
    }
    return true;
  } catch (err) {
    console.warn("Could not mark order as printed on server:", err);
    showToast("تم إرسال الفاتورة للطباعة، لكن تعذر تحديث حالة الطباعة", "error");
    return false;
  }
}

// ===================================================
//  All Orders
// ===================================================
let allOrdersList = [];
let allOrdersFilter = "all";
let allOrdersSearchTerm = "";
let allOrdersPaymentFilter = "";
let allOrdersSearchTimer = null;
let allOrdersRequestId = 0;
let allOrdersCurrentPage = 1;
let allOrdersTotal = 0;

function setAllOrdersFilter(filter, btn) {
  allOrdersFilter = filter;
  const btns = document.querySelectorAll("#all_orders_filters .filter_btn");
  btns.forEach((b) => b.classList.remove("active"));
  if (btn) btn.classList.add("active");
  allOrdersCurrentPage = 1;
  fetchAllOrdersServer(1);
}

function handleAllOrdersSearch(term) {
  allOrdersSearchTerm = term.trim().toLowerCase();
  allOrdersCurrentPage = 1;
  clearTimeout(allOrdersSearchTimer);
  allOrdersSearchTimer = setTimeout(() => fetchAllOrdersServer(1), 250);
}

function setAllOrdersPaymentFilter(method) {
  allOrdersPaymentFilter = method;
  allOrdersCurrentPage = 1;
  fetchAllOrdersServer(1);
}

function renderAllOrders() {
  const grid = document.getElementById("all_orders_grid");
  if (!grid) return;

  if (!ordersSnapshotLoaded) {
    grid.innerHTML = `<p style="color:var(--color-primary);text-align:center;grid-column:1/-1;padding:40px;">جاري الاتصال بالتحديثات المباشرة...</p>`;
    return;
  }

  const filteredList = allOrdersList;

  const completedOrders = allOrdersList.filter((order) => ["completed", "delivered"].includes(order.order_status));
  const kpis = {
    allOrdersTotalKpi: allOrdersTotal.toLocaleString("ar-EG"),
    allOrdersDeliveryKpi: allOrdersList.filter((order) => order.order_type === "delivery").length.toLocaleString("ar-EG"),
    allOrdersCompletedKpi: completedOrders.length.toLocaleString("ar-EG"),
  };
  Object.entries(kpis).forEach(([id, value]) => { const el = document.getElementById(id); if (el) el.textContent = value; });
  const resultCount = document.getElementById("allOrdersResultCount");
  if (resultCount) resultCount.textContent = `${allOrdersTotal.toLocaleString("ar-EG")} طلب`;

  if (filteredList.length === 0) {
    grid.innerHTML = `<p style="color:var(--color-subtext);text-align:center;grid-column:1/-1;padding:40px;">لا توجد طلبات</p>`;
    return;
  }

  grid.innerHTML = "";

  const statusMap = {
    new: { label: "جديد", cls: "badge_new" },
    completed: { label: "مكتمل", cls: "badge_ready" },
    cancelled: { label: "ملغي", cls: "badge_canceled" },
    confirmed: { label: "مؤكد", cls: "badge_ready" },
    out_for_delivery: { label: "خرج للتوصيل", cls: "badge_ready" },
    delivered: { label: "تم التسليم", cls: "badge_ready" },
  };

  window.createAllOrderCardElement = function(order) {
    const typeLabel =
      order.order_type === "delivery"
        ? "دليفري"
        : order.order_type === "takeaway"
          ? "تيك أواي"
          : order.order_type === "phone_reservation"
            ? "حجز تلفون"
            : "صالة";

    let statusObj = statusMap[order.order_status] || {
      label: order.order_status,
      cls: "",
    };
    let badgeHtml = `<span class="order_status ${statusObj.cls}">${statusObj.label}</span>`;

    let timeStr = "---";
    const backendTime = order.created_at || order.order_date;
    if (backendTime) {
      let d = new Date(backendTime);
      if (!isNaN(d)) {
        const timePart = d.toLocaleTimeString("ar-EG", {
          hour: "2-digit",
          minute: "2-digit",
        });
        const datePart = d.toLocaleDateString("ar-EG");
        timeStr =
          String(backendTime).length > 10
            ? `${timePart} - ${datePart}`
            : datePart;
      } else {
        timeStr = backendTime;
      }
    }

    let actionsHtml = "";

    if (order.order_status === "confirmed" || order.order_status === "out_for_delivery") {
      const isDelivery = order.order_type === "delivery";
      const completeAction = isDelivery ? deliveryOrderAction(order) :
        `<button onclick="event.stopPropagation(); changeOrderStatus(${order.id}, 'completed')" style="background:#1d5c2b; color:#fff; border:none; padding:5px 12px; border-radius:6px; cursor:pointer;">مكتمل</button>`;

      actionsHtml = `
          <button onclick="event.stopPropagation(); printOrderFromList(${order.id})" style="background:#5c5c5c; color:#fff; border:none; padding:5px 12px; border-radius:6px; font-family:Cairo,sans-serif; font-size:11px; font-weight:700; cursor:pointer; margin-left:6px;">طباعة</button>
          ${completeAction}
          <button onclick="event.stopPropagation(); changeOrderStatus(${order.id}, 'cancelled')" style="background:#e40411; color:#fff; border:none; padding:5px 12px; border-radius:6px; font-family:Cairo,sans-serif; font-size:11px; font-weight:700; cursor:pointer; margin-left:6px;">إلغاء</button>
          <button onclick="event.stopPropagation(); openEditOrderModal(${order.id}, 'all')" style="background:var(--color-secondary, #2980b9); color:#fff; border:none; padding:5px 12px; border-radius:6px; font-family:Cairo,sans-serif; font-size:11px; font-weight:700; cursor:pointer;"> تعديل</button>
        `;
    } else if (order.order_status === "new") {
      actionsHtml = `
          <button onclick="event.stopPropagation(); printOrderFromList(${order.id})" style="background:#5c5c5c; color:#fff; border:none; padding:5px 12px; border-radius:6px; font-family:Cairo,sans-serif; font-size:11px; font-weight:700; cursor:pointer; margin-left:6px;">طباعة</button>
          <button onclick="event.stopPropagation(); changeOrderStatus(${order.id}, 'confirmed')" style="background:var(--color-primary); color:#000; border:none; padding:5px 12px; border-radius:6px; font-family:Cairo,sans-serif; font-size:11px; font-weight:700; cursor:pointer; margin-left:6px;">مؤكد</button>
          <button onclick="event.stopPropagation(); openEditOrderModal(${order.id}, 'all')" style="background:var(--color-secondary, #2980b9); color:#fff; border:none; padding:5px 12px; border-radius:6px; font-family:Cairo,sans-serif; font-size:11px; font-weight:700; cursor:pointer;"> تعديل</button>
        `;
    } else if (order.order_status !== "cancelled") {
      actionsHtml = `
          <button onclick="event.stopPropagation(); printOrderFromList(${order.id})" style="background:#5c5c5c; color:#fff; border:none; padding:5px 12px; border-radius:6px; font-family:Cairo,sans-serif; font-size:11px; font-weight:700; cursor:pointer;">طباعة</button>
        `;
    }

    const totalAmount = parseFloat(order.total_amount || 0).toFixed(2);

    let itemsHtml = "";
    if (order.items && order.items.length > 0) {
      let itemsList = order.items
        .map((item) => {
          let prod = products.find((p) => p.id === item.product_id);
          let variantName = "";
          if (prod && prod.variants) {
            let v = prod.variants.find(
              (v) => parseFloat(v.price) === parseFloat(item.unit_price),
            );
            if (v && v.name !== prod.product_name) variantName = v.name + " - ";
          }
          let name = prod
            ? variantName + prod.product_name
            : ` صنف #${item.product_id}`;
          return `
            <div style="display:flex; justify-content:space-between; margin-bottom:2px; font-size:11px;">
              <span style="color:var(--color-text);">- ${name}</span>
              <span style="color:var(--color-subtext);">${item.quantity}x (${parseFloat(item.unit_price).toFixed(2)} ج.م)</span>
            </div>
          `;
        })
        .join("");

      itemsHtml = `
          <div style="background:rgba(0,0,0,0.15); padding:6px; border-radius:6px; margin-top:6px;">
            ${itemsList}
          </div>
        `;
    }

    let updatedTimeStr = "";
    if (order.updated_at && order.created_at && Math.abs(new Date(order.updated_at).getTime() - new Date(order.created_at).getTime()) > 2000) {
        let du = new Date(order.updated_at);
        if (!isNaN(du)) {
            updatedTimeStr = `<span style="display:block; color:#f39c12; font-size:10px; margin-top:2px;">عدل في: ${du.toLocaleTimeString("ar-EG", {hour: "2-digit", minute: "2-digit"})} - ${du.toLocaleDateString("ar-EG")}</span>`;
        }
    }

    const card = document.createElement("div");
    card.className = "online_order_card";
    card.id = `all_order_card_${order.id}`;
    card.onclick = () => openOrderDetails(order.id, "all");
    card.style.cssText =
      "padding:12px; gap:8px; min-height:0; display:flex; flex-direction:column;";
    card.innerHTML = `
        <div style="display:flex; justify-content:space-between; align-items:flex-start;">
          <div style="display:flex; align-items:center; gap:8px;">
            ${badgeHtml}
            ${!order.is_printed ? `<span style="font-size:10px; padding:2px 6px; background:rgba(228,4,17,0.15); color:#ff6b6b; border:1px solid rgba(228,4,17,0.3); border-radius:4px; font-weight:bold;">غير مطبوع</span>` : ""}
            <span style="font-size:14px; font-weight:800; color:var(--color-primary);">#${escapeOrderText(displayOrderNumber(order.order_number, order.id))}</span>
            <span style="font-size:11px; padding:2px 6px; background:rgba(255,255,255,0.05); border-radius:4px; color:var(--color-subtext);">${typeLabel}</span>
          </div>
          <div style="display:flex; flex-direction:column; align-items:flex-end;">
            <span style="font-size:11px; color:var(--color-subtext);">${timeStr}</span>
            ${updatedTimeStr}
          </div>
        </div>
        <div style="display:flex; justify-content:space-between; align-items:center; border-top:1px dashed rgba(201,168,76,0.3); padding-top:8px; margin-top:2px;">
          <span style="font-size:15px; font-weight:800; color:var(--color-primary);">${totalAmount} ج.م</span>
          <div style="display:flex; flex-direction:column; align-items:flex-end; gap:2px;">
            ${order.customer_phone ? `<span style="font-size:12px; color:var(--color-text);">${order.customer_phone}</span>` : ""}
            ${order.order_type === "delivery" && order.delivery_person_name ? `<span style="font-size:11px; color:var(--color-primary); font-weight:bold;">المندوب: ${order.delivery_person_name}</span>` : ""}
            <span style="font-size:11px; color:var(--color-subtext); text-align:right; max-width:200px;">
              ${
                typeof order.address === "object" && order.address !== null
                  ? order.address.address
                  : order.customer_address ||
                    order.address ||
                    "---"
              }
            </span>
          </div>
        </div>
        ${itemsHtml}
        ${appliedOfferCardHtml(order)}
        ${
          actionsHtml
            ? `
          <div style="margin-top:auto; padding-top:8px; display:flex; justify-content:flex-end; border-top:1px solid rgba(255,255,255,0.05)">
            ${actionsHtml}
          </div>
        `
            : ""
        }
      `;
    return card;
  };

  window.updateOrAddAllOrderDOM = function(order) {
    const grid = document.getElementById("all_orders_grid");
    if (!grid) return;

    if (grid.innerHTML.includes("لا توجد طلبات") || grid.innerHTML.includes("جاري الاتصال")) {
        grid.innerHTML = "";
    }

    const newCard = createAllOrderCardElement(order);
    const existingCard = document.getElementById(`all_order_card_${order.id}`);

    if (existingCard) {
      existingCard.replaceWith(newCard);
    } else {
      // Prepend before pagination if exists
      const firstCard = grid.querySelector('.online_order_card'); // note: both use online_order_card class
      if (firstCard) {
        grid.insertBefore(newCard, firstCard);
      } else {
        grid.prepend(newCard);
      }
    }
  };

  filteredList.forEach((order) => {
    grid.appendChild(createAllOrderCardElement(order));
  });

  const pagination = renderPagination(
    allOrdersTotal,
    allOrdersCurrentPage,
    ordersPageSize,
    "changeAllOrdersPage",
  );
  if (pagination) grid.appendChild(pagination);
}

function renderPagination(totalItems, currentPage, pageSize, onPageChangeName) {
  const totalPages = Math.max(1, Math.ceil(totalItems / pageSize));

  const container = document.createElement("div");
  container.className = "pagination-container";
  container.style.cssText =
    "grid-column:1/-1; display:flex; justify-content:center; align-items:center; margin-top:20px; padding:10px; gap:8px;";

  const btnPrev = document.createElement("button");
  btnPrev.textContent = "السابق";
  btnPrev.disabled = currentPage === 1;
  btnPrev.style.cssText = `padding:6px 12px; border-radius:8px; border:1px solid rgba(255,255,255,0.1); background:rgba(255,255,255,0.05); color:white; cursor:${currentPage === 1 ? "default" : "pointer"}; opacity:${currentPage === 1 ? "0.3" : "1"}; font-family:Cairo,sans-serif; font-size:12px;`;
  btnPrev.onclick = (e) => {
    e.stopPropagation();
    window[onPageChangeName](currentPage - 1);
  };
  container.appendChild(btnPrev);

  // Show page numbers
  let startPage = Math.max(1, currentPage - 2);
  let endPage = Math.min(totalPages, startPage + 4);
  if (endPage - startPage < 4) startPage = Math.max(1, endPage - 4);

  for (let i = startPage; i <= endPage; i++) {
    const pBtn = document.createElement("button");
    pBtn.textContent = i;
    const isActive = i === currentPage;
    pBtn.style.cssText = `min-width:32px; height:32px; border-radius:6px; border:none; background:${isActive ? "var(--color-primary)" : "rgba(255,255,255,0.08)"}; color:${isActive ? "#000" : "#fff"}; cursor:pointer; font-weight:bold; font-family:Cairo,sans-serif; font-size:12px;`;
    pBtn.onclick = (e) => {
      e.stopPropagation();
      window[onPageChangeName](i);
    };
    container.appendChild(pBtn);
  }

  const btnNext = document.createElement("button");
  btnNext.textContent = "التالي";
  btnNext.disabled = currentPage === totalPages;
  btnNext.style.cssText = `padding:6px 12px; border-radius:8px; border:1px solid rgba(255,255,255,0.1); background:rgba(255,255,255,0.05); color:white; cursor:${currentPage === totalPages ? "default" : "pointer"}; opacity:${currentPage === totalPages ? "0.3" : "1"}; font-family:Cairo,sans-serif; font-size:12px;`;
  btnNext.onclick = (e) => {
    e.stopPropagation();
    window[onPageChangeName](currentPage + 1);
  };
  container.appendChild(btnNext);

  return container;
}

function changeOnlinePage(newPage) {
  fetchOnlineOrdersServer(newPage);
}

function changeAllOrdersPage(newPage) {
  fetchAllOrdersServer(newPage);
}

// Expose to window for the onclick strings if any
window.changeOnlinePage = changeOnlinePage;
window.changeAllOrdersPage = changeAllOrdersPage;

async function printOrderFromList(orderId) {
  const order = allOrdersList.find((o) => o.id === orderId);
  if (!order) {
    showToast("لا يمكن العثور على الطلب", "error");
    return;
  }

  const cartMapped = (order.items || []).map((item) => {
    let prod = products.find((p) => p.id === item.product_id);
    let variantName = "";
    if (prod && prod.variants) {
      let v = prod.variants.find(
        (v) => parseFloat(v.price) === parseFloat(item.unit_price),
      );
      if (v && v.name !== prod.product_name) variantName = v.name + " - ";
    }
    let name = prod
      ? variantName + prod.product_name
      : ` صنف #${item.product_id}`;
    return {
      qty: item.quantity,
      item: {
        name: name,
        price: parseFloat(item.unit_price),
      },
    };
  });

  // نمرر كائن الطلب بالكامل لضمان استخدام بيانات السيرفر (order_number, created_at, creator_name)
  const printData = {
    ...order,
    order_type: order.order_type || order.orderType,
    orderType: order.order_type || order.orderType,
    cart: cartMapped,
    customerAddress: getOrderAddressText(order),
  };

  if (typeof printReceipt === "function") {
    if (await printReceipt(printData)) {
      await markOrderAsPrinted(order.id);
      showToast("تم إرسال الفاتورة للطباعة", "success");
    }
  } else {
    console.error("Function printReceipt not found.");
    showToast("خطأ: دالة الطباعة غير موجودة", "error");
  }
}

function deliveryOrderAction(order) {
  const style = "background:#1d5c2b;color:#fff;border:none;padding:5px 12px;border-radius:6px;cursor:pointer";
  const connectedDelivery = order.delivery_app_enabled === true;
  if (order.order_status === "out_for_delivery") {
    return connectedDelivery && order.delivery_ready_at ? '<span>مع الكابتن</span>' :
      `<button onclick="event.stopPropagation(); changeOrderStatus(${order.id}, 'delivered')" style="${style}">تم التوصيل</button>`;
  }
  if (!order.delivery_person_id) return "<span>في انتظار إسناد كابتن</span>";
  if (!connectedDelivery) {
    return `<button onclick="event.stopPropagation(); changeOrderStatus(${order.id}, 'out_for_delivery')" style="${style}">خرج للتوصيل</button>`;
  }
  if (order.delivery_ready_at) return "<span>جاهز للاستلام</span>";
  return `<button onclick="event.stopPropagation(); changeOrderStatus(${order.id}, 'ready-for-pickup')" style="${style}">جاهز للاستلام</button>`;
}

function refreshDetailPickupAction(orderId) {
  const overlay = document.getElementById("order_detail_overlay");
  if (overlay?.dataset.orderId !== String(orderId)) return;
  const target = overlay.querySelector("#od_pickup_action");
  if (!target) return;
  const list = overlay.dataset.source === "online" ? onlineOrdersList : allOrdersList;
  const order = list.find(item => String(item.id) === String(orderId));
  target.innerHTML = order?.order_type === "delivery" &&
    ["confirmed", "out_for_delivery"].includes(order.order_status) ? deliveryOrderAction(order) : "";
}

async function changeOrderStatus(orderId, status) {
  const statusLabels = {
    completed: "مكتمل",
    delivered: "تم التسليم",
    cancelled: "ملغي",
    confirmed: "مؤكد",
    out_for_delivery: "خرج للتوصيل",
    "ready-for-pickup": "جاهز للاستلام",
  };
  if (status === "cancelled") {
    await requestOrderCancellation(orderId);
    return;
  }
  const markingReady = status === "ready-for-pickup";
  const confirmed = markingReady || await showCustomActionConfirm(
    `هل أنت متأكد من تغيير حالة الطلب إلى ${statusLabels[status] || status}؟`,
  );
  if (!confirmed) return;

  try {
    const digitalPaymentVerified = status === "confirmed" ? await confirmDigitalPaymentForOrder(orderId) : false;
    if (digitalPaymentVerified === null) return;
    const res = markingReady
      ? await apiFetch(`/orders/${orderId}/ready-for-pickup`, { method: "POST" })
      : await apiFetch(`/orders/${orderId}/status`, {
      method: "PATCH",
      body: JSON.stringify({
        order_status: status,
        digital_payment_verified: digitalPaymentVerified,
      }),
    });

    if (res.ok) {
      const changes = markingReady
        ? { delivery_ready_at: (await res.json()).delivery_ready_at }
        : { order_status: status };
      // Update in-memory lists immediately
      const updateInList = (list) => {
        const idx = list.findIndex((o) => String(o.id) === String(orderId));
        if (idx !== -1) {
          list[idx] = { ...list[idx], ...changes };
        }
      };
      updateInList(allOrdersList);
      if (typeof onlineOrdersList !== "undefined")
        updateInList(onlineOrdersList);

      refreshDetailPickupAction(orderId);
      showToast(markingReady ? "تم تسجيل جاهزية الطلب للاستلام" : "تم تحديث حالة الطلب", "success");
      const oIdx = typeof onlineOrdersList !== "undefined" ? onlineOrdersList.findIndex((o) => String(o.id) === String(orderId)) : -1;
      if (oIdx !== -1) {
        window.updateOrAddOnlineOrderDOM(onlineOrdersList[oIdx]);
      }

      const aIdx = allOrdersList.findIndex((o) => String(o.id) === String(orderId));
      if (aIdx !== -1) {
        window.updateOrAddAllOrderDOM(allOrdersList[aIdx]);
      }
      updateOnlineStats();
      refreshNewOrdersBadge();
    } else {
      const err = await res.json().catch(() => ({}));
      console.error("Change status error details:", err);
      let errMsg = "خطأ غير معروف";
      if (typeof err.detail === "string") {
        errMsg = err.detail;
      } else if (Array.isArray(err.detail)) {
        errMsg = err.detail.map((e) => e.msg).join(", ");
      }
      showToast("فشل تحديث الحالة", "error");
      showErrorModal("الخادم رفض العملية بسبب:<br><br>" + errMsg);
    }
  } catch (e) {
    console.error(e);
    showToast("خطأ في الاتصال بالخادم", "error");
  }
}

// Custom Error Modal to avoid native alert()
function showErrorModal(message) {
  const overlay = document.createElement("div");
  overlay.style.position = "fixed";
  overlay.style.inset = "0";
  overlay.style.background = "rgba(0,0,0,0.8)";
  overlay.style.backdropFilter = "blur(5px)";
  overlay.style.display = "flex";
  overlay.style.alignItems = "center";
  overlay.style.justifyContent = "center";
  overlay.style.zIndex = "9999";
  overlay.innerHTML = `
    <div style="background:var(--color-primary-light, #1a1500); border:1px solid #e40411; border-radius:12px; padding:24px; min-width:300px; max-width:90%; text-align:center; box-shadow:0 10px 30px rgba(228,4,17,0.2);">
      <svg style="width:48px;height:48px;color:#e40411;margin-bottom:16px;" xmlns="http://www.w3.org/2000/svg" fill="none" viewBox="0 0 24 24" stroke="currentColor">
        <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M12 9v2m0 4h.01m-6.938 4h13.856c1.54 0 2.502-1.667 1.732-3L13.732 4c-.77-1.333-2.694-1.333-3.464 0L3.34 16c-.77 1.333.192 3 1.732 3z" />
      </svg>
      <h3 style="color:#e40411; margin-bottom:12px; font-weight:bold; font-family:'Cairo',sans-serif;">تنبيه</h3>
      <p style="color:var(--color-text, #fff); font-size:14px; line-height:1.8; margin-bottom:24px; font-family:'Cairo',sans-serif; white-space:normal; overflow-wrap:anywhere; word-break:break-word;">${message}</p>
      <button style="background:#e40411; color:#fff; border:none; padding:8px 32px; border-radius:6px; font-weight:bold; font-family:'Cairo',sans-serif; cursor:pointer; font-size:14px;" onclick="this.parentElement.parentElement.remove()">حسناً</button>
    </div>
  `;
  document.body.appendChild(overlay);
}

// Custom Confirm Modal to avoid native confirm()
function showCustomActionConfirm(message) {
  return new Promise((resolve) => {
    const overlay = document.createElement("div");
    overlay.style.position = "fixed";
    overlay.style.inset = "0";
    overlay.style.background = "rgba(0,0,0,0.8)";
    overlay.style.backdropFilter = "blur(5px)";
    overlay.style.display = "flex";
    overlay.style.alignItems = "center";
    overlay.style.justifyContent = "center";
    overlay.style.zIndex = "20000";
    overlay.innerHTML = `
      <div style="background:var(--color-primary-light, #1a1500); border:1px solid var(--color-primary, #c9a84c); border-radius:12px; padding:24px; min-width:300px; max-width:90%; text-align:center; box-shadow:0 10px 30px rgba(201,168,76,0.15);">
        <svg style="width:48px;height:48px;color:var(--color-primary, #c9a84c);margin-bottom:16px;" xmlns="http://www.w3.org/2000/svg" fill="none" viewBox="0 0 24 24" stroke="currentColor">
          <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M8.228 9c.549-1.165 2.03-2 3.772-2 2.21 0 4 1.343 4 3 0 1.4-1.278 2.575-3.006 2.907-.542.104-.994.54-.994 1.093m0 3h.01M21 12a9 9 0 11-18 0 9 9 0 0118 0z" />
        </svg>
        <h3 style="color:var(--color-primary, #c9a84c); margin-bottom:12px; font-weight:bold; font-family:'Cairo',sans-serif;">تأكيد الإجراء</h3>
        <p style="color:var(--color-text, #fff); font-size:14px; margin-bottom:24px; font-family:'Cairo',sans-serif;">${message}</p>
        <div style="display:flex; justify-content:center; gap:12px;">
          <button id="btn_confirm_yes" style="background:var(--color-primary, #c9a84c); color:#000; border:none; padding:8px 24px; border-radius:6px; font-weight:bold; font-family:'Cairo',sans-serif; cursor:pointer; font-size:14px;">تأكيد</button>
          <button id="btn_confirm_no" style="background:transparent; border:1px solid rgba(255,255,255,0.2); color:#fff; padding:8px 24px; border-radius:6px; font-family:'Cairo',sans-serif; cursor:pointer; font-size:14px;">إلغاء</button>
        </div>
      </div>
    `;
    document.body.appendChild(overlay);

    overlay.querySelector("#btn_confirm_yes").addEventListener("click", () => {
      overlay.remove();
      resolve(true);
    });

    overlay.querySelector("#btn_confirm_no").addEventListener("click", () => {
      overlay.remove();
      resolve(false);
    });
  });
}

// ===================================================
//  Logout
// ===================================================
async function logout(leaveShiftOpen = false) {
  const token = localStorage.getItem("token");
  const headers = token ? { Authorization: "Bearer " + token } : {};

  try {
    const response = await fetch(`${API_BASE}/auth/logout${leaveShiftOpen ? "?close_shift=false" : ""}`, {
      method: "POST",
      headers: {
        ...headers,
        "Content-Type": "application/json",
      },
    });
    // Another device may already have revoked this token. The local session is
    // already unusable, so clear it here instead of trapping the cashier.
    if (response.status === 401) {
      localStorage.removeItem("token");
      localStorage.removeItem("token_type");
      localStorage.removeItem("user_id");
      localStorage.removeItem("username");
      localStorage.removeItem("role");
      localStorage.removeItem("user");
      window.location.replace("../index.html");
      return;
    }
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
  } catch (err) {
    console.warn("Logout API error:", err);
    if (String(err.message).includes("400")) {
      const leaveOpen = await showCustomActionConfirm("لم تُسجّل تسوية الشيفت. هل تريد الخروج وترك الشيفت مفتوحًا لتكمله لاحقًا؟");
      if (leaveOpen) return logout(true);
    } else {
      showToast("تعذر تسجيل الخروج. تأكد من الاتصال وحاول مرة أخرى", "error");
    }
    return;
  }

  localStorage.removeItem("token");
  localStorage.removeItem("token_type");
  localStorage.removeItem("user_id");
  localStorage.removeItem("username");
  localStorage.removeItem("role");
  localStorage.removeItem("user");
  window.location.replace("../index.html");
}

// ===================================================
//  Order Details Modal
// ===================================================
function openOrderDetails(orderId, source) {
  const list = source === "online" ? onlineOrdersList : allOrdersList;
  const order = list.find((o) => o.id === orderId);
  if (!order) return;

  const typeLabels = {
    delivery: "دليفري",
    takeaway: "تيك أواي",
    phone_reservation: "حجز تلفون",
    dine_in: "صالة",
    hall: "صالة",
  };
  const paymentMethodLabels = {
    cash: "نقدي",
    instapay: "InstaPay",
    wallet: "محفظة",
  };

  const statusMap = {
    new: { label: "جديد", cls: "badge_new" },
    completed: { label: "مكتمل", cls: "badge_ready" },
    cancelled: { label: "ملغي", cls: "badge_canceled" },
    confirmed: { label: "مؤكد", cls: "badge_ready" },
    out_for_delivery: { label: "خرج للتوصيل", cls: "badge_ready" },
    delivered: { label: "تم التسليم", cls: "badge_ready" },
  };
  const statusObj = statusMap[order.order_status] || {
    label: order.order_status,
    cls: "",
  };

  const overlay = document.createElement("div");
  overlay.id = "order_detail_overlay";
  overlay.dataset.orderId = orderId;
  overlay.dataset.source = source;
  overlay.style.position = "fixed";
  overlay.style.inset = "0";
  overlay.style.background = "rgba(0,0,0,0.85)";
  overlay.style.backdropFilter = "blur(10px)";
  overlay.style.display = "flex";
  overlay.style.alignItems = "center";
  overlay.style.justifyContent = "center";
  overlay.style.zIndex = "10000";

  let itemsHtml = (order.items || [])
    .map((item) => {
      let prod = products.find((p) => p.id === item.product_id);
      let variantName = "";
      if (prod && prod.variants) {
        let v = prod.variants.find(
          (v) => parseFloat(v.price) === parseFloat(item.unit_price),
        );
        if (v && v.name !== prod.product_name) variantName = v.name + " - ";
      }
      let name = prod
        ? variantName + prod.product_name
        : ` صنف #${item.product_id}`;
      let subtotal = (
        parseFloat(item.unit_price) * parseInt(item.quantity)
      ).toFixed(2);
      return `
      <tr>
        <td>${name}</td>
        <td>${item.quantity}</td>
        <td>${parseFloat(item.unit_price).toFixed(2)}</td>
        <td>${subtotal} ج.م</td>
      </tr>
    `;
    })
    .join("");

  const deliveryFee = parseFloat(order.delivery_fee || 0);
  const itemsTotal = parseFloat(order.subtotal || order.total_amount || 0);
  const loyaltyDiscount = Number(order.loyalty_discount_amount || 0);
  const otherDiscount = Math.max(0, Number(order.discount_amount || 0) - loyaltyDiscount);

  // Compute modification date display
  let modificationHtml = "";
  if (order.updated_at && order.created_at) {
    const createdMs = new Date(order.created_at).getTime();
    const updatedMs = new Date(order.updated_at).getTime();
    if (Math.abs(updatedMs - createdMs) > 2000) {
      modificationHtml = `<div style="color:#f39c12;">
        <span style="opacity:0.8;">آخر تعديل:</span>
        <span style="font-weight:700; margin-right:4px;">${new Date(order.updated_at).toLocaleString("ar-EG")}</span>
      </div>`;
    }
  }
  const createdAtStr = order.created_at ? new Date(order.created_at).toLocaleString("ar-EG") : "---";

  // قسم تخصيص الدليفري — يظهر فقط لطلبات الأونلاين نوع delivery
  const isOnlineDelivery =
    source === "online" &&
    order.order_type === "delivery" &&
    order.order_status !== "cancelled";
  const deliveryAssignSection = isOnlineDelivery
    ? `
    <div id="od_delivery_section" style="
      margin:20px 0 4px; background:rgba(201,168,76,0.06);
      border:1px solid rgba(201,168,76,0.25); border-radius:12px; padding:16px;
    ">
      <div style="display:flex; align-items:center; gap:8px; margin-bottom:12px;">
        <svg width="16" height="16" fill="none" stroke="var(--color-primary)" stroke-width="2" viewBox="0 0 24 24">
          <rect x="1" y="3" width="15" height="13" rx="2"/><path d="M16 8h4l3 3v5h-7V8z"/><circle cx="5.5" cy="18.5" r="2.5"/><circle cx="18.5" cy="18.5" r="2.5"/>
        </svg>
        <span style="color:var(--color-primary); font-size:14px; font-weight:700;">تخصيص الدليفري ورسوم التوصيل</span>
      </div>
      <div id="od_delivery_body">
        <p style="color:var(--color-subtext);font-size:13px;text-align:center;">جاري تحميل المناديب...</p>
      </div>
    </div>
  `
    : "";

  overlay.innerHTML = `
    <div class="order_detail_modal" style="background:var(--color-bg); border:1px solid var(--color-primary); border-radius:16px; width:680px; max-width:95vw; max-height:92vh; display:flex; flex-direction:column; box-shadow:0 20px 60px rgba(0,0,0,0.5); position:relative; overflow:hidden;">
      <button class="order_detail_close" onclick="document.getElementById('order_detail_overlay').remove()" style="position:absolute; left:20px; top:20px; background:none; border:none; color:var(--color-subtext); font-size:24px; cursor:pointer; z-index:10;">&times;</button>
      
      <div class="order_detail_scroll" style="padding:32px; overflow-y:auto; scrollbar-gutter:stable;">
        <div class="order_detail_heading" style="text-align:center; margin-bottom:24px; border-bottom:1px solid rgba(201,168,76,0.2); padding-bottom:16px;">
          <h2 style="color:var(--color-primary); margin-bottom:8px;">تفاصيل الطلب #${escapeOrderText(displayOrderNumber(order.order_number, order.id))}</h2>
          <span class="order_status ${statusObj.cls}">${statusObj.label}</span>
          <div class="order_detail_timeline" style="display:flex; justify-content:center; gap:20px; margin-top:12px; font-size:12px;">
            <div style="color:var(--color-subtext);">
              <span style="opacity:0.7;">تاريخ الإنشاء:</span>
              <span style="font-weight:700; margin-right:4px;">${createdAtStr}</span>
            </div>
            ${modificationHtml}
          </div>
        </div>

        <div class="order_detail_info_grid">
          <div class="info_group">
            <h4>العميل</h4>
            <p>${order.customer_name || "عميل نقدي"}</p>
          </div>
          <div class="info_group">
            <h4>الهاتف</h4>
            <p>${order.customer_phone || "---"}</p>
          </div>
          <div class="info_group">
            <h4>نوع الطلب</h4>
            <p>${typeLabels[order.order_type] || order.order_type}</p>
          </div>
          <div class="info_group">
            <h4>طريقة الدفع</h4>
            <p>${paymentMethodLabels[order.payment_method] || "غير محددة"}</p>
            ${["instapay", "wallet"].includes(order.payment_method)
              ? `<small>${order.digital_payment_verified_at
                ? `الكاشير #${Number(order.digital_payment_verified_by_user_id)} أكد وصول التحويل ${new Date(order.digital_payment_verified_at).toLocaleString("ar-EG")}`
                : "التحويل لم يؤكد الكاشير وصوله بعد"}</small>`
              : ""}
          </div>
          <div class="info_group">
            <h4>العنوان</h4>
            <p>${
              typeof order.address === "object" && order.address !== null
                ? order.address.address
                : order.customer_address ||
                  order.address ||
                  "---"
            }</p>
          </div>
          ${
            order.delivery_person_name
              ? `
          <div class="info_group">
            <h4 style="color:var(--color-primary)">المندوب المخصص</h4>
            <p style="font-weight:bold; color:var(--color-primary)">${order.delivery_person_name}</p>
          </div>`
              : ""
          }
          ${
            order.customer_notes
              ? `
          <div class="info_group" style="grid-column: 1 / -1;">
            <h4>ملاحظات</h4>
            <p>${escapeOrderText(order.customer_notes)}</p>
          </div>`
              : ""
          }
        </div>

        ${deliveryAssignSection}

        <table class="order_detail_table">
          <thead>
            <tr>
              <th>الصنف</th>
              <th>الكمية</th>
              <th>السعر</th>
              <th>الإجمالي</th>
            </tr>
          </thead>
          <tbody>
            ${itemsHtml}
          </tbody>
        </table>

        <div class="order_detail_summary">
          <div class="summary_row">
            <span>إجمالي الأصناف:</span>
            <span id="od_items_total">${itemsTotal.toFixed(2)} ج.م</span>
          </div>
          <div class="summary_row">
            <span>خدمة التوصيل:</span>
            <span id="od_delivery_fee">${deliveryFee.toFixed(2)} ج.م</span>
          </div>
          ${order.applied_offer ? `
          <div class="summary_row" style="color:#f1c75b;">
            <span>العرض: ${escapeOrderText(order.applied_offer.display_name || order.applied_offer.code)} (${escapeOrderText(order.applied_offer.code)})</span>
            <span>قيمة الخصم: ${Number(order.applied_offer.discount_amount || order.discount_amount || 0).toFixed(2)} ج.م</span>
          </div>` : ""}
          ${loyaltyDiscount > 0 ? `
          <div class="summary_row" style="color:#f1c75b;">
            <span>${order.loyalty_reward_type === "free_product"
              ? `صنف مجاني بالنقاط: ${escapeOrderText(order.loyalty_product_name || "صنف")} ${escapeOrderText(order.loyalty_variant_name || "")}`
              : "خصم ثابت بالنقاط"} (${Number(order.loyalty_points_spent || 0)} نقطة، ${order.loyalty_status === "reserved" ? "محجوزة حتى تأكيد الطلب" : "مخصومة"})</span>
            <span>- ${loyaltyDiscount.toFixed(2)} ج.م</span>
          </div>` : ""}
          ${
            otherDiscount > 0
              ? `
          <div class="summary_row" style="color: #e74c3c;">
            <span>الخصم${order.discount_reason ? ` (${order.discount_reason})` : ""}:</span>
            <span>- ${otherDiscount.toFixed(2)} ج.م</span>
          </div>
              `
              : ""
          }
          <div class="summary_row total">
            <span>الإجمالي الكلي:</span>
            <span id="od_grand_total">${parseFloat(order.total_amount).toFixed(2)} ج.م</span>
          </div>
        </div>
        ${order.payment_method === "cash" ? '<section id="order_cash_custody" aria-live="polite" style="margin-top:18px;padding:15px;border:1px solid rgba(201,168,76,.3);border-radius:10px">جاري تحميل حركة النقد...</section>' : ""}
        
        ${
          order.modifications && order.modifications.length > 0
            ? `
        <div style="margin-top: 24px; padding: 16px; background: rgba(243, 156, 18, 0.05); border: 1px solid rgba(243, 156, 18, 0.2); border-radius: 8px;">
          <h4 style="color: #f39c12; margin-bottom: 12px; font-size: 14px; display: flex; align-items: center; gap: 8px;">
            <i class="fa-solid fa-clock-rotate-left"></i> سجل التعديلات
          </h4>
          <div style="display: flex; flex-direction: column; gap: 12px;">
            ${order.modifications.map(mod => `
              <div style="font-size: 12px; border-right: 2px solid #f39c12; padding-right: 12px;">
                <div style="color: var(--color-subtext); margin-bottom: 4px;">
                  <span style="font-weight: 700; color: var(--color-text);">${new Date(mod.changed_at).toLocaleString("ar-EG")}</span>
                </div>
                <ul style="margin: 0; padding-right: 16px; color: var(--color-text);">
                  ${mod.changes.map(c => `<li>${c}</li>`).join("")}
                </ul>
              </div>
            `).join("")}
          </div>
        </div>
            `
            : ""
        }



        <div class="order_detail_actions" style="margin-top:24px; display:flex; flex-direction:column; gap:12px;">
          <div style="display:flex; justify-content:center; gap:12px;">
            <span id="od_pickup_action"></span>
            ${
              order.order_status === "new"
                ? `
              <button id="od_accept_btn" onclick="acceptOrderFromModal(${order.id}, '${source}')" style="background:var(--color-primary); color:#000; border:none; padding:6px 12px; border-radius:6px; font-weight:bold; cursor:pointer; font-family:Cairo,sans-serif; font-size:12px;"> قبول الطلب</button>
            `
                : ""
            }
            
            ${
              order.order_status !== "cancelled"
                ? `
              <button onclick="document.getElementById('order_detail_overlay').remove(); if('${source}'==='online') printOrderFromOnline(${order.id}); else printOrderFromList(${order.id});" style="background:#5c5c5c; color:#fff; border:none; padding:10px 24px; border-radius:8px; font-weight:bold; cursor:pointer; font-family:Cairo,sans-serif; font-size:13px;">🖨 طباعة</button>
            `
                : ""
            }
            
            <button onclick="document.getElementById('order_detail_overlay').remove()" style="background:rgba(255,255,255,0.08); color:var(--color-subtext); border:1px solid rgba(255,255,255,0.1); padding:10px 24px; border-radius:8px; font-weight:bold; cursor:pointer; font-family:Cairo,sans-serif; font-size:13px;">إغلاق</button>
          </div>
        </div>
      </div>
    </div>
  `;

  document.body.appendChild(overlay);
  refreshDetailPickupAction(orderId);
  overlay.onclick = (e) => {
    if (e.target === overlay) overlay.remove();
  };

  // إذا كان طلب أونلاين دليفري → حمّل قائمة المناديب
  if (isOnlineDelivery) {
    loadDeliveryRidersForModal(order);
  }
  if (order.payment_method === "cash") loadOrderCashCustody(order.id);
}

async function loadOrderCashCustody(orderId) {
  const target = document.getElementById("order_cash_custody");
  if (!target) return;
  target.textContent = "جاري مراجعة عهدة النقد...";
  try {
    const response = await apiFetch(`/shifts/cash/orders/${orderId}`, { hideLoader: true });
    if (!response.ok) {
      const error = await response.json().catch(() => ({}));
      throw new Error(typeof error.detail === "string" ? error.detail : "تعذر تحميل حركة النقد");
    }
    const data = await response.json();
    const format = (value) => Number(value || 0).toLocaleString("ar-EG", { maximumFractionDigits: 2 });
    const order = [...onlineOrdersList, ...allOrdersList].find((item) => Number(item.id) === Number(orderId));
    if (!data.cash_collection_available && !data.cash_tracking_enabled) {
      target.innerHTML = `<strong>عهدة النقد لهذا الطلب</strong><p>الطلب قديم وسابق لسجل التحصيل الجديد. راجع نقده مع الإدارة يدويًا؛ لا يمكن إنشاء حركة تحصيل جديدة عليه.</p>`;
      return;
    }
    const canCollect = order && order.order_type !== "delivery" && order.order_status !== "cancelled" && Number(data.uncollected) > 0;
    const canHandoff = order && order.order_type === "delivery" && Number(data.rider_holding) > 0;
    const canDirect = order && order.order_type === "delivery" && (order.delivery_person_id || (data.legacy_same_shift && order.order_status === "delivered")) && !["new", "cancelled"].includes(order.order_status) && Number(data.restaurant_due) > 0 && Number(data.customer_paid) === 0 && Number(data.cashier_received) === 0 && Number(data.rider_holding) === 0;
    target.innerHTML = `<strong>عهدة النقد لهذا الطلب</strong>${data.legacy_same_shift ? '<p>الطلب اتسجل قبل النشر في نفس الشيفت. تحصيله غير مؤكد لحد ما تسجل الاستلام الفعلي.</p>' : ""}<p>حصة المطعم: ${format(data.restaurant_due)} ج.م • وصل للصندوق: ${format(data.cashier_received)} ج.م • مع المندوب مؤكد: ${format(data.rider_holding)} ج.م • لم يؤكد تحصيله: ${format(data.uncollected)} ج.م</p><div class="cash_custody_actions" data-cashier-only>${canCollect ? '<button type="button" class="cash_custody_button" data-cash-action="collect">أؤكد استلام النقد من العميل</button>' : ""}${canHandoff ? '<button type="button" class="cash_custody_button" data-cash-action="handoff">أؤكد استلام النقد من المندوب</button>' : ""}${canDirect ? '<button type="button" class="cash_custody_button" data-cash-action="direct">تسوية مباشرة من المندوب</button>' : ""}</div><small>كل تأكيد يُحفظ باسم المستخدم ووقت العملية. عند وجود فرق في المبلغ راجع الإدارة.</small>`;
    if (order?.order_status === "cancelled" && data.movements?.some((movement) => movement.reversal_of_id)) {
      const notice = document.createElement("p");
      notice.textContent = "الطلب ملغي، وسُجّلت تصحيحات لحركات التحصيل مع الاحتفاظ بالسجل الأصلي.";
      target.appendChild(notice);
      const reversedIds = new Set(data.movements.map((movement) => movement.reversal_of_id).filter(Boolean));
      for (const movement of data.movements) {
        const row = document.createElement("p");
        const state = movement.reversal_of_id ? "تصحيح إلغاء" : reversedIds.has(movement.id) ? "ملغاة" : "مسجلة";
        row.textContent = `حركة #${Number(movement.id)}: ${format(movement.amount)} ج.م — ${state}`;
        target.appendChild(row);
      }
    }
    target.querySelector("[data-cash-action='collect']")?.addEventListener("click", () => recordOrderCash(orderId, "collect", data.uncollected));
    target.querySelector("[data-cash-action='handoff']")?.addEventListener("click", () => recordOrderCash(orderId, "handoff", data.rider_holding));
    target.querySelector("[data-cash-action='direct']")?.addEventListener("click", () => recordOrderCash(orderId, "direct", data.restaurant_due));
  } catch (error) {
    target.textContent = error.message;
  }
}

async function recordOrderCash(orderId, action, availableAmount) {
  const target = document.getElementById("order_cash_custody");
  const button = target?.querySelector(`[data-cash-action='${action}']`);
  if (!button || button.disabled) return;
  const amount = Number(availableAmount);
  if (!Number.isFinite(amount) || amount <= 0 || amount > Number(availableAmount)) return;
  const confirmed = await showCustomActionConfirm(action === "collect"
    ? `هل استلمت من العميل ${amount.toFixed(2)} جنيه نقدًا بالفعل؟`
    : action === "direct"
      ? `هل عديت واستلمت كامل حصة المطعم ${amount.toFixed(2)} جنيه من المندوب؟ هيُحفظ إقرارك بدل تأكيد المندوب.`
      : `هل عديت واستلمت ${amount.toFixed(2)} جنيه من المندوب فعلًا؟`);
  if (!confirmed) return;
  button.disabled = true;
  const originalLabel = button.textContent;
  button.textContent = "جاري التسجيل...";
  try {
    const key = globalThis.crypto?.randomUUID?.() || `${Date.now()}-${Math.random().toString(36).slice(2)}`;
    const url = action === "direct" ? `/shifts/cash/orders/${orderId}/direct-rider-settlement` : action === "handoff" ? `/shifts/cash/orders/${orderId}/rider-handoff` : `/shifts/cash/orders/${orderId}/customer-collection`;
    const response = await apiFetch(url, {
      method: "POST",
      body: JSON.stringify({ idempotency_key: key, ...(action !== "collect" ? { amount } : {}) }),
      signal: AbortSignal.timeout(15000),
    });
    if (!response.ok) {
      const data = await response.json().catch(() => ({}));
      throw new Error(typeof data.detail === "string" ? data.detail : "تعذر تسجيل التحصيل");
    }
    await loadOrderCashCustody(orderId);
    showToast("تم تسجيل حركة النقد", "success");
  } catch (error) {
    showToast(error.name === "TimeoutError" ? "تأخر الرد؛ حدّث الطلب قبل إعادة التسجيل" : error.message, "error");
    button.disabled = false;
    button.textContent = originalLabel;
  }
}

// ===================================================
//  Accept Order from Modal (new → confirmed)
// ===================================================
async function confirmDigitalPaymentForOrder(orderId) {
  const response = await apiFetch(`/orders/${orderId}`, { cache: "no-store" });
  if (!response.ok) throw new Error("تعذر مراجعة وسيلة دفع الطلب");
  const order = await response.json();
  if (!["instapay", "wallet"].includes(order.payment_method)) return false;
  if (adminCashierView) {
    showToast("تأكيد وصول التحويل متاح من حساب الكاشير", "error");
    return null;
  }
  const confirmed = await showCustomActionConfirm(
    `هل راجعت حساب المطعم وتأكدت إن تحويل ${Number(order.total_amount).toFixed(2)} جنيه وصل بالفعل؟`
  );
  return confirmed ? true : null;
}

async function acceptOrderFromModal(orderId, source) {
  const btn = document.getElementById("od_accept_btn");
  if (!btn) return;
  const originalButtonHtml = btn.innerHTML;

  // حالة تحميل
  btn.disabled = true;
  btn.style.opacity = "0.7";
  btn.style.cursor = "not-allowed";
  btn.innerHTML = `
    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5"
      style="animation:spinLoader 0.8s linear infinite;">
      <path d="M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0" stroke-linecap="round"/>
    </svg>
    جاري القبول...
  `;

  try {
    const digitalPaymentVerified = await confirmDigitalPaymentForOrder(orderId);
    if (digitalPaymentVerified === null) {
      btn.disabled = false;
      btn.style.opacity = "1";
      btn.style.cursor = "pointer";
      btn.innerHTML = originalButtonHtml;
      return;
    }
    const res = await apiFetch(`/orders/${orderId}/status`, {
      method: "PATCH",
      body: JSON.stringify({ order_status: "confirmed", digital_payment_verified: digitalPaymentVerified }),
    });

    if (!res.ok) {
      const errorData = await res.json().catch(() => ({}));
      throw new Error(errorData.detail || "فشل تحديث الحالة");
    }

    // ✅ تحديث الـ badge داخل المودال
    const statusBadge = document.querySelector(
      "#order_detail_overlay .order_status",
    );
    if (statusBadge) {
      statusBadge.textContent = "مؤكد";
      statusBadge.className = "order_status badge_ready";
    }

    // استبدال زر قبول الطلب بتأكيد الحالة
    btn.outerHTML = `
      <div style="
        width:100%; padding:14px; border-radius:10px;
        background:rgba(29,92,43,0.25); border:1px solid rgba(35,128,56,0.5);
        display:flex; align-items:center; justify-content:center; gap:10px;
        font-family:Cairo,sans-serif; font-size:15px; font-weight:700; color:#3d9e6b;
      ">
        <svg width="20" height="20" fill="none" stroke="#3d9e6b" stroke-width="2.5" viewBox="0 0 24 24">
          <polyline points="20 6 9 17 4 12"/>
        </svg>
        تم قبول الطلب بنجاح — الحالة: مؤكد
      </div>
    `;

    // ✅ Update local memory state so re-renders use fresh data
    const updateInList = (list) => {
      const idx = list.findIndex((o) => String(o.id) === String(orderId));
      if (idx !== -1) {
        list[idx] = { ...list[idx], order_status: "confirmed" };
      }
    };
    updateInList(onlineOrdersList);
    if (typeof allOrdersList !== "undefined") updateInList(allOrdersList);
    refreshDetailPickupAction(orderId);

    // تحديث القائمة في الخلفية
    if (source === "online") {
      updateOnlineStats();
      renderOnlineOrders();
    } else {
      renderAllOrders();
    }

    showToast("تم قبول الطلب بنجاح ✓", "success");
  } catch (err) {
    console.error(err);
    btn.disabled = false;
    btn.style.opacity = "1";
    btn.style.cursor = "pointer";
    btn.innerHTML = `
      <svg width="18" height="18" fill="none" stroke="currentColor" stroke-width="2.5" viewBox="0 0 24 24">
        <polyline points="20 6 9 17 4 12"/>
      </svg>
      قبول الطلب
    `;
    showToast(err.message || "حدث خطأ أثناء قبول الطلب", "error");
  }
}

// ===================================================
//  Delivery Assignment (Online Orders Modal)
// ===================================================
async function loadDeliveryRidersForModal(order) {
  const body = document.getElementById("od_delivery_body");
  if (!body) return;

  try {
    const riders = await loadAssignableRiders();
    renderRidersInModal(body, order, riders);
  } catch (err) {
    body.innerHTML = `<p style="color:#e40411;font-size:12px;text-align:center;">لا يمكن تحميل قائمة المناديب</p>`;
  }
}

function renderRidersInModal(body, order, riders) {
  // ✅ NEW: If delivery person is already assigned, show the success state immediately
  if (order.delivery_person_id) {
    const riderName = order.delivery_person_name || "تم التخصيص";
    const fee = parseFloat(order.delivery_fee || 0);

    body.innerHTML = `
      <div style="display:flex; align-items:center; gap:10px; padding:12px;
        background:rgba(29,92,43,0.15); border:1px solid rgba(35,128,56,0.3); border-radius:10px;">
        <svg width="20" height="20" fill="none" stroke="#3d9e6b" stroke-width="2.5" viewBox="0 0 24 24">
          <polyline points="20 6 9 17 4 12"/>
        </svg>
        <div>
          <p style="color:#3d9e6b; font-size:14px; font-weight:700; margin:0;">تم التخصيص مسبقاً ✓</p>
          <p style="color:var(--color-subtext); font-size:13px; margin:4px 0 0 0;">
            المندوب: <strong style="color:var(--color-text);">${riderName}</strong> —
            الرسوم: <strong style="color:var(--color-primary);">${fee.toFixed(2)} ج.م</strong>
          </p>
        </div>
        <button 
          onclick="this.parentElement.parentElement.innerHTML = \`<p style='color:var(--color-subtext);font-size:13px;text-align:center;'>جاري تحميل القائمة...</p>\`; loadDeliveryRidersForModal({...onlineOrdersList.find(o=>o.id===${order.id}), delivery_person_id: null});"
          style="margin-right:auto; background:none; border:none; color:var(--color-primary); font-size:11px; cursor:pointer; text-decoration:underline;">
          تغيير
        </button>
      </div>
    `;
    return;
  }

  if (!riders || riders.length === 0) {
    body.innerHTML = `<p style="color:var(--color-subtext);font-size:13px;text-align:center;">لا يوجد مناديب متاحين</p>`;
    return;
  }

  const orderId = order.id;
  body.innerHTML = `
    <p style="color:var(--color-subtext);font-size:12px;margin-bottom:10px;">اختر المندوب:</p>
    <div style="display:flex; flex-wrap:wrap; gap:8px;">
      ${riders
        .map(
          (r) => `
        <button
          onclick="showFeeSelectorInModal(${r.id}, '${(r.full_name || r.username).replace(/'/g, "\\'")}', ${orderId})"
          style="background:rgba(201,168,76,0.1); border:1px solid rgba(201,168,76,0.3); color:var(--color-text);
            border-radius:8px; padding:7px 14px; font-family:Cairo,sans-serif; font-size:13px; cursor:pointer;
            transition:all 0.2s;"
          onmouseover="this.style.background='rgba(201,168,76,0.25)'"
          onmouseout="this.style.background='rgba(201,168,76,0.1)'"
        >${escapeOrderText(deliveryRiderOptionLabel(r))}</button>
      `,
        )
        .join("")}
    </div>
  `;
}

function showFeeSelectorInModal(riderId, riderName, orderId) {
  const body = document.getElementById("od_delivery_body");
  if (!body) return;

  const fees = [
    0, 5, 10, 15, 20, 25, 30, 35, 40, 45, 50, 55, 60, 65, 70, 75, 80, 85, 90, 95,
    100,
  ];

  body.innerHTML = `
    <div style="display:flex; align-items:center; gap:8px; margin-bottom:10px;">
      <button
        onclick="loadDeliveryRidersForModal(onlineOrdersList.find(o=>o.id===${orderId}))"
        style="background:transparent; border:none; color:var(--color-subtext);
          font-family:Cairo,sans-serif; font-size:12px; cursor:pointer; padding:0;">
        ← رجوع
      </button>
      <span style="color:var(--color-primary); font-size:13px; font-weight:700;">${riderName}</span>
    </div>
    <p style="color:var(--color-subtext);font-size:12px;margin-bottom:8px;">اختر رسوم التوصيل:</p>
    <div style="display:grid; grid-template-columns:repeat(4,1fr); gap:8px;">
      ${fees
        .map(
          (fee) => `
        <button
          onclick="assignDeliveryToOnlineOrder(${orderId}, ${riderId}, '${riderName}', ${fee})"
          class="delivery_fee_btn"
          style="font-size:13px; padding:8px 4px;"
        >${fee} ج.م</button>
      `,
        )
        .join("")}
    </div>
  `;
}

async function assignDeliveryToOnlineOrder(orderId, riderId, riderName, fee) {
  const body = document.getElementById("od_delivery_body");
  if (body)
    body.innerHTML = `<p style="color:var(--color-subtext);font-size:13px;text-align:center;">جاري الحفظ...</p>`;

  try {
    const resFull = await apiFetch(`/orders/${orderId}`, {
      method: "PATCH",
      body: JSON.stringify({
        delivery_person_id: riderId,
        delivery_fee: parseFloat(fee),
      }),
    });
    if (!resFull.ok) throw new Error("فشل تحديث بيانات التوصيل");

    // Confirm the bank receipt against the final amount after delivery fees
    // have been saved, never against the customer's earlier checkout total.
    const digitalPaymentVerified = await confirmDigitalPaymentForOrder(orderId);
    if (digitalPaymentVerified === null) {
      await fetchOnlineOrdersServer(onlineOrdersCurrentPage, true);
      openOrderDetails(orderId, "online");
      showToast("تم حفظ رسوم التوصيل؛ الطلب ما زال جديدًا حتى تأكيد وصول المبلغ النهائي", "error");
      return;
    }

    const resStatus = await apiFetch(`/orders/${orderId}/status`, {
      method: "PATCH",
      body: JSON.stringify({
        order_status: "confirmed",
        digital_payment_verified: digitalPaymentVerified,
      }),
    });
    if (!resStatus.ok) throw new Error("فشل تحديث الحالة");

    // تحديث الأرقام في السامري داخل المودال
    const feeEl = document.getElementById("od_delivery_fee");
    const itemsTotEl = document.getElementById("od_items_total");
    const grandEl = document.getElementById("od_grand_total");

    const itemsAmt = parseFloat(itemsTotEl ? itemsTotEl.textContent : 0) || 0;
    if (feeEl) feeEl.textContent = fee.toFixed(2) + " ج.م";
    if (grandEl) grandEl.textContent = (itemsAmt + fee).toFixed(2) + " ج.م";

    // ✅ Update local memory state so re-renders/re-opens use fresh data
    const updateInList = (list) => {
      const idx = list.findIndex((o) => String(o.id) === String(orderId));
      if (idx !== -1) {
        list[idx] = {
          ...list[idx],
          order_status: "confirmed",
          delivery_person_id: riderId,
          delivery_person_name: riderName,
          delivery_fee: fee,
        };
      }
    };
    updateInList(onlineOrdersList);
    if (typeof allOrdersList !== "undefined") updateInList(allOrdersList);

    // ✅ Update modal header badge to confirmed
    const statusBadge = document.querySelector(
      "#order_detail_overlay .order_status",
    );
    if (statusBadge) {
      statusBadge.textContent = "مؤكد";
      statusBadge.className = "order_status badge_ready";
    }

    if (body)
      body.innerHTML = `
      <div style="display:flex; align-items:center; gap:10px; padding:10px;
        background:rgba(29,92,43,0.2); border:1px solid rgba(35,128,56,0.4); border-radius:8px;">
        <svg width="18" height="18" fill="none" stroke="#3d9e6b" stroke-width="2.5" viewBox="0 0 24 24">
          <polyline points="20 6 9 17 4 12"/>
        </svg>
        <div>
          <p style="color:#3d9e6b; font-size:13px; font-weight:700; margin:0;">تم التخصيص بنجاح ✓</p>
          <p style="color:var(--color-subtext); font-size:12px; margin:2px 0 0 0;">
            المندوب: <strong style="color:var(--color-text);">${riderName}</strong> —
            الرسوم: <strong style="color:var(--color-primary);">${fee} ج.م</strong>
          </p>
        </div>
      </div>
    `;

    updateOnlineStats();
    const oIdx = onlineOrdersList.findIndex((o) => String(o.id) === String(orderId));
    if (oIdx !== -1) {
      window.updateOrAddOnlineOrderDOM(onlineOrdersList[oIdx]);
    }
    if (typeof allOrdersList !== "undefined") {
      const aIdx = allOrdersList.findIndex((o) => String(o.id) === String(orderId));
      if (aIdx !== -1) {
        window.updateOrAddAllOrderDOM(allOrdersList[aIdx]);
      }
    }
    document.getElementById("od_accept_btn")?.remove();
    refreshDetailPickupAction(orderId);
    showToast(`تم تخصيص ${riderName} برسوم ${fee} ج.م`, "success");
  } catch (err) {
    console.error(err);
    if (body)
      body.innerHTML = `<p style="color:#e40411;font-size:13px;text-align:center;">حدث خطأ أثناء الحفظ. حاول مرة أخرى.</p>`;
    showToast("حدث خطأ أثناء تخصيص الدليفري", "error");
  }
}

// ===================================================
//  Edit Order Details In Modal (Workaround for patches)
// ===================================================
let editModalState = {
  originalOrder: null,
  cart: [],
  activeCatId: null,
  sourceList: "",
  orderType: null,
  selectedDelivery: null,
  selectedDeliveryFee: null,
  selectedDineInFee: null,
  customerName: "",
  customerPhone: "",
  customerAddress: "",
};

function openEditOrderModal(orderId, sourceList) {
  const list = sourceList === "online" ? onlineOrdersList : allOrdersList;
  const order = list.find((o) => o.id === orderId);

  if (!order) {
    showToast("لا يمكن العثور على الطلب!", "error");
    return;
  }

  // إغلاق تفاصيل الطلب العادية إن كانت مفتوحة
  const detailOverlay = document.getElementById("order_detail_overlay");
  if (detailOverlay) detailOverlay.remove();

  editModalState.originalOrder = order;
  editModalState.activeCatId = categories.length > 0 ? categories[0].id : null;
  editModalState.sourceList = sourceList;

  // Initialize order type and fees for the "mini cashier"
  editModalState.orderType =
    order.order_type === "hall" ? "dine_in" : order.order_type;
  editModalState.selectedDelivery = order.delivery_person_id
    ? { id: order.delivery_person_id, name: order.delivery_person_name }
    : null;

  if (editModalState.orderType === "delivery") {
    editModalState.selectedDeliveryFee = parseFloat(order.delivery_fee) || 0;
    editModalState.selectedDineInFee = null;
  } else if (editModalState.orderType === "dine_in") {
    editModalState.selectedDineInFee = parseFloat(order.delivery_fee) || 0;
    editModalState.selectedDeliveryFee = null;
    editModalState.selectedDelivery = null;
  } else {
    editModalState.selectedDeliveryFee = null;
    editModalState.selectedDineInFee = null;
    editModalState.selectedDelivery = null;
  }

  // Initialize customer info for editing
  editModalState.customerName = order.customer_name || "";
  editModalState.customerPhone = normalizePhoneDigits(order.customer_phone || "");
  editModalState.customerAddress =
    typeof order.address === "object" && order.address !== null
      ? order.address.address
      : getOrderAddressText(order);

  editModalState.discountType = order.discount_type || "";
  editModalState.discountValue = parseFloat(order.discount_value) || 0;
  editModalState.discountReason = order.discount_reason || "";

  editModalState.cart = (order.items || []).map((item) => {
    let prod = products.find((p) => p.id === item.product_id);
    let name = prod ? prod.product_name : `صنف #${item.product_id}`;
    let hasVariant = false;
    if (prod && prod.variants) {
      let v = prod.variants.find(
        (v) => parseFloat(v.price) === parseFloat(item.unit_price),
      );
      if (v) {
        name = prod.product_name + " - " + v.name;
        hasVariant = true;
      }
    }
    return {
      qty: parseInt(item.quantity) || 1,
      item: {
        id: hasVariant
          ? item.product_id + "_" + Date.now() + Math.random()
          : item.product_id, // we might need variant ID strictly later if applicable, but currently variants are matched by price
        originalProductId: item.product_id,
        name: name,
        price: parseFloat(item.unit_price),
      },
    };
  });

  renderEditOrderModal();
}

function renderEditOrderModal() {
  let oldModal = document.getElementById("edit_order_modal_overlay");
  if (oldModal) oldModal.remove();

  const overlay = document.createElement("div");
  overlay.id = "edit_order_modal_overlay";
  overlay.innerHTML = `
    <div class="edit_order_modal_shell">
      <div class="edit_order_modal_header">
        <div class="edit_order_modal_heading">
          <img src="/assets/توب شيف 1@2x.png" alt="" />
          <div><span>نقطة البيع</span><h2>تعديل الطلب #${escapeOrderText(displayOrderNumber(editModalState.originalOrder.order_number, editModalState.originalOrder.id))}</h2></div>
        </div>
        <button type="button" class="edit_order_modal_close" onclick="document.getElementById('edit_order_modal_overlay').remove()" aria-label="إغلاق نافذة التعديل">&times;</button>
      </div>

      <div class="main_layout edit_order_modal_layout">
        <div class="right_section">
          <header class="local_menu_header">
            <div><p>منيو الطلب</p><h1>تعديل الأصناف</h1><span>اختر التصنيف ثم أضف الأصناف إلى الأوردر</span></div>
            <label class="local_product_search">
              <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="11" cy="11" r="8"></circle><line x1="21" y1="21" x2="16.65" y2="16.65"></line></svg>
              <input id="edit_modal_product_search" type="search" placeholder="ابحث عن صنف..." oninput="renderEditModalItems()" />
            </label>
          </header>
          <div class="category_tabs" id="edit_modal_cat_tabs"></div>
          <div class="items_grid" id="edit_modal_items_grid"></div>
        </div>

        <aside class="order_setup_panel" aria-label="إعداد تعديل الطلب">
          <header class="order_setup_header">
            <div><span>بيانات الطلب</span><h2>استكمال التعديل</h2><p>راجع بيانات العميل والخصم قبل الحفظ</p></div>
          </header>
          <div class="order_setup_body">
            <section id="edit_modal_customer_form" class="order_setup_section" style="display:${editModalState.orderType ? "block" : "none"}">
              <div class="delivery_customer_card">
                <div class="dcf_title" id="edit_modal_dcf_title">
                  <div style="display:flex; align-items:center; gap:6px;">
                    <svg width="13" height="13" fill="none" stroke="currentColor" stroke-width="2" viewBox="0 0 24 24"><path d="M20 21v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2"/><circle cx="12" cy="7" r="4"/></svg>
                    <span>${editModalState.orderType === "delivery" ? "تعديل بيانات عميل الديليفري" : "تعديل بيانات العميل (اختياري)"}</span>
                  </div>
                  <button class="dcf_close_btn" onclick="hideEditModalCustomerForm()" title="إخفاء بيانات العميل">✕</button>
                </div>
                <div class="dcf_field"><span class="dcf_label">📞 رقم التليفون</span><input type="tel" class="dcf_input" placeholder="01xxxxxxxxx" maxlength="11" value="${editModalState.customerPhone}" oninput="editModalState.customerPhone = normalizePhoneDigits(this.value); this.value = editModalState.customerPhone" /></div>
                <div class="dcf_field"><span class="dcf_label">👤 الاسم</span><input type="text" class="dcf_input" placeholder="اسم العميل" value="${editModalState.customerName}" oninput="editModalState.customerName = this.value" /></div>
                <div class="dcf_field"><span class="dcf_label">📍 العنوان</span><input type="text" class="dcf_input" placeholder="العنوان بالتفصيل" value="${editModalState.customerAddress}" oninput="editModalState.customerAddress = this.value" /></div>
              </div>
            </section>

            <section id="edit_modal_discount_form" class="order_setup_section">
              <div class="order_setup_section_title"><span>خصم إضافي</span><small>اختياري</small></div>
              <div class="delivery_customer_card discount_card">
                <div class="discount_fields">
                  <label><span>نوع الخصم</span><select id="edit_modal_discount_type" class="dcf_select" onchange="editModalState.discountType = this.value; updateEditModalGrandTotal()">
                    <option value="" ${!editModalState.discountType ? "selected" : ""}>بدون خصم</option>
                    <option value="fixed" ${editModalState.discountType === "fixed" ? "selected" : ""}>مبلغ ثابت</option>
                    <option value="percentage" ${editModalState.discountType === "percentage" ? "selected" : ""}>نسبة مئوية (%)</option>
                  </select></label>
                  <label><span>قيمة الخصم</span><input type="number" id="edit_modal_discount_value" class="dcf_input" placeholder="0.00" min="0" step="0.01" value="${editModalState.discountValue || ""}" oninput="editModalState.discountValue = parseFloat(this.value) || 0; updateEditModalGrandTotal()"></label>
                </div>
                <label class="discount_reason_field"><span>السبب (اختياري)</span><input type="text" id="edit_modal_discount_reason" class="dcf_input" placeholder="مثال: عميل دائم" value="${editModalState.discountReason || ""}" oninput="editModalState.discountReason = this.value"></label>
              </div>
            </section>
          </div>
        </aside>

        <div class="total_container" id="edit_modal_cart_container">
          <div class="total_header"><h1>الطلب الحالي</h1></div>
          <div class="total_cards" id="edit_modal_cart_list"></div>
          <div class="total_footer">
            <div class="total_sum"><h1>الإجمالي</h1><h2 id="edit_modal_items_total">0 ج.م</h2></div>
            <section class="checkout_order_type" aria-label="نوع الطلب">
              <div class="checkout_order_type_title"><span>نوع الطلب</span><small>اختر طريقة الاستلام</small></div>
              <div id="edit_modal_order_type_btns" class="order_type_btns"></div>
              <div id="edit_modal_order_type_badge" class="order_type_badge" style="display:none"></div>
            </section>
            <div class="footer_btns">
              <button class="btn_confirm" onclick="updateEditOrderConfirm()">حفظ التعديلات</button>
              <button class="btn_cancel" onclick="document.getElementById('edit_order_modal_overlay').remove()">إلغاء</button>
            </div>
          </div>
        </div>
      </div>

      <div id="edit_modal_sub_container" class="delivery_modal_container" style="display:none; z-index:12000; position:absolute; inset:0;"></div>
    </div>
  `;
  document.body.appendChild(overlay);

  renderEditModalCategories();
  renderEditModalItems();
  renderEditModalCart();
  renderEditModalOrderTypeButtons();
  renderEditModalOrderTypeBadge();
}

// --------------------------- Edit Modal Mini Cashier Logic ---------------------------

function renderEditModalOrderTypeButtons() {
  const container = document.getElementById("edit_modal_order_type_btns");
  if (!container) return;
  container.innerHTML = "";

  ORDER_TYPES.forEach((t) => {
    const btn = document.createElement("button");
    const isActive = editModalState.orderType === t.key;
    btn.className = "order_type_btn" + (isActive ? " active" : "");
    btn.textContent = t.label;
    btn.onclick = () => selectOrderTypeInEditModal(t.key);
    container.appendChild(btn);
  });
}

function renderEditModalOrderTypeBadge() {
  const badge = document.getElementById("edit_modal_order_type_badge");
  if (!badge) return;

  if (!editModalState.orderType) {
    badge.style.display = "none";
    badge.innerHTML = "";
    return;
  }

  badge.style.display = "flex";

  if (
    editModalState.orderType === "delivery" &&
    editModalState.selectedDelivery &&
    hasFeeValue(editModalState.selectedDeliveryFee)
  ) {
    badge.innerHTML = `
      <span class="badge_icon"></span>
      <span class="badge_name" style="cursor:pointer" onclick="showEditModalCustomerForm()">${editModalState.selectedDelivery.name}</span>
      <span class="badge_fee">رسوم توصيل: ${formatFeeValue(editModalState.selectedDeliveryFee)}</span>
      <button class="badge_clear" onclick="clearOrderTypeInEditModal()">✕</button>
    `;
  } else if (editModalState.orderType === "takeaway") {
    badge.innerHTML = `
      <span class="badge_icon"></span>
      <span class="badge_name" style="cursor:pointer" onclick="showEditModalCustomerForm()">تيك اواي</span>
      <button class="badge_clear" onclick="clearOrderTypeInEditModal()">✕</button>
    `;
  } else if (editModalState.orderType === "phone_reservation") {
    badge.innerHTML = `<span class="badge_icon"></span><span class="badge_name" style="cursor:pointer" onclick="showEditModalCustomerForm()">حجز تلفون</span><button class="badge_clear" onclick="clearOrderTypeInEditModal()">✕</button>`;
  } else if (editModalState.orderType === "dine_in") {
    badge.innerHTML = `
      <span class="badge_icon"></span>
      <span class="badge_name" style="cursor:pointer" onclick="showEditModalCustomerForm()">صالة</span>
      ${hasFeeValue(editModalState.selectedDineInFee) ? `<span class="badge_fee">رسوم خدمة: ${formatFeeValue(editModalState.selectedDineInFee)}</span>` : ""}
      <button class="badge_clear" onclick="clearOrderTypeInEditModal()">✕</button>
    `;
  } else if (editModalState.orderType === "delivery") {
    badge.innerHTML = `
      <span class="badge_icon"></span>
      <span class="badge_name" style="color:var(--color-subtext);font-size:12px;cursor:pointer" onclick="showEditModalCustomerForm()">لم يتم اختيار الدليفري بعد (اضغط للإكمال)</span>
      <button class="badge_clear" onclick="clearOrderTypeInEditModal()">✕</button>
    `;
  }
}

function clearOrderTypeInEditModal() {
  editModalState.selectedDelivery = null;
  editModalState.selectedDeliveryFee = null;
  editModalState.selectedDineInFee = null;
  editModalState.orderType = null;

  const customerForm = document.getElementById("edit_modal_customer_form");
  if (customerForm) customerForm.style.display = "none";

  renderEditModalOrderTypeBadge();
  renderEditModalOrderTypeButtons();
  renderEditModalCart();
}

function selectOrderTypeInEditModal(type) {
  const customerForm = document.getElementById("edit_modal_customer_form");
  if (customerForm) {
    customerForm.style.display = "block";
    const title = document.getElementById("edit_modal_dcf_title");
    if (title) {
      title.innerHTML = `
         <div style="display:flex; align-items:center; gap:6px;">
           <svg width="13" height="13" fill="none" stroke="currentColor" stroke-width="2" viewBox="0 0 24 24">
             <path d="M20 21v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2"/><circle cx="12" cy="7" r="4"/>
           </svg>
           <span>${type === "delivery" ? "تعديل بيانات عميل الديليفري" : type === "phone_reservation" ? "بيانات الحجز (اختياري)" : "تعديل بيانات العميل (اختياري)"}</span>
         </div>
         <button class="dcf_close_btn" onclick="hideEditModalCustomerForm()" title="إغلاق البيانات مؤقتاً">✕</button>
       `;
    }
  }

  if (type === "delivery") {
    showDeliveryModalInEditModal();
  } else if (type === "dine_in") {
    showDineInFeeSelectorInEditModal();
  } else {
    editModalState.orderType = type;
    editModalState.selectedDelivery = null;
    editModalState.selectedDeliveryFee = null;
    editModalState.selectedDineInFee = null;
    renderEditModalOrderTypeBadge();
    renderEditModalOrderTypeButtons();
    renderEditModalCart();
  }
}

async function showDeliveryModalInEditModal() {
  const container = document.getElementById("edit_modal_sub_container");
  if (!container) return;

  container.style.display = "flex";
  container.innerHTML = `
    <div class="delivery_modal">
      <div class="delivery_modal_header">
        <h2>اختر الدليفري (تعديل)</h2>
        <button class="delivery_modal_close" onclick="closeEditModalSub()">✕</button>
      </div>
      <div class="delivery_modal_body" id="edit_modal_delivery_names_list">
        <p style="color:var(--color-subtext);text-align:center;font-size:13px">جاري التحميل...</p>
      </div>
    </div>
  `;

  try {
    const riders = await loadAssignableRiders();
    renderDeliveryNamesInEditModal(riders);
  } catch (err) {
    console.error("خطأ في جلب الدليفري:", err);
    const list = document.getElementById("edit_modal_delivery_names_list");
    if (list)
      list.innerHTML = `<p style="color:#e40411;text-align:center;font-size:12px;padding:10px">فشل تحميل المناديب</p>`;
  }
}

function renderDeliveryNamesInEditModal(riders) {
  const list = document.getElementById("edit_modal_delivery_names_list");
  if (!list) return;

  if (!riders || riders.length === 0) {
    list.innerHTML = `<p style="color:var(--color-subtext);text-align:center;font-size:13px">لا يوجد دليفري متاح</p>`;
    return;
  }

  list.innerHTML = "";
  riders.forEach((r) => {
    const btn = document.createElement("button");
    btn.className = "delivery_name_btn";
    btn.textContent = deliveryRiderOptionLabel(r);
    btn.onclick = () =>
      showDeliveryFeeSelectorInEditModal({
        id: r.id,
        name: r.full_name || r.username,
      });
    list.appendChild(btn);
  });
}

function showDeliveryFeeSelectorInEditModal(rider) {
  const list = document.getElementById("edit_modal_delivery_names_list");
  if (!list) return;

  const fees = [
    0, 5, 10, 15, 20, 25, 30, 35, 40, 45, 50, 55, 60, 65, 70, 75, 80, 85, 90, 95,
    100,
  ];

  list.innerHTML = `
    <button onclick="showDeliveryModalInEditModal()" style="
      background:transparent;border:none;color:var(--color-subtext);
      font-family:Cairo,sans-serif;font-size:13px;cursor:pointer;
      display:flex;align-items:center;gap:4px;margin-bottom:8px;padding:0;
    ">← رجوع</button>
    <p style="color:var(--color-primary);font-size:14px;font-weight:700;text-align:center;margin-bottom:12px">${rider.name}</p>
    <p style="color:var(--color-subtext);font-size:12px;text-align:center;margin-bottom:10px">اختر رسوم التوصيل</p>
  `;

  const grid = document.createElement("div");
  grid.style.cssText =
    "display:grid;grid-template-columns:repeat(4,1fr);gap:8px;";

  fees.forEach((fee) => {
    const btn = document.createElement("button");
    btn.className = "delivery_fee_btn";
    btn.textContent = `${fee} ج.م`;
    btn.onclick = () => {
      editModalState.selectedDelivery = { id: rider.id, name: rider.name };
      editModalState.selectedDeliveryFee = Number(fee);
      editModalState.orderType = "delivery";
      closeEditModalSub();
      renderEditModalOrderTypeBadge();
      renderEditModalOrderTypeButtons();
      renderEditModalCart();
    };
    grid.appendChild(btn);
  });

  list.appendChild(grid);
}

function showDineInFeeSelectorInEditModal() {
  const container = document.getElementById("edit_modal_sub_container");
  if (!container) return;

  const fees = [
    0, 5, 10, 15, 20, 25, 30, 35, 40, 45, 50, 55, 60, 65, 70, 75, 80, 85, 90, 95,
    100,
  ];

  container.style.display = "flex";
  container.innerHTML = `
    <div class="delivery_modal">
      <div class="delivery_modal_header">
        <h2>رسوم الصالة (تعديل)</h2>
        <button class="delivery_modal_close" onclick="closeEditModalSub()">✕</button>
      </div>
      <div class="delivery_modal_body">
        <p style="color:var(--color-subtext);font-size:13px;text-align:center;margin-bottom:16px">اختر قيمة رسوم الخدمة</p>
        <div style="display:grid;grid-template-columns:repeat(4,1fr);gap:8px;">
          ${fees
            .map(
              (fee) => `
            <button class="delivery_fee_btn" onclick="selectDineInFeeInEditModal(${fee})">${fee} ج.م</button>
          `,
            )
            .join("")}
          <button class="delivery_fee_btn" onclick="selectDineInFeeInEditModal(0)" style="background:rgba(255,255,255,0.05);color:var(--color-subtext)">بدون</button>
        </div>
      </div>
    </div>
  `;
}

function selectDineInFeeInEditModal(fee) {
  editModalState.selectedDineInFee = Number(fee);
  editModalState.selectedDeliveryFee = null;
  editModalState.selectedDelivery = null;
  editModalState.orderType = "dine_in";
  closeEditModalSub();
  renderEditModalOrderTypeBadge();
  renderEditModalOrderTypeButtons();
  renderEditModalCart();
}

function closeEditModalSub() {
  const container = document.getElementById("edit_modal_sub_container");
  if (container) {
    container.style.display = "none";
    container.innerHTML = "";
  }
}

function hideEditModalCustomerForm() {
  const el = document.getElementById("edit_modal_customer_form");
  if (el) el.style.display = "none";
}

function showEditModalCustomerForm() {
  const el = document.getElementById("edit_modal_customer_form");
  if (el) el.style.display = "block";
}

// --------------------------- Edit Modal Cat & Items ---------------------------
function renderEditModalCategories() {
  const container = document.getElementById("edit_modal_cat_tabs");
  if (!container) return;
  container.innerHTML = "";

  categories.forEach((cat) => {
    const btn = document.createElement("button");
    btn.className =
      "tab_btn" + (cat.id === editModalState.activeCatId ? " active" : "");
    btn.textContent = cat.cat_name;
    btn.onclick = () => {
      editModalState.activeCatId = cat.id;
      renderEditModalCategories();
      renderEditModalItems();
    };
    container.appendChild(btn);
  });
}

function renderEditModalItems() {
  const grid = document.getElementById("edit_modal_items_grid");
  if (!grid) return;
  grid.innerHTML = "";

  const searchTerm = document.getElementById("edit_modal_product_search")?.value.trim().toLowerCase() || "";
  const catProducts = products.filter(
    (p) => p.cat_id === editModalState.activeCatId && p.is_available &&
      (!searchTerm || String(p.product_name || "").toLowerCase().includes(searchTerm) ||
        String(p.description || p.desc || "").toLowerCase().includes(searchTerm)),
  );
  if (catProducts.length === 0) {
    grid.innerHTML = `<p style="color:var(--color-subtext);grid-column:1/-1;text-align:center;padding:30px">لا توجد أصناف في هذا التصنيف</p>`;
    return;
  }

  catProducts.forEach((product) => {
    const variants = product.variants || [];
    const price = product.price || (variants[0] ? variants[0].price : 0);
    const priceLabel =
      variants.length > 1 ? `بدءاً من ${price} ج.م` : `${price} ج.م`;

    const description =
      product.description || product.desc || product.product_desc || "";
    const descriptionHtml = description
      ? `<p style="font-size: 11px; color: var(--color-subtext); line-height: 1.4; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; text-overflow: ellipsis; margin:0">${description}</p>`
      : "";

    const card = document.createElement("div");
    const unavailable = isDailyUnavailable(product);
    card.className = `item_card${unavailable ? " daily_unavailable" : ""}`;
    card.innerHTML = `
      ${unavailable ? '<span class="daily_unavailable_badge">غير متاح</span>' : ""}
      <h1>${product.product_name}</h1>
      ${descriptionHtml}
      <h2>${priceLabel}</h2>
    `;
    card.onclick = () => {
      if (isDailyUnavailable(product)) return showToast("الصنف غير متاح لباقي يوم العمل", "error");
      handleEditModalProductClick(product, price);
    };
    grid.appendChild(card);
  });
}

// --------------------------- Edit Modal Cart ---------------------------
function addEditModalCartItem(itemInfo) {
  let existing = editModalState.cart.find(
    (c) => String(c.item.id) === String(itemInfo.id),
  );
  if (!existing && itemInfo.originalProductId) {
    // fallback matching by price & name if ID format differs between local added vs loaded
    existing = editModalState.cart.find(
      (c) =>
        c.item.originalProductId === itemInfo.originalProductId &&
        c.item.price === itemInfo.price,
    );
  }

  if (existing) {
    existing.qty++;
  } else {
    editModalState.cart.push({ qty: 1, item: itemInfo });
  }
  renderEditModalCart();
}

function changeEditModalCartQty(idx, delta) {
  if (editModalState.cart[idx]) {
    editModalState.cart[idx].qty += delta;
    if (editModalState.cart[idx].qty <= 0) {
      editModalState.cart.splice(idx, 1);
    }
    renderEditModalCart();
  }
}

function renderEditModalCart() {
  const list = document.getElementById("edit_modal_cart_list");
  const totalEl = document.getElementById("edit_modal_items_total");
  if (!list || !totalEl) return;

  list.innerHTML = "";
  if (editModalState.cart.length === 0) {
    list.innerHTML = `
      <div class="cart_empty">
        <svg width="40" height="40" fill="none" stroke="currentColor" stroke-width="1.5" viewBox="0 0 24 24">
          <path d="M16 11V7a4 4 0 00-8 0v4M5 9h14l1 12H4L5 9z"/>
        </svg>
        <p>لا توجد أصناف في التعديل</p>
      </div>
    `;
    totalEl.textContent = "0 ج.م";
    return;
  }

  let totalNum = 0;
  editModalState.cart.forEach((cItem, idx) => {
    let price = cItem.item.price || 0;
    let qty = cItem.qty || 1;
    totalNum += price * qty;

    const card = document.createElement("div");
    card.className = "total_card";
    card.innerHTML = `
      <div class="card_info">
        <h1>${cItem.item.name}</h1>
        <h2 class="card_price">${(price * qty).toFixed(2)} ج.م</h2>
      </div>
      <div class="card_controls">
        <div class="qty_controls">
          <button class="btn_qty" onclick="changeEditModalCartQty(${idx}, -1)">−</button>
          <span class="qty_num">${qty}</span>
          <button class="btn_qty" onclick="changeEditModalCartQty(${idx}, 1)">+</button>
        </div>
        <button class="btn_delete" onclick="removeFromEditModalCart(${idx})">
          <svg fill="none" viewBox="0 0 24 24" stroke-width="2">
            <path stroke-linecap="round" stroke-linejoin="round" d="M6 18L18 6M6 6l12 12"/>
          </svg>
        </button>
      </div>
    `;
    list.appendChild(card);
  });

  updateEditModalGrandTotal();
}

function updateEditModalGrandTotal() {
  const totalEl = document.getElementById("edit_modal_items_total");
  if (!totalEl) return;

  const itemsTotal = editModalState.cart.reduce(
    (sum, c) => sum + c.item.price * c.qty,
    0,
  );
  let fee = 0;
  if (
    editModalState.orderType === "delivery" &&
    hasFeeValue(editModalState.selectedDeliveryFee)
  ) {
    fee = editModalState.selectedDeliveryFee;
  } else if (
    editModalState.orderType === "dine_in" &&
    hasFeeValue(editModalState.selectedDineInFee)
  ) {
    fee = editModalState.selectedDineInFee;
  }

  let discount = 0;
  if (editModalState.discountType === "fixed") {
    discount = editModalState.discountValue;
  } else if (editModalState.discountType === "percentage") {
    discount = itemsTotal * (editModalState.discountValue / 100);
  }

  const grandTotal = Math.max(0, itemsTotal + fee - discount);
  totalEl.textContent = grandTotal.toFixed(2) + " ج.م";
}

function removeFromEditModalCart(idx) {
  editModalState.cart.splice(idx, 1);
  renderEditModalCart();
}

function handleEditModalProductClick(product, defaultPrice) {
  const variants = product.variants || [];
  if (variants.length <= 1) {
    addEditModalCartItem({
      originalProductId: product.id,
      id: product.id,
      name: product.product_name,
      price: defaultPrice,
    });
    return;
  }

  // Reuse existing variant picker logic but targeted for edit modal
  const old = document.getElementById("variant_picker");
  if (old) old.remove();

  const overlay = document.createElement("div");
  overlay.id = "variant_picker";
  overlay.style.cssText = `position:fixed;inset:0;background:rgba(0,0,0,0.75);display:flex;align-items:center;justify-content:center;z-index:12000;`;

  const box = document.createElement("div");
  box.style.cssText = `background:rgba(15,12,6,0.97);border:1px solid var(--color-primary-border);border-radius:16px;padding:24px;min-width:280px;display:flex;flex-direction:column;gap:12px;direction:rtl;`;

  box.innerHTML = `
    <h2 style="color:var(--color-primary);font-size:16px;margin:0;text-align:center">${product.product_name}</h2>
    <p style="color:var(--color-subtext);font-size:13px;text-align:center;margin:0">اختر الحجم (تعديل)</p>
  `;

  variants.forEach((v) => {
    const btn = document.createElement("button");
    btn.style.cssText = `background:var(--color-primary-light);border:1px solid var(--color-primary-border);border-radius:10px;padding:10px 16px;color:var(--color-text);font-family:Cairo,sans-serif;font-size:14px;font-weight:700;cursor:pointer;display:flex;justify-content:space-between;align-items:center;`;
    btn.innerHTML = ` <span>${v.name}</span><span style="color:var(--color-primary)">${parseFloat(v.price)} ج.م</span>`;
    btn.onclick = () => {
      addEditModalCartItem({
        originalProductId: product.id,
        id: `${product.id}_${v.id}`,
        name: `${product.product_name} - ${v.name}`,
        price: parseFloat(v.price),
      });
      overlay.remove();
    };
    box.appendChild(btn);
  });

  const cancelBtn = document.createElement("button");
  cancelBtn.textContent = "إلغاء";
  cancelBtn.style.cssText = `background:transparent;border:1px solid var(--color-subtext);border-radius:10px;padding:8px;color:var(--color-subtext);font-family:Cairo,sans-serif;font-size:14px;cursor:pointer;margin-top:4px;`;
  cancelBtn.onclick = () => overlay.remove();
  box.appendChild(cancelBtn);
  overlay.appendChild(box);
  document.body.appendChild(overlay);
}

// --------------------------- Edit Modal API Save Call ---------------------------
async function updateEditOrderConfirm() {
  editModalState.customerPhone = normalizePhoneDigits(editModalState.customerPhone);
  editModalState.customerName = String(editModalState.customerName || "").trim();
  editModalState.customerAddress = String(editModalState.customerAddress || "").trim();

  if (editModalState.customerPhone && !isValidEgyptianPhone(editModalState.customerPhone)) {
    showToast("رقم التليفون يجب أن يكون 11 رقم", "error");
    return;
  }

  if (editModalState.orderType === "delivery" && !editModalState.customerName) {
    showEditModalCustomerForm();
    showToast("يرجى إدخال اسم العميل قبل حفظ طلب الدليفري", "error");
    return;
  }

  if (editModalState.orderType === "delivery" && !editModalState.customerAddress) {
    showEditModalCustomerForm();
    showToast("يرجى إدخال عنوان العميل قبل حفظ طلب الدليفري", "error");
    return;
  }

  if (editModalState.cart.length === 0) {
    showToast("الفاتورة فارغة، لا يمكن حفظ طلب فارغ!", "error");
    return;
  }

  const orig = editModalState.originalOrder;

  // تجهيز الأصناف الجديدة (نفس منطق الكاشير الأساسي للتعامل مع الـ variants)
  const newItems = editModalState.cart.map((c) => {
    let prodId = c.item.originalProductId || c.item.id;
    if (typeof prodId === "string" && prodId.includes("_")) {
      prodId = parseInt(prodId.split("_")[0], 10);
    } else {
      prodId = parseInt(prodId, 10);
    }
    return {
      product_id: prodId,
      quantity: c.qty,
      unit_price: c.item.price,
    };
  });

  const mappedOrderType =
    editModalState.orderType === "dine_in"
      ? "hall"
      : editModalState.orderType;

  if (!mappedOrderType) {
    showToast("يجب اختيار نوع الطلب أولاً", "error");
    return;
  }

  // تجهيز حمولة البيانات (Payload) للـ PATCH
  const fullUpdate = {
    customer_id: orig.customer_id,
    customer_name: editModalState.customerName,
    customer_phone: editModalState.customerPhone,
    order_type: mappedOrderType,
    customer_notes: orig.customer_notes,
    internal_notes: orig.internal_notes,
    items: newItems,
    address_id: orig.address_id,
    customer_address: editModalState.customerAddress,
    delivery_person_id: editModalState.selectedDelivery
      ? editModalState.selectedDelivery.id
      : null,
    delivery_fee:
      editModalState.orderType === "delivery"
        ? editModalState.selectedDeliveryFee
        : editModalState.orderType === "dine_in"
          ? editModalState.selectedDineInFee
          : 0,
    manual_discount_type: editModalState.discountType || null,
    manual_discount_value: editModalState.discountValue || null,
    discount_reason: editModalState.discountReason || null,
  };

  const requestedAddress = fullUpdate.customer_address;
  const addressChanged = mappedOrderType === "delivery"
    && requestedAddress !== String(getOrderAddressText(orig) || "").trim();
  const originalItems = orig.items || [];
  const addressOnly = addressChanged
    && orig.order_type === mappedOrderType
    && fullUpdate.customer_name === String(orig.customer_name || "").trim()
    && fullUpdate.customer_phone === normalizePhoneDigits(orig.customer_phone || "")
    && fullUpdate.delivery_person_id === (orig.delivery_person_id ?? null)
    && Number(fullUpdate.delivery_fee || 0) === Number(orig.delivery_fee || 0)
    && fullUpdate.manual_discount_type === (orig.discount_type || null)
    && Number(fullUpdate.manual_discount_value || 0) === Number(orig.discount_value || 0)
    && fullUpdate.discount_reason === (orig.discount_reason || null)
    && newItems.length === originalItems.length
    && newItems.every((item, index) => {
      const previous = originalItems[index];
      return item.product_id === Number(previous.product_id)
        && Number(item.quantity) === Number(previous.quantity)
        && Number(item.unit_price) === Number(previous.unit_price);
    });

  if (orig.order_type === "delivery" && orig.order_status === "out_for_delivery" && orig.delivery_ready_at && !addressOnly) {
    showToast("بعد الاستلام، تقدر تعدّل عنوان التسليم فقط", "error");
    return;
  }

  let digitalPaymentVerified = false;
  if (!addressOnly && ["instapay", "wallet"].includes(orig.payment_method)) {
    if (adminCashierView) {
      showToast("تعديل طلب التحويل يتطلب تأكيده من حساب الكاشير", "error");
      return;
    }
    digitalPaymentVerified = await showCustomActionConfirm("هل راجعت حساب المطعم وتأكدت إن مبلغ التحويل بعد التعديل وصل بالفعل؟");
    if (!digitalPaymentVerified) return;
  }

  const confirmed = await showCustomActionConfirm(
    "هل أنت متأكد من حفظ التعديلات على هذا الطلب؟",
  );
  if (!confirmed) return;

  showGlobalLoader(true);

  try {
    const payload = addressOnly
      ? { customer_address: requestedAddress }
      : { ...fullUpdate, digital_payment_verified: digitalPaymentVerified };

    // إرسال طلب التحديث (PATCH)
    const res = await apiFetch(`/orders/${orig.id}`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    });

    if (!res.ok) {
      const errData = await res.json().catch(() => ({}));
      console.error("API Error during update:", errData);
      throw new Error(typeof errData.detail === "string" ? errData.detail : "فشل تحديث الطلب في الباك إند");
    }

    let updatedOrder = await res.json();
    if (addressChanged) {
      const verifyRes = await apiFetch(`/orders/${orig.id}`, {
        cache: "no-store",
      });
      if (!verifyRes.ok) {
        throw new Error("تعذر التأكد من حفظ عنوان الطلب. حاول مرة أخرى.");
      }
      const storedOrder = await verifyRes.json();
      if (String(getOrderAddressText(storedOrder) || "").trim() !== requestedAddress) {
        throw new Error("لم يُحفظ العنوان الجديد. لم تُغلق نافذة التعديل.");
      }
      updatedOrder = storedOrder;
    }
    showToast("تم تعديل الطلب بنجاح ✓", "success");

    // إغلاق المودال بعد النجاح
    const modal = document.getElementById("edit_order_modal_overlay");
    if (modal) modal.remove();

    // Prepare fully populated local order object
    const itemsTotal = newItems.reduce(
      (sum, item) =>
        sum + parseFloat(item.unit_price) * parseInt(item.quantity),
      0,
    );
    const deliveryFee =
      (editModalState.orderType === "delivery"
        ? editModalState.selectedDeliveryFee
        : editModalState.orderType === "dine_in"
          ? editModalState.selectedDineInFee
          : 0) || 0;

    const updatedLocalOrder = {
      ...orig,
      ...updatedOrder
    };

    // تحديث القائمة المحلية فوراً لضمان ظهور التعديلات في الكارد (Card)
    if (editModalState.sourceList === "online") {
      const idx = onlineOrdersList.findIndex((o) => o.id === orig.id);
      if (idx !== -1) {
        onlineOrdersList[idx] = updatedLocalOrder;
        window.updateOrAddOnlineOrderDOM(onlineOrdersList[idx]);
      }
    } else {
      const idx = allOrdersList.findIndex((o) => o.id === orig.id);
      if (idx !== -1) {
        allOrdersList[idx] = updatedLocalOrder;
        window.updateOrAddAllOrderDOM(allOrdersList[idx]);
      }
    }

    // طباعة الفاتورة المعدلة
    if (typeof printReceipt === "function") {
      const cartMapped = (updatedLocalOrder.items || []).map((item) => {
        let prod = products.find((p) => p.id === item.product_id);
        let variantName = "";
        if (prod && prod.variants) {
          let v = prod.variants.find(
            (v) => parseFloat(v.price) === parseFloat(item.unit_price),
          );
          if (v && v.name !== prod.product_name) variantName = v.name + " - ";
        }
        let name = prod
          ? variantName + prod.product_name
          : ` صنف #${item.product_id}`;
        return {
          qty: item.quantity,
          item: {
            name: name,
            price: parseFloat(item.unit_price),
          },
        };
      });

      const printData = {
        ...updatedLocalOrder,
        cart: cartMapped,
        itemsTotal: itemsTotal,
        // The native print agent checks the camelCase field first. Override any
        // stale value retained from the pre-edit local order.
        customerAddress: getOrderAddressText(updatedLocalOrder),
      };

      printReceipt(printData);
    }
  } catch (err) {
    console.error(err);
    showToast(err.message || "حدث خطأ أثناء الاتصال بالسيرفر لحفظ التعديلات", "error");
  } finally {
    showGlobalLoader(false);
  }
}
