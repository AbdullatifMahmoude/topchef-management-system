function displayOrderNumber(orderNumber, fallback = "—") {
  const value = String(orderNumber ?? fallback).trim() || String(fallback);
  return value.replace(/^.+-([0-9]+)$/, "$1");
}

const orderDeviceStorageKey = "topchef_order_device_id";
let temporaryOrderDeviceId = null;

async function getOrderDeviceId() {
  function readOrCreate() {
    try {
      const stored = localStorage.getItem(orderDeviceStorageKey);
      if (/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i.test(stored || "")) {
        return stored;
      }
      temporaryOrderDeviceId ||= globalThis.crypto?.randomUUID?.() || null;
      if (temporaryOrderDeviceId) localStorage.setItem(orderDeviceStorageKey, temporaryOrderDeviceId);
    } catch {
      temporaryOrderDeviceId ||= globalThis.crypto?.randomUUID?.() || null;
    }
    return temporaryOrderDeviceId;
  }

  if (globalThis.navigator?.locks) {
    try {
      return await navigator.locks.request(orderDeviceStorageKey, readOrCreate);
    } catch {
      return readOrCreate();
    }
  }
  return readOrCreate();
}
