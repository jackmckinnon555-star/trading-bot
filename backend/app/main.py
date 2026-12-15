"""FastAPI application factory.

Usage:
    uv run uvicorn app.main:create_app --factory --host 0.0.0.0 --port 8000

The factory pattern lets tests construct fresh apps in isolation.

Per T1 (desktop distribution): when `app/web_static/` exists (built
frontend bundle), the SPA is mounted at `/` and the same FastAPI server
delivers both API + UI on a single port. In dev mode without a built
bundle, only the API is served and the operator runs Vite separately.
"""
from __future__ import annotations

import sys
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.types import Scope

from app.api import (
    admin as admin_api,
)
from app.api import incidents as incidents_api
from app.api import (
    analytics_stats,
    audit,
    billing,
    health,
    learning,
    live_lock,
    optimizer,
    pending_review,
    reports,
    simulator,
    strategies,
    symbols,
    tenants,
    trades,
    training,
    ws,
)
from app.api import (
    backtest as backtest_api,
)
from app.api import (
    control as control_api,
)
from app.api import (
    earnings as earnings_api,
)
from app.api import (
    equity_curve as equity_curve_api,
)
from app.api import (
    events as events_api,
)
from app.api import (
    metrics as metrics_api,
)
from app.api import (
    mode as mode_api,
)
from app.api import (
    risk as risk_api,
)
from app.api import (
    settings as settings_api,
)
from app.api import (
    support as support_api,
)
from app.api import (
    timemachine as timemachine_api,
)
from app.config import Settings
from app.lifespan import lifespan
from app.logging_setup import setup_logging
from app.middleware.error_capture import ErrorCaptureMiddleware
from app.middleware.metrics import MetricsMiddleware
from app.middleware.request_id import RequestIdMiddleware
from app.middleware.tenant_resolver import TenantResolverMiddleware

# uvloop on Linux for 2-4x throughput vs default asyncio loop (Step 5 ref)
if sys.platform != "win32":
    try:
        import uvloop  # type: ignore[import-not-found]
        uvloop.install()
    except ImportError:
        pass


setup_logging()


def _resolve_web_static() -> Path | None:
    """Locate the bundled frontend dist.

    Order:
      1. `_MEIPASS/app/web_static` (PyInstaller --onefile)
      2. `<app pkg>/web_static` (alongside this file in dev / wheel)
    """
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidate = Path(meipass) / "app" / "web_static"
        if candidate.exists():
            return candidate
    here = Path(__file__).resolve().parent / "web_static"
    if here.exists():
        return here
    return None


# P.99 — an already-open window must land on the new UI after an upgrade.
# index.html names the hashed bundles, so it is revalidated on every load
# (before this it went out with no Cache-Control, and a window kept open
# through an install could keep running the old bundle); the hashed files
# under /assets never change for a given name, so they cache for a year.
_INDEX_HEADERS = {"Cache-Control": "no-cache"}
_IMMUTABLE_CACHE = "public, max-age=31536000, immutable"


class _ImmutableStaticFiles(StaticFiles):
    """`/assets` — Vite's content-hashed bundles: cacheable forever on a 200."""

    async def get_response(self, path: str, scope: Scope):  # type: ignore[override]
        response = await super().get_response(path, scope)
        if response.status_code == 200:
            response.headers["Cache-Control"] = _IMMUTABLE_CACHE
        return response


