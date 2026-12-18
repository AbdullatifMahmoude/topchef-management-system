from starlette.types import ASGIApp, Message, Receive, Scope, Send


def _is_https_request(scope: Scope) -> bool:
    if scope.get("scheme") == "https":
        return True
    for name, value in scope.get("headers", ()):
        if name.lower() == b"x-forwarded-proto":
            return value.decode("latin-1").split(",", 1)[0].strip().lower() == "https"
    return False


class SecurityHeadersMiddleware:
    """Pure ASGI middleware that attaches baseline security response headers.

    Avoids BaseHTTPMiddleware so WebSocket upgrades are unaffected.
    """

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        is_https = _is_https_request(scope)

        async def send_with_headers(message: Message):
            if message["type"] == "http.response.start":
                raw_headers = list(message.get("headers", ()))
                existing = {name.lower() for name, _ in raw_headers}
                defaults: list[tuple[bytes, bytes]] = [
                    (b"x-content-type-options", b"nosniff"),
                    (b"x-frame-options", b"DENY"),
                    (b"referrer-policy", b"strict-origin-when-cross-origin"),
                    (b"permissions-policy", b"geolocation=(), microphone=(), camera=()"),
                ]
                if is_https:
                    defaults.append(
                        (b"strict-transport-security", b"max-age=31536000; includeSubDomains")
                    )
                for key, val in defaults:
                    if key not in existing:
                        raw_headers.append((key, val))
                message = {**message, "headers": raw_headers}
            await send(message)

        await self.app(scope, receive, send_with_headers)
