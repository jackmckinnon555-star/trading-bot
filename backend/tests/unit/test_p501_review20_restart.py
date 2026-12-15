"""P.101 review 20 (CRIT19-1, critical) — a mode switch must never mix two
accounts in the daily-loss breaker, the equity history or the P&L baseline.

A switch sets ``settings.mode`` a few seconds BEFORE soft_restart tears the
old broker and the old breaker down. Before round 20, in that window:

- the breaker loop saved the OLD account's equity as the NEW mode's starting
  equity for the whole ET day (PAPER -> LIVE: the live loss limits too loose
  by the ratio of the two accounts' equity);
- it judged the old LIVE breaker by the new mode's (PAPER) P&L against the
  live account's equity (LIVE -> PAPER: a false real-money flatten and a
  7-day kill flag);
- a mode flip landing mid-cycle scoped the realized read / stamped the row
  with the NEW mode while the broker read was the OLD account's;
- the equity writer stamped the new mode on the old account's equity;
- the header / equity curve seeded a first LIVE baseline from the PAPER
  account, permanently, and a header poll during the rebuild (credential
  origin cleared) stamped the $100k default over an own-key PAPER account;
- a P&L reset during the switch rebased the new mode on the old account.

The boot tests use a dashboard-only lifespan with 1 s breaker / equity-writer
cadences (the harness of tests/integration/test_p28a_lifespan_periodic_loops
.py) and arrange app.state with synchronous assignments only, so no await
separates them. Each test FAILS on the pre-round-20 code (shown in its
docstring) except those labelled control.
"""
from __future__ import annotations

import asyncio
import time
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
import pytest_asyncio

# ─────────────────────────────── boot harness ───────────────────────────────


@pytest_asyncio.fixture
async def app_fast(monkeypatch, tmp_path, no_real_side_effects):
    monkeypatch.setenv("ALPACA_KEY", "")
    monkeypatch.setenv("ALPACA_SECRET", "")
    monkeypatch.setenv("MODE", "")
    monkeypatch.setenv("DEMO_REPLAY_LOOP", "0")
    monkeypatch.setenv("TRA_BREAKER_BOOT_DELAY_S", "0")
    monkeypatch.setenv("TRA_BREAKER_INTERVAL_RTH_S", "1")
    monkeypatch.setenv("TRA_BREAKER_INTERVAL_OFF_HOURS_S", "1")
    monkeypatch.setenv("TRA_EQUITY_WRITER_BOOT_DELAY_S", "0")
    monkeypatch.setenv("TRA_EQUITY_WRITER_INTERVAL_S", "1")
    url = f"sqlite+aiosqlite:///{tmp_path / 'app.db'}"
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.chdir(tmp_path)
    from app.config import Settings
    from app.db.models import Base
    from app.db.session import Database
    from app.lifespan import lifespan as lifespan_cm
    from app.main import create_app

    pre = await Database.connect(url)
    await pre.run_pragmas()
    async with pre.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await pre.close()
    app = create_app()
    app.state.settings = Settings(
        alpaca_key="", alpaca_secret="", mode="",
        demo_replay_loop=False, database_url=url,
    )
    async with lifespan_cm(app):
        yield app


class _PaperBroker:
    venue = "paper"
    equity = 100_000.0

    def __init__(self, on_account=None):
        self.on_account = on_account

    async def get_account(self):
        if self.on_account is not None:
            cb, self.on_account = self.on_account, None
            cb()
        return SimpleNamespace(equity=self.equity, last_equity=self.equity)

    async def list_positions(self):
        return []

    async def list_orders(self, **_k):
        return []


class _LiveBroker(_PaperBroker):
    venue = "live"
    equity = 5_000.0