def create_app() -> FastAPI:
    settings = Settings()

    app = FastAPI(
        title="TRA Trading",
        description="TRA Trading desktop — algorithmic trading platform",
        version="0.1.0",
        lifespan=lifespan,
        docs_url="/api/docs",
        openapi_url="/api/openapi.json",
        redoc_url="/api/redoc",
    )
    app.state.settings = settings

    # Middleware (order matters: RequestId before Metrics so logs include request_id)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        # P.91 Batch 6 — PUT is on the list because `/api/risk/live-limits`
        # is a PUT; without it a cross-origin dashboard (cloud deploy, or
        # dev served from a different port) fails the preflight and the
        # operator can never edit their LIVE caps.
        allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
        allow_headers=["*"],
    )
    app.add_middleware(MetricsMiddleware)
    # P.41.A.3 — ErrorCaptureMiddleware writes 4xx/5xx /api/* responses
    # to agent_inbox so the support agent can pick them up. Registers
    # AFTER MetricsMiddleware (we want metrics regardless of capture)
    # but BEFORE RequestId so the captured payload includes the
    # request_id once propagated.
    app.add_middleware(ErrorCaptureMiddleware)
    # P.F.3 — TenantResolverMiddleware registers BEFORE RequestId so tenant
    # context is bound on the same logger record. `require_explicit=False`
    # keeps single-operator mode (no header → tenant=default).
    app.add_middleware(
        TenantResolverMiddleware,
        require_explicit=getattr(settings, "saas_require_tenant_header", False),
    )
    app.add_middleware(RequestIdMiddleware)
    # P.55 — dashboard password auth. Registered LAST → runs FIRST
    # (outermost): unauthorized 401s never reach ErrorCaptureMiddleware
    # (which would write every pre-login poll to agent_inbox). With no
    # TRA_DASHBOARD_PASSWORD set (the desktop default) it passes
    # everything through untouched.
    from app.middleware.auth import DashboardAuthMiddleware
    app.add_middleware(DashboardAuthMiddleware, settings=settings)
    # P.103 (G2) — registered after the auth middleware so it runs FIRST
    # (outermost): a state-changing /api request that a browser marks as
    # coming from another web site (or a DNS-rebinding name) is refused 403
    # before anything else sees it. See app/middleware/origin_guard.py.
    from app.middleware.origin_guard import OriginGuardMiddleware
    app.add_middleware(OriginGuardMiddleware, settings=settings)
    # P.103 round 22 (security#4) — outermost: every response, the guard's
    # 403 included, forbids framing by another site (clickjacking).
    from app.middleware.frame_guard import FrameGuardMiddleware
    app.add_middleware(FrameGuardMiddleware)

    # API routers — these MUST be registered before the SPA catch-all so
    # /api/* requests don't fall through to index.html.
    app.include_router(health.router)
    app.include_router(ws.router)
    app.include_router(trades.router)
    app.include_router(optimizer.router)
    app.include_router(training.router)
    app.include_router(reports.router)
    app.include_router(simulator.router)
    app.include_router(strategies.router)
    app.include_router(pending_review.router)
    app.include_router(settings_api.router)
    app.include_router(mode_api.router)
    app.include_router(metrics_api.router)
    # P.F — multi-tenant SaaS endpoints
    app.include_router(tenants.router)
    app.include_router(billing.router)
    # P.17 — audit log + LLM cost governor surface
    app.include_router(audit.router)
    # P.51 — live bot thought-process surface (in-memory ThoughtTrace)
    from app.api import thoughts as thoughts_api
    app.include_router(thoughts_api.router)
    # P.101 H — the pre-session checklist
    from app.api import session_brief as session_brief_api
    app.include_router(session_brief_api.router)
    # P.107 — the host login behaviour this app installed. The keep-alive
    # task silently undoes a deliberate Quit within 2 hours and no screen
    # in the app mentioned it existed, let alone offered an off switch.
    from app.api import autostart as autostart_api
    app.include_router(autostart_api.router)
    # P.20 — per-symbol chart history for the dashboard
    app.include_router(symbols.router)
    # P.21 — backtest results surface for the Strategy Lab visualizer
    app.include_router(backtest_api.router)
    # P.21.F3 — live-trading 7-check lock status
    app.include_router(live_lock.router)
    # P.91 — LIVE readiness actions (arm-today / enable toggle / quiz)
    from app.api import live_readiness as live_readiness_api
    app.include_router(live_readiness_api.router)
    # P.41.E E2 — preflight dry-run endpoint
    app.include_router(risk_api.router)
    # P.41.E E8 — admin diagnostic-bundle endpoint
    app.include_router(admin_api.router)
    # P.21.F7 — EDGAR + Finnhub event-stream health
    app.include_router(events_api.router)
    # P.21.F9 — upcoming earnings calendar
    app.include_router(earnings_api.router)
    # P.22.2 — performance-statistics surface
    app.include_router(analytics_stats.router)
    # P.92 — incident ledger + repair tickets.
    app.include_router(incidents_api.router)
    app.include_router(equity_curve_api.router)

    app.include_router(learning.router)

    # P.28.B2 — counterfactual fork verdicts surface
    from app.api import counterfactual as counterfactual_api
    app.include_router(counterfactual_api.router)

    app.include_router(timemachine_api.router)
    # P.22.E1 — engine control (kill / pause / resume / start)
    app.include_router(control_api.router)
    # P.40 — in-app support agent (Claude-powered diagnose + patch + feature)
    app.include_router(support_api.router)

    # P.41.H — BASELINE subsystem state / reset / recent-trades.
    from app.api import baseline as baseline_api
    app.include_router(baseline_api.router)

    # P.43 — federated-sync Phase 0: solo-mode identity + status.
    from app.api import federation as federation_api
    app.include_router(federation_api.router)

    # P.55 — dashboard login surface (cloud deploys; no-op locally).
    from app.api import auth as auth_api
    app.include_router(auth_api.router)

    # SPA — when a built frontend bundle is available, mount it at /.
    # Dev mode (Vite running on :5173) doesn't need this; production
    # PyInstaller bundles do.
    web_static = _resolve_web_static()
    if web_static is not None:
        app.mount(
            "/assets",
            _ImmutableStaticFiles(directory=web_static / "assets", check_dir=False),
            name="spa-assets",
        )

        @app.get("/", include_in_schema=False)
        async def _spa_root() -> FileResponse:
            return FileResponse(web_static / "index.html", headers=_INDEX_HEADERS)

        @app.get("/{full_path:path}", include_in_schema=False)
        async def _spa_catchall(full_path: str, request: Request):
            # API + WS routes already matched above; this catch-all serves
            # client-routed paths (/paper, /strategies, etc.) by returning
            # index.html. Static files (favicon.svg, fonts/*.woff2) get
            # served from the on-disk file when present.
            if full_path.startswith("api/") or full_path == "ws":
                return JSONResponse(
                    status_code=404,
                    content={"detail": f"unknown api route /{full_path}"},
                )
            on_disk = web_static / full_path
            if on_disk.is_file():
                return FileResponse(on_disk)
            return FileResponse(web_static / "index.html", headers=_INDEX_HEADERS)

    return app
