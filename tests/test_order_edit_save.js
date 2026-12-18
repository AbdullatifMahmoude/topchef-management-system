const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");

const source = fs.readFileSync("app/frontend/cashier/js/cashier.js", "utf8");
const addressHelper = source.slice(
  source.indexOf("function getOrderAddressText"),
  source.indexOf("// ===================================================", source.indexOf("function getOrderAddressText")),
);
const saveFunction = source.slice(source.indexOf("async function updateEditOrderConfirm()"));

async function runEdit(verifiedAddress, overrides = {}, patchError = null) {
  const calls = [];
  const toasts = [];
  const prints = [];
  const payloads = [];
  const originalOrder = {
    id: 42,
    customer_id: 7,
    customer_name: "Test Customer",
    customer_phone: "01000000001",
    customer_address: "Old address",
    address_id: 3,
    order_type: "takeaway",
    ...overrides.originalOrder,
  };
  const context = vm.createContext({
    editModalState: {
      originalOrder,
      customerName: "Test Customer",
      customerPhone: "01000000001",
      customerAddress: "New address",
      orderType: "delivery",
      cart: [{ item: { id: 1, price: 10 }, qty: 1 }],
      sourceList: "all",
      ...overrides.editModalState,
    },
    allOrdersList: [originalOrder],
    onlineOrdersList: [],
    products: [],
    window: { updateOrAddAllOrderDOM() {} },
    document: { getElementById() { return null; } },
    console: { error() {} },
    adminCashierView: overrides.adminCashierView ?? false,
    normalizePhoneDigits: (phone) => phone,
    isValidEgyptianPhone: () => true,
    showCustomActionConfirm: overrides.confirm ?? (async () => true),
    showGlobalLoader() {},
    showEditModalCustomerForm() {},
    showToast: (message, kind) => toasts.push([message, kind]),
    printReceipt: (data) => prints.push(data),
    apiFetch: async (path, options) => {
      calls.push([path, options.method || "GET"]);
      const payload = options.method === "PATCH" ? JSON.parse(options.body) : null;
      if (payload) payloads.push(payload);
      const error = payload && (typeof patchError === "function" ? patchError(payload) : patchError);
      return {
        ok: !error,
        json: async () => options.method === "PATCH"
          ? error || { ...originalOrder, customer_address: "New address" }
          : { ...originalOrder, customer_address: verifiedAddress },
      };
    },
  });
  vm.runInContext(addressHelper + saveFunction, context);
  await vm.runInContext("updateEditOrderConfirm()", context);
  return { calls, toasts, prints, payloads };
}

(async () => {
  const saved = await runEdit("New address");
  assert.deepEqual(saved.calls, [["/orders/42", "PATCH"], ["/orders/42", "GET"]]);
  assert.equal(saved.toasts.at(-1)[1], "success");
  assert.equal(saved.prints.length, 1);

  const existingDelivery = {
    order_type: "delivery",
    delivery_person_id: 9,
    delivery_fee: "20.00",
    items: [{ product_id: 1, quantity: 1, unit_price: "10.00" }],
    payment_method: "wallet",
  };
  const confirmations = [];
  const addressOnly = await runEdit("New address", {
    originalOrder: existingDelivery,
    editModalState: { selectedDelivery: { id: 9 }, selectedDeliveryFee: 20 },
    confirm: async (message) => { confirmations.push(message); return true; },
  }, (payload) => payload.items ? { detail: "أحد الأصناف لم يعد موجودًا" } : null);
  assert.deepEqual(addressOnly.payloads, [{ customer_address: "New address" }]);
  assert.equal(addressOnly.toasts.at(-1)[1], "success");
  assert.equal(confirmations.length, 1);

  const inFlight = await runEdit("New address", {
    originalOrder: { ...existingDelivery, order_status: "out_for_delivery" },
    editModalState: { selectedDelivery: { id: 9 }, selectedDeliveryFee: 20 },
  });
  assert.deepEqual(inFlight.payloads, [{ customer_address: "New address" }]);
  assert.equal(inFlight.toasts.at(-1)[1], "success");

  const quantityChanged = await runEdit("New address", {
    originalOrder: existingDelivery,
    editModalState: {
      selectedDelivery: { id: 9 },
      selectedDeliveryFee: 20,
      cart: [{ item: { id: 1, price: 10 }, qty: 2 }],
    },
  });
  assert.equal(quantityChanged.payloads[0].items[0].quantity, 2);
  assert.equal(quantityChanged.payloads[0].digital_payment_verified, true);

  const notSaved = await runEdit("Old address");
  assert.equal(notSaved.toasts.at(-1)[1], "error");
  assert.equal(notSaved.prints.length, 0);

  const converted = await runEdit("New address", {
    originalOrder: { customer_id: null, customer_name: null, customer_phone: null, address_id: null },
  });
  assert.equal(converted.payloads[0].order_type, "delivery");
  assert.equal(converted.payloads[0].customer_name, "Test Customer");
  assert.equal(converted.payloads[0].customer_phone, "01000000001");
  assert.equal(converted.payloads[0].customer_address, "New address");

  const missingName = await runEdit("New address", {
    originalOrder: { customer_id: null, customer_name: null, address_id: null },
    editModalState: { customerName: "  " },
  });
  assert.equal(missingName.calls.length, 0);
  assert.match(missingName.toasts.at(-1)[0], /اسم العميل/);

  const missingAddress = await runEdit("New address", {
    editModalState: { customerAddress: "  " },
  });
  assert.equal(missingAddress.calls.length, 0);
  assert.match(missingAddress.toasts.at(-1)[0], /عنوان العميل/);

  const serverRejected = await runEdit("New address", {}, { detail: "رسالة التحقق من السيرفر" });
  assert.equal(serverRejected.toasts.at(-1)[0], "رسالة التحقق من السيرفر");
  console.log("Edited order save verification tests passed");
})().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