async def _beats(app, name: str, n: int, timeout: float = 20.0) -> None:
    """Wait until the loop's heartbeat has advanced ``n`` times."""
    hb = app.state.heartbeat_repo
    row = await hb.get(name)
    last = row.last_heartbeat_unix if row is not None else 0.0
    seen = 0
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        await asyncio.sleep(0.1)
        row = await hb.get(name)
        if row is not None and row.last_heartbeat_unix > last:
            last = row.last_heartbeat_unix
            seen += 1
            if seen >= n:
                return
    raise AssertionError(f"{name} did not beat {n} times in {timeout}s")


async def _quiesce_breaker(app) -> None:
    """No breaker for one full cycle, so no cycle of the previous phase is
    still in flight when the next phase arranges app.state."""
    app.state.daily_loss_breaker = None
    app.state.soft_restart_in_progress = False
    await _beats(app, "breaker_loop", 2)
    await app.state.engine_state_repo.set("starting_equity", None)


def _spied_breaker(mode, *, kills=None, evals=None):
    from app.modules.risk.daily_loss_breaker import DailyLossBreaker

    async def _kill(reason):
        if kills is not None:
            kills.append(reason)

    async def _pause():
        return None

    br = DailyLossBreaker(engage_kill=_kill, pause=_pause, mode=mode)
    orig = br.evaluate

    async def _spy(**kw):
        if evals is not None:
            evals.append(kw)
        return await orig(**kw)

    br.evaluate = _spy
    return br


# ──────────────────────────── breaker loop (boot) ────────────────────────────


@pytest.mark.timeout(240)
@pytest.mark.asyncio
async def test_the_breaker_never_evaluates_or_seeds_across_two_accounts(
    app_fast, monkeypatch
):
    """Three phases, one boot.

    1. LIVE -> PAPER teardown window: settings.mode already PAPER, rebuild
       flag set, the OLD live broker ($5k) and the OLD LIVE breaker still on
       app.state, PAPER realized -$500. Pre-round-20: evaluate(starting=5000,
       realized=-500) = -10% fired engage_kill('DAILY_LOSS_10PCT_7D') and the
       7-day kill flag, and cached {PAPER, 5000}. Now: nothing evaluated,
       nothing cached, no kill, no note (a rebuild skip is not an error).
    2. PAPER -> LIVE window: mode LIVE, flag set, the old paper broker
       ($100k) and PAPER breaker. Pre-round-20: cached {LIVE, 100000} for the
       whole ET day. Now: nothing cached, nothing evaluated.
    3. Outside a rebuild (flag clear) a LIVE breaker with a paper broker is
       reported on the heartbeat (mode_mismatch ... PAPER account), not
       evaluated. Pre-round-20: cached {LIVE, 100000} and evaluated."""
    from app.modules.risk.daily_loss_breaker import DailyLossBreaker

    app = app_fast
    es = app.state.engine_state_repo
    kills: list = []
    flags: list = []
    evals: list = []

    async def _flag(self, **kw):
        flags.append(kw.get("reason"))

    monkeypatch.setattr(DailyLossBreaker, "_write_or_skip_kill_flag", _flag)

    async def _realized(source=None):
        return -500.0 if str(source or "").upper() == "PAPER" else 0.0

    monkeypatch.setattr(app.state.trades_repo, "realized_pnl_today", _realized)

    # ── phase 1: LIVE -> PAPER teardown window
    await _quiesce_breaker(app)
    br = _spied_breaker("LIVE", kills=kills, evals=evals)
    app.state.settings.mode = "PAPER"
    app.state.soft_restart_in_progress = True
    app.state.alpaca = _LiveBroker()
    app.state.daily_loss_breaker = br
    await _beats(app, "breaker_loop", 3)
    assert evals == []
    assert kills == []
    assert flags == []
    assert await es.get("starting_equity") is None
    row = await app.state.heartbeat_repo.get("breaker_loop")
    assert row.last_error is None  # a skip during a rebuild writes no note

    # ── phase 2: PAPER -> LIVE window
    await _quiesce_breaker(app)
    evals.clear()
    br = _spied_breaker("PAPER", kills=kills, evals=evals)
    app.state.settings.mode = "LIVE"
    app.state.soft_restart_in_progress = True
    app.state.alpaca = _PaperBroker()
    app.state.daily_loss_breaker = br
    await _beats(app, "breaker_loop", 3)
    assert evals == []
    assert await es.get("starting_equity") is None

    # ── phase 3: a broker of another mode outside a rebuild
    await _quiesce_breaker(app)
    evals.clear()
    br = _spied_breaker("LIVE", kills=kills, evals=evals)
    app.state.settings.mode = "LIVE"
    app.state.soft_restart_in_progress = False
    app.state.alpaca = _PaperBroker()
    app.state.daily_loss_breaker = br
    await _beats(app, "breaker_loop", 3)
    assert evals == []
    assert await es.get("starting_equity") is None
    row = await app.state.heartbeat_repo.get("breaker_loop")
    assert row.last_error is not None
    assert row.last_error.startswith("mode_mismatch")
    assert "PAPER account" in row.last_error
    assert kills == []

    app.state.daily_loss_breaker = None
    app.state.alpaca = None


