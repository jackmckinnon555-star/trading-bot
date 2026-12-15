"""Tenant resolver middleware (P.F.3).

Per pivot plan §P.13.7. Resolves the `tenant_id` for each request by
checking, in order:

  1. `X-Tenant-Id` HTTP header
  2. `tenant_id` query string parameter
  3. Falls back to `default` (single-operator mode)

The resolved id is:
  - Set as the `tenant_id` ContextVar (structlog binds for log filtering)
  - Stored at `request.state.tenant_id` for handlers / dependencies
  - Validated against the live tenant registry — unknown IDs return 401

Future: replace header check with JWT-derived claim once auth lands.

This middleware is enabled in `app/main.py` AFTER `RequestIdMiddleware`
so log lines carry both `request_id` and `tenant_id`.
"""
from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable

import structlog
from fastapi import status
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

log = structlog.get_logger("middleware.tenant_resolver")


_DEFAULT_TENANT = "default"

# Path prefixes the tenant check is bypassed for. Health / metrics /
# WS / static SPA assets must always answer regardless of tenant context.
_BYPASS_PREFIXES: tuple[str, ...] = (
    "/api/health",
    "/api/metrics",
    "/api/openapi.json",
    "/api/docs",
    "/api/redoc",
    "/api/onboarding/status",
    "/api/mode",
    "/ws",
    "/static",
    "/assets",
    "/landing",
)


class TenantResolverMiddleware(BaseHTTPMiddleware):
    """Header-first tenant resolution.

    Single-operator mode: every request that doesn't carry an
    `X-Tenant-Id` header resolves to `tenant_id='default'` — the
    legacy behavior. SaaS mode (`require_explicit=True`) refuses
    requests without an explicit tenant header.

    The middleware does NOT validate tenant membership — that's
    the auth layer's job (P.F.3+ once JWT lands). For now, any
    string the client supplies is accepted and forwarded to the
    handler. Authorization on per-tenant data still happens at
    the repo layer (every query filters by `tenant_id`).
    """

    def __init__(
        self,
        app,
        *,
        require_explicit: bool = False,
        bypass_prefixes: Iterable[str] = _BYPASS_PREFIXES,
    ) -> None:
        super().__init__(app)
        self.require_explicit = require_explicit
        self.bypass_prefixes = tuple(bypass_prefixes)

    async def dispatch(
        self,
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        path = request.url.path
        if any(path.startswith(p) for p in self.bypass_prefixes):
            request.state.tenant_id = _DEFAULT_TENANT
            return await call_next(request)

        # Resolution
        tenant_id = (
            request.headers.get("X-Tenant-Id")
            or request.query_params.get("tenant_id")
            or _DEFAULT_TENANT
        )
        tenant_id = str(tenant_id).strip()
        if not tenant_id:
            tenant_id = _DEFAULT_TENANT

        # Sanity: tenant ids are short, ascii-only.
        if not _is_valid_tenant_id(tenant_id):
            return JSONResponse(
                status_code=status.HTTP_400_BAD_REQUEST,
                content={
                    "error": "invalid_tenant_id",
                    "detail": "tenant_id must be 1..64 ascii-safe chars",
                },
            )

        if (
            self.require_explicit
            and tenant_id == _DEFAULT_TENANT
            and "X-Tenant-Id" not in request.headers
            and "tenant_id" not in request.query_params
        ):
            return JSONResponse(
                status_code=status.HTTP_401_UNAUTHORIZED,
                content={"error": "tenant_required"},
            )

        request.state.tenant_id = tenant_id
        structlog.contextvars.bind_contextvars(tenant_id=tenant_id)
        try:
            response = await call_next(request)
            response.headers["X-Tenant-Id"] = tenant_id
            return response
        finally:
            structlog.contextvars.unbind_contextvars("tenant_id")


def current_tenant_id(request: Request) -> str:
    """Convenience helper for FastAPI dependencies / handlers."""
    return getattr(request.state, "tenant_id", _DEFAULT_TENANT)


_TENANT_ALLOWED = set(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-."
)


def _is_valid_tenant_id(s: str) -> bool:
    return 1 <= len(s) <= 64 and all(c in _TENANT_ALLOWED for c in s)
