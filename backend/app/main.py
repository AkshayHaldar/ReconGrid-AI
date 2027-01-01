"""FastAPI Application Entrypoint for ReconGrid AI."""

from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, Request, Response, status
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api.v1.router import api_router
from app.core.config import settings
from app.core.database import init_db
from app.core.logging import logger, setup_logging
from app.core.origin_guard import OriginGuardMiddleware
from app.core.security import metrics_access_guard
from app.core.telemetry import CONTENT_TYPE_LATEST, get_latest_metrics, setup_telemetry


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup: configure logging and database schemas
    setup_logging()
    setup_telemetry()
    logger.info("recondgrid_api_starting", env=settings.ENV, test_mode=settings.IS_TEST_MODE)
    await init_db()
    logger.info("database_schema_initialized")
    yield
    # Shutdown
    logger.info("recongrid_api_shutting_down")


# The API schema is only published outside production.
PUBLISH_DOCS = settings.ENV != "production"

app = FastAPI(
    title="ReconGrid AI API",
    description="Autonomous settlement reconciliation and discrepancy-diagnostic engine for Razorpay merchants",
    version="0.1.0",
    lifespan=lifespan,
    docs_url="/docs" if PUBLISH_DOCS else None,
    redoc_url="/redoc" if PUBLISH_DOCS else None,
    openapi_url="/openapi.json" if PUBLISH_DOCS else None,
)

# The middleware added last runs first, so CORS answers preflights before the origin check.
app.add_middleware(OriginGuardMiddleware, allowed_origins=settings.CORS_ORIGINS)

# CORS Configuration: only what the dashboard (frontend/src/lib/api.ts) uses
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["GET", "POST"],
    allow_headers=["Content-Type"],
)


# Global Exception Handlers for Standardized Envelopes (CODE-STANDARDS.md §7)
@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException):
    if isinstance(exc.detail, dict):
        error_code = exc.detail.get("code", f"HTTP_{exc.status_code}")
        error_msg = exc.detail.get("message", "An error occurred.")
        error_details = exc.detail.get("hints") or exc.detail.get("details") or exc.detail.get("errors")
    else:
        error_code = f"HTTP_{exc.status_code}"
        error_msg = str(exc.detail)
        error_details = None

    return JSONResponse(
        status_code=exc.status_code,
        content={
            "success": False,
            "data": None,
            "error": {
                "code": error_code,
                "message": error_msg,
                "details": error_details,
            },
        },
    )


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        content={
            "success": False,
            "data": None,
            "error": {
                "code": "VALIDATION_ERROR",
                "message": "Invalid request schema or parameters",
                "details": exc.errors(),
            },
        },
    )


@app.exception_handler(Exception)
async def general_exception_handler(request: Request, exc: Exception):
    logger.error("unhandled_server_exception", error=str(exc), path=request.url.path)
    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        content={
            "success": False,
            "data": None,
            "error": {
                "code": "INTERNAL_SERVER_ERROR",
                "message": "An unexpected error occurred during reconciliation processing.",
                "details": str(exc) if (settings.ENV == "development" and settings.DEBUG_ERRORS) else None,
            },
        },
    )


# Mount API v1 Routes
app.include_router(api_router)


@app.get("/health", tags=["Health"])
async def health_check():
    return {"status": "ok", "service": "recongrid-ai-backend", "version": "0.1.0"}


@app.get(
    "/metrics",
    tags=["Observability"],
    dependencies=[Depends(metrics_access_guard)],
    summary="Prometheus reconciliation metrics",
    response_class=Response,
)
async def prometheus_metrics() -> Response:
    """Returns real-time Prometheus-compatible gauges, counters, and histograms."""
    return Response(
        content=get_latest_metrics(),
        media_type=CONTENT_TYPE_LATEST,
    )
