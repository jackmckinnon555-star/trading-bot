"""P.107 — a broker KEY SWAP must never fabricate a realized P&L.

The defect (audit, 3/3 CRITICAL): `run_once()` scopes the open book by MODE
only (P.103 G1) and never by ACCOUNT. The operator pastes their own Alpaca
paper key over the shared built-in one and presses RESTART ENGINE — which
the Settings copy tells them to do. The broker is now a DIFFERENT account;
`alpaca_position_symbols` no longer contains their open symbols; branch (e)
reads that as "closed externally", `_resolve_exit_price` finds no matching
order, and the quote-mid fallback writes an `exit_price` and a `pnl` that no
fill ever produced. That number is PERMANENT and feeds
`realized_pnl_today` → the daily-loss breaker, the equity curve, the header
P&L and every stat. Meanwhile the real positions are still open on the
previous account, where this install can no longer see, stop, target or
flatten them.

The worse variant the fix also closes: if the row were left OPEN and the
operator's new account happened to hold the same symbol, the max-hold sweep
would later call `close()` and liquidate a position this bot never opened.

These tests use the SAME harness as `test_reconciler_unit.py`.
"""
from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from app.db.repos.slippage_repo import SlippageRepo
from app.db.repos.trades_repo import TradesRepo
from app.modules.executor.paper import PaperExecutor
from app.modules.executor.reconciler import ACCOUNT_FP_KEY, Reconciler
from app.modules.risk.sizing import OrderPlan


class _Alpaca:
    """Broker fake whose ACCOUNT identity (venue + key) can be swapped."""

    def __init__(self, *, api_key: str, venue: str = "paper", quote_mid: float | None = 120.0):
        self._api_key = api_key
        self.venue = venue
        self._quote_mid = quote_mid

    async def list_orders(self, *, status="all", limit=200):
        return []

    async def list_positions(self):
        return []  # the new account holds none of the old account's symbols

    async def get_quote(self, symbol):
        if self._quote_mid is None:
            return None
        # A fresh, two-sided quote — exactly what makes the fabricated
        # price look legitimate to branch (e).
        return SimpleNamespace(
            mid=self._quote_mid,
            two_sided=True,
            is_fresh=lambda: True,
        )


class _SubmitAlpaca:
    def __init__(self, order_id):
        self._id = order_id

    async def submit_bracket(self, req):
        return SimpleNamespace(id=self._id, legs=[])

    async def get_account(self):
        return SimpleNamespace(equity=10_000_000.0)


class _EngineState:
    def __init__(self, initial: dict | None = None):
        self._d = dict(initial or {})

    async def get(self, key):
        return self._d.get(key)

    async def set(self, key, value):
        self._d[key] = value


def _plan(symbol: str) -> OrderPlan:
    return OrderPlan(
        symbol=symbol, side="BUY", qty=10, entry_price=100.0,
        stop_price=98.0, target_price=104.0, stop_limit_price=97.9,
        max_hold_seconds=3600, price_tier="MID", atr_stop_mult=1.5,
        atr_target_mult=3.0, hold_mult=1.0, binding_cap="risk",
    )


async def _open_trade(db, *, order_id: str, symbol: str):
    trades = TradesRepo(db)
    ex = PaperExecutor(
        alpaca=_SubmitAlpaca(order_id), trades=trades,
        slippage=SlippageRepo(db), mode="PAPER",
    )
    res = await ex.submit(_plan(symbol), signal_score=0.7, signal_tags=["t"])
    assert res is not None
    await trades.update_fields(res.trade_id, sm_state="ENTERED")
    return trades, res.trade_id


def _recon(alpaca, trades, es, audit=None) -> Reconciler:
    return Reconciler(
        alpaca=alpaca, trades=trades, broadcaster=None, mode="PAPER",
        engine_state_repo=es, audit_logger=audit,
    )


class _Audit:
    def __init__(self):
        self.rows: list[tuple[str, dict]] = []

    async def record(self, *, action, user, payload):
        self.rows.append((action, payload))


# ───────────────────────── the defect ─────────────────────────


