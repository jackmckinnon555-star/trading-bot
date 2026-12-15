"""P.91 — every LIVE `PaperExecutor.submit` passes the ONE six-gate
LiveTradingLock (REAL lock, real flag files under tmp) before anything else.

Pins the plan's contract verbatim:
  * LIVE submit blocked when NOT armed for today
  * LIVE submit blocked when the in-app toggle / env is off
  * LIVE submit blocked by an active kill flag
  * an evaluation exception FAILS CLOSED
  * a stale cached report is refreshed after `invalidate()` (arm → order)
  * PAPER is completely unaffected (never consults the lock)
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.modules.executor import live_trading_lock as ltl
from app.modules.executor.live_trading_lock import LiveTradingLock
from app.modules.executor.paper import PaperExecutor


@pytest.fixture
def flags(monkeypatch, tmp_path):
    monkeypatch.setattr(ltl, "KILL_FLAG", tmp_path / "kill.flag")
    monkeypatch.setattr(ltl, "UNLOCK_FLAG", tmp_path / "unlock.flag")
    monkeypatch.setattr(ltl, "QUIZ_FLAG", tmp_path / "quiz.flag")
    monkeypatch.setenv("LIVE_TRADING_ENABLED", "1")
    LiveTradingLock.write_quiz_completed()
    LiveTradingLock.write_unlock_flag()
    return tmp_path


def _plan(*, qty=100, entry=10.0, stop=9.5):
    return SimpleNamespace(
        symbol="AAPL", side="BUY", qty=qty, entry_price=entry,
        stop_price=stop, target_price=entry * 1.1, stop_limit_price=stop * 0.99,
        price_tier="MID", atr_stop_mult=1.5, atr_target_mult=3.0,
        max_hold_seconds=3600,
    )


def _lock(*, live_enabled=None, key_ok=True, account_ok=True, ttl=30.0):
    return LiveTradingLock(
        live_enabled=live_enabled,
        key_verified=(lambda: {"at": "x", "key_last4": "1234"}) if key_ok else (lambda: None),
        account_check=(lambda: (True, "ACTIVE")) if account_ok else (lambda: (False, "blocked")),
        cache_ttl_s=ttl,
    )


def _executor(lock, *, mode="LIVE"):
    alpaca = MagicMock()
    # P.91 Batch 3 — a LIVE executor asserts it sits on a LIVE-venue client
    # (anything else is refused before the lock even matters); a PAPER
    # executor refuses a LIVE-venue client. The double declares its venue.
    alpaca.venue = "live" if mode == "LIVE" else "paper"
    alpaca.get_account = AsyncMock(return_value=SimpleNamespace(equity=100_000.0))
    alpaca.list_positions = AsyncMock(return_value=[])
    # P.100 review C23 — a LIVE entry needs a fresh quote that prices it inside
    # the slippage the gate assumed (a market fallback is refused), as production has.
    from tests.unit._live_executor_harness import fresh_quote

    alpaca.get_quote = AsyncMock(return_value=fresh_quote("AAPL", 10.0))
    alpaca.submit_bracket = AsyncMock(return_value=SimpleNamespace(id="o1", legs=[]))
    trades = MagicMock()
    trades.insert = AsyncMock(return_value=1)
    trades.list_open = AsyncMock(return_value=[])
    return PaperExecutor(alpaca=alpaca, trades=trades, slippage=MagicMock(),
                         mode=mode, live_lock=lock)


@pytest.mark.asyncio
async def test_all_six_green_submits(flags):
    ex = _executor(_lock())
    res = await ex.submit(_plan(), signal_score=1.0, signal_tags=[])
    assert res is not None
    ex.alpaca.submit_bracket.assert_called_once()
    assert ex.last_block_reasons == []


@pytest.mark.asyncio
async def test_not_armed_today_blocks(flags):
    LiveTradingLock.clear_unlock_flag()
    ex = _executor(_lock())
    res = await ex.submit(_plan(), signal_score=1.0, signal_tags=[])
    assert res is None
    ex.alpaca.submit_bracket.assert_not_called()
    assert ex.last_block_reasons == ["live_lock:Armed for today"]


@pytest.mark.asyncio
async def test_toggle_and_env_off_blocks(flags, monkeypatch):
    monkeypatch.delenv("LIVE_TRADING_ENABLED", raising=False)

    async def _off():
        return False

    ex = _executor(_lock(live_enabled=_off))
    res = await ex.submit(_plan(), signal_score=1.0, signal_tags=[])
    assert res is None
    ex.alpaca.submit_bracket.assert_not_called()
    assert any(r.startswith("live_lock:LIVE trading enabled") for r in ex.last_block_reasons)


@pytest.mark.asyncio
async def test_active_kill_flag_blocks(flags):
    LiveTradingLock.write_kill_flag(
        until=datetime.now(UTC) + timedelta(days=1), tier="KILL_24H",
    )
    ex = _executor(_lock())
    res = await ex.submit(_plan(), signal_score=1.0, signal_tags=[])
    assert res is None
    ex.alpaca.submit_bracket.assert_not_called()
    assert "live_lock:No active kill flag" in ex.last_block_reasons


@pytest.mark.asyncio
async def test_unverified_key_or_unusable_account_blocks(flags):
    ex = _executor(_lock(key_ok=False))
    assert await ex.submit(_plan(), signal_score=1.0, signal_tags=[]) is None
    assert "live_lock:LIVE account key saved + verified" in ex.last_block_reasons
    ex2 = _executor(_lock(account_ok=False))
    assert await ex2.submit(_plan(), signal_score=1.0, signal_tags=[]) is None
    assert any("Live account usable" in r for r in ex2.last_block_reasons)


@pytest.mark.asyncio
async def test_evaluation_exception_fails_closed(flags):
    lock = _lock()

    async def _boom():
        raise RuntimeError("keychain exploded")

    lock.key_verified = _boom  # a callable error fails THAT gate closed
    ex = _executor(lock)
    assert await ex.submit(_plan(), signal_score=1.0, signal_tags=[]) is None
    ex.alpaca.submit_bracket.assert_not_called()

    async def _kaboom():
        raise RuntimeError("evaluate exploded")

    lock2 = _lock()
    lock2.is_unlocked = _kaboom  # the WHOLE evaluation blowing up → closed
    ex2 = _executor(lock2)
    assert await ex2.submit(_plan(), signal_score=1.0, signal_tags=[]) is None
    assert any(r.startswith("live_lock:lock_evaluate_error(") for r in ex2.last_block_reasons)


@pytest.mark.asyncio
async def test_cached_report_refreshes_after_invalidate(flags):
    """Arm → order: the executor's ≤30 s cache must not keep refusing after
    the operator arms; the arm action invalidates the shared lock."""
    LiveTradingLock.clear_unlock_flag()
    lock = _lock()
    ex = _executor(lock)
    assert await ex.submit(_plan(), signal_score=1.0, signal_tags=[]) is None
    LiveTradingLock.write_unlock_flag()  # the /arm-today action …
    # … WITHOUT invalidate the cached refusal still stands (≤ TTL):
    assert await ex.submit(_plan(), signal_score=1.0, signal_tags=[]) is None
    lock.invalidate()  # … which /arm-today also does
    res = await ex.submit(_plan(), signal_score=1.0, signal_tags=[])
    assert res is not None


@pytest.mark.asyncio
async def test_paper_never_consults_the_lock(flags):
    LiveTradingLock.clear_unlock_flag()
    LiveTradingLock.write_kill_flag(until=datetime.now(UTC) + timedelta(days=1))
    lock = _lock()
    calls = {"n": 0}
    orig = lock.report_cached

    async def _counting():
        calls["n"] += 1
        return await orig()

    lock.report_cached = _counting
    ex = _executor(lock, mode="PAPER")
    ex.alpaca.get_account = AsyncMock(return_value=SimpleNamespace(equity=10_000_000.0))
    await ex.submit(_plan(qty=10), signal_score=1.0, signal_tags=[])
    assert calls["n"] == 0
