"""CSRF protection: browser requests that change data must come from an allowed origin."""

from collections.abc import Iterable
from urllib.parse import urlsplit

from fastapi.responses import JSONResponse
from starlette.datastructures import Headers
from starlette.types import ASGIApp, Receive, Scope, Send

from app.core.logging import logger

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})

# Called by the gateway, never by a browser. Every delivery is authenticated by its HMAC signature instead.
EXEMPT_PATHS = frozenset({"/api/v1/webhooks/razorpay"})


def _referer_origin(referer: str) -> str:
    try:
        parts = urlsplit(referer)
    except ValueError:
        return ""
    return f"{parts.scheme}://{parts.netloc}".lower()


def is_trusted_source(headers: Headers, allowed_origins: frozenset[str]) -> bool:
    """Checks Origin, or Referer when there is no Origin, against the allowed origins.

    Browsers send Origin with every cross-site write. A request with neither header passes only if
    nothing else marks it as a browser request: curl and server-to-server calls carry no Sec-Fetch-Site
    and no cookies, so there is no login that another site could misuse.
    """
    if "*" in allowed_origins:  # refused at startup in production
        return True
    origin = headers.get("origin")
    if origin is not None:
        return origin.lower() in allowed_origins
    referer = headers.get("referer")
    if referer is not None:
        return _referer_origin(referer) in allowed_origins
    return "sec-fetch-site" not in headers and "cookie" not in headers


class OriginGuardMiddleware:
    """Answers 403 to state-changing requests from other origins before their body is read."""

    def __init__(self, app: ASGIApp, allowed_origins: Iterable[str]) -> None:
        self.app = app
        self.allowed_origins = frozenset(allowed_origins)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope["method"] not in SAFE_METHODS and scope["path"] not in EXEMPT_PATHS:
            headers = Headers(scope=scope)
            if not is_trusted_source(headers, self.allowed_origins):
                logger.warning(
                    "cross_origin_write_rejected",
                    method=scope["method"],
                    path=scope["path"],
                    origin=headers.get("origin", "")[:200],
                )
                response = JSONResponse(
                    status_code=403,
                    content={
                        "success": False,
                        "data": None,
                        "error": {
                            "code": "ORIGIN_NOT_ALLOWED",
                            "message": "This origin may not change data. Add the dashboard's address to CORS_ORIGINS.",
                            "details": None,
                        },
                    },
                )
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)
