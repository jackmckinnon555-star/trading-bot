"""P.56 — /api/analytics/account + equity-curve series=account."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app.api.analytics_stats import account
from app.api.equity_curve import equity_curve


class _FakeEngineState:
    def __init__(self):
        self.store = {}

    async def get(self, key):
        return self.store.get(key)

    async def set(self, key, value):
        self.store[key] = value


class _FakeAlpaca:
    def __init__(self, *, equity, last_equity, positions=0):
        self._acct = SimpleNamespace(equity=equity, last_equity=last_equity)
        self._n = positions

    async def get_account(self):
        return self._acct

    async def list_positions(self):
        return [SimpleNamespace() for _ in range(self._n)]


def _settings():
    return SimpleNamespace(
        mode="PAPER",
        demo_starting_equity=50_000.0,
        account_equity_baseline_default=100_000.0,
    )


def _request(*, alpaca=None, eq_repo=None):
    state = SimpleNamespace(
        alpaca=alpaca,
        engine_state_repo=_FakeEngineState(),
        settings=_settings(),
        equity_curve_repo=eq_repo,
    )
    return SimpleNamespace(app=SimpleNamespace(state=state))


@pytest.mark.asyncio
async def test_account_endpoint_total_and_today():
    req = _request(
        alpaca=_FakeAlpaca(
            equity=103_792.06, last_equity=103_500.0, positions=1
        )
    )
    body = await account(req)  # type: ignore[arg-type]
    assert body["available"] is True
    assert body["total_pnl"] == pytest.approx(3_792.06)
    assert body["today_pnl"] == pytest.approx(292.06)
    assert body["baseline"] == pytest.approx(100_000.0)
    assert body["open_positions"] == 1


@pytest.mark.asyncio
async def test_account_endpoint_no_broker():
    body = await account(_request(alpaca=None))  # type: ignore[arg-type]
    assert body["available"] is False
    assert body["total_pnl"] == 0.0


@pytest.mark.asyncio
async def test_account_endpoint_baseline_since():
    # P.90 C12 — the validation book's lifetime figure only counts rows
    # after the P.73 real-price cutover; the endpoint surfaces that date so
    # the header labels it "since <date>". None when the stamp is unset.
    req = _request(alpaca=_FakeAlpaca(equity=100_000.0, last_equity=100_000.0))
    body = await account(req)  # type: ignore[arg-type]
    assert body["baseline_since"] is None

    req2 = _request(alpaca=_FakeAlpaca(equity=100_000.0, last_equity=100_000.0))
    await req2.app.state.engine_state_repo.set(
        "baseline_real_prices_since", "2026-07-08T14:00:00+00:00"
    )
    body2 = await account(req2)  # type: ignore[arg-type]
    assert body2["baseline_since"] == "2026-07-08T14:00:00+00:00"


# ── equity-curve series=account ──────────────────────────────────────

@dataclass
class _Snap:
    ts: datetime
    account_equity: float | None


class _FakeEquityRepo:
    def __init__(self, rows):
        self._rows = rows

    async def list_recent(self, *, limit=5000):
        return self._rows


@pytest.mark.asyncio
async def test_equity_curve_account_series_uses_snapshots():
    now = datetime.now(timezone.utc)
    rows = [
        _Snap(now - timedelta(hours=3), None),          # pre-P.56 → skipped
        _Snap(now - timedelta(hours=2), 100_500.0),
        _Snap(now - timedelta(hours=1), 103_792.06),
    ]
    req = _request(
        alpaca=_FakeAlpaca(equity=103_792.06, last_equity=103_000.0),
        eq_repo=_FakeEquityRepo(rows),
    )
    res = await equity_curve(req, window="all", series="account")  # type: ignore[arg-type]
    # NULL-account_equity row dropped; bot = account_equity − baseline(100k).
    assert [round(p["bot"], 2) for p in res] == [500.0, 3_792.06]


@pytest.mark.asyncio
async def test_equity_curve_default_series_unchanged():
    # series omitted → trade-derived path (back-compat); no trades_repo
    # on this request → [].
    req = _request(alpaca=None, eq_repo=_FakeEquityRepo([]))
    req.app.state.trades_repo = None
    res = await equity_curve(req, window="today")  # type: ignore[arg-type]
    assert res == []
