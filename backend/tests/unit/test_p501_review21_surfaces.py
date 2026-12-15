"""P.103 (round 21) — honest surfaces.

S2 (sleeves#1, claims#3, tests#4): a stored drawdown-throttle tier whose level
this mode's ladder does not know (a damaged or foreign name) still caps a lock
no higher than the strategy runs, but the throttle never recovers it and a
relaunch does not apply it (`reapply_active_tier` skips an unknown level).
Round 20's notes promised the tier's cut at a relaunch and a restore at its
recovery; the lock and unlock notes now say what happens.

CG3: the support agent's `get_health_tasks` tool and `/api/support/diagnose`
counted every not-alive heartbeat row as dead, so during a relaunch's grace
window they told the agent the drawdown throttle (a real-money safety loop)
was down. They now read each row as the dashboard's TASKS pill does.

P1 (positions-restart#0): the header and the equity-curve polls read the
mode twice; a switch landing between the reads paired one mode's baseline
with the other mode's equity (a fabricated ±$95,000). Each poll now reads the
mode once.

T5 (control): after a rebuild that failed and left no broker or executor,
the woken equity writer's heartbeat says not_wired.

Tests named "control" pass on the pre-P.103 code too; every other test fails
there for a behavioural reason.
"""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

import app.api.strategies as strategies_mod
import app.modules.risk.drawdown_throttle as dt
from app.api.strategies import SleeveLockIn, lock_sleeve, unlock_sleeve
from app.db.repos.heartbeat_repo import HeartbeatRow
from app.modules.analytics.account_equity import BASELINE_MAP_KEY, account_snapshot
from app.modules.support_agent.tools import dispatch
from tests.unit.test_p501_review6_sleeves import _Tom
from tests.unit.test_p501_review13_sleeves import _CopyRepo
from tests.unit.test_p501_review15_sleeves import _tom_req
from tests.unit.test_p501_review16_sleeves import (
    _HEALTHY,
    _relaunch,
    _sleeve,
    _state_of,
    _throttle,
)

THROTTLE = "drawdown_throttle_state"
LOCKS = "sleeve_operator_locks"
CUTS = "correlation_cuts_applied"
LEVELS = "correlation_cut_levels"
LEGACY = "DRAWDOWN_THROTTLE_LEGACY_40PCT"


@pytest.fixture(autouse=True)
def fresh_locks(monkeypatch) -> asyncio.Lock:
    lock = asyncio.Lock()
    monkeypatch.setattr(dt, "THROTTLE_STATE_LOCK", lock, raising=True)
    monkeypatch.setattr(strategies_mod, "_SLEEVE_OP_LOCK", asyncio.Lock(), raising=True)
    return lock


async def _lock(req: Any, pct: float) -> dict[str, Any]:
    return await asyncio.wait_for(lock_sleeve("TOM", SleeveLockIn(sleeve_pct=pct), req), 5)


async def _unlock(req: Any) -> dict[str, Any]:
    return await asyncio.wait_for(unlock_sleeve("TOM", req), 5)


def _unknown_note(lock: float, runs: float, cap_clause: str = "") -> str:
    return (
        f"lock recorded at {lock:.4f}; the strategy runs at {runs:.4f} because a "
        "drawdown-throttle tier is stored as active. That tier "
        f"({LEGACY}) is not one of this mode's drawdown levels, so the app "
        "cannot work out its cut and the throttle never recovers it or restores "
        "a sleeve for it. A relaunch does not apply it and runs the strategy at "
        f"no more than the lock{cap_clause}; until then it stays at {runs:.4f}, "
        "and a re-lock keeps it there while that tier is stored."
    )


async def _never_recovers(repo: Any, state: Any) -> None:
    thr, eq, _a = _throttle(repo, state, "PAPER")
    eq.rows = list(_HEALTHY)
    kinds = [(await asyncio.wait_for(thr.run_once(), 5)).kind
             for _ in range(thr.recovery_evals_required + 2)]
    assert "RECOVERY" not in kinds
    assert repo.data[THROTTLE]["active_level"] == LEGACY


