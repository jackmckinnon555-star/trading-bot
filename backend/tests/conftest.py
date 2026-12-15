"""Shared test fixtures.

Defines:
  - `tmp_db_url`        — fresh SQLite file per test, with schema applied.
  - `db`                — connected `Database` against tmp_db_url.
  - `app`               — FastAPI app built via `create_app()` with overrides.
  - `client`            — httpx.AsyncClient against the app (for HTTP tests).
  - `fake_alpaca`       — in-memory broker substitute (account, orders, fills).
  - `silent_broadcaster` — Broadcaster that records publishes but doesn't fan out.

Per pivot plan §P.A.7.
"""
from __future__ import annotations
import os
import sys
from pathlib import Path
from typing import AsyncIterator

import pytest
import pytest_asyncio


# Make the `app` package importable when pytest is run from project root.
_BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))


# ─────────────────── Session TRA_DATA_DIR floor (P.99) ───────────────────
#
# `paths.user_data_dir()` refuses the real per-user folder inside any pytest
# process (P.99 isolation guard). The autouse fixture below pins a per-test
# scratch dir, but module-level code runs at COLLECTION time, before any
# fixture exists — so set a session-wide scratch dir here as the floor. An
# outer TRA_DATA_DIR (CI) is kept.
if not os.environ.get("TRA_DATA_DIR", "").strip():
    import atexit
    import shutil
    import tempfile

    _SESSION_DATA_DIR = tempfile.mkdtemp(prefix="tra-pytest-userdata-")
    os.environ["TRA_DATA_DIR"] = _SESSION_DATA_DIR
    atexit.register(shutil.rmtree, _SESSION_DATA_DIR, True)


# ───────────────────── User-data-dir isolation (P.91) ─────────────────────
#
# P.91 moved the live-trading lock files (kill / unlock / quiz flags) from
# the process-CWD `data/` dir to `paths.user_data_dir()`. `user_data_dir()`
# honors `TRA_DATA_DIR` (P.79), so pin it to a per-test scratch dir for
# EVERY test — a lifespan-booting test must never read/clear/write the
# operator's REAL kill flag, audit chain, reports, or `.onboarded` marker.
# Tests that additionally monkeypatch `paths.user_data_dir` (the `app`
# fixture) still win — this is the floor, not the ceiling.
@pytest.fixture(autouse=True)
def _isolate_user_data_dir(monkeypatch, tmp_path: Path):
    scratch = tmp_path / "_tra_userdata"
    scratch.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("TRA_DATA_DIR", str(scratch))
    yield scratch


# ───────────────────── Offline websocket streams (P.102) ─────────────────────
#
# Until P.102 `AlpacaClient._supervise` never actually ran a stream, so the
# lifespan-booting tests (PAPER/LIVE boots, soft_restart, venue derivation)
# silently never touched the network. Now they would open real websockets to
# Alpaca with their fake keys. Park each stream cycle instead — a connected
# but silent stream, cancelled by `stop_streams` as in production. A test
# module that drives the real cycle against fake stream objects sets
# `USES_REAL_STREAM_CYCLE = True`.
@pytest.fixture(autouse=True)
def _offline_alpaca_streams(request, monkeypatch):
    if getattr(request.module, "USES_REAL_STREAM_CYCLE", False):
        yield
        return
    try:
        from app.modules.market_data.alpaca_client import AlpacaClient
    except Exception:  # pragma: no cover — module unimportable in this env
        yield
        return
    import asyncio

    async def _parked_cycle(self, stream, name, *, send_subscriptions, state):
        await asyncio.Event().wait()

    monkeypatch.setattr(AlpacaClient, "_run_stream_cycle", _parked_cycle)
    yield


# ─────────────── In-memory keychain + inert alert channels (P.103) ───────────────
#
# `secrets._keyring()` imports the REAL `keyring` package — on the operator's
# machine that is Windows Credential Manager, which holds their Alpaca keys and
# their private ntfy alert topic. Any test that reached the credential store
# without its own fake (every lifespan boot, the credential API, the
# not-configured endpoint tests) read — and could write — that real store, and
# a critical audit raised during a boot could push to the operator's phone.
# Give every test an EMPTY in-memory keychain; a test that patches `_keyring`
# itself still wins (its monkeypatch runs after this one). The tray toast and
# the two network senders are made inert too. A module that drives a real
# sender against a fake httpx client sets `USES_REAL_ALERT_SENDERS = True`.
# `secrets._keyring()` also refuses the real backend inside any pytest
# process, so a probe run from outside backend/tests fails loudly instead.
class _TestKeyringErrors:
    class PasswordDeleteError(Exception):
        pass


class InMemoryTestKeyring:
    """The `keyring` surface secrets.py uses, held in a dict."""

    errors = _TestKeyringErrors

    def __init__(self) -> None:
        self.storage: dict[tuple[str, str], str] = {}

    def set_password(self, service, key, value):
        self.storage[(service, key)] = value

    def get_password(self, service, key):
        return self.storage.get((service, key))

    def delete_password(self, service, key):
        if (service, key) not in self.storage:
            raise _TestKeyringErrors.PasswordDeleteError(key)
        del self.storage[(service, key)]

    def get_keyring(self):
        return self