@pytest.mark.timeout(240)
@pytest.mark.asyncio
async def test_a_consistent_pair_still_evaluates_and_a_mid_cycle_switch_keeps_the_cycles_mode(
    app_fast, monkeypatch
):
    """1. CONTROL (passes before and after round 20): a same-mode rebuild
       (flag set, PAPER mode, PAPER breaker, paper broker) still evaluates
       and caches {PAPER, 100000} — the guard never loosens the breaker.
    2. A switch landing INSIDE a cycle (the broker's get_account flips
       settings.mode to LIVE): the cycle stays on the mode it started with.
       Pre-round-20: the realized read was scoped to 'LIVE' after the
       starting equity was read from the paper account."""
    app = app_fast
    es = app.state.engine_state_repo
    evals: list = []
    sources: list = []
    real_realized = app.state.trades_repo.realized_pnl_today

    async def _realized(source=None):
        sources.append(source)
        return await real_realized(source=source)

    monkeypatch.setattr(app.state.trades_repo, "realized_pnl_today", _realized)
    # The equity writer shares app.state.alpaca: left unwired (no executor)
    # it neither reads the broker (whose flip fires on the first
    # get_account) nor the realized P&L this test records.
    app.state.executor = None

    # ── phase 1 (control)
    await _quiesce_breaker(app)
    br = _spied_breaker("PAPER", evals=evals)
    app.state.settings.mode = "PAPER"
    app.state.soft_restart_in_progress = True
    app.state.alpaca = _PaperBroker()
    app.state.daily_loss_breaker = br
    await _beats(app, "breaker_loop", 3)
    assert evals, "a consistent pair must still be evaluated during a rebuild"
    cache = await es.get("starting_equity")
    assert cache["mode"] == "PAPER" and cache["value"] == 100_000.0

    # ── phase 2: the switch lands inside the cycle
    await _quiesce_breaker(app)
    sources.clear()

    def _flip():
        app.state.settings.mode = "LIVE"
        app.state.soft_restart_in_progress = True

    br = _spied_breaker("PAPER", evals=evals)
    app.state.settings.mode = "PAPER"
    app.state.soft_restart_in_progress = False
    app.state.alpaca = _PaperBroker(on_account=_flip)
    app.state.daily_loss_breaker = br
    await _beats(app, "breaker_loop", 3)
    assert sources, "the cycle that saw the flip read realized P&L"
    assert sources[0] == "PAPER"
    cache = await es.get("starting_equity")
    assert cache["mode"] == "PAPER" and cache["value"] == 100_000.0

    app.state.daily_loss_breaker = None
    app.state.alpaca = None
    app.state.soft_restart_in_progress = False


# ─────────────────────────── equity writer (boot) ───────────────────────────


