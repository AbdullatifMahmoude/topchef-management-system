from fastapi.testclient import TestClient

from app.main import app


def test_root_serves_new_react_login_ui():
    with TestClient(app) as client:
        res = client.get("/")
        assert res.status_code == 200
        assert "text/html" in res.headers.get("content-type", "")
        assert "/ui/assets/" in res.text
        assert res.headers.get("x-content-type-options") == "nosniff"
        assert res.headers.get("x-frame-options") == "DENY"


def test_ui_logo_asset_is_served():
    with TestClient(app) as client:
        res = client.get("/ui/logo.png")
        assert res.status_code == 200
        assert "image/png" in res.headers.get("content-type", "")


def test_ui_cashier_spa_fallback_serves_react_index():
    with TestClient(app) as client:
        res = client.get("/ui/cashier")
        assert res.status_code == 200
        assert "text/html" in res.headers.get("content-type", "")
        assert "/ui/assets/" in res.text


def test_ui_route_blocks_path_traversal():
    with TestClient(app) as client:
        res = client.get("/ui/..%2F..%2Fapp%2Fmain.py")
        assert res.status_code == 200
        assert "FastAPI" not in res.text
        assert "text/html" in res.headers.get("content-type", "")