@pytest.fixture(autouse=True)
def _isolated_keychain_and_alerts(request, monkeypatch):
    try:
        import app.modules.secrets as secrets_mod
    except Exception:  # pragma: no cover — module unimportable in this env
        yield None
        return
    kr = InMemoryTestKeyring()
    monkeypatch.setattr(secrets_mod, "_keyring", lambda: kr)
    try:
        import app.tray as tray_mod

        monkeypatch.setattr(tray_mod, "notify", lambda *a, **k: False)
    except Exception:  # pragma: no cover
        pass
    if not getattr(request.module, "USES_REAL_ALERT_SENDERS", False):
        try:
            from app.modules.notifier.alerts import AlertSink

            async def _inert_ntfy(self, req):
                return None

            async def _inert_slack(self, payload, *, strict=False):
                return None

            monkeypatch.setattr(AlertSink, "_send_via_ntfy", _inert_ntfy)
            monkeypatch.setattr(AlertSink, "_send_via_slack", _inert_slack)
        except Exception:  # pragma: no cover
            pass
    yield kr


@pytest.fixture
def no_real_side_effects(monkeypatch):
    """For lifespan-booting tests: no credential is read and no alert is
    sent. On top of the autouse isolation above, credential reads return
    nothing, the retired-name migration and the keychain probe are no-ops,
    and every alert the boot raises is recorded in the returned list instead
    of being dispatched. P.103 round 22 — it does not stop network reads: a
    DEMO boot still downloads public market data (no key, nothing sent about
    the operator)."""
    import app.modules.secrets as sec
    import app.tray as tray
    from app.modules.notifier.alerts import AlertSink

    monkeypatch.setattr(sec, "get", lambda *a, **k: None)
    monkeypatch.setattr(sec, "migrate_retired_credentials", lambda *a, **k: {})
    monkeypatch.setattr(sec, "keychain_available", lambda *a, **k: (False, "test"))
    monkeypatch.setattr(tray, "notify", lambda *a, **k: False)
    sent: list = []

    async def _dispatch(self, alert):
        sent.append(alert)

    async def _deliver_once(self, send, payload, *, channel):
        return "test"

    monkeypatch.setattr(AlertSink, "_dispatch", _dispatch)
    monkeypatch.setattr(AlertSink, "_deliver_once", _deliver_once)
    return sent


# ───────────────────────── Test DB ─────────────────────────


@pytest_asyncio.fixture
async def tmp_db_url(tmp_path: Path) -> AsyncIterator[str]:
    """SQLite URL pointing at a fresh per-test file. Schema is applied via
    Base.metadata.create_all (skipping Alembic for speed)."""
    db_file = tmp_path / "test.db"
    url = f"sqlite+aiosqlite:///{db_file}"
    yield url


@pytest_asyncio.fixture
async def db(tmp_db_url: str):
    from app.db.models import Base
    from app.db.session import Database

    database = await Database.connect(tmp_db_url)
    await database.run_pragmas()
    async with database.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    try:
        yield database
    finally:
        await database.close()


# ───────────────────────── Fake Alpaca ─────────────────────────


