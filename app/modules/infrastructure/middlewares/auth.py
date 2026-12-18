from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from app.core.config import settings
from app.core.logging import logger
from app.core.security import decode_token

# Public paths that don't require authentication
PUBLIC_PATHS = {
    "/",
    "/index.html",
    "/dashboard.html",
    "/docs",
    "/redoc",
    "/openapi.json",
    "/favicon.ico",
    "/auth/login",
    "/pricing/preview",
    "/settings/menu-checkout",
    "/health",
}

# Paths that allow prefix matching (like WebSockets)
PUBLIC_PREFIXES = {
    "/docs",
    "/redoc",
    "/openapi.json",
    "/orders/ws",
    "/customer-auth",
}


class AuthMiddleware:
    """
    Pure ASGI Middleware for robust handling of both HTTP and WebSockets.
    BaseHTTPMiddleware is avoided here because it often interferes with 
    WebSocket handshake propagation in some ASGI environments.
    """
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")
        
        # ─── 0. WebSocket Bypass ───
        if scope["type"] == "websocket" or path.startswith("/orders/ws"):
            logger.debug("WebSocket authentication delegated to channel handler path=%s", path)
            await self.app(scope, receive, send)
            return

        # For HTTP requests, we wrap them in a Request object for easier handling
        request = Request(scope, receive)
        method = request.method

        # The bundled frontend also contains a static OpenAPI export.
        if not settings.docs_enabled and path.rstrip("/").lower() in {
            "/docs", "/docs/oauth2-redirect", "/redoc", "/openapi.json",
        }:
            response = JSONResponse(status_code=404, content={"detail": "Not Found"})
            await response(scope, receive, send)
            return

        if method == "POST" and path in {
            "/internal/delivery-registration/email", "/internal/delivery-registration/account",
        }:
            await self.app(scope, receive, send)
            return

        # ─── 1. Public Path Bypass ───
        if path in PUBLIC_PATHS:
            await self.app(scope, receive, send)
            return

        if path == "/metrics" and (
            not settings.is_production or bool(request.headers.get("x-metrics-token"))
        ):
            await self.app(scope, receive, send)
            return
            
        is_public_prefix = False
        for prefix in PUBLIC_PREFIXES:
            if path.startswith(prefix):
                is_public_prefix = True
                break
        
        if is_public_prefix:
            await self.app(scope, receive, send)
            return

        # ─── 2. Static / Media / Frontend Assets Bypass ───
        if path.startswith(("/static", "/media", "/assets", "/css", "/js", "/cashier", "/ui")):
            await self.app(scope, receive, send)
            return

        # ─── 3. Domain Logic Bypasses (GET menu, POST guest orders) ───
        if method == "GET" and (
            path.startswith(("/menu/categories", "/menu/products", "/offers", "/comments"))
        ):
            await self.app(scope, receive, send)
            return
        
        if method == "POST" and (
            path in ["/orders", "/orders/"] or
            path in ["/comments", "/comments/"]
        ):
             await self.app(scope, receive, send)
             return

        if method == "OPTIONS":
            await self.app(scope, receive, send)
            return

        # ─── 4. Standard Auth Check ───
        auth_header = request.headers.get("Authorization")
        if not auth_header or not auth_header.startswith("Bearer "):
            response = JSONResponse(
                status_code=401,
                content={
                    "detail": "Missing or invalid Authorization header",
                    "error_code": "AUTH_ERROR",
                },
            )
            await response(scope, receive, send)
            return

        token = auth_header.split(" ")[1]
        payload = decode_token(token)
        
        if payload is None:
            response = JSONResponse(
                status_code=401,
                content={
                    "detail": "Invalid or expired token",
                    "error_code": "AUTH_ERROR",
                },
            )
            await response(scope, receive, send)
            return

        # Inject state into request for later use in route handlers
        request.state.user_id = payload.get("user_id")
        request.state.username = payload.get("sub")
        request.state.user_role = payload.get("role")

        logger.debug("Authenticated request role=%s path=%s", payload.get("role"), path)

        await self.app(scope, receive, send)