@pytest.mark.timeout(240)
@pytest.mark.asyncio
async def test_the_equity_writer_stamps_the_mode_it_read_the_broker_with(app_fast):
    """1. A switch lands during the writer's get_account: nothing is
       recorded for that cycle, its reads were the old engine's account
       (LOOPS19-9; the first round-20 fix recorded the row under the mode
       the cycle started with). Pre-round-20: a LIVE row holding the PAPER
       account's $100k equity.
    2. Outside a rebuild, a broker of another mode (mode LIVE, paper
       broker): no row, and the heartbeat says why. Pre-round-20: a LIVE
       row from the paper account."""
    app = app_fast
    repo = app.state.equity_curve_repo
    # No breaker: its loop would read the broker too (the flip fires once).
    app.state.daily_loss_breaker = None
    app.state.executor = SimpleNamespace(trades=app.state.trades_repo)

    # ── phase 1
    def _flip():
        app.state.settings.mode = "LIVE"
        app.state.soft_restart_in_progress = True

    app.state.settings.mode = "PAPER"
    app.state.soft_restart_in_progress = False
    app.state.alpaca = _PaperBroker(on_account=_flip)
    await _beats(app, "equity_writer_loop", 3)
    assert app.state.settings.mode == "LIVE", "precondition: the writer read the broker"
    assert await repo.latest_account_equity(mode="LIVE") is None
    assert await repo.latest_account_equity(mode="PAPER") is None

    # ── phase 2
    app.state.settings.mode = "LIVE"
    app.state.soft_restart_in_progress = False
    app.state.alpaca = _PaperBroker()
    await _beats(app, "equity_writer_loop", 3)
    assert await repo.latest_account_equity(mode="LIVE") is None
    row = await app.state.heartbeat_repo.get("equity_writer_loop")
    assert row.last_error is not None and "mode_mismatch" in row.last_error

    app.state.alpaca = None
    app.state.executor = None


# ─────────────────────────────── unit (no boot) ───────────────────────────────


class _Repo:
    def __init__(self, **initial):
        self.d: dict = dict(initial)

    async def get(self, key):
        return self.d.get(key)

    async def set(self, key, value):
        self.d[key] = value


def _settings(mode, **kw):
    base = dict(
        mode=mode,
        demo_starting_equity=50_000.0,
        account_equity_baseline_default=100_000.0,
    )
    base.update(kw)
    return SimpleNamespace(**base)


class _Venue:
    def __init__(self, venue, equity):
        self.venue = venue
        self._eq = equity

    async def get_account(self):
        return SimpleNamespace(equity=self._eq, last_equity=self._eq)

    async def list_positions(self):
        return []


@pytest.mark.asyncio
async def test_a_first_live_baseline_is_never_seeded_from_another_modes_broker():
    """Pre-round-20: persisted {'LIVE': 250000, broker_equity} from a
    paper-venue broker (a header poll inside a PAPER->LIVE switch). The
    mismatched broker's equity (250k) differs from the config default
    (100k) so the two outcomes are told apart."""
    from app.modules.analytics.account_equity import (
        BASELINE_MAP_KEY,
        get_or_init_baseline,
    )

    repo = _Repo()
    b = await get_or_init_baseline(
        engine_state_repo=repo,
        settings=_settings("LIVE"),
        alpaca=_Venue("paper", 250_000.0),
    )
    assert b == 100_000.0  # the config default, unpersisted
    assert BASELINE_MAP_KEY not in repo.d
    # the live account itself then seeds it
    b = await get_or_init_baseline(
        engine_state_repo=repo,
        settings=_settings("LIVE"),
        alpaca=_Venue("live", 5_000.0),
    )
    assert b == 5_000.0
    assert repo.d[BASELINE_MAP_KEY]["LIVE"]["source"] == "broker_equity"
    # own-key PAPER with a live broker: nothing persisted for PAPER
    b = await get_or_init_baseline(
        engine_state_repo=repo,
        settings=_settings("PAPER"),
        alpaca=_Venue("live", 5_000.0),
        credential_origin="user",
    )
    assert "PAPER" not in repo.d[BASELINE_MAP_KEY]


