"""Request context middleware: request id, CSRF origin check, timing, access log."""

from __future__ import annotations

import logging
import time
import uuid
from urllib.parse import urlsplit

from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import Response

logger = logging.getLogger("securerag.access")

_UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
_SESSION_COOKIES = ("sr_access_token", "sr_refresh_token")


def _normalize_origin(raw: str | None) -> str:
    value = (raw or "").strip()
    if not value or value.lower() == "null":
        return ""
    parsed = urlsplit(value)
    if not parsed.scheme or not parsed.netloc:
        return ""
    return f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"


def _allowed_origins(request: Request) -> set[str]:
    allowed: set[str] = set()
    self_origin = _normalize_origin(f"{request.url.scheme}://{request.url.netloc}")
    if self_origin:
        allowed.add(self_origin)
    settings = getattr(request.app.state, "settings", None)
    if settings is not None:
        for entry in getattr(settings, "cors_origins_list", []) or []:
            norm = _normalize_origin(entry)
            if norm:
                allowed.add(norm)
        frontend = _normalize_origin(getattr(settings, "frontend_url", ""))
        if frontend:
            allowed.add(frontend)
    return allowed


def _is_csrf_origin_blocked(request: Request) -> bool:
    """Reject cross-site unsafe cookie-authenticated browser requests.

    Explicit Bearer requests and server-to-server callers without browser
    Origin/Referer/Sec-Fetch-Site headers are unaffected; cross-origin browser
    requests from untrusted sites (or opaque ``null`` origins) are denied.
    """
    if request.method.upper() not in _UNSAFE_METHODS:
        return False
    if request.headers.get("authorization"):
        return False
    if not any(request.cookies.get(name) for name in _SESSION_COOKIES):
        return False

    allowed = _allowed_origins(request)
    origin_header = request.headers.get("origin")
    if origin_header is not None:
        normalized = _normalize_origin(origin_header)
        return not normalized or normalized not in allowed

    referer_header = request.headers.get("referer")
    if referer_header is not None:
        normalized = _normalize_origin(referer_header)
        return not normalized or normalized not in allowed

    if request.headers.get("sec-fetch-site", "").strip().lower() == "cross-site":
        return True

    return False


class RequestContextMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        request_id = request.headers.get("x-request-id") or uuid.uuid4().hex
        request.state.request_id = request_id
        started = time.perf_counter()
        if _is_csrf_origin_blocked(request):
            logger.warning(
                "Blocked cross-site cookie request %s %s (origin=%r)",
                request.method,
                request.url.path,
                request.headers.get("origin"),
            )
            response: Response = JSONResponse(
                status_code=403,
                content={
                    "detail": "Cross-site request origin is not allowed.",
                    "error": {
                        "code": "CSRF_ORIGIN_DENIED",
                        "message": "Cross-site request origin is not allowed.",
                    },
                },
            )
        else:
            response = await call_next(request)
        duration_ms = (time.perf_counter() - started) * 1000
        response.headers["X-Request-ID"] = request_id
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        logger.info(
            "%s %s -> %s (%.1f ms)",
            request.method,
            request.url.path,
            response.status_code,
            duration_ms,
        )
        return response