@pytest.mark.asyncio
async def test_key_swap_never_invents_an_exit_price_or_pnl(db):
    """THE regression. Pre-P.107 this booked CRM CLOSED at the quote mid."""
    trades, tid = await _open_trade(db, order_id="o-crm", symbol="CRM")
    es = _EngineState({ACCOUNT_FP_KEY: {"fp": "paper:AAAA"}})
    audit = _Audit()

    # Same mode, DIFFERENT account (the operator's own key).
    out = await _recon(_Alpaca(api_key="KEY-BBBB"), trades, es, audit).run_once()

    row = await trades.get(tid)
    assert row.status == "CLOSED"           # off the open book…
    assert row.reason == "ORPHANED_ACCOUNT_CHANGED"
    assert row.exit_price is None           # …but NOTHING was invented
    assert row.pnl is None
    assert out["orphaned_account_changed"] == 1
    assert out["external_closed"] == 0
    assert any(a == "RECONCILED_ORPHANED_ACCOUNT_CHANGED" for a, _ in audit.rows)


@pytest.mark.asyncio
async def test_the_audit_row_says_the_position_is_still_open_elsewhere(db):
    trades, _ = await _open_trade(db, order_id="o-spy", symbol="SPY")
    es = _EngineState({ACCOUNT_FP_KEY: {"fp": "paper:AAAA"}})
    audit = _Audit()
    await _recon(_Alpaca(api_key="KEY-BBBB"), trades, es, audit).run_once()
    payload = next(p for a, p in audit.rows if a == "RECONCILED_ORPHANED_ACCOUNT_CHANGED")
    assert payload["symbol"] == "SPY"
    assert "still" in payload["note"] and "previous account" in payload["note"]


@pytest.mark.asyncio
async def test_same_account_still_books_a_real_external_close(db):
    """The guard must not disable ordinary orphan reconciliation."""
    trades, tid = await _open_trade(db, order_id="o-nvda", symbol="NVDA")
    es = _EngineState({ACCOUNT_FP_KEY: {"fp": "paper:AAAA"}})

    out = await _recon(_Alpaca(api_key="KEY-AAAA"), trades, es).run_once()

    row = await trades.get(tid)
    assert row.status == "CLOSED"
    assert row.reason in ("RECONCILED_EXTERNAL", "RECONCILED_EXTERNAL_EST")
    assert row.exit_price == 120.0          # the real (same-account) path
    assert out["orphaned_account_changed"] == 0


@pytest.mark.asyncio
async def test_only_the_first_pass_after_the_swap_is_guarded(db):
    """Once the new account is the known one, normal rules resume."""
    trades, _ = await _open_trade(db, order_id="o-a", symbol="CRM")
    es = _EngineState({ACCOUNT_FP_KEY: {"fp": "paper:AAAA"}})
    alp = _Alpaca(api_key="KEY-BBBB")
    r = _recon(alp, trades, es)

    first = await r.run_once()
    assert first["orphaned_account_changed"] == 1

    # A row opened AFTER the swap belongs to the new account and is
    # reconciled normally.
    _, tid2 = await _open_trade(db, order_id="o-b", symbol="AMD")
    second = await r.run_once()
    assert second["orphaned_account_changed"] == 0
    row2 = await trades.get(tid2)
    assert row2.reason in ("RECONCILED_EXTERNAL", "RECONCILED_EXTERNAL_EST")


@pytest.mark.asyncio
async def test_a_first_ever_run_is_not_treated_as_a_swap(db):
    """No stored fingerprint = a fresh install, not an account change."""
    trades, tid = await _open_trade(db, order_id="o-x", symbol="CRM")
    out = await _recon(_Alpaca(api_key="KEY-AAAA"), trades, _EngineState()).run_once()
    assert out["orphaned_account_changed"] == 0
    assert (await trades.get(tid)).reason != "ORPHANED_ACCOUNT_CHANGED"


@pytest.mark.asyncio
async def test_detection_fails_closed_when_engine_state_is_unreadable(db):
    """A storage problem must not strand live rows as 'account changed'."""
    class _Boom(_EngineState):
        async def get(self, key):
            raise RuntimeError("db gone")

    trades, tid = await _open_trade(db, order_id="o-y", symbol="CRM")
    out = await _recon(_Alpaca(api_key="KEY-BBBB"), trades, _Boom()).run_once()
    assert out["orphaned_account_changed"] == 0
    assert (await trades.get(tid)).reason != "ORPHANED_ACCOUNT_CHANGED"


@pytest.mark.asyncio
async def test_the_new_fingerprint_is_persisted_so_a_restart_still_detects_it(db):
    trades, _ = await _open_trade(db, order_id="o-z", symbol="CRM")
    es = _EngineState({ACCOUNT_FP_KEY: {"fp": "paper:AAAA"}})
    await _recon(_Alpaca(api_key="KEY-BBBB"), trades, es).run_once()
    assert (await es.get(ACCOUNT_FP_KEY))["fp"].endswith("BBBB")
