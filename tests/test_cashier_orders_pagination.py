from pathlib import Path


def test_cashier_order_tabs_request_the_selected_server_page():
    source = Path("app/frontend/cashier/js/cashier.js").read_text(encoding="utf-8")

    assert "`/orders/?page=${page}&page_size=${ordersPageSize}&source=online`" in source
    cashier_fetch = source.split("async function fetchAllOrdersServer(", 1)[1].split("async function fetchAllOrders(", 1)[0]
    assert "`/orders/?page=${page}&page_size=${ordersPageSize}&source=cashier`" in cashier_fetch
    assert "if (!adminCashierView) {" in cashier_fetch
    assert "url += `&shift_id=${shift.shift_id}`" in cashier_fetch
    assert "/orders/?page=1&page_size=500&source=online" not in source
    assert "/orders/?page=1&page_size=500&source=cashier" not in source
