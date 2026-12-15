"""P.72.R — the daily-loss-breaker loop task is ALWAYS created at boot.

The p45.0 gate only created the `_breaker_loop` task when a breaker
existed at boot. A dashboard-only boot (keyless LIVE — the built-in key
never powers LIVE) therefore never started the loop; a later runtime
soft_restart to PAPER/LIVE rebuilt a real breaker into
`app.state.daily_loss_breaker` that NO loop ever evaluated — the -5%
daily-loss circuit breaker was dead for the whole live session while the
UI showed everything green. The loop now always starts and reads
`app.state.daily_loss_breaker` fresh each cycle (idling while it's
None), so a later-wired breaker is picked up automatically.

These tests pin both sides of the removed gate.
"""
from __future__ import annotations

import asyncio

import pytest

from tests.integration.test_soft_restart_full_suite import _mk_app


def _breaker_task() -> asyncio.Task | None:
    return next(
        (
            t
            for t in asyncio.all_tasks()
            if t.get_name() == "daily_loss_breaker"
        ),
        None,
    )


@pytest.mark.asyncio
async def test_breaker_loop_task_created_on_dashboard_only_boot(
    monkeypatch, tmp_path
):
    """Keyless LIVE boots dashboard-only (orchestrator None → breaker
    None) — the loop task must exist anyway, idling until a soft_restart
    wires a breaker into app.state."""
    app = await _mk_app(tmp_path, monkeypatch, mode="LIVE")
    from app.lifespan import lifespan as lifespan_cm

    async with lifespan_cm(app):
        # Precondition: this really is the breaker-None boot path.
        assert app.state.daily_loss_breaker is None
        task = _breaker_task()
        assert task is not None, (
            "P.72.R regression: _breaker_loop task was not created on a "
            "dashboard-only boot — a later soft_restart to PAPER/LIVE "
            "would leave the daily-loss breaker evaluated by nobody"
        )
        # The loop must IDLE with a None breaker (boot-delay sleep), not
        # crash on the missing components.
        await asyncio.sleep(0.05)
        assert not task.done(), "breaker loop crashed on a None breaker"


@pytest.mark.asyncio
async def test_breaker_loop_task_created_with_wired_breaker(app):
    """The auto-DEMO boot (breaker wired) keeps the task too — both
    sides of the removed boot-time gate stay covered."""
    assert app.state.daily_loss_breaker is not None
    task = _breaker_task()
    assert task is not None and not task.done()
