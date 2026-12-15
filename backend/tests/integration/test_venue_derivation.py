"""P.91 — the trading VENUE is derived from MODE at boot (never from a flag).

Pins the load-bearing invariant of the two-slot credential model on the
REAL lifespan boot path:

  * LIVE  + live-slot key  → AlpacaClient(paper=False), venue "live"
  * LIVE  + paper-slot key ONLY → dashboard-only (no client), broker_note
  * PAPER + paper-slot key → AlpacaClient(paper=True), venue "paper"/user
  * PAPER + live-slot key ONLY → the live key is NEVER used; PAPER falls
    back to the built-in paper key (venue "paper"/builtin)
"""
from __future__ import annotations

import pytest

from tests.integration.test_soft_restart_full_suite import _mk_app


def _record_client_ctor(monkeypatch):
    from app.modules.market_data.alpaca_client import AlpacaClient
    from app.modules.market_data.models import Account

    seen: list[dict] = []
    orig_init = AlpacaClient.__init__

    def _init(self, *, api_key, secret_key, paper=True, data_feed="iex", data_only=False):
        seen.append({"key": api_key, "paper": paper, "data_only": data_only})
        orig_init(
            self,
            api_key=api_key,
            secret_key=secret_key,
            paper=paper,
            data_feed=data_feed,
            data_only=data_only,
        )

    async def _fake_account(self):
        return Account(
            equity=21_000.0, cash=21_000.0, buying_power=42_000.0,
            portfolio_value=21_000.0, daytrading_buying_power=84_000.0,
            last_equity=21_000.0, pattern_day_trader=False,
            trading_blocked=False, transfers_blocked=False, account_blocked=False,
            account_number="PA00001234", status="ACTIVE", daytrade_count=0,
            multiplier=2.0,
        )

    monkeypatch.setattr(AlpacaClient, "__init__", _init)
    monkeypatch.setattr(AlpacaClient, "get_account", _fake_account)
    return seen


@pytest.mark.asyncio
async def test_live_mode_builds_paper_false_from_live_slot(monkeypatch, tmp_path):
    app = await _mk_app(tmp_path, monkeypatch, mode="LIVE")
    monkeypatch.setenv("ALPACA_LIVE_KEY", "AKLIVEFAKEFAKEFAKE1")
    monkeypatch.setenv("ALPACA_LIVE_SECRET", "livesecretlivesecretlivesecret")
    # Re-create settings so the env fields land.
    from app.config import Settings

    app.state.settings = Settings(
        mode="LIVE", demo_replay_loop=False,
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'app.db'}",
    )
    seen = _record_client_ctor(monkeypatch)
    from app.lifespan import lifespan as lifespan_cm

    async with lifespan_cm(app):
        trading = [s for s in seen if not s["data_only"]]
        assert trading, "expected a trading client to be built in LIVE"
        assert all(s["paper"] is False for s in trading)
        assert all(s["key"] == "AKLIVEFAKEFAKEFAKE1" for s in trading)
        assert app.state.trading_venue == "live"
        assert app.state.credential_origin == "user"
        assert app.state.alpaca is not None
        assert app.state.alpaca.venue == "live"


@pytest.mark.asyncio
async def test_live_mode_ignores_paper_slot_key(monkeypatch, tmp_path):
    """A PAPER-slot key must NEVER be pointed at the live host: LIVE with
    only `alpaca_key` set boots dashboard-only with an explicit note."""
    app = await _mk_app(
        tmp_path, monkeypatch, mode="LIVE",
        key="PKPAPERFAKEFAKEFAKE", secret="papersecretpapersecretpaper",
    )
    seen = _record_client_ctor(monkeypatch)
    from app.lifespan import lifespan as lifespan_cm

    async with lifespan_cm(app):
        assert [s for s in seen if not s["data_only"]] == []
        assert app.state.orchestrator is None
        assert app.state.alpaca is None
        assert app.state.trading_venue is None
        note = getattr(app.state, "broker_note", None)
        assert note and "LIVE" in note and "slot" in note.lower()


@pytest.mark.asyncio
async def test_paper_mode_builds_paper_true_from_paper_slot(monkeypatch, tmp_path):
    app = await _mk_app(
        tmp_path, monkeypatch, mode="PAPER",
        key="PKPAPERFAKEFAKEFAKE", secret="papersecretpapersecretpaper",
    )
    seen = _record_client_ctor(monkeypatch)
    from app.lifespan import lifespan as lifespan_cm

    async with lifespan_cm(app):
        trading = [s for s in seen if not s["data_only"]]
        assert trading and all(s["paper"] is True for s in trading)
        assert all(s["key"] == "PKPAPERFAKEFAKEFAKE" for s in trading)
        assert app.state.trading_venue == "paper"
        assert app.state.credential_origin == "user"


@pytest.mark.asyncio
async def test_paper_mode_never_uses_live_slot_key(monkeypatch, tmp_path):
    """PAPER with ONLY a live-slot key falls back to the built-in paper
    key — the live key is never routed to the paper host."""
    app = await _mk_app(tmp_path, monkeypatch, mode="PAPER")
    monkeypatch.setenv("ALPACA_LIVE_KEY", "AKLIVEFAKEFAKEFAKE1")
    monkeypatch.setenv("ALPACA_LIVE_SECRET", "livesecretlivesecretlivesecret")
    monkeypatch.setenv("TRA_BUILTIN_ALPACA_DATA_KEY", "PKBUILTINFAKEFAKE")
    monkeypatch.setenv("TRA_BUILTIN_ALPACA_DATA_SECRET", "builtinsecretbuiltinsecret")
    from app.config import Settings

    app.state.settings = Settings(
        mode="PAPER", demo_replay_loop=False,
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'app.db'}",
    )
    seen = _record_client_ctor(monkeypatch)
    from app.lifespan import lifespan as lifespan_cm

    async with lifespan_cm(app):
        trading = [s for s in seen if not s["data_only"]]
        assert trading and all(s["paper"] is True for s in trading)
        assert all(s["key"] == "PKBUILTINFAKEFAKE" for s in trading)
        assert not any(s["key"] == "AKLIVEFAKEFAKEFAKE1" for s in seen)
        assert app.state.trading_venue == "paper"
        assert app.state.credential_origin == "builtin"
