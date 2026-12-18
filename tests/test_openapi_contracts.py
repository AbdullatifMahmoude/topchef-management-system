from fastapi.routing import APIRoute

from app.main import app

EXCLUDED_PATHS = {"/", "/health", "/metrics"}


def test_openapi_schema_generates_cleanly():
    schema = app.openapi()
    assert schema["openapi"].startswith("3.")
    assert len(schema["paths"]) > 50


def test_no_duplicate_shifts_prefix():
    paths = [route.path for route in app.routes if isinstance(route, APIRoute)]
    assert not any(path.startswith("/shifts/shifts") for path in paths)
    expected = {
        "/shifts",
        "/shifts/business-date",
        "/shifts/cash/orders/{order_id}",
        "/shifts/cash/orders/{order_id}/customer-collection",
        "/shifts/cash/riders/outstanding",
        "/shifts/current/cash",
        "/shifts/current/expenses",
        "/shifts/admin/expenses",
        "/shifts/{shift_id}/confirm-close",
        "/shifts/{shift_id}/admin-close",
        "/shifts/{shift_id}/cash-additions",
    }
    assert expected.issubset(set(paths))


def test_all_api_routes_declare_typed_response_models():
    missing = []
    for route in app.routes:
        if not isinstance(route, APIRoute):
            continue
        if route.path in EXCLUDED_PATHS:
            continue
        if route.status_code == 204:
            continue
        if route.response_model is None:
            missing.append((sorted(route.methods or []), route.path))
    assert missing == [], f"Routes missing response_model: {missing}"
