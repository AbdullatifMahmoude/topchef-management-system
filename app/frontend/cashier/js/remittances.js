(function () {
  if (document.body.dataset.cashierRole !== "cashier") return;
  const el = id => document.getElementById(id);
  const queue = el("cashier-remittance-queue");
  const more = el("cashier-remittance-more");
  const review = el("cashier-remittance-review");
  const feedback = el("cashier-remittance-feedback");
  const count = el("cashier-remittance-count");
  const allocation = el("cashier-remittance-allocation");
  if (!queue || !more || !review) return;

  const formatter = new Intl.NumberFormat("ar-EG", { style: "currency", currency: "EGP" });
  const money = piastres => formatter.format(piastres / 100);
  let rows = new Map();
  let selected = null;
  let nextOffset = null;
  let fetching = false;
  let reviewing = false;
  let saving = false;

  async function request(path = "", options = {}) {
    const response = await apiFetch(`/shifts/cash/remittances${path}`, { hideLoader: true, cache: "no-store", ...options });
    const result = await response.json().catch(() => ({}));
    if (!response.ok) {
      const error = new Error(typeof result.detail === "string" ? result.detail : "تعذّر إكمال عملية التوريد");
      error.status = response.status;
      throw error;
    }
    return result;
  }

  async function refresh(append = false) {
    if (fetching || saving || (append && nextOffset === null)) return;
    fetching = true;
    try {
      const data = await request(`?offset=${append ? nextOffset : 0}`);
      if (!append) {
        el("cashier-remittance-section").hidden = !data.delivery_app_enabled && !data.requests.length;
        rows = new Map();
        queue.replaceChildren();
      }
      for (const item of data.requests) {
        rows.set(item.id, item);
        const button = document.createElement("button");
        button.className = "cash_custody_button";
        button.type = "button";
        button.dataset.remittance = item.id;
        button.textContent = `${item.rider_name} · ${money(item.amount_piastres)}`;
        queue.append(button);
      }
      if (!rows.size) queue.textContent = "مفيش طلبات في انتظار التأكيد";
      nextOffset = data.next_offset;
      more.hidden = nextOffset === null;
    } catch (error) {
      if (!rows.size) queue.textContent = error.message;
    } finally {
      fetching = false;
    }
  }

  function close() {
    selected = null;
    count.value = "";
    feedback.textContent = "";
    review.hidden = true;
  }

  function setDisabled(disabled) {
    for (const button of review.querySelectorAll("button[type='submit']")) button.disabled = disabled;
  }

  async function open(item) {
    if (saving) return;
    close();
    selected = item;
    el("cashier-remittance-request").textContent = `طلب #${item.id} · ${item.rider_name} · المطلوب ${money(item.amount_piastres)}`;
    allocation.replaceChildren();
    feedback.textContent = "جاري حساب التوزيع…";
    review.hidden = false;
    reviewing = true;
    setDisabled(true);
    try {
      const preview = await request(`/${item.id}/preview`);
      if (selected !== item) return;
      selected = { ...item, ...preview };
      for (const part of preview.allocations) {
        const li = document.createElement("li");
        li.textContent = `طلب ${displayOrderNumber(part.order_number, part.order_id)} · توريد ${money(part.paid_piastres)} · باقي ${money(part.remaining_piastres)}`;
        allocation.append(li);
      }
      feedback.textContent = "";
    } catch (error) {
      if (selected === item) feedback.textContent = error.message;
    } finally {
      if (selected?.id === item.id) {
        reviewing = false;
        setDisabled(false);
      }
    }
  }

  queue.addEventListener("click", event => {
    const item = rows.get(Number(event.target.closest("[data-remittance]")?.dataset.remittance));
    if (item) open(item);
  });
  more.addEventListener("click", () => refresh(true));
  el("cashier-remittance-cancel").addEventListener("click", () => { if (!saving) close(); });
  review.addEventListener("submit", async event => {
    event.preventDefault();
    if (saving || reviewing || !selected) return;
    const match = /^([0-9]{1,10})(?:\.([0-9]{1,2}))?$/.exec(count.value);
    const action = event.submitter?.value;
    if (!match || !["confirm", "return"].includes(action)) {
      feedback.textContent = "ادخل المبلغ الفعلي اللي عدّيته";
      return;
    }
    const counted = Number(match[1]) * 100 + Number((match[2] || "").padEnd(2, "0"));
    if (action === "confirm" && counted !== selected.amount_piastres) {
      feedback.textContent = "المبلغ مختلف. رجّع الطلب للكابتن للتعديل.";
      return;
    }
    saving = true;
    setDisabled(true);
    try {
      await request(`/${selected.id}/decision`, {
        method: "POST", body: JSON.stringify({ action, version: selected.version, counted_piastres: counted }),
      });
      close();
      showToast(action === "confirm" ? "تم تأكيد استلام الكاش" : "اترجع الطلب للكابتن للتعديل", "success");
      if (action === "confirm") renderRidersTab();
    } catch (error) {
      feedback.textContent = error.message;
    } finally {
      saving = false;
      setDisabled(false);
      refresh();
    }
  });

  window.refreshRiderRemittances = refresh;
  setInterval(() => {
    if (!document.hidden && !el("cashier-remittance-section").hidden && el("riders_layout")?.style.display !== "none" && !selected && nextOffset === null) refresh();
  }, 20000);
})();
