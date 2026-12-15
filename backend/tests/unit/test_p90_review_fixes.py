"""P.90 ship-gate adversarial-review fixes — regression pins.

Each test pins one confirmed finding from the p48.3 review:
  * breaker pro-rates a SHARED symbol's aggregate unrealized_pl by own qty
    (foreign qty's P/L no longer leaks into the daily-loss ladder);
  * the kill switch verifies its qty-scoped closes by ORDER STATUS, so a
    foreign install's residual qty can never trigger a re-sell of shares
    we do not own;
  * the day-vs-GTC TIF chooser honors the broker clock's REAL next close
    (early-close days no longer strand day-TIF legs);
  * the reconciler's RECONCILER_DEGRADED episode fires when
    list_positions (not just list_orders) is the persistent failure;
  * a FAILED alert email does not consume the 30-min rate-limit budget;
  * PROBATION_RISK_MULT is clamped to [0, 1] (a config typo can never
    invert the shrink lever into an up-size).
"""
from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from app.modules.executor.kill_switch import KillSwitch
from app.modules.executor.paper import PaperExecutor
from app.modules.notifier.alerts import AlertSink
from app.modules.risk.daily_loss_breaker import own_book_unrealized

ET = ZoneInfo("America/New_York")


# ── breaker: shared-symbol pro-rating ────────────────────────────────────


def test_own_book_unrealized_prorates_shared_symbol():
    # One aggregate AAPL position: our 10 shares + a foreign install's
    # 1000, down $9,090 total. With a qty map we charge our 10/1010.
    positions = [
        SimpleNamespace(symbol="AAPL", qty=1010, unrealized_pl=-9090.0)
    ]
    own = own_book_unrealized(positions, {"AAPL": 10.0})
    assert own["AAPL"] == pytest.approx(-90.0)


def test_own_book_unrealized_set_keeps_legacy_full_charge():
    positions = [
        SimpleNamespace(symbol="AAPL", qty=1010, unrealized_pl=-9090.0)
    ]
    own = own_book_unrealized(positions, {"AAPL"})
    assert own["AAPL"] == pytest.approx(-9090.0)


def test_own_book_unrealized_never_scales_up():
    # Own qty exceeding the aggregate (stale row) clamps at 1.0x.
    positions = [
        SimpleNamespace(symbol="AAPL", qty=5, unrealized_pl=-100.0)
    ]
    own = own_book_unrealized(positions, {"AAPL": 50.0})
    assert own["AAPL"] == pytest.approx(-100.0)


# ── kill switch: order-status verify (no foreign re-sell) ────────────────


class _KillAlpaca:
    def __init__(self, *, order_status_sequence=("filled",)):
        self.close_calls: list[tuple[str, int]] = []
        self._statuses = list(order_status_sequence)
        self._by_oid: dict[str, str] = {}

    async def list_orders(self, **kw):
        return []

    async def cancel_order(self, oid):
        return None

    async def close_position(self, symbol, qty=None):
        self.close_calls.append((symbol, int(qty or 0)))
        oid = f"c{len(self.close_calls)}"
        status = (
            self._statuses.pop(0) if self._statuses else "filled"
        )
        self._by_oid[oid] = status
        return SimpleNamespace(id=oid)

    async def get_order(self, oid):
        st = self._by_oid.get(oid, "filled")
        filled = st == "filled"
        return SimpleNamespace(
            status=st,
            filled_qty=10 if filled else 0,
            filled_avg_price=50.0 if filled else None,
        )

    async def list_positions(self):
        # The foreign install's residual qty keeps the aggregate
        # position present FOREVER — the old position-based verify
        # retried against this and re-sold our qty twice.
        return [SimpleNamespace(symbol="MSFT", qty=500)]


class _KillRepo:
    def __init__(self, rows):
        self._rows = rows

    async def list_open(self, *, source=None):  # P.91 C9 — accepts source=
        return self._rows


@pytest.mark.asyncio
async def test_kill_verify_does_not_resell_against_foreign_residual():
    alpaca = _KillAlpaca()
    ks = KillSwitch(
        alpaca=alpaca,  # type: ignore[arg-type]
        trades_repo=_KillRepo([SimpleNamespace(symbol="MSFT", qty=10)]),
    )
    ks._verify_delay_s = 0.0
    res = await ks.engage(reason="TEST")
    # Our close order FILLED — despite the foreign 500 shares keeping
    # list_positions non-empty, exactly ONE close was submitted.
    assert alpaca.close_calls == [("MSFT", 10)]
    assert res["retries"] == 0


