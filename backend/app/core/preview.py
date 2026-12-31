"""Access boundary for the private application on an internet-facing Free instance."""
import hmac

from starlette.datastructures import Headers
from starlette.responses import Response

from app.core.config import settings

# Requests still awaiting a response. Uvicorn's own limit also counts finished request tasks and refused
# health checks well below its number, so it is kept only as a higher backstop. Measured: no errors at 24
# concurrent clients, database pool timeouts at 50.
MAX_IN_FLIGHT = 32


class PreviewGate:
    def __init__(self, app):
        self.app = app
        self.in_flight = 0

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            return await self.app(scope, receive, send)
        if scope["type"] != "http":
            return await send({"type": "websocket.close", "code": 1008})

        headers = Headers(scope=scope)
        path = scope["path"].rstrip("/")
        if path == "/health/live" and scope["method"] in {"HEAD", "GET"}:
            return await self.app(scope, receive, send)
        origins = headers.getlist("origin")
        if origins and origins != settings.cors_origins:
            return await Response(status_code=403)(scope, receive, send)
        keys = headers.getlist("x-north-preview")
        if (len(keys) != 1 or not settings.north_proxy_key or not hmac.compare_digest(
            keys[0].encode(), settings.north_proxy_key.encode()
        )):
            return await Response(status_code=404)(scope, receive, send)
        if path in {"/api/v1/security/users/invite", "/api/v1/security/mfa/setup"} or (
            path == "/api/v1/security/api-keys" and scope["method"] == "POST"
        ):
            return await Response(status_code=403)(scope, receive, send)
        return await self._bounded(scope, receive, send)

    async def _bounded(self, scope, receive, send):
        if self.in_flight >= MAX_IN_FLIGHT:
            return await Response(status_code=503, headers={"Retry-After": "1"})(scope, receive, send)
        self.in_flight += 1
        held = True

        def release():
            nonlocal held
            if held:
                held = False
                self.in_flight -= 1

        async def tracked_send(message):
            # Free the slot before the client can react to the end of the response.
            if message["type"] == "http.response.body" and not message.get("more_body", False):
                release()
            await send(message)

        try:
            await self.app(scope, receive, tracked_send)
        finally:
            release()
