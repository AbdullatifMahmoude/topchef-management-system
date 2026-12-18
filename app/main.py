import hmac
import os
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text

from app.core.config import settings
from app.core.database import AsyncSessionLocal, engine
from app.core.enums import UserRole
from app.core.events import order_events_manager
from app.core.leader import global_leader_manager
from app.core.logfire_setup import configure_logfire
from app.core.logging import logger
from app.core.observability import ObservabilityMiddleware, metrics
from app.core.redis import redis_client
from app.core.security import decode_token
from app.core.token_blacklist import TokenBlacklist
from app.cors import add_cors_middleware
from app.modules.auth import register_auth
from app.modules.auth.repository import AuthRepository
from app.modules.comments import register_comments
from app.modules.customer import register_customer
from app.modules.infrastructure.middlewares.auth import AuthMiddleware
from app.modules.infrastructure.middlewares.error_handler import (
    ErrorHandlerMiddleware,
    register_error_handlers,
)
from app.modules.infrastructure.middlewares.security_headers import (
    SecurityHeadersMiddleware,
)
from app.modules.menu import register_menu
from app.modules.offer import register_offer
from app.modules.orders import register_orders
from app.modules.pricing import register_pricing
from app.modules.report import register_report
from app.modules.settings import register_settings
from app.modules.shifts import register_shifts
from app.modules.users import register_user

APP_ROLE = os.getenv("APP_ROLE", "all").lower()
_startup_executed = False




@asynccontextmanager
async def lifespan(app: FastAPI):
    global _startup_executed
    pid = os.getpid()
    if _startup_executed:
        yield
        return

    logger.info(f"[STARTUP] Initializing application [PID: {pid}]")
    # Database schema changes are applied exclusively through Alembic before
    # the application starts. Runtime DDL makes startup destructive and masks
    # missing deployment migrations.

    # 2. Infrastructure & Cache (Cloud Only)
    logger.info("[NETWORK] Connecting to Redis/Infrastructure...")
    if not redis_client.is_available:
        await redis_client.connect()
    logger.info("[NETWORK] Redis status: %s", redis_client.status_label)
    try:
        async with AsyncExitStack() as cleanup:
            cleanup.push_async_callback(redis_client.disconnect)
            if APP_ROLE in ("api", "all"):
                await order_events_manager.start()
                cleanup.push_async_callback(order_events_manager.stop)
            if APP_ROLE in ("worker", "all"):
                from app.modules.infrastructure.workers.sync_worker import (
                    init_global_workers,
                )

                init_global_workers()
                await global_leader_manager.start()
                cleanup.push_async_callback(global_leader_manager.stop)
            logger.info("[STARTUP] Application ready PID=%s role=%s", pid, APP_ROLE)
            _startup_executed = True
            yield
    finally:
        _startup_executed = False



app = FastAPI(
    title=settings.PROJECT_NAME,
    version=settings.VERSION,
    lifespan=lifespan,
    docs_url="/docs" if settings.docs_enabled else None,
    redoc_url="/redoc" if settings.docs_enabled else None,
    openapi_url="/openapi.json" if settings.docs_enabled else None,
)
register_error_handlers(app)

async def collect_health(db_engine=engine, cache=redis_client) -> tuple[int, dict]:
    try:
        async with db_engine.connect() as connection:
            await connection.execute(text("SELECT 1"))
    except Exception as exc:  # noqa: BLE001
        logger.error("Database health check failed: %s", exc)
        return 503, {"status": "unhealthy", "database": "disconnected", "redis": cache.status_label}

    redis_status = cache.status_label
    if cache.redis is not None:
        try:
            await cache.redis.ping()
        except Exception as exc:  # noqa: BLE001
            logger.warning("Redis health check failed: %s", exc)
            redis_status = "disconnected"
    status = "healthy" if redis_status == "connected" else "degraded"
    return 200, {"status": status, "database": "connected", "redis": redis_status}


