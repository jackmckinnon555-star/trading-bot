"""P.41.A.3 — auto-capture middleware for /api/* failures.

When a backend route returns 4xx/5xx (excluding noise: 401 auth,
422 validation, 404 on agent's own paths), write a row to
`agent_inbox` so the operator can click "🤖 Fix this →" in the
Support drawer to spawn an agent session pre-loaded with the
failure context.

Throttling: per-path, 5 rows per hour (count_recent_for_path).
Without this, an error storm would saturate the inbox in seconds.

Per-spec, P.41.A.3 ships the capture only — auto-spawn from inbox
to agent session is operator-explicit (next P.41.B step). Keeps
the operator in the loop while the trust gradient is still being
calibrated.
"""
from __future__ import annotations

import structlog
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

log = structlog.get_logger("middleware.error_capture")


# Status codes we DO NOT enqueue: auth (operator-driven), validation
# (user-error), method-not-allowed (client-error), and the agent's
# own diagnostic paths (avoid feedback loops).
_SKIP_STATUS = {401, 405, 422}
_SKIP_PATH_PREFIXES = (
    "/api/support/",       # avoid feedback loops on the support agent's own surface
    "/api/audit/",          # operators query audit constantly; noise
    "/api/timemachine/",    # similar, read-only inspection
    "/api/health",          # noisy + uninteresting
    "/api/metrics",
    "/api/quotas",
    "/api/cache",
    "/api/alerts",
)


def _should_capture(path: str, status_code: int) -> bool:
    if not path.startswith("/api/"):
        return False
    if status_code < 400:
        return False
    if status_code in _SKIP_STATUS:
        return False
    return all(not path.startswith(prefix) for prefix in _SKIP_PATH_PREFIXES)


class ErrorCaptureMiddleware(BaseHTTPMiddleware):
    """Captures 4xx/5xx on /api/* and writes throttled rows to
    `agent_inbox`. Read-only on the request — never modifies the
    response or the request body."""

    async def dispatch(self, request: Request, call_next) -> Response:
        response: Response = await call_next(request)
        try:
            await self._maybe_enqueue(request, response)
        except Exception as e:
            log.warning("error_capture.enqueue_err", err=str(e))
        return response

    async def _maybe_enqueue(self, request: Request, response: Response) -> None:
        path = request.url.path
        sc = response.status_code
        if not _should_capture(path, sc):
            return

        repo = getattr(request.app.state, "agent_inbox_repo", None)
        if repo is None:
            return

        # Per-path 5/hr throttle
        try:
            recent = await repo.count_recent_for_path(path, hours=1)
        except Exception:
            recent = 0
        if recent >= 5:
            return

        source = "5xx" if sc >= 500 else "4xx"
        payload = {
            "method": request.method,
            "path": path,
            "query": str(request.url.query)[:500],
            "status_code": sc,
            "client": (request.client.host if request.client else None),
        }
        try:
            await repo.create(
                source=source,
                path=path,
                status_code=sc,
                payload=payload,
            )
        except Exception as e:
            log.warning("error_capture.create_err", err=str(e), path=path, sc=sc)