@pytest.mark.asyncio
async def test_a_header_poll_during_a_rebuild_persists_no_baseline():
    """soft_restart clears credential_origin and nulls/replaces the broker
    for the length of the rebuild. Pre-round-20 a header poll then stamped
    {'PAPER': 100000, config_default} permanently — over an own-key paper
    account (e.g. $25k) that had no PAPER baseline yet."""
    from app.api import analytics_stats
    from app.modules.analytics.account_equity import BASELINE_MAP_KEY

    repo = _Repo()
    state = SimpleNamespace(
        soft_restart_in_progress=True,
        settings=_settings("PAPER"),
        credential_origin=None,
        alpaca=None,
        engine_state_repo=repo,
        trades_repo=None,
        baseline_trade_repo=None,
        equity_curve_repo=None,
    )
    await analytics_stats.account(SimpleNamespace(app=SimpleNamespace(state=state)))
    assert BASELINE_MAP_KEY not in repo.d


@pytest.mark.asyncio
async def test_control_outside_a_rebuild_the_builtin_paper_default_is_still_persisted():
    """CONTROL (passes before and after): the shared built-in PAPER key
    keeps its persisted $100k default outside a rebuild."""
    from app.api import analytics_stats
    from app.modules.analytics.account_equity import BASELINE_MAP_KEY

    repo = _Repo()
    state = SimpleNamespace(
        soft_restart_in_progress=False,
        settings=_settings("PAPER"),
        credential_origin="builtin",
        alpaca=None,
        engine_state_repo=repo,
        trades_repo=None,
        baseline_trade_repo=None,
        equity_curve_repo=None,
    )
    await analytics_stats.account(SimpleNamespace(app=SimpleNamespace(state=state)))
    assert repo.d[BASELINE_MAP_KEY]["PAPER"]["baseline"] == 100_000.0


class _EqRepo:
    def __init__(self, rows):
        self.rows = rows

    async def latest_account_equity(self, mode=None):
        return self.rows.get(mode)


@pytest.mark.asyncio
async def test_the_header_reads_a_broker_of_another_mode_as_no_broker():
    """Pre-round-20: available True with the PAPER account's $100k as the
    LIVE equity."""
    from app.modules.analytics.account_equity import account_snapshot

    snap = await account_snapshot(
        alpaca=_Venue("paper", 100_000.0),
        engine_state_repo=_Repo(),
        settings=_settings("LIVE"),
    )
    assert snap.available is False
    snap = await account_snapshot(
        alpaca=_Venue("paper", 100_000.0),
        engine_state_repo=_Repo(),
        settings=_settings("LIVE"),
        equity_curve_repo=_EqRepo({"LIVE": (5_000.0, datetime.now(UTC))}),
    )
    assert snap.stale is True
    assert snap.equity == 5_000.0


@pytest.mark.asyncio
async def test_reset_baseline_refuses_a_broker_of_another_mode():
    """Pre-round-20: rebased LIVE's baseline on the paper account's
    equity; the endpoint wrapped every failure as 502 'Could not read
    account equity'. Now: BrokerModeMismatch, map unchanged, 409 with the
    message verbatim."""
    from fastapi import HTTPException

    from app.api import analytics_stats
    from app.modules.analytics.account_equity import (
        BASELINE_MAP_KEY,
        reset_baseline,
    )

    repo = _Repo(**{BASELINE_MAP_KEY: {"LIVE": {"baseline": 5_000.0}}})
    # (the new exception subclasses ValueError; imported by name only after
    # the call, so the pre-round-20 code fails on the rebase, not an import)
    with pytest.raises(ValueError) as ex:
        await reset_baseline(
            engine_state_repo=repo,
            settings=_settings("LIVE"),
            alpaca=_Venue("paper", 100_000.0),
        )
    assert repo.d[BASELINE_MAP_KEY]["LIVE"]["baseline"] == 5_000.0
    assert type(ex.value).__name__ == "BrokerModeMismatch"

    state = SimpleNamespace(
        alpaca=_Venue("paper", 100_000.0),
        engine_state_repo=repo,
        settings=_settings("LIVE"),
        audit_logger=None,
        trades_repo=None,
        credential_origin="user",
    )
    with pytest.raises(HTTPException) as ei:
        await analytics_stats.reset_account_baseline(
            SimpleNamespace(app=SimpleNamespace(state=state))
        )
    assert ei.value.status_code == 409
    assert "Could not read" not in str(ei.value.detail)
    assert "PAPER account, not LIVE" in str(ei.value.detail)