@app.get("/health")
async def health_check():
    """
    Health check endpoint for the application.
    Used by the hosting platform to verify server readiness.
    """
    status_code, payload = await collect_health()
    return JSONResponse(status_code=status_code, content=payload)


@app.get("/metrics", include_in_schema=False)
async def application_metrics(request: Request):
    if settings.is_production:
        provided_token = request.headers.get("x-metrics-token", "")
        expected_token = (
            settings.METRICS_TOKEN.get_secret_value()
            if settings.METRICS_TOKEN is not None
            else ""
        )
        token_ok = bool(
            provided_token and expected_token and hmac.compare_digest(provided_token.encode(), expected_token.encode())
        )
        if not token_ok:
            auth_header = request.headers.get("Authorization", "")
            admin_ok = False
            if auth_header.startswith("Bearer "):
                bearer_token = auth_header.split(" ", 1)[1].strip()
                payload = decode_token(bearer_token)
                if payload and payload.get("role") == UserRole.ADMIN.value:
                    revoked = await TokenBlacklist().is_revoked(bearer_token)
                    if revoked is False:
                        async with AsyncSessionLocal() as session:
                            actor = await AuthRepository(session).get_user_by_id(payload["user_id"])
                            admin_ok = bool(actor and actor.is_active and actor.role == UserRole.ADMIN)
            if not admin_ok:
                return JSONResponse(
                    status_code=403,
                    content={"detail": "Metrics access forbidden", "error_code": "FORBIDDEN"},
                )
    return PlainTextResponse(metrics.render(), media_type="text/plain; version=0.0.4")

app.add_middleware(AuthMiddleware)
app.add_middleware(ErrorHandlerMiddleware)
app.add_middleware(SecurityHeadersMiddleware)
app.add_middleware(ObservabilityMiddleware)
add_cors_middleware(app)

register_auth(app)
register_menu(app)
register_user(app)
register_offer(app)
register_pricing(app)
register_orders(app)
register_customer(app)
register_settings(app)
register_comments(app)
register_report(app)
register_shifts(app)
configure_logfire(app)




frontend_path = os.path.join(os.path.dirname(__file__), "frontend")


@app.get("/")
def root():
    new_ui_index = os.path.join(frontend_path, "ui", "index.html")
    if os.path.exists(new_ui_index):
        return FileResponse(new_ui_index)
    index_file = os.path.join(frontend_path, "index.html")
    if os.path.exists(index_file):
        return FileResponse(index_file)
    return {"message": "Welcome to RMS API"}


def serve_react_ui(request: Request):
    subpath = request.path_params["subpath"]
    ui_root = Path(frontend_path, "ui").resolve()
    ui_index = ui_root / "index.html"
    if subpath:
        candidate = (ui_root / subpath).resolve()
        if candidate.is_relative_to(ui_root) and candidate.is_file():
            return FileResponse(candidate)
        if subpath.startswith("assets/"):
            return JSONResponse(status_code=404, content={"detail": "Asset not found", "error_code": "NOT_FOUND"})
    if ui_index.is_file():
        return FileResponse(ui_index)
    return JSONResponse(status_code=404, content={"detail": "UI bundle not found", "error_code": "NOT_FOUND"})


# Serve the SPA as a file route, outside the typed JSON API.
app.add_route("/ui/{subpath:path}", serve_react_ui, methods=["GET"], include_in_schema=False)


# Mount frontend last to avoid route shadowing
if os.path.exists(frontend_path):
    # Check if index.html exists to avoid mounting empty directories
    if os.path.exists(os.path.join(frontend_path, "index.html")):
        app.mount("/", StaticFiles(directory=frontend_path, html=True), name="frontend")
    else:
        logger.warning(f"Frontend path {frontend_path} exists but index.html is missing.")
else:
    logger.warning(f"Frontend path {frontend_path} not found. UI will not be served locally.")
