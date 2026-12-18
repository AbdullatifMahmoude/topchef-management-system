import os
from collections.abc import Awaitable, Callable

from fastapi import FastAPI, Request, Response


def configure_logfire(app: FastAPI) -> None:
    if not os.getenv("LOGFIRE_TOKEN", "").strip():
        return

    import logfire
    from opentelemetry.trace import SpanKind

    logfire.configure(
        service_name=os.getenv("LOGFIRE_SERVICE_NAME", "topchef-main"),
        console=False,
        inspect_arguments=False,
        distributed_tracing=False,
        add_baggage_to_attributes=False,
    )

    @app.middleware("http")
    async def trace_request(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        path = request.scope.get("path", "")
        if path in {"/health", "/metrics", "/favicon.ico"} or path.startswith(
            ("/assets/", "/static/", "/css/", "/js/", "/media/"),
        ):
            return await call_next(request)

        failure = None
        # Start with only the method so even a pending span carries no URL or user input.
        with logfire.span("HTTP {method}", method=request.method, _span_kind=SpanKind.SERVER) as span:
            span.set_attribute("http.request.method", request.method)
            try:
                response = await call_next(request)
            except Exception as exc:  # noqa: BLE001 - re-raise after the span closes to keep exception content private.
                failure = exc
                span.set_attribute("error.type", type(exc).__name__)
            route = getattr(request.scope.get("route"), "path", None)
            if route:
                span.set_attribute("http.route", route)
                span.message = f"{request.method} {route}"
            status_code = 500 if failure is not None else response.status_code
            span.set_attribute("http.response.status_code", status_code)
            if status_code >= 500:
                span.set_level("error")

        if failure is not None:
            raise failure
        return response
