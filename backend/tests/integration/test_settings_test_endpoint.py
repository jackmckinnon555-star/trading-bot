"""P.34 — POST /api/settings/credentials/test/{service} integration tests.

Each branch exercised:
  - alpaca       — calls AlpacaClient.get_account(); covers OK + NOT_CONFIGURED
  - anthropic    — synthesize() with max_tokens=1; covers NOT_CONFIGURED
  - finnhub      — quote("AAPL"); covers OK + NOT_CONFIGURED + EMPTY_RESPONSE
  - polygon_news — direct httpx call; covers NOT_CONFIGURED (no key)
  - slack        — direct httpx POST; covers NOT_CONFIGURED (no webhook)

The tests favour state injection on `app.state` over real network calls.
The `app` fixture from conftest.py wires lifespan with `alpaca_key=""`,
so the default state has no broker / LLM / news clients enabled — most
branches naturally hit NOT_CONFIGURED. Where we want OK we mount a tiny
fake on `app.state.<client>`.
"""
import pytest

from app.api import settings as settings_api
from app.modules import secrets

pytestmark = pytest.mark.asyncio


class _MemKeyring:
    """In-memory keyring so the Alpaca branches read a KNOWN saved key
    (never this machine's real keychain)."""

    class errors:  # noqa: N801 — mirrors keyring.errors
        class PasswordDeleteError(Exception):
            pass

    def __init__(self):
        self.storage: dict[tuple[str, str], str] = {}

    def set_password(self, svc, user, val):
        self.storage[(svc, user)] = val

    def get_password(self, svc, user):
        return self.storage.get((svc, user))

    def delete_password(self, svc, user):
        if (svc, user) not in self.storage:
            raise self.errors.PasswordDeleteError()
        del self.storage[(svc, user)]

    def get_keyring(self):
        return self


@pytest.fixture
def mem_keyring(monkeypatch):
    kr = _MemKeyring()
    monkeypatch.setattr(secrets, "_keyring", lambda: kr)
    return kr


class _FakeAccount:
    account_number = "PA12345678"
    status = "ACTIVE"
    equity = 25000.0
    pattern_day_trader = False
    daytrade_count = 1
    multiplier = 2.0
    shorting_enabled = False
    options_approved_level = 0
    options_trading_level = 0
    trading_blocked = False
    account_blocked = False


@pytest.mark.asyncio
async def test_unknown_service_400(client):
    r = await client.post("/api/settings/credentials/test/unknown_service")
    assert r.status_code == 400
    assert "unknown service" in r.json()["detail"]


@pytest.mark.asyncio
async def test_alpaca_not_configured(client, app, mem_keyring, monkeypatch):
    """P.91 — no SAVED paper-slot key → NOT_CONFIGURED, even though DEMO's
    `app.state.alpaca` (a DemoBroker) would happily answer get_account.
    The old endpoint false-greened here."""
    monkeypatch.setattr(app.state.settings, "alpaca_key", "", raising=False)
    monkeypatch.setattr(app.state.settings, "alpaca_secret", "", raising=False)
    r = await client.post("/api/settings/credentials/test/alpaca")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is False
    assert body["status"] == "NOT_CONFIGURED"
    assert "no paper account key" in body["detail"].lower()
    assert body["slot"] == "paper"


@pytest.mark.asyncio
async def test_alpaca_ok_probes_saved_key_not_app_state(
    client, app, mem_keyring, monkeypatch
):
    """P.91 — the endpoint probes the SAVED key on the paper venue via a
    throwaway client (never `app.state.alpaca`) and returns a profile."""
    secrets.store("default", "alpaca_key", "PKPAPERKEY000001")
    secrets.store("default", "alpaca_secret", "PAPERSECRET000001")
    seen: list[tuple[str, bool]] = []

    async def _probe(key, secret, *, paper, timeout_s=10.0):
        seen.append((key, paper))
        return _FakeAccount()

    monkeypatch.setattr(settings_api, "_probe_alpaca_key", _probe)
    # A poisoned app.state.alpaca proves it is NOT consulted.
    app.state.alpaca = object()
    r = await client.post("/api/settings/credentials/test/alpaca")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["status"] == "OK"
    assert body["venue"] == "paper"
    assert seen == [("PKPAPERKEY000001", True)]
    assert body["profile"]["account_last4"] == "5678"
    assert body["profile"]["account_type"] == "margin"
    assert body["profile"]["daytrade_count"] == 1
    # Never the full account number.
    assert "PA12345678" not in body["detail"]


