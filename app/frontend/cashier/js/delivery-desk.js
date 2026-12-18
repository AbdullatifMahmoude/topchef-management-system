(() => {
  if (document.body.dataset.cashierRole !== "cashier") return;
  const el = id => document.getElementById(`delivery-desk-${id}`);
  const queue = el('orders');
  const form = el('assignment');
  const captain = el('captain');
  const fee = el('fee');
  const feedback = el('feedback');
  const deskPath = '/cashier/delivery/orders';
  const actions = {
    assign: 'إسناد لكابتن', reassign: 'تغيير الكابتن', confirm: 'تأكيد الطلب',
    ready: 'جاهز للاستلام', return: 'تأكيد استلام المرتجع',
    retry: 'إعادة الإسناد', cancel: 'طلب إلغاء',
  };
  let selected = null;
  let nextOffset = null;
  let showingMore = false;
  let loading = false;
  let busy = false;

  async function request(path, method = 'GET', data) {
    const response = await apiFetch(path, {
      method, cache: 'no-store', ...(data === undefined ? {} : { body: JSON.stringify(data) }),
    });
    if (response.ok) return response.status === 204 ? null : response.json();
    const error = await response.json().catch(() => null);
    throw new Error(typeof error?.detail === 'string' ? error.detail : 'تعذّر تنفيذ العملية');
  }

  function renderOrder(order) {
    const buttons = [];
    let status = 'في انتظار الإسناد';
    if (order.cancellation_pending) status = 'طلب الإلغاء قيد المراجعة';
    else if (order.return_id) {
      status = order.returned_at ? 'تم استلام المرتجع' : 'تعذّر التسليم — في انتظار الرجوع';
      buttons.push(...(order.returned_at ? ['retry', 'cancel'] : ['return']));
    } else if (order.order_status === 'out_for_delivery') status = 'خرج للتوصيل';
    else if (order.delivery_person_id) {
      status = 'في انتظار تأكيد الطلب';
      if (order.order_status === 'new') buttons.push('confirm', 'reassign');
      else {
        status = order.delivery_ready_at ? 'جاهز للاستلام' : 'تم التأكيد — في انتظار الجاهزية';
        if (!order.delivery_ready_at) buttons.push('ready');
        buttons.push('reassign');
      }
    } else buttons.push('assign');

    const row = document.createElement('article');
    row.className = 'delivery-desk-order';
    row.innerHTML = `<strong>${escapeOrderText(displayOrderNumber(order.order_number, order.id))} — ${escapeOrderText(order.customer_name || 'عميل')}</strong>
      <p>${status}${order.delivery_person_id ? ` · ${escapeOrderText(order.full_name || order.username || 'كابتن')}` : ''}</p>
      ${order.reason ? `<p>سبب التعذّر: ${escapeOrderText(order.reason)}</p>` : ''}`;
    for (const action of buttons) {
      const button = document.createElement('button');
      button.type = 'button';
      button.className = 'cash_custody_button';
      button.textContent = actions[action];
      button.addEventListener('click', () => onAction(order, action));
      row.append(button);
    }
    return row;
  }

  async function refresh(append = false) {
    if (loading || selected || (append && nextOffset === null)) return;
    loading = true;
    try {
      const result = await request(`${deskPath}?offset=${append ? nextOffset : 0}`);
      if (!append) el('section').hidden = !result.delivery_app_enabled && !result.orders.length;
      const rows = result.orders.map(renderOrder);
      if (append) queue.append(...rows);
      else queue.replaceChildren(...rows);
      if (!queue.childElementCount) queue.textContent = 'مفيش طلبات دليفري مفتوحة';
      nextOffset = result.next_offset;
      showingMore = append;
      el('more').hidden = nextOffset === null;
    } catch (error) {
      feedback.textContent = error.message;
    } finally {
      loading = false;
    }
  }

  function closeAssignment() {
    form.hidden = true;
    selected = null;
  }

  async function chooseCaptain(order, action) {
    const riders = await loadAssignableRiders();
    captain.replaceChildren(...riders.map(rider => new Option(rider.display_name || rider.full_name || rider.username, rider.id)));
    if (!riders.length) throw new Error('مفيش كباتن متصلين وجاهزين للإسناد');
    captain.selectedIndex = -1;
    fee.disabled = action === 'retry' || order.order_status !== 'new';
    el('fee-label').hidden = fee.disabled;
    fee.required = !fee.disabled;
    fee.value = order.delivery_fee ?? 0;
    selected = { order, action };
    el('selection').textContent = `${actions[action]} للطلب ${displayOrderNumber(order.order_number, order.id)}`;
    form.hidden = false;
    captain.focus();
  }

  async function run(operation) {
    if (busy) return;
    busy = true;
    feedback.textContent = '';
    try {
      const message = await operation();
      if (message) feedback.textContent = message;
    } catch (error) {
      feedback.textContent = error.message;
    } finally {
      busy = false;
      if (!selected) await refresh();
    }
  }

  function onAction(order, action) {
    if (selected) return;
    return run(async () => {
      const orderPath = `/orders/${order.id}`;
      if (['assign', 'reassign', 'retry'].includes(action)) return chooseCaptain(order, action);
      if (action === 'return') {
        if (!await showCustomActionConfirm(`هل استلمت الأوردر ${displayOrderNumber(order.order_number, order.id)} فعليًا من الكابتن؟`)) return;
        await request(`${deskPath}/${order.id}/return`, 'POST', { attempt: order.delivery_attempt });
        return 'تم تأكيد استلام المرتجع';
      }
      if (action === 'cancel') {
        if (!await showCustomActionConfirm(`إرسال طلب إلغاء للأوردر ${displayOrderNumber(order.order_number, order.id)}؟`)) return;
        await request(`${orderPath}/cancellation-request`, 'POST', { attempt: order.delivery_attempt });
        return 'تم إرسال طلب الإلغاء للمراجعة';
      }
      if (action === 'ready') {
        await request(`${orderPath}/ready-for-pickup`, 'POST', { attempt: order.delivery_attempt });
        return 'الأوردر جاهز للاستلام';
      }
      const verified = await confirmDigitalPaymentForOrder(order.id);
      if (verified === null) return;
      await request(`${orderPath}/status`, 'PATCH', { order_status: 'confirmed', digital_payment_verified: verified });
      return 'تم تأكيد الطلب';
    });
  }

  form.addEventListener('submit', event => {
    event.preventDefault();
    if (!selected) return;
    run(async () => {
      const { order, action } = selected;
      const rider = Number(captain.value);
      if (action === 'retry') {
        await request(`${deskPath}/${order.id}/retry`, 'POST', { captain_id: rider, attempt: order.delivery_attempt });
      } else {
        await request(`/orders/${order.id}`, 'PATCH', {
          delivery_person_id: rider, ...(fee.disabled ? {} : { delivery_fee: fee.valueAsNumber }),
        });
      }
      closeAssignment();
      return 'تم حفظ الإسناد';
    });
  });
  el('close').addEventListener('click', () => { if (!busy) closeAssignment(); });
  el('more').addEventListener('click', () => refresh(true));
  window.refreshDeliveryDesk = () => refresh();
  setInterval(() => {
    if (!document.hidden && !el('section').hidden && document.getElementById('riders_layout').style.display !== 'none' && !busy && !showingMore) refresh();
  }, 20000);
})();