# ───────────────── S2 — a stored tier this mode's ladder does not know ─────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "snap",
    [{"OTHER": 0.08}, {"TOM": 0.08, "OTHER": 0.08}],
    ids=["no-entry-for-the-strategy", "entry-for-the-strategy"],
)
async def test_a_lock_under_an_unknown_tier_promises_no_cut_and_no_recovery(snap):
    """PAPER, stored level DRAWDOWN_THROTTLE_LEGACY_40PCT (not on the
    ladder), TOM running at 0.04, lock 0.06: applied 0.04 (the tier is still
    held no higher than it runs). The note says the tier never recovers and
    a relaunch does not apply it; and so it is: the throttle never recovers,
    a re-lock stays at 0.04, and a relaunch runs TOM at the 0.06 lock.
    Round 20, no entry: 'a relaunch while the tier is active runs it at the
    tier's cut of the lock, and the tier's recovery then restores the lock';
    with an entry: 'When the tier recovers the strategy returns to the
    sleeve the tier recorded'."""
    repo = _CopyRepo({THROTTLE: _state_of("PAPER", LEGACY, snap)})
    tom, req = _tom_req(0.04, repo, "PAPER")

    out = await _lock(req, 0.06)

    assert out["applied_pct"] == pytest.approx(0.04)
    assert out["drawdown_tier_capped"] is True
    assert out["note"] == _unknown_note(0.06, 0.04)
    assert "recovery then restores" not in out["note"]
    assert "When the tier recovers" not in out["note"]

    await _never_recovers(repo, req.app.state)
    assert tom.sleeve_pct == pytest.approx(0.04)
    again = await _lock(req, 0.06)
    assert again["applied_pct"] == pytest.approx(0.04)
    state = await _relaunch(repo, "PAPER", _Tom)
    assert _sleeve(state, "TOM") == pytest.approx(0.06)


@pytest.mark.asyncio
async def test_a_lock_under_an_unknown_tier_and_a_correlation_cut_names_the_cut():
    """The same under a correlation cut at 0.05: a relaunch runs TOM at the
    cut, and the note says so. Round 20: 'the tier's cut of the correlation
    cut on it (0.0500, below the lock), and the tier's recovery then
    restores 0.0500'."""
    repo = _CopyRepo({
        THROTTLE: _state_of("PAPER", LEGACY, {"OTHER": 0.08}),
        CUTS: ["TOM"],
        LEVELS: {"TOM": {"level": 0.05, "design": 0.08, "on_lock": None}},
    })
    tom, req = _tom_req(0.04, repo, "PAPER")

    out = await _lock(req, 0.06)

    assert out["applied_pct"] == pytest.approx(0.04)
    assert out["note"] == _unknown_note(
        0.06, 0.04, " (the correlation cut on it, 0.0500)"
    )
    state = await _relaunch(repo, "PAPER", _Tom)
    assert _sleeve(state, "TOM") == pytest.approx(0.05)


@pytest.mark.asyncio
async def test_an_unlock_under_an_unknown_tier_promises_no_recovery():
    """TOM locked at 0.06 (pre-lock 0.08), then an unknown tier is stored:
    the unlock leaves the sleeve where it is and says the tier never
    recovers. Round 20: 'its RECOVERY snapshot now carries the pre-lock
    value and restores it when the drawdown clears'."""
    repo = _CopyRepo({})
    tom, req = _tom_req(0.08, repo, "PAPER")
    await _lock(req, 0.06)
    assert tom.sleeve_pct == pytest.approx(0.06)
    repo.data[THROTTLE] = _state_of("PAPER", LEGACY, {"TOM": 0.06, "OTHER": 0.08})

    out = await _unlock(req)

    assert tom.sleeve_pct == pytest.approx(0.06)
    assert out["note"].startswith(
        "lock released; a drawdown-throttle tier is stored as active, so the "
        f"sleeve is left where it is. That tier ({LEGACY}) is not one of this "
        "mode's drawdown levels, so the throttle never recovers it and nothing "
        "restores the pre-lock value"
    )
    # P.103 round 22 — the note now also names the remedy: the drawdown
    # override restores the sleeves the tier recorded (here the rewritten
    # pre-lock value).
    assert "a relaunch does not apply that tier. Clearing that tier with the drawdown override" in out["note"]
    # P.103 round 23 — updated: the note now ends with what the override
    # also does (it pauses the whole throttle for its cooldown).
    assert "this strategy's pre-lock value included." in out["note"]
    assert out["note"].endswith("restores every sleeve that tier recorded.")
    assert "when the drawdown clears" not in out["note"]


