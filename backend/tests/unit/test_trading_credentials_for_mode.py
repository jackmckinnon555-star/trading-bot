"""P.53 / P.91 — trading credential resolution tests.

P.91 two-slot model: the trading VENUE is derived from MODE, never from a
flag. PAPER resolves the paper slot (`alpaca_key`/`alpaca_secret`) or the
built-in paper key (both paper=True); LIVE resolves ONLY the live slot
(`alpaca_live_key`/`alpaca_live_secret`, paper=False). The built-in key
never trades LIVE; the paper slot never trades LIVE either.
"""
from __future__ import annotations

from types import SimpleNamespace

from app.api.settings import (
    resolve_trading_credentials,
    trading_credentials_for_mode,
)


def _settings(
    key: str = "",
    secret: str = "",
    *,
    live_key: str = "",
    live_secret: str = "",
) -> SimpleNamespace:
    return SimpleNamespace(
        alpaca_key=key,
        alpaca_secret=secret,
        alpaca_live_key=live_key,
        alpaca_live_secret=live_secret,
        mode="PAPER",
    )


def test_user_key_wins(monkeypatch):
    monkeypatch.setenv("TRA_BUILTIN_ALPACA_DATA_KEY", "BUILTINKEY")
    monkeypatch.setenv("TRA_BUILTIN_ALPACA_DATA_SECRET", "BUILTINSECRET")
    k, s, origin = trading_credentials_for_mode(
        _settings("USERKEY", "USERSECRET"), "PAPER"
    )
    assert (k, s, origin) == ("USERKEY", "USERSECRET", "user")


def test_paper_falls_back_to_builtin(monkeypatch):
    monkeypatch.setenv("TRA_BUILTIN_ALPACA_DATA_KEY", "BUILTINKEY")
    monkeypatch.setenv("TRA_BUILTIN_ALPACA_DATA_SECRET", "BUILTINSECRET")
    k, s, origin = trading_credentials_for_mode(_settings(), "PAPER")
    assert (k, s, origin) == ("BUILTINKEY", "BUILTINSECRET", "builtin")


def test_live_never_uses_builtin(monkeypatch):
    """REGRESSION PIN — the built-in key is paper-only; LIVE must not
    resolve it even when present."""
    monkeypatch.setenv("TRA_BUILTIN_ALPACA_DATA_KEY", "BUILTINKEY")
    monkeypatch.setenv("TRA_BUILTIN_ALPACA_DATA_SECRET", "BUILTINSECRET")
    k, s, origin = trading_credentials_for_mode(_settings(), "LIVE")
    assert (k, s, origin) == ("", "", None)


def test_live_never_uses_paper_slot(monkeypatch):
    """P.91 PIN — a PAPER-slot key must NOT resolve for LIVE (the venue is
    a function of the slot; Alpaca issues distinct keypairs per venue)."""
    monkeypatch.delenv("TRA_BUILTIN_ALPACA_DATA_KEY", raising=False)
    tc = resolve_trading_credentials(_settings("USERKEY", "USERSECRET"), "LIVE")
    assert not tc.present
    assert tc.slot is None
    assert tc.paper is False


def test_live_uses_live_slot_with_paper_false(monkeypatch):
    monkeypatch.delenv("TRA_BUILTIN_ALPACA_DATA_KEY", raising=False)
    tc = resolve_trading_credentials(
        _settings(live_key="LIVEKEY", live_secret="LIVESECRET"), "LIVE"
    )
    assert tc.present
    assert (tc.key, tc.secret, tc.origin) == ("LIVEKEY", "LIVESECRET", "user")
    assert tc.paper is False
    assert tc.slot == "live"
    assert tc.venue == "live"
    # The legacy 3-tuple shim agrees.
    assert trading_credentials_for_mode(
        _settings(live_key="LIVEKEY", live_secret="LIVESECRET"), "LIVE"
    ) == ("LIVEKEY", "LIVESECRET", "user")


def test_paper_never_uses_live_slot(monkeypatch):
    """P.91 PIN — a LIVE-slot key must NOT be routed to the paper venue
    (and must not make PAPER look 'user'-keyed)."""
    monkeypatch.delenv("TRA_BUILTIN_ALPACA_DATA_KEY", raising=False)
    monkeypatch.delenv("TRA_BUILTIN_ALPACA_DATA_SECRET", raising=False)
    tc = resolve_trading_credentials(
        _settings(live_key="LIVEKEY", live_secret="LIVESECRET"), "PAPER"
    )
    assert not tc.present
    assert tc.paper is True


def test_paper_slot_is_paper_venue(monkeypatch):
    monkeypatch.delenv("TRA_BUILTIN_ALPACA_DATA_KEY", raising=False)
    tc = resolve_trading_credentials(_settings("USERKEY", "USERSECRET"), "PAPER")
    assert tc.present and tc.paper is True and tc.slot == "paper"
    assert tc.venue == "paper"


def test_nothing_resolves_to_none(monkeypatch):
    monkeypatch.delenv("TRA_BUILTIN_ALPACA_DATA_KEY", raising=False)
    monkeypatch.delenv("TRA_BUILTIN_ALPACA_DATA_SECRET", raising=False)
    k, s, origin = trading_credentials_for_mode(_settings(), "PAPER")
    assert (k, s, origin) == ("", "", None)


def test_demo_resolves_nothing(monkeypatch):
    monkeypatch.setenv("TRA_BUILTIN_ALPACA_DATA_KEY", "BUILTINKEY")
    monkeypatch.setenv("TRA_BUILTIN_ALPACA_DATA_SECRET", "BUILTINSECRET")
    tc = resolve_trading_credentials(_settings("USERKEY", "USERSECRET"), "DEMO")
    assert not tc.present
