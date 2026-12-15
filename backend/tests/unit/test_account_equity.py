"""P.56 — account-equity baseline + live snapshot helpers."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.modules.analytics.account_equity import (
    BASELINE_MAP_KEY,
    ENGINE_STATE_KEY,
    account_snapshot,
    get_or_init_baseline,
    reset_baseline,
)


class _FakeEngineState:
    def __init__(self, store=None):
        self.store = dict(store or {})
        self.sets = 0

    async def get(self, key):
        return self.store.get(key)

    async def set(self, key, value):
        self.sets += 1
        self.store[key] = value


class _FakeAlpaca:
    def __init__(
        self, *, equity, last_equity, positions=0, starting_equity=None,
        pos_unrealized=None,
    ):
        self._acct = SimpleNamespace(equity=equity, last_equity=last_equity)
        if pos_unrealized is not None:
            # P.96 D — accepts either bare floats (legacy: anonymous
            # positions with no symbol → never own-book) or
            # (symbol, qty, unrealized_pl) tuples.
            self._positions = [
                SimpleNamespace(symbol=u[0], qty=u[1], unrealized_pl=u[2])
                if isinstance(u, tuple)
                else SimpleNamespace(unrealized_pl=u)
                for u in pos_unrealized
            ]
        else:
            self._positions = [SimpleNamespace() for _ in range(positions)]
        if starting_equity is not None:
            self._starting_equity = starting_equity

    async def get_account(self):
        return self._acct

    async def list_positions(self):
        return self._positions


class _FakeTradesRepo:
    def __init__(self, realized_today=0.0, open_rows=None):
        self._realized = realized_today
        self._open_rows = list(open_rows or [])
        self.last_source = "__unset__"

    async def realized_pnl_today(self, *, source=None):
        # P.75 — record the source the snapshot scoped by (the header should
        # pass the current mode).
        self.last_source = source
        return self._realized

    async def list_open(self, *, source=None):
        # P.96 D — the snapshot builds its own-book {symbol: qty} map from
        # THIS install's OPEN rows.
        return self._open_rows


class _FakeBaselineRepo:
    def __init__(self, today=0.0, total=0.0):
        self._today = today
        self._total = total

    async def realized_pnl_today(self):
        return self._today

    async def realized_pnl_total(self):
        return self._total


def _settings(mode: str, **kw):
    base = dict(
        mode=mode,
        demo_starting_equity=50_000.0,
        account_equity_baseline_default=100_000.0,
    )
    base.update(kw)
    return SimpleNamespace(**base)


@pytest.mark.asyncio
async def test_baseline_paper_uses_config_default_and_persists_once():
    es = _FakeEngineState()
    alp = _FakeAlpaca(equity=103_792.06, last_equity=103_000.0)
    b1 = await get_or_init_baseline(
        engine_state_repo=es, settings=_settings("PAPER"), alpaca=alp
    )
    assert b1 == pytest.approx(100_000.0)
    # P.91 Batch 5 — the baseline is MODE-KEYED now (a $10k LIVE account
    # must not inherit PAPER's $100k default).
    assert es.store[BASELINE_MAP_KEY]["PAPER"]["baseline"] == pytest.approx(
        100_000.0
    )
    # Idempotent: second call reads the persisted value, no new write.
    es.sets = 0
    b2 = await get_or_init_baseline(
        engine_state_repo=es, settings=_settings("PAPER"), alpaca=alp
    )
    assert b2 == pytest.approx(100_000.0)
    assert es.sets == 0


@pytest.mark.asyncio
async def test_baseline_demo_uses_broker_starting_equity():
    es = _FakeEngineState()
    alp = _FakeAlpaca(
        equity=51_000.0, last_equity=50_500.0, starting_equity=50_000.0
    )
    b = await get_or_init_baseline(
        engine_state_repo=es, settings=_settings("DEMO"), alpaca=alp
    )
    assert b == pytest.approx(50_000.0)


@pytest.mark.asyncio
async def test_account_snapshot_math():
    es = _FakeEngineState()
    alp = _FakeAlpaca(equity=103_792.06, last_equity=103_500.0, positions=2)
    snap = await account_snapshot(
        alpaca=alp, engine_state_repo=es, settings=_settings("PAPER")
    )
    assert snap.available is True
    assert snap.equity == pytest.approx(103_792.06)
    assert snap.baseline == pytest.approx(100_000.0)
    # total = equity − baseline; today = equity − last_equity.
    assert snap.total_pnl == pytest.approx(3_792.06)
    assert snap.today_pnl == pytest.approx(292.06)
    assert snap.open_positions == 2


@pytest.mark.asyncio
async def test_account_snapshot_bot_today_realized_plus_unrealized():
    # P.65 — the second header line = realized closed-trade P&L today +
    # open-position unrealized. P.96 D deliberately narrowed the unrealized
    # term to the bot's OWN book (positions with an OPEN row in OUR trades
    # table, pro-rated by own qty): when the bot genuinely owns every
    # position — this fixture — the number is unchanged (the no-regression
    # guarantee); a foreign position now contributes 0 (pinned in
    # test_p96_attribution.py).
    es = _FakeEngineState({ENGINE_STATE_KEY: {"baseline": 100_000.0}})
    alp = _FakeAlpaca(
        equity=100_000.0, last_equity=100_000.0,
        pos_unrealized=[("SPY", 10, 120.0), ("QQQ", 5, -30.0)],
    )
    snap = await account_snapshot(
        alpaca=alp, engine_state_repo=es, settings=_settings("PAPER"),
        trades_repo=_FakeTradesRepo(
            realized_today=250.0,
            open_rows=[
                SimpleNamespace(symbol="SPY", qty=10),
                SimpleNamespace(symbol="QQQ", qty=5),
            ],
        ),
    )
    assert snap.realized_today == pytest.approx(250.0)
    assert snap.unrealized_open == pytest.approx(90.0)  # 120 + (−30), all owned
    assert snap.bot_today == pytest.approx(340.0)       # 250 + 90
    assert snap.open_positions == 2
    assert snap.own_open_positions == 2
    # The account-equity "today" is flat ($0) even though the bot has a
    # nonzero result — the exact scenario that motivated the 2nd line.
    assert snap.today_pnl == pytest.approx(0.0)


@pytest.mark.asyncio
async def test_account_snapshot_surfaces_baseline_and_combined():
    # P.71 — the account is FLAT + no primary trades today (bot_today=0), but
    # the VIRTUAL validation book has realized +105 today. It must surface
    # separately (baseline_realized_today) and in combined_today, WITHOUT
    # touching total_pnl (which stays the real equity−baseline).
    es = _FakeEngineState({ENGINE_STATE_KEY: {"baseline": 92_620.22}})
    alp = _FakeAlpaca(equity=92_069.43, last_equity=92_069.43)  # flat, down $551
    snap = await account_snapshot(
        alpaca=alp, engine_state_repo=es, settings=_settings("PAPER"),
        trades_repo=_FakeTradesRepo(realized_today=0.0),
        baseline_trade_repo=_FakeBaselineRepo(today=105.0, total=982.0),
    )
    assert snap.bot_today == pytest.approx(0.0)          # real account quiet
    assert snap.total_pnl == pytest.approx(-550.79)      # real, unchanged
    assert snap.baseline_realized_today == pytest.approx(105.0)  # the visible trades
    assert snap.baseline_realized_total == pytest.approx(982.0)
    assert snap.combined_today == pytest.approx(105.0)   # 0 (bot) + 105 (validation)


@pytest.mark.asyncio
async def test_account_snapshot_baseline_zero_without_repo():
    # Back-compat: no baseline_trade_repo → the P.71 fields are 0.
    es = _FakeEngineState({ENGINE_STATE_KEY: {"baseline": 100_000.0}})
    alp = _FakeAlpaca(equity=100_000.0, last_equity=100_000.0)
    snap = await account_snapshot(
        alpaca=alp, engine_state_repo=es, settings=_settings("PAPER"),
        trades_repo=_FakeTradesRepo(realized_today=50.0),
    )
    assert snap.baseline_realized_today == 0.0
    assert snap.baseline_realized_total == 0.0
    assert snap.combined_today == pytest.approx(50.0)  # bot_today + 0


@pytest.mark.asyncio
async def test_account_snapshot_bot_today_zero_without_trades_repo():
    # Back-compat: no trades_repo + no unrealized → bot fields are 0.
    es = _FakeEngineState({ENGINE_STATE_KEY: {"baseline": 100_000.0}})
    alp = _FakeAlpaca(equity=101_000.0, last_equity=100_500.0, positions=1)
    snap = await account_snapshot(
        alpaca=alp, engine_state_repo=es, settings=_settings("PAPER"),
    )
    assert snap.realized_today == 0.0
    assert snap.unrealized_open == 0.0
    assert snap.bot_today == 0.0


@pytest.mark.asyncio
async def test_reset_baseline_rebases_to_current_equity():
    # P.65 — "start from here": baseline becomes the current equity so
    # total_pnl reads 0.
    es = _FakeEngineState({ENGINE_STATE_KEY: {"baseline": 100_000.0}})
    alp = _FakeAlpaca(equity=92_620.22, last_equity=92_620.22)
    new_baseline = await reset_baseline(
        engine_state_repo=es, settings=_settings("PAPER"), alpaca=alp
    )
    assert new_baseline == pytest.approx(92_620.22)
    # P.91 Batch 5 — reset writes THIS mode entry; other modes untouched.
    assert es.store[BASELINE_MAP_KEY]["PAPER"]["baseline"] == pytest.approx(
        92_620.22
    )
    # The snapshot now reads total ≈ 0.
    snap = await account_snapshot(
        alpaca=alp, engine_state_repo=es, settings=_settings("PAPER")
    )
    assert snap.total_pnl == pytest.approx(0.0)


@pytest.mark.asyncio
async def test_reset_baseline_refuses_zero_equity():
    es = _FakeEngineState()
    alp = _FakeAlpaca(equity=0.0, last_equity=0.0)
    with pytest.raises(ValueError):
        await reset_baseline(
            engine_state_repo=es, settings=_settings("PAPER"), alpaca=alp
        )
    # Nothing persisted on refusal.
    assert ENGINE_STATE_KEY not in es.store
    assert BASELINE_MAP_KEY not in es.store


@pytest.mark.asyncio
async def test_account_snapshot_no_broker_is_unavailable():
    snap = await account_snapshot(
        alpaca=None, engine_state_repo=_FakeEngineState(),
        settings=_settings("PAPER"),
    )
    assert snap.available is False
    assert snap.equity == 0.0 and snap.total_pnl == 0.0 and snap.today_pnl == 0.0


@pytest.mark.asyncio
async def test_account_snapshot_get_account_error_is_unavailable():
    class _Boom:
        async def get_account(self):
            raise RuntimeError("broker down")

    snap = await account_snapshot(
        alpaca=_Boom(), engine_state_repo=_FakeEngineState(),
        settings=_settings("PAPER"),
    )
    assert snap.available is False


# ─────────────────── P.74 — last-known equity fallback ───────────────────


class _FakeEquityRepo:
    """Returns a persisted (account_equity, ts) — the P.56 snapshot the header
    falls back to when a live get_account() fails (a transient DNS/net blip)."""

    def __init__(self, last_known):
        # last_known: (equity, datetime) | None
        self._last = last_known

    async def latest_account_equity(self):
        return self._last


class _BoomBroker:
    async def get_account(self):
        raise RuntimeError("getaddrinfo failed")

    async def list_positions(self):
        raise RuntimeError("getaddrinfo failed")


@pytest.mark.asyncio
async def test_account_snapshot_falls_back_to_last_known_on_broker_error():
    # The confirmed bug: a broker/DNS blip must NOT blank the P/L to $0. It
    # falls back to the last persisted account_equity + flags stale=True, and
    # still surfaces the DB-sourced bot + validation figures.
    from datetime import UTC, datetime

    as_of = datetime(2026, 7, 8, 12, 39, 0, tzinfo=UTC)
    es = _FakeEngineState({ENGINE_STATE_KEY: {"baseline": 100_000.0}})
    snap = await account_snapshot(
        alpaca=_BoomBroker(),
        engine_state_repo=es,
        settings=_settings("PAPER"),
        trades_repo=_FakeTradesRepo(realized_today=42.0),
        baseline_trade_repo=_FakeBaselineRepo(today=105.0, total=982.0),
        equity_curve_repo=_FakeEquityRepo((101_500.0, as_of)),
    )
    assert snap.available is True          # NOT blanked to $0
    assert snap.stale is True
    assert snap.equity_source == "last_known"
    assert snap.equity == pytest.approx(101_500.0)
    assert snap.total_pnl == pytest.approx(1_500.0)   # 101,500 − 100,000
    assert snap.today_pnl == pytest.approx(0.0)        # not computable offline
    assert snap.equity_as_of == as_of.isoformat()
    # DB-sourced figures are still live (no broker needed).
    assert snap.realized_today == pytest.approx(42.0)
    assert snap.bot_today == pytest.approx(42.0)       # no unrealized offline
    assert snap.baseline_realized_today == pytest.approx(105.0)
    assert snap.combined_today == pytest.approx(147.0)  # 42 + 105


@pytest.mark.asyncio
async def test_account_snapshot_falls_back_when_alpaca_none_but_snapshot_exists():
    from datetime import UTC, datetime

    as_of = datetime(2026, 7, 8, 9, 0, 0, tzinfo=UTC)
    es = _FakeEngineState({ENGINE_STATE_KEY: {"baseline": 100_000.0}})
    snap = await account_snapshot(
        alpaca=None,
        engine_state_repo=es,
        settings=_settings("PAPER"),
        equity_curve_repo=_FakeEquityRepo((99_000.0, as_of)),
    )
    assert snap.available is True and snap.stale is True
    assert snap.equity == pytest.approx(99_000.0)
    assert snap.total_pnl == pytest.approx(-1_000.0)


@pytest.mark.asyncio
async def test_account_snapshot_scopes_realized_to_current_mode():
    # P.75 — the header's Bot line must reflect only the current mode's fills;
    # the snapshot passes settings.mode as the realized-P&L source scope.
    es = _FakeEngineState({ENGINE_STATE_KEY: {"baseline": 100_000.0}})
    alp = _FakeAlpaca(equity=100_000.0, last_equity=100_000.0)
    tr = _FakeTradesRepo(realized_today=25.0)
    await account_snapshot(
        alpaca=alp, engine_state_repo=es, settings=_settings("PAPER"),
        trades_repo=tr,
    )
    assert tr.last_source == "PAPER"


@pytest.mark.asyncio
async def test_account_snapshot_live_read_is_not_stale():
    es = _FakeEngineState({ENGINE_STATE_KEY: {"baseline": 100_000.0}})
    alp = _FakeAlpaca(equity=101_000.0, last_equity=100_800.0, positions=1)
    snap = await account_snapshot(
        alpaca=alp, engine_state_repo=es, settings=_settings("PAPER"),
        equity_curve_repo=_FakeEquityRepo((50_000.0, None)),  # ignored on live
    )
    assert snap.available is True and snap.stale is False
    assert snap.equity_source == "live"
    assert snap.equity == pytest.approx(101_000.0)  # live, not the fallback


@pytest.mark.asyncio
async def test_account_snapshot_cold_when_broker_down_and_no_snapshot():
    es = _FakeEngineState({ENGINE_STATE_KEY: {"baseline": 100_000.0}})
    snap = await account_snapshot(
        alpaca=_BoomBroker(), engine_state_repo=es, settings=_settings("PAPER"),
        equity_curve_repo=_FakeEquityRepo(None),
    )
    assert snap.available is False
    assert snap.equity_source == "none"
