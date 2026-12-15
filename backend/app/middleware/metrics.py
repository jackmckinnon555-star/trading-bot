"""Per-request HTTP latency log + X-Response-Time-Ms header."""
import time

import structlog
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request

log = structlog.get_logger("middleware.metrics")


class MetricsMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        start = time.perf_counter()
        try:
            response = await call_next(request)
            elapsed_ms = (time.perf_counter() - start) * 1000
            log.info(
                "http.request",
                method=request.method,
                path=str(request.url.path),
                status=response.status_code,
                latency_ms=round(elapsed_ms, 2),
            )
            response.headers["X-Response-Time-Ms"] = str(round(elapsed_ms, 2))
            return response
        except Exception:
            elapsed_ms = (time.perf_counter() - start) * 1000
            log.exception(
                "http.error",
                method=request.method,
                path=str(request.url.path),
                latency_ms=round(elapsed_ms, 2),
            )
            raise
