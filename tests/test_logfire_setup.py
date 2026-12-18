import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.logfire_setup import configure_logfire


def test_logfire_exports_status_and_route_without_request_or_exception_content(monkeypatch):
    logfire = pytest.importorskip("logfire")
    from logfire.testing import TestExporter
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor

    monkeypatch.setenv("LOGFIRE_TOKEN", "test-token-for-local-export-only")
    monkeypatch.setenv("LOGFIRE_TRACE_SAMPLE_RATE", "1")
    exporter = TestExporter()
    configure = logfire.configure

    def configure_for_test(**kwargs):
        local_fire = configure(**kwargs, local=True, send_to_logfire=False,
                               additional_span_processors=[SimpleSpanProcessor(exporter)])
        monkeypatch.setattr(logfire, "span", local_fire.span)
        return local_fire

    monkeypatch.setattr(logfire, "configure", configure_for_test)
    app = FastAPI()

    @app.post("/items/{item_id}")
    def item(item_id: int, payload: dict):
        raise ValueError(payload["secret"])

    @app.get("/health")
    def health():
        return {"status": "ok"}

    configure_logfire(app)
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.post("/items/1?user=private-query-probe", headers={"Authorization": "private-header-probe"},
                               json={"secret": "private-body-and-error-probe"})
        assert response.status_code == 500
        assert client.get("/health").status_code == 200

    attrs = [dict(span.attributes or {}) for span in exporter.exported_spans]
    captured = next(attr for attr in attrs if attr.get("http.route") == "/items/{item_id}")
    assert captured["http.response.status_code"] == 500
    assert captured["error.type"] == "ValueError"
    assert all(attr.get("http.route") != "/health" for attr in attrs)
    telemetry = repr([(dict(span.attributes or {}), span.events) for span in exporter.exported_spans])
    assert "private-query-probe" not in telemetry
    assert "private-header-probe" not in telemetry
    assert "private-body-and-error-probe" not in telemetry