@pytest.mark.asyncio
async def test_a_known_tier_still_gets_the_tier_notes():
    """control — a stored level this mode's ladder knows keeps round 20's
    no-entry note (the tier's cut of the lock, restored at recovery). Passes
    on both."""
    repo = _CopyRepo({THROTTLE: _state_of("PAPER", "DRAWDOWN_THROTTLE_50PCT", {"OTHER": 0.08})})
    tom, req = _tom_req(0.04, repo, "PAPER")
    out = await _lock(req, 0.06)
    assert out["applied_pct"] == pytest.approx(0.04)
    assert "the tier's cut of the lock, and the tier's recovery then restores the lock" in out["note"]


# ───────────────── CG3 — the support agent reads loops like the dashboard ─────────────────


def _row(name: str, *, alive: bool, spawned: bool | None, in_grace: bool = False,
         safety: bool = False) -> HeartbeatRow:
    return HeartbeatRow(
        name=name, last_heartbeat_unix=0.0, last_heartbeat_iso="2026-09-15T14:00:00+00:00",
        expected_interval_s=300, alive=alive, spawned=spawned, in_grace=in_grace,
        safety=safety,
    )


_ROWS = [
    _row("drawdown_throttle", alive=False, spawned=True, in_grace=True, safety=True),
    _row("reconciler", alive=False, spawned=False, safety=True),
    _row("equity_writer_loop", alive=False, spawned=True, safety=True),
    _row("snapshot_loop", alive=True, spawned=True),
]


class _Repo:
    async def list_all(self):
        return list(_ROWS)


@pytest.mark.asyncio
async def test_the_tool_does_not_call_a_starting_or_idle_loop_dead():
    """Just after a relaunch: the drawdown throttle is inside its start-up
    grace, the reconciler is not run this session (DEMO), the equity writer
    is dead. The tool says one dead loop and names each state. Round 20:
    three dead (every not-alive row)."""
    from tests.unit.test_agent_tools_extended import _ctx

    res = await dispatch(_ctx(state=SimpleNamespace(heartbeat_repo=_Repo())),
                         "get_health_tasks", {})
    assert res.ok
    assert res.payload["n_dead"] == 1
    assert (res.payload["n_starting"], res.payload["n_idle"]) == (1, 1)
    states = {t["name"]: t["state"] for t in res.payload["tasks"]}
    assert states == {
        "drawdown_throttle": "starting",
        "reconciler": "idle",
        "equity_writer_loop": "dead",
        "snapshot_loop": "alive",
    }


@pytest.mark.asyncio
async def test_diagnose_hands_the_agent_each_loops_state(monkeypatch):
    """`/api/support/diagnose` passes each loop's state (and whether it is a
    safety loop) to the agent. Round 20: only name and alive."""
    import app.api.support as support_api

    seen: dict[str, Any] = {}

    class _Agent:
        async def diagnose(self, *, question, file_hints, health_signals):
            seen.update(health_signals)
            return SimpleNamespace(ok=True, answer=None, parse_error=None,
                                   governor_action="allow")

    monkeypatch.setattr(support_api, "_build_agent", lambda request: _Agent())
    req = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(heartbeat_repo=_Repo())))
    out = await support_api.diagnose(support_api.DiagnoseRequest(question="why?"), req)
    assert out["ok"] is True
    states = {t["name"]: (t["state"], t["safety"]) for t in seen["tasks"]}
    assert states == {
        "drawdown_throttle": ("starting", True),
        "reconciler": ("idle", True),
        "equity_writer_loop": ("dead", True),
        "snapshot_loop": ("alive", False),
    }


# ───────────────── P1 — each poll reads the mode once ─────────────────


class _ES:
    def __init__(self, store=None):
        self.store = dict(store or {})

    async def get(self, k):
        return self.store.get(k)

    async def set(self, k, v):
        self.store[k] = v


class _PaperBroker:
    venue = "paper"

    async def get_account(self):
        return SimpleNamespace(equity=100_000.0, last_equity=100_000.0)

    async def list_positions(self):
        return []


_MAP = {
    "PAPER": {"baseline": 100_000.0, "source": "config_default"},
    "LIVE": {"baseline": 5_000.0, "source": "broker_equity"},
}