@pytest.mark.asyncio
async def test_alpaca_live_not_configured(client, app, mem_keyring, monkeypatch):
    monkeypatch.setattr(app.state.settings, "alpaca_live_key", "", raising=False)
    monkeypatch.setattr(app.state.settings, "alpaca_live_secret", "", raising=False)
    r = await client.post("/api/settings/credentials/test/alpaca_live")
    body = r.json()
    assert body["ok"] is False
    assert body["status"] == "NOT_CONFIGURED"
    assert body["slot"] == "live"


@pytest.mark.asyncio
async def test_alpaca_live_ok_persists_verification(
    client, app, mem_keyring, monkeypatch
):
    """P.91 — a successful LIVE-slot probe (paper=False) stamps
    engine_state.live_key_verified with the key's last-4 + profile."""
    secrets.store("default", "alpaca_live_key", "AKLIVEKEY0000WXYZ")
    secrets.store("default", "alpaca_live_secret", "LIVESECRET000001")
    seen: list[tuple[str, bool]] = []

    async def _probe(key, secret, *, paper, timeout_s=10.0):
        seen.append((key, paper))
        return _FakeAccount()

    monkeypatch.setattr(settings_api, "_probe_alpaca_key", _probe)
    r = await client.post("/api/settings/credentials/test/alpaca_live")
    body = r.json()
    assert body["ok"] is True and body["venue"] == "live"
    assert seen == [("AKLIVEKEY0000WXYZ", False)]
    stamp = await app.state.engine_state_repo.get("live_key_verified")
    assert stamp is not None
    assert stamp["key_last4"] == "WXYZ"
    assert stamp["profile"]["account_last4"] == "5678"
    assert "AKLIVEKEY0000WXYZ" not in str(stamp)


@pytest.mark.asyncio
async def test_alpaca_venue_mismatch_detected(client, app, mem_keyring, monkeypatch):
    """P.91 — a LIVE key saved in the PAPER slot fails on paper-api but
    authenticates on the live host → VENUE_MISMATCH with a fix, nothing
    stored."""
    secrets.store("default", "alpaca_key", "AKACTUALLYLIVE0001")
    secrets.store("default", "alpaca_secret", "LIVESECRET000001")

    async def _probe(key, secret, *, paper, timeout_s=10.0):
        if paper:
            raise RuntimeError("401 unauthorized")
        return _FakeAccount()

    monkeypatch.setattr(settings_api, "_probe_alpaca_key", _probe)
    r = await client.post("/api/settings/credentials/test/alpaca")
    body = r.json()
    assert body["ok"] is False
    assert body["status"] == "VENUE_MISMATCH"
    assert "live" in body["detail"].lower()
    assert await app.state.engine_state_repo.get("live_key_verified") is None


@pytest.mark.asyncio
async def test_alpaca_bad_key_is_error_not_mismatch(
    client, app, mem_keyring, monkeypatch
):
    secrets.store("default", "alpaca_key", "PKBADKEY00000001")
    secrets.store("default", "alpaca_secret", "BADSECRET0000001")

    async def _probe(key, secret, *, paper, timeout_s=10.0):
        raise RuntimeError("401 unauthorized")

    monkeypatch.setattr(settings_api, "_probe_alpaca_key", _probe)
    r = await client.post("/api/settings/credentials/test/alpaca")
    body = r.json()
    assert body["ok"] is False
    assert body["status"] == "ERROR"
    assert "RuntimeError" in body["detail"]