class FakeAlpaca:
    """In-memory broker that satisfies the surface BotEngine + Reconciler
    use. Doesn't simulate fills automatically; tests drive fills manually."""

    def __init__(self, *, equity: float = 100_000.0):
        self._equity = equity
        self._orders: list = []
        self._positions: list = []
        self._fill_handlers: list = []
        self._bar_handlers: list = []
        self.streams_started = False
        self.calls: dict[str, int] = {
            "submit_bracket": 0,
            "cancel_all_orders": 0,
            "close_all_positions": 0,
            "get_account": 0,
            "list_positions": 0,
            "list_orders": 0,
        }

    async def get_account(self):
        from app.modules.market_data.models import Account

        self.calls["get_account"] += 1
        return Account(
            equity=self._equity,
            cash=self._equity,
            buying_power=self._equity * 4,
            portfolio_value=self._equity,
            daytrading_buying_power=self._equity * 4,
            last_equity=self._equity,
            pattern_day_trader=False,
            trading_blocked=False,
            transfers_blocked=False,
            account_blocked=False,
        )

    async def list_positions(self):
        self.calls["list_positions"] += 1
        return list(self._positions)

    async def list_orders(self, *, status="all", limit=100, after=None):
        self.calls["list_orders"] += 1
        return list(self._orders)

    async def submit_bracket(self, req):
        from app.modules.market_data.models import OrderRef
        from datetime import datetime, timezone

        self.calls["submit_bracket"] += 1
        oid = f"fake-{len(self._orders) + 1}"
        order = OrderRef(
            id=oid,
            client_order_id=req.client_order_id or oid,
            symbol=req.symbol,
            side=req.side,
            qty=req.qty,
            status="new",
            submitted_at=datetime.now(timezone.utc),
        )
        self._orders.append(order)
        return order

    async def cancel_all_orders(self):
        self.calls["cancel_all_orders"] += 1
        n = len(self._orders)
        self._orders = []
        return list(range(n))

    async def close_all_positions(self, cancel_orders: bool = True):
        self.calls["close_all_positions"] += 1
        closed = list(self._positions)
        self._positions = []
        return closed

    async def close_position(self, symbol: str, qty=None):
        from app.modules.market_data.models import OrderRef
        from datetime import datetime, timezone

        self._positions = [p for p in self._positions if p.symbol != symbol]
        return OrderRef(
            id=f"close-{symbol}",
            client_order_id="",
            symbol=symbol,
            side="SELL",
            qty=int(qty or 0),
            status="filled",
            submitted_at=datetime.now(timezone.utc),
        )

    async def bars(self, symbols, *, timeframe="5Min", start=None, end=None, limit=None):
        return {s: [] for s in symbols}

    async def daily(self, symbols, lookback_days=30):
        return {s: [] for s in symbols}

    async def get_quote(self, symbol):
        return None

    def on_fill(self, fn):
        self._fill_handlers.append(fn)

    def on_bar(self, fn):
        self._bar_handlers.append(fn)

    async def start_streams(self, *, bar_symbols=()):
        self.streams_started = True

    async def stop_streams(self):
        self.streams_started = False

    async def update_bar_subscriptions(self, symbols):
        pass

    async def health(self):
        return {"status": "OK", "fake": True}


@pytest.fixture
def fake_alpaca() -> FakeAlpaca:
    return FakeAlpaca()


# ───────────────────────── Silent broadcaster ─────────────────────────


class SilentBroadcaster:
    """Records publishes; no clients, no fan-out, no asyncio tasks."""

    def __init__(self) -> None:
        self.published: list[tuple[str, dict]] = []

    def publish(self, topic: str, payload: dict) -> None:
        self.published.append((topic, payload))

    async def add_client(self, ws): pass
    async def remove_client(self, ws): pass
    async def subscribe(self, ws, topics): pass
    async def unsubscribe(self, ws, topics=None): pass
    async def shutdown(self): pass

    def by_topic(self, topic: str) -> list[dict]:
        return [p for t, p in self.published if t == topic]


@pytest.fixture
def silent_broadcaster() -> SilentBroadcaster:
    return SilentBroadcaster()


# ───────────────────────── App factory ─────────────────────────


@pytest_asyncio.fixture
async def app(monkeypatch, tmp_path: Path):
    """Build a FastAPI app pointed at a tmp DB. Alpaca-dependent components
    are SKIPPED because no broker key is set — that's the dashboard-only
    code path we want to exercise in most tests.

    Tests that need a wired broker should override `app.state.alpaca` and
    re-run lifespan-equivalent wiring manually."""
    monkeypatch.setenv("ALPACA_KEY", "")
    monkeypatch.setenv("ALPACA_SECRET", "")
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path / 'app.db'}")
    # Side-effect isolation: chdir so AuditLogger / BarFetcher / etc. write
    # under tmp_path and don't pollute the project's `data/` dir.
    monkeypatch.chdir(tmp_path)

    # P.41.I — isolate `paths` so the test doesn't poke real-machine
    # `.onboarded` state (which would change is_first_run() behavior
    # between test environments). Default canonical fixture pretends the
    # operator has already onboarded (is_first_run() → False); tests that
    # want to exercise the first-run path opt in via their own fixture.
    from app import paths as _paths
    _user_dir = tmp_path / "_userdata"
    _user_dir.mkdir(parents=True, exist_ok=True)
    (_user_dir / ".onboarded").write_text("2026-01-01T00:00:00")
    monkeypatch.setattr(_paths, "user_data_dir", lambda: _user_dir)
    monkeypatch.setattr(
        _paths, "first_run_marker_path", lambda: _user_dir / ".onboarded"
    )

    from app.config import Settings
    from app.db.models import Base
    from app.db.session import Database
    from app.main import create_app

    # Pre-create the schema so lifespan doesn't need Alembic.
    pre_db = await Database.connect(f"sqlite+aiosqlite:///{tmp_path / 'app.db'}")
    await pre_db.run_pragmas()
    async with pre_db.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await pre_db.close()

    app = create_app()
    # Override Settings instance with our tmp DB URL.
    app.state.settings = Settings(
        alpaca_key="",
        alpaca_secret="",
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'app.db'}",
    )

    # Manually trigger the lifespan to wire components.
    from app.lifespan import lifespan as lifespan_cm

    async with lifespan_cm(app):
        yield app


@pytest_asyncio.fixture
async def client(app):
    """httpx.AsyncClient bound to the app via in-process ASGI transport."""
    import httpx

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c
