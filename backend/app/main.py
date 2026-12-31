import logging
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.orm import Session

from app.api.deps import get_db, require_authenticated_by_default, require_role
from app.core.config import settings
from app.core.database import check_db_health
from app.core.exceptions import AppError
from app.core.logging import configure_logging
from app.core.middleware import RequestIdMiddleware, RequestLoggingMiddleware


if settings.north_preview:
    from app.api.v1.preview import router as api_v1_router
    from app.core.preview import PreviewGate
else:
    from app.api.v1.router import router as api_v1_router

configure_logging()
logger = logging.getLogger("app.main")


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info(f"Starting {settings.app_name} v{settings.app_version} ({settings.app_env})")
    yield
    # Return pooled connections on shutdown (no in-flight requests remain at this point).
    from app.core.database import engine
    engine.dispose()
    logger.info(f"Shutting down {settings.app_name}")


app = FastAPI(
    title=settings.app_name,
    version=settings.app_version,
    debug=settings.debug,
    lifespan=lifespan,
    openapi_url=None if settings.app_env.lower() == "production" else "/openapi.json",
)

# Middleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=not settings.north_preview,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"] if settings.north_preview else ["*"],
    allow_headers=["Authorization", "Content-Type", "X-Tenant-ID"] if settings.north_preview else ["*"],
)
app.add_middleware(RequestLoggingMiddleware)
app.add_middleware(RequestIdMiddleware)
if settings.north_preview:
    app.add_middleware(PreviewGate)


# Exception Handlers
@app.exception_handler(AppError)
async def app_error_handler(request: Request, exc: AppError):
    request_id = getattr(request.state, "request_id", None)
    headers = {"Retry-After": str(exc.retry_after)} if hasattr(exc, "retry_after") else None
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "error": {
                "code": exc.code,
                "message": exc.message,
                "request_id": request_id,
            }
        },
        headers=headers,
    )


@app.exception_handler(404)
async def not_found_handler(request: Request, exc: Exception):
    request_id = getattr(request.state, "request_id", None)
    return JSONResponse(
        status_code=404,
        content={
            "error": {
                "code": "RESOURCE_NOT_FOUND",
                "message": "Resource not found",
                "request_id": request_id,
            }
        },
    )


@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException):
    request_id = getattr(request.state, "request_id", None)
    code_map = {
        401: "AUTH_REQUIRED",
        403: "FORBIDDEN",
        404: "RESOURCE_NOT_FOUND",
        409: "CONFLICT",
        429: "RATE_LIMITED",
    }
    code = code_map.get(exc.status_code, "HTTP_ERROR")
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "error": {
                "code": code,
                "message": "Request refused" if settings.north_preview else str(exc.detail),
                "request_id": request_id,
            }
        },
    )


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    request_id = getattr(request.state, "request_id", None)
    errs = exc.errors()
    default_msg = "Invalid request body or parameters"
    message = errs[0].get("msg", default_msg) if errs and not settings.north_preview else default_msg
    return JSONResponse(
        status_code=422,
        content={
            "error": {
                "code": "VALIDATION_ERROR",
                "message": message,
                "request_id": request_id,
            }
        },
    )


@app.exception_handler(Exception)
async def generic_exception_handler(request: Request, exc: Exception):
    request_id = getattr(request.state, "request_id", None)
    if settings.north_preview:
        logger.error("Unhandled exception on [%s] (%s)", request_id, type(exc).__name__)
    else:
        logger.exception("Unhandled exception on [%s]", request_id)
    return JSONResponse(
        status_code=500,
        content={
            "error": {
                "code": "INTERNAL_ERROR",
                "message": "An unexpected error occurred",
                "request_id": request_id,
            }
        },
    )


@app.exception_handler(ProgrammingError)
async def database_programming_error(request: Request, exc: ProgrammingError):
    """The preview's database role reads only a few tables; say so instead of failing with a 500."""
    if settings.north_preview and getattr(exc.orig, "sqlstate", None) == "42501":
        request_id = getattr(request.state, "request_id", None)
        logger.warning("Feature unavailable to the preview database role on [%s]", request_id)
        return JSONResponse(status_code=503, content={"error": {
            "code": "FEATURE_UNAVAILABLE", "message": "This feature is not available in the private preview.",
            "request_id": request_id}})
    return await generic_exception_handler(request, exc)


# Health Check Endpoints
@app.get("/health")
def health():
    return {"data": {"status": "ok", "app": settings.app_name, "version": settings.app_version}}


@app.get("/health/live")
def live():
    return {"data": {"status": "alive"}}


@app.get("/health/ready")
def ready(db: Session = Depends(get_db)):
    db_healthy = check_db_health(db)
    if db_healthy:
        return {"data": {"status": "ready", "database": "connected"}}
    return JSONResponse(
        status_code=503,
        content={"data": {"status": "degraded", "database": "disconnected"}},
    )


@app.get("/health/deep")
def deep_health(
    db: Session = Depends(get_db),
    _admin=Depends(require_role("ADMIN")),
):
    """Administrative deep health (ADMIN or OWNER only). Probes subsystems and reports per-component status.

    Unauthenticated callers get a plain 401 with no infrastructure detail; use /health/live and
    /health/ready for orchestrator probes.
    """
    from app.reliability.health import DeepHealthEngine

    result = DeepHealthEngine(db).evaluate_deep_health()
    return {"data": result.model_dump(mode="json")}


# Mount API V1 Router
app.include_router(
    api_v1_router,
    prefix=settings.api_v1_prefix,
    dependencies=[Depends(require_authenticated_by_default)],
)