@pytest.mark.asyncio
async def test_anthropic_not_configured(client, app):
    """No Anthropic key was supplied → app.state.anthropic._enabled is False
    (or the client itself is None)."""

    # Force the disabled path regardless of current wiring.
    class _FakeDisabledClient:
        _enabled = False

    app.state.anthropic = _FakeDisabledClient()
    r = await client.post("/api/settings/credentials/test/anthropic")
    body = r.json()
    assert body["ok"] is False
    assert body["status"] == "NOT_CONFIGURED"


@pytest.mark.asyncio
async def test_anthropic_ok_with_fake(client, app):
    """Mount a fake AnthropicClient that responds successfully + records the
    feature kwarg. Expect OK + a non-zero latency."""
    seen_features = []

    class _FakeAnthropic:
        # P.72 — the real client exposes `_available` (the endpoint reads it).
        _available = True

        async def synthesize(self, **kw):
            seen_features.append(kw.get("feature"))
            return {"content": "ok", "usage": {}}

    app.state.anthropic = _FakeAnthropic()
    r = await client.post("/api/settings/credentials/test/anthropic")
    body = r.json()
    assert body["ok"] is True
    assert body["status"] == "OK"
    assert seen_features == ["settings_test"]


@pytest.mark.asyncio
async def test_finnhub_not_configured(client, app):
    class _FakeDisabled:
        _enabled = False

    app.state.finnhub = _FakeDisabled()
    r = await client.post("/api/settings/credentials/test/finnhub")
    body = r.json()
    assert body["ok"] is False
    assert body["status"] == "NOT_CONFIGURED"


@pytest.mark.asyncio
async def test_finnhub_ok_with_fake(client, app):
    """Quote returns a positive 'c' field → OK; price echoed in detail."""

    class _FakeFinnhub:
        _enabled = True

        async def quote(self, symbol):
            return {"c": 195.42, "d": 0.0, "h": 196.0, "l": 194.0}

    app.state.finnhub = _FakeFinnhub()
    r = await client.post("/api/settings/credentials/test/finnhub")
    body = r.json()
    assert body["ok"] is True
    assert body["status"] == "OK"
    assert "AAPL" in body["detail"]
    assert "195.42" in body["detail"]


@pytest.mark.asyncio
async def test_finnhub_empty_response(client, app):
    """Quote returns price = 0 → EMPTY_RESPONSE branch."""

    class _FakeEmptyFinnhub:
        _enabled = True

        async def quote(self, symbol):
            return {"c": 0, "d": 0, "h": 0, "l": 0}

    app.state.finnhub = _FakeEmptyFinnhub()
    r = await client.post("/api/settings/credentials/test/finnhub")
    body = r.json()
    assert body["ok"] is False
    assert body["status"] == "EMPTY_RESPONSE"


@pytest.mark.asyncio
async def test_polygon_news_not_configured(client):
    # No polygon_news_key in the keychain → NOT_CONFIGURED before any HTTP call.
    r = await client.post("/api/settings/credentials/test/polygon_news")
    body = r.json()
    assert body["ok"] is False
    assert body["status"] == "NOT_CONFIGURED"


@pytest.mark.asyncio
async def test_slack_not_configured(client, app):
    # Slack webhook unset on settings → NOT_CONFIGURED.
    if hasattr(app.state.settings, "slack_alerts_webhook"):
        app.state.settings.slack_alerts_webhook = None
    r = await client.post("/api/settings/credentials/test/slack")
    body = r.json()
    assert body["ok"] is False
    assert body["status"] == "NOT_CONFIGURED"


@pytest.mark.asyncio
async def test_anthropic_error_path(client, app):
    """When synthesize raises, the endpoint returns ERROR with a concise
    detail; never lets the exception propagate as a 500."""

    class _FakeRaisingAnthropic:
        _available = True

        async def synthesize(self, **_kw):
            raise RuntimeError("simulated network failure")

    app.state.anthropic = _FakeRaisingAnthropic()
    r = await client.post("/api/settings/credentials/test/anthropic")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is False
    assert body["status"] == "ERROR"
    assert "RuntimeError" in body["detail"]
    assert "simulated" in body["detail"]
