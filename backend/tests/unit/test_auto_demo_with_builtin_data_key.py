"""P.49 — channel-separation regression guard.

The built-in paper DATA key must live on a SEPARATE channel from the
user's trading credentials. If it leaked into `_effective_credentials()`
as `alpaca_key`/`alpaca_secret`, then `has_alpaca` would go true and the
app would boot PAPER (trading on the shared bundled account!) instead of
auto-DEMO. This test pins that the built-in key does NOT populate the
trading creds, so a fresh user still auto-DEMOs.
"""
from __future__ import annotations

import app.defaults.builtin_data as bd
from app.config import Settings
from app.lifespan import _effective_credentials


def test_builtin_data_key_not_in_trading_creds(monkeypatch):
    # No keychain values at all.
    monkeypatch.setattr("app.lifespan.secrets.get", lambda tenant, name: None)
    # A built-in DATA key IS configured (separate env channel).
    monkeypatch.setenv(bd._ENV_KEY, "PKBUILTIN")
    monkeypatch.setenv(bd._ENV_SECRET, "builtinsecret")

    settings = Settings(alpaca_key="", alpaca_secret="")
    creds = _effective_credentials(settings)

    # The trading creds must remain empty — the built-in DATA key uses
    # different env var names and never flows into `creds`.
    assert creds.get("alpaca_key", "") == ""
    assert creds.get("alpaca_secret", "") == ""

    # The exact gate lifespan uses for auto-DEMO:
    has_alpaca = bool(creds.get("alpaca_key") and creds.get("alpaca_secret"))
    assert has_alpaca is False

    # Yet the built-in DATA key IS resolvable on its own channel.
    assert bd.builtin_data_credentials() == ("PKBUILTIN", "builtinsecret")


def test_user_trading_key_still_populates_creds(monkeypatch):
    # User HAS set their own Alpaca trading key in the keychain.
    def fake_get(tenant, name):
        return {"alpaca_key": "AKUSER", "alpaca_secret": "usersecret"}.get(name)

    monkeypatch.setattr("app.lifespan.secrets.get", fake_get)
    settings = Settings(alpaca_key="", alpaca_secret="")
    creds = _effective_credentials(settings)
    assert creds.get("alpaca_key") == "AKUSER"
    has_alpaca = bool(creds.get("alpaca_key") and creds.get("alpaca_secret"))
    assert has_alpaca is True