def test_control_broker_mode_of_and_the_pair_check():
    """CONTROL (new names): the mapping and the pair check. A test double
    (MagicMock / SimpleNamespace / no venue) is unknown — no evidence of a
    mismatch, so no existing harness is skipped."""
    from unittest.mock import MagicMock

    from app.lifespan import _breaker_pair_mismatch
    from app.modules.market_data.broker_protocol import broker_mode_of
    from app.modules.market_data.demo_broker import DemoBroker

    assert broker_mode_of(DemoBroker.__new__(DemoBroker)) == "DEMO"
    assert broker_mode_of(SimpleNamespace(venue="live")) == "LIVE"
    assert broker_mode_of(SimpleNamespace(venue="paper")) == "PAPER"
    assert broker_mode_of(MagicMock()) is None
    assert broker_mode_of(SimpleNamespace()) is None
    assert broker_mode_of(None) is None

    br = SimpleNamespace(mode="PAPER")
    assert _breaker_pair_mismatch("PAPER", SimpleNamespace(venue="paper"), br) is None
    assert "breaker is the PAPER one" in _breaker_pair_mismatch(
        "LIVE", SimpleNamespace(venue="live"), br
    )
    assert "broker is the LIVE account" in _breaker_pair_mismatch(
        "PAPER", SimpleNamespace(venue="live"), br
    )
    assert _breaker_pair_mismatch("PAPER", MagicMock(), MagicMock()) is None
    assert _breaker_pair_mismatch("", SimpleNamespace(venue="live"), br) is None
    assert _breaker_pair_mismatch("PAPER", SimpleNamespace(venue="paper"), None) is None


# ─────────────── R19-RESTART-OBS-2: the rebuild's baseline setting ───────────────


@pytest.mark.asyncio
async def test_an_unreadable_baseline_setting_is_logged_as_a_read_failure(
    monkeypatch,
):
    """Round 19 logged soft_restart.baseline_build_err although no build was
    attempted (the saved setting, maybe 'off', could not be read). Now the
    log names the read; nothing is built; the conviction loop is woken. With
    a runner already present nothing is read and nothing is logged
    (control: no false 'refused build')."""
    from tests.unit import test_p501_review19_restart as r19

    import app.api.settings as settings_mod

    calls: list = []

    async def _build(**kw):
        calls.append(kw)
        raise AssertionError("must not build")

    monkeypatch.setattr(
        "app.modules.baseline.bootstrap.build_baseline_subsystem", _build
    )
    spy = r19._LogSpy()
    monkeypatch.setattr(settings_mod, "log", spy)

    st = r19._rebuilt_state(cfg={"enabled": True})
    st.engine_state_repo.fail = True
    await settings_mod._after_engine_rebuilt(st, SimpleNamespace(), None)
    assert [(lv, e) for lv, e, _ in spy.records] == [
        ("exception", "soft_restart.baseline_config_read_err"),
    ]
    assert calls == []
    assert st.baseline_runner is None
    assert st.conviction_wake.sets == 1

    # control — a runner already exists: nothing is read, nothing logged.
    spy.records.clear()
    st2 = r19._rebuilt_state(cfg={"enabled": True})
    st2.baseline_runner = object()
    st2.engine_state_repo.fail = True
    await settings_mod._after_engine_rebuilt(st2, SimpleNamespace(), None)
    assert spy.records == []
    assert st2.conviction_wake.sets == 1