@pytest.mark.asyncio
async def test_a_switch_during_a_header_poll_never_pairs_live_baseline_with_paper_equity():
    """PAPER on the built-in key ($100k); the LIVE baseline ($5k) is stored
    from an earlier session. The switch to LIVE lands while the header poll
    awaits today's realized P&L. Now: the PAPER baseline with the PAPER
    equity (total 0). Round 20: the LIVE $5k against the PAPER $100k — a
    live-looking +$95,000."""
    settings = SimpleNamespace(mode="PAPER", account_equity_baseline_default=100_000.0)
    es = _ES({BASELINE_MAP_KEY: dict(_MAP)})

    class _Trades:
        async def realized_pnl_today(self, source=None):
            settings.mode = "LIVE"
            return 0.0

        async def list_open(self, source=None):
            return []

    snap = await account_snapshot(
        alpaca=_PaperBroker(), engine_state_repo=es, settings=settings,
        trades_repo=_Trades(), credential_origin="builtin",
    )
    assert snap.baseline == 100_000.0
    assert snap.equity == 100_000.0
    assert snap.total_pnl == 0.0


@pytest.mark.asyncio
async def test_a_switch_during_an_equity_curve_poll_never_pairs_modes():
    """The switch lands while the equity curve reads the baseline. Now:
    PAPER rows against the PAPER baseline (0). Round 20: LIVE rows ($5k)
    against the PAPER baseline — -$95,000."""
    from app.api.equity_curve import _account_equity_series

    settings = SimpleNamespace(mode="PAPER", account_equity_baseline_default=100_000.0)

    class _FlipES(_ES):
        async def get(self, k):
            v = self.store.get(k)
            if k == BASELINE_MAP_KEY:
                settings.mode = "LIVE"
            return v

    es = _FlipES({BASELINE_MAP_KEY: dict(_MAP)})

    class _Rows:
        async def list_recent(self, limit=5000, mode=None):
            eq = 5_000.0 if mode == "LIVE" else 100_000.0
            return [SimpleNamespace(account_equity=eq, ts=datetime.now(UTC))]

    state = SimpleNamespace(
        equity_curve_repo=_Rows(), engine_state_repo=es, settings=settings,
        alpaca=_PaperBroker(), credential_origin="builtin",
        soft_restart_in_progress=False,
    )
    out = await _account_equity_series(SimpleNamespace(app=SimpleNamespace(state=state)), "1D")
    assert out and out[-1]["bot"] == 0.0


# ───────────────── T5 — the writer after a failed rebuild ─────────────────

NOT_WIRED = "not_wired: the engine has no broker or executor - no equity recorded"


@pytest.mark.timeout(300)
async def test_the_writer_says_not_wired_after_a_rebuild_that_left_no_engine(
    monkeypatch, tmp_path, no_real_side_effects
):
    """control (T5) — a rebuild tears the engine down and fails, leaving no
    broker, executor or orchestrator; it wakes the equity writer, whose next
    heartbeat says not_wired (round 19 read clean). Pins round 20's
    `_after_rebuild` wake. Passes on both."""
    import app.api.settings as settings_mod
    from app.lifespan import lifespan as lifespan_cm
    from tests.unit.test_p501_review20_loops import _equity_rows, _keyless_app

    monkeypatch.setenv("TRA_EQUITY_WRITER_BOOT_DELAY_S", "0")
    monkeypatch.setenv("TRA_EQUITY_WRITER_INTERVAL_S", "3600")
    app = await _keyless_app(monkeypatch, tmp_path, mode_env="DEMO")
    async with lifespan_cm(app):
        for _ in range(100):
            if await _equity_rows(app):
                break
            await asyncio.sleep(0.1)
        assert await _equity_rows(app) >= 1
        row0 = await app.state.heartbeat_repo.get("equity_writer_loop")
        saved = (app.state.alpaca, app.state.executor, app.state.orchestrator)

        async def _inner(request, state, settings):
            state.alpaca = None
            state.executor = None
            state.orchestrator = None
            raise RuntimeError("rebuild failed")

        monkeypatch.setattr(settings_mod, "_soft_restart_inner", _inner)
        with pytest.raises(RuntimeError):
            await settings_mod.soft_restart(SimpleNamespace(app=app))
        err = None
        for _ in range(100):
            await asyncio.sleep(0.1)
            r = await app.state.heartbeat_repo.get("equity_writer_loop")
            if r.last_heartbeat_unix > row0.last_heartbeat_unix:
                err = r.last_error
                break
        app.state.alpaca, app.state.executor, app.state.orchestrator = saved
    assert err is not None and NOT_WIRED in err