@pytest.mark.asyncio
async def test_kill_verify_retries_only_terminal_unfilled_close():
    # First close order is REJECTED at the broker → exactly one retry,
    # whose order fills; no third submission.
    alpaca = _KillAlpaca(order_status_sequence=("rejected", "filled"))
    ks = KillSwitch(
        alpaca=alpaca,  # type: ignore[arg-type]
        trades_repo=_KillRepo([SimpleNamespace(symbol="MSFT", qty=10)]),
    )
    ks._verify_delay_s = 0.0
    res = await ks.engage(reason="TEST")
    assert alpaca.close_calls == [("MSFT", 10), ("MSFT", 10)]
    assert res["retries"] == 1


# ── TIF chooser: real next close on early-close days ─────────────────────


def test_horizon_crosses_real_early_close():
    # Jul 3 (13:00 ET close): a 4h hold entered at 10:00 crosses the
    # REAL close but not the hardcoded 16:00 — must classify as crossing
    # (→ GTC legs), the exact LUNR naked-gap class.
    now = datetime(2026, 7, 3, 10, 0, tzinfo=ET)
    early_close = datetime(2026, 7, 3, 13, 0, tzinfo=ET)
    assert PaperExecutor._horizon_crosses_close(
        4 * 3600, now_et=now, next_close_et=early_close
    )
    # Without the clock the hardcoded 16:00 says no-cross (the old bug).
    assert not PaperExecutor._horizon_crosses_close(4 * 3600, now_et=now)


def test_horizon_next_close_on_other_day_falls_back():
    # A stale clock pointing at TOMORROW's close must not be used —
    # falls back to today's hardcoded 16:00.
    now = datetime(2026, 7, 6, 10, 0, tzinfo=ET)
    tomorrow_close = datetime(2026, 7, 7, 16, 0, tzinfo=ET)
    assert not PaperExecutor._horizon_crosses_close(
        3600, now_et=now, next_close_et=tomorrow_close
    )


# ── reconciler: positions-failure degraded episode ───────────────────────


class _AuditSpy:
    def __init__(self):
        self.actions: list[str] = []

    async def record(self, *, action, user="system", payload=None):
        self.actions.append(action)


class _PositionsBrokenAlpaca:
    async def list_orders(self, **kw):
        return []

    async def list_positions(self):
        raise ConnectionError("positions endpoint down")


@pytest.mark.asyncio
async def test_reconciler_degraded_fires_on_positions_failures():
    from app.modules.executor.reconciler import Reconciler

    audit = _AuditSpy()
    rec = Reconciler(
        alpaca=_PositionsBrokenAlpaca(),  # type: ignore[arg-type]
        trades=SimpleNamespace(),  # type: ignore[arg-type]
        audit_logger=audit,
    )
    for _ in range(9):
        await rec.run_once()
    assert "RECONCILER_DEGRADED" not in audit.actions
    await rec.run_once()  # 10th consecutive failure
    assert audit.actions.count("RECONCILER_DEGRADED") == 1
    await rec.run_once()  # same episode — no re-emit
    assert audit.actions.count("RECONCILER_DEGRADED") == 1


# ── alerts: failed email must not consume the rate-limit budget ──────────


class _FlakyEmail:
    def __init__(self):
        self.attempts = 0

    async def __call__(self, subject, body):
        self.attempts += 1
        if self.attempts == 1:
            raise RuntimeError("smtp unreachable")
        return True


@pytest.mark.asyncio
async def test_failed_email_does_not_hold_rate_limit_slot():
    email = _FlakyEmail()
    sink = AlertSink(email_func=email, tray_notify=lambda t, m: None)
    # P.95 — sends are background tasks now; drain between episodes so
    # each attempt has actually completed before the next is judged.
    await sink.critical_action("RECONCILER_DEGRADED", {})  # send fails
    await sink.drain()
    await sink.critical_action("RECONCILER_DEGRADED", {})  # must retry
    await sink.drain()
    assert email.attempts == 2  # the failed attempt did NOT stamp
    # A third within the window IS rate-limited (the success stamped).
    await sink.critical_action("RECONCILER_DEGRADED", {})
    await sink.drain()
    assert email.attempts == 2


# ── probation multiplier clamp ───────────────────────────────────────────


def test_probation_mult_clamped_to_shrink_only():
    from app.modules.strategies import conviction_gate as cg

    assert 0.0 <= cg.PROBATION_RISK_MULT <= 1.0
