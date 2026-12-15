"""P.100 — every route decorator is still attached to the function it names.

Found by the integration suite, not by review: inserting the P.0.5
`_restore_kill_state` helper directly under `@router.post("/api/control/restart")`
moved the decorator OFF `soft_restart` and ONTO the helper. FastAPI read the
helper's `(state, kill_switch, orchestrator)` parameters as required query
params, so the route answered 422 to every call — the operator's "Restart
broker" control was dead, and the kill-state rehydration it was added for
never ran through the route. Nothing in the unit suite noticed because every
unit test calls `soft_restart()` directly.

This pins the specific binding AND the class: no route may expose an internal
object name as a request parameter.
"""
from __future__ import annotations

from fastapi.routing import APIRoute

from app import main as main_mod

# Parameter names that only ever mean an injected internal object. A route
# exposing one of these is a decorator attached to the wrong function.
_INTERNAL_PARAM_NAMES = {
    "state",
    "kill_switch",
    "orchestrator",
    "executor",
    "repo",
    "engine_state_repo",
    "trades_repo",
    "audit_logger",
    "broker",
    "alpaca",
}


def _routes():
    app = main_mod.create_app()
    return [r for r in app.routes if isinstance(r, APIRoute)]


def test_control_restart_routes_to_the_restart_endpoint():
    # P.103 round 25 (API-2) — the route is a thin wrapper now: it calls
    # `soft_restart` and turns a failed rebuild into a 503 (the teardown has
    # already run, so a 200 told the caller nothing was wrong). The binding
    # this file exists to pin is unchanged: the decorator must sit on the
    # endpoint, never slide onto a helper.
    matches = [
        r for r in _routes()
        if r.path == "/api/control/restart" and "POST" in (r.methods or set())
    ]
    assert len(matches) == 1, [r.path for r in matches]
    assert matches[0].endpoint.__name__ == "restart_engine"
    # and the internal API it wraps is still importable + not itself a route.
    from app.api.settings import soft_restart

    assert callable(soft_restart)
    assert "soft_restart" not in {r.endpoint.__name__ for r in _routes()}


def test_the_kill_state_helper_is_not_a_route():
    names = {r.endpoint.__name__ for r in _routes()}
    assert "_restore_kill_state" not in names


def test_no_route_exposes_an_internal_object_as_a_request_param():
    offenders = []
    for r in _routes():
        for p in r.dependant.query_params + r.dependant.path_params:
            if p.name in _INTERNAL_PARAM_NAMES:
                offenders.append((sorted(r.methods or []), r.path, p.name,
                                  r.endpoint.__name__))
    assert not offenders, offenders


def test_no_private_helper_is_bound_as_a_route():
    """A leading-underscore function is a helper by convention; one bound to
    a route is almost certainly a decorator that slid onto the wrong def."""
    # The SPA shell's own two handlers are deliberately private — they serve
    # index.html, not an API, and are registered by create_app itself.
    allowed = {("/", "_spa_root"), ("/{full_path:path}", "_spa_catchall")}
    bound = sorted(
        (r.path, r.endpoint.__name__) for r in _routes()
        if r.endpoint.__name__.startswith("_")
        and (r.path, r.endpoint.__name__) not in allowed
    )
    assert not bound, bound
