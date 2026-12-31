import logging
import time
import uuid

from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import Response

from app.core.config import settings

logger = logging.getLogger("app.middleware")

REQUEST_ID_HEADER = "X-Request-ID"


class RequestIdMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        request_id = None if settings.north_preview else request.headers.get(REQUEST_ID_HEADER)
        request_id = request_id or str(uuid.uuid4())
        request.state.request_id = request_id

        response = await call_next(request)
        response.headers[REQUEST_ID_HEADER] = request_id
        return response


class RequestLoggingMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        start_time = time.time()
        request_id = getattr(request.state, "request_id", "unknown")

        response = await call_next(request)

        process_time_ms = (time.time() - start_time) * 1000
        path = request.url.path
        if settings.north_preview:
            path = getattr(request.scope.get("route"), "path", "<unmatched>")
        logger.info(
            f"[{request_id}] {request.method} {path} "
            f"status={response.status_code} latency={process_time_ms:.2f}ms"
        )
        return response
