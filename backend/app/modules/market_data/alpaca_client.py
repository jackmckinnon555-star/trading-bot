"""Alpaca client — REST + WebSocket data + WebSocket trade streams.

Per plan Step 11:
  - REST: submit_bracket, cancel_all_orders, close_all_positions,
          list_positions, list_orders, get_account, bars, daily, get_quote
  - WS:   subscribe_fills, subscribe_bars, start_streams, stop_streams
  - Reconnect: `_supervise` owns one connect → subscribe → consume cycle
               per attempt and backs off exponentially (1s base, 60s cap,
               50% jitter) whenever a cycle ends — 406 "connection limit
               exceeded", auth failure, DNS/socket error, or a dropped
               socket. A cycle that stayed connected ≥ STREAM_STABLE_S
               resets the backoff so a blip after hours of uptime
               reconnects in ~1s.
  - alpaca-py >= 0.30 with v0.43.x corporate-action response shape

This file deliberately wraps the SDK so:
  1. The rest of the codebase has ONE seam to mock for tests.
  2. We can swap to a different broker later without touching engine code.
  3. Reconnect/backoff/circuit-breaker logic lives in one place.

Stream lifecycle (P.102, alpaca-py 0.43.3):
  - `StockDataStream._run_forever` / `TradingStream._run_forever` are
    COROUTINE functions. Until P.102 `_supervise` ran them through
    `asyncio.to_thread`, which only built a coroutine object that was never
    awaited: neither websocket ever connected, in any release. Every "dead
    fill stream on the shared paper account" diagnosis (P.49.7, P.80) and the
    frozen-core-universe bars were this.
  - We do NOT simply `await stream._run_forever()` either. Its internal loop
    (verified against 0.43.3 with the network stubbed out) (a) catches the
    406 ValueError and reconnects with `sleep(0)` between attempts — no
    backoff, the 406 never reaches us; (b) on TradingStream, a `_consume`
    error leaves `_running=True`, after which the loop spins without ever
    reading or reconnecting again — a silently dead trade stream; and
    (c) never closes the old socket before a non-websocket-error retry.
    So `_run_stream_cycle` drives the SDK's own `_start_ws` /
    `_send_subscribe_msg` / `_consume` / `close` coroutines directly, ON the
    event loop. `tests/unit/test_p102_stream_supervisor.py` pins that SDK
    surface so an alpaca-py upgrade that renames it fails loudly.
  - The SDK's public `subscribe_bars` / `unsubscribe_bars` / `stop()` do
    `run_coroutine_threadsafe(...).result()` once the stream runs — called
    from the loop thread that blocks the loop waiting on itself (a full app
    deadlock in the strategy warmups). `update_bar_subscriptions` and
    `stop_streams` therefore use the on-loop coroutines instead.
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import os
import random
import threading
import uuid
from collections.abc import Awaitable, Callable, Iterable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import structlog

# alpaca-py imports are lazy at module level so unit tests that only need the
# pure-python types can import this module without the SDK installed.
try:
    from alpaca.common.enums import Sort
    from alpaca.data.historical import StockHistoricalDataClient
    from alpaca.data.live import StockDataStream
    from alpaca.data.requests import StockBarsRequest, StockLatestQuoteRequest
    from alpaca.data.timeframe import TimeFrame, TimeFrameUnit
    from alpaca.trading.client import TradingClient
    from alpaca.trading.enums import OrderClass, OrderSide, QueryOrderStatus, TimeInForce
    from alpaca.trading.requests import (
        ClosePositionRequest,
        GetOrdersRequest,
        LimitOrderRequest,
        MarketOrderRequest,
        StopLossRequest,
        TakeProfitRequest,
    )
    from alpaca.trading.stream import TradingStream
    _ALPACA_AVAILABLE = True
except ImportError:  # pragma: no cover — only relevant in unit-test envs
    _ALPACA_AVAILABLE = False
    TradingClient = object  # type: ignore[misc,assignment]

# T1.E — alpaca-py options SDK is gated separately because older
# alpaca-py versions don't ship it. Methods that use these gracefully
# return empty results when the import is missing.
try:
    from alpaca.data.historical.option import OptionHistoricalDataClient
    from alpaca.data.requests import OptionChainRequest
    from alpaca.trading.enums import (
        AssetStatus as _AlpacaAssetStatus,
    )
    from alpaca.trading.enums import (
        ContractType as _AlpacaContractType,
    )
    from alpaca.trading.enums import (
        OrderClass as _AlpacaOrderClass,
    )
    from alpaca.trading.requests import (
        GetOptionContractsRequest,
        OptionLegRequest,
    )
    _ALPACA_OPTIONS_AVAILABLE = True
except ImportError:  # pragma: no cover
    _ALPACA_OPTIONS_AVAILABLE = False
    OptionHistoricalDataClient = None  # type: ignore[assignment]

import contextlib

# P.102 — transient websocket failures (dropped socket, bad handshake) are
# logged without a traceback; `websockets` ships with alpaca-py.
try:
    from websockets.exceptions import WebSocketException as _WebSocketException
except ImportError:  # pragma: no cover — only relevant in unit-test envs
    class _WebSocketException(Exception):  # type: ignore[no-redef]  # noqa: N818
        pass

from app.modules.market_data.models import (
    Account,
    Bar,
    BracketRequest,
    Fill,
    MarketClock,
    OptionContract,
    OptionQuote,
    OptionSpreadRequest,
    OrderRef,
    Position,
    Quote,
    parse_occ_symbol,
)

log = structlog.get_logger("md.alpaca")

# P.89 — this install's short identity, stamped into every order's
# client_order_id so shared-account activity is attributable per system.
_INSTANCE_TAG: str | None = None


def _instance_tag() -> str:
    """First 8 hex chars of this install's persistent instance id
    (P.43 federation identity); "00000000" when unresolvable."""
    global _INSTANCE_TAG
    if _INSTANCE_TAG is None:
        try:
            from app.modules.federation.identity import get_instance_id

            _INSTANCE_TAG = (
                get_instance_id().replace("-", "")[:8].lower() or "00000000"
            )
        except Exception:
            _INSTANCE_TAG = "00000000"
    return _INSTANCE_TAG

# Reconnect parameters (plan §11.2 risk #2).
RECONNECT_BASE = 1.0
RECONNECT_CAP = 60.0
JITTER = 0.5
# P.102 — websocket stream cycle bounds. The SDK's `_auth` awaits the
# server's reply with no timeout, so a half-open connect could hang a cycle
# forever; a cycle that stays connected this long resets the backoff.
STREAM_CONNECT_TIMEOUT_S = 30.0
STREAM_STABLE_S = 60.0
STREAM_CLOSE_TIMEOUT_S = 3.0
STREAM_SUBSCRIBE_TIMEOUT_S = 10.0

# Circuit breaker thresholds.
CB_FAILURE_THRESHOLD = 3
CB_OPEN_DURATION = 30.0  # seconds
# P.98 review2 [C3] — the longest a measurement-only `peek_quote` may take.
# It never touches the breaker, so a slow/failing data feed can't block the
# trading calls; this bound keeps it from stalling its caller either.
PEEK_QUOTE_TIMEOUT_S = 1.0
# P.98 review 3 — alpaca-py passes no request timeout, so a peek whose socket
# never returns leaves its future unfinished forever; single-flight then
# refused every later peek for the life of the process. A read stuck this
# long is abandoned (its daemon thread is left behind) and a new peek may run.
PEEK_QUOTE_ABANDON_S = 60.0


def _envf(name: str, default: float) -> float:
    """Env-overridable float (bad/absent value -> default)."""
    try:
        v = os.environ.get(name)
        return float(v) if v not in (None, "") else default
    except (TypeError, ValueError):
        return default


# P.100 P0.1 — BOUNDED BROKER I/O.
#
# alpaca-py builds its own `requests.Session` and never passes a timeout, so
# a half-open socket can park ANY broker call forever. That is survivable on
# a read; it is not survivable on the emergency flatten, which cancels every
# protective stop BEFORE it closes the positions those stops were guarding.
# On 2026-09 the kill path was unbounded end to end: a hang on row 1 meant
# rows 2..N were never submitted (naked, with their broker-side protection
# already removed) and `POST /api/control/kill` never returned at all.
#
# Three layers, because each answers a different failure:
#   1. SDK session timeout      — the socket itself gives up.
#   2. asyncio.wait_for         — the awaiting coroutine gives up.
#   3. dedicated daemon thread  — an abandoned call leaks ONE thread instead
#                                 of occupying a slot in the shared default
#                                 executor (wait_for cancels the await, never
#                                 the worker).
#
# The budgets are judgement, not measurement — no real close has ever been
# timed against Alpaca's live endpoints from this app — so every one is
# env-overridable.
SDK_CONNECT_TIMEOUT_S = _envf("TRA_BROKER_CONNECT_TIMEOUT_S", 5.0)
SDK_READ_TIMEOUT_S = _envf("TRA_BROKER_READ_TIMEOUT_S", 15.0)
CLOSE_POSITION_TIMEOUT_S = _envf("TRA_BROKER_CLOSE_POSITION_TIMEOUT_S", 20.0)
CLOSE_ALL_POSITIONS_TIMEOUT_S = _envf("TRA_BROKER_CLOSE_ALL_TIMEOUT_S", 45.0)
CANCEL_TIMEOUT_S = _envf("TRA_BROKER_CANCEL_TIMEOUT_S", 10.0)


def _install_session_timeout(client: Any, *, label: str) -> bool:
    """Give `client`'s underlying requests.Session a DEFAULT timeout.

    Best-effort and defensive by construction: alpaca-py's `_session` is a
    private attribute, so a rename in a future SDK must degrade to today's
    behaviour plus a warning — never break the constructor. Returns True
    only when the wrap actually took.
    """
    try:
        session = getattr(client, "_session", None)
        if session is None:
            log.warning("alpaca.session_timeout_unavailable", label=label)
            return False
        if getattr(session, "_tra_timeout_wrapped", False):
            return True
        original = session.request

        def _request(*args: Any, **kwargs: Any) -> Any:
            if kwargs.get("timeout") is None:
                kwargs["timeout"] = (SDK_CONNECT_TIMEOUT_S, SDK_READ_TIMEOUT_S)
            return original(*args, **kwargs)

        session.request = _request  # type: ignore[method-assign]
        session._tra_timeout_wrapped = True
        return True
    except Exception as e:  # noqa: BLE001 — never block construction
        log.warning(
            "alpaca.session_timeout_wrap_failed", label=label, err=str(e)
        )
        return False

# P.62 — transient connection-drop markers. A read that hits one of these gets
# ONE retry before the circuit counts a failure (the alpaca-py SDK wraps
# requests/urllib3, whose ConnectionError/ProtocolError are NOT stdlib
# ConnectionError, so match by class-name/message too). Reads only.
_TRANSIENT_DROP_MARKERS = (
    "remotedisconnected",
    "connectionreset",
    "connectionaborted",
    "connectionerror",
    "protocolerror",
    "incompleteread",
    "connection aborted",
    "connection reset",
    "connection refused",
    "broken pipe",
    "timed out",
    "timeout",
)


def _is_order_state_reject(exc: BaseException) -> bool:
    """P.98 review 3 — True when a cancel was refused because of the ORDER's
    own state, not because the broker is unreachable: HTTP 422 (already
    filled / cancelled / expired — Alpaca "order is not cancelable") or 404
    (no such order).

    `executor.close()` cancels every order a trade owns, which includes its
    already-FILLED entry parent. Counting those refusals as broker failures
    let one failed close ratchet the shared circuit breaker open on its own
    retries (three refused cancels per attempt), after which every
    close_position was refused too: a position left with no stop, retried
    and refused every tick."""
    status = getattr(exc, "status_code", None)
    try:
        if status is not None and int(status) in (404, 422):
            return True
    except (TypeError, ValueError):
        pass
    text = str(exc).lower()
    return "not cancelable" in text or "not cancellable" in text


def _is_held_qty_reject(exc: BaseException, *, require_403: bool = True) -> bool:
    """P.99 INC-1 — True when a close was refused only because the shares are
    still HELD by the position's own open orders: Alpaca HTTP 403, code
    40310000, "insufficient qty available", with a `held_for_orders` count.

    `executor.close()` cancels the bracket legs first, but a cancel settles
    asynchronously, and a close_position sent before it lands is refused this
    way. That is the broker answering, not the broker failing, so it must not
    strike the shared circuit breaker (on 2026-09-10 it did, stacking with the
    retry). Code 40310000 alone is NOT enough: Alpaca also uses it for
    insufficient buying power, which is a real refusal.

    ``require_403=False`` lets the executor recognise the same refusal from a
    test double that carries no HTTP status."""
    if require_403:
        status = getattr(exc, "status_code", None)
        try:
            if status is None or int(status) != 403:
                return False
        except (TypeError, ValueError):
            return False
    text = str(exc).lower()
    return "insufficient qty" in text or "held_for_orders" in text


def _is_order_not_found(exc: BaseException, order_id: str) -> bool:
    """P.99 review — True when a single-order read failed because the order
    does not exist for this account: HTTP 404, or a ValueError for an id that
    is not a UUID at all (alpaca-py validates it locally, so no request went
    out). Every Alpaca order id is a UUID."""
    status = getattr(exc, "status_code", None)
    try:
        if status is not None and int(status) == 404:
            return True
    except (TypeError, ValueError):
        pass
    if isinstance(exc, ValueError):
        import uuid

        try:
            uuid.UUID(str(order_id))
        except (TypeError, ValueError):
            return True
    return False


def _is_transient_drop(exc: Exception) -> bool:
    """True if `exc` (or its cause/context chain) looks like a transient
    connection drop worth a single retry. Conservative for READS only."""
    seen: set[int] = set()
    cur: BaseException | None = exc
    for _ in range(5):
        if cur is None or id(cur) in seen:
            break
        seen.add(id(cur))
        if isinstance(cur, (ConnectionError, TimeoutError)):
            return True
        blob = f"{type(cur).__name__} {cur}".lower()
        if any(m in blob for m in _TRANSIENT_DROP_MARKERS):
            return True
        cur = cur.__cause__ or cur.__context__
    return False


class AlpacaCircuitOpen(Exception):
    """REST circuit breaker is open — refuse new requests until cooldown."""


class BrokerCallTimeout(TimeoutError):
    """P.100 P0.1 — a BOUNDED broker call (close / cancel) did not return
    inside its budget.

    Subclasses TimeoutError so callers that already treat a timeout as
    "broker unreachable" keep working unchanged. Two rules ride on this
    type, and both matter with real money:

      * a timing-out broker is a FAILING broker — it strikes the circuit
        breaker like any other transport failure;
      * a timed-out CLOSE is never retried. The call may well have reached
        Alpaca; re-submitting a close on a position that did close would
        open a short. The kill switch counts the row as UNVERIFIED instead,
        which is what makes its verdict `complete: false`.
    """


class BrokerSubmitAmbiguous(TimeoutError):
    """P.100 review C21 — an order SUBMIT whose outcome is unknown.

    The POST left this machine (the socket gave up waiting for the answer,
    or the gateway timed out), and the follow-up lookup by client order id
    could not settle whether Alpaca accepted it. Treating that as a failed
    submit is the dangerous reading: no counters are booked, no row is
    written, nothing blocks the symbol, and the next tick can open a SECOND
    real position while the first one is live. Callers must book it
    conservatively and refuse re-entry on the symbol until it resolves.
    """

    def __init__(self, message: str, *, client_order_id: str, symbol: str, qty: int):
        super().__init__(message)
        self.client_order_id = client_order_id
        self.symbol = symbol
        self.qty = qty


# P.100 review C00/C21 — a failure on a WRITE (close, cancel, submit) splits
# three ways, and only one of them is safe to retry:
#   * the request provably never left this machine (connect timeout, DNS
#     failure, refused connection) — a genuine failure, retry is safe;
#   * the broker answered with a refusal (4xx, a held-qty reject) — a
#     genuine failure, the caller's own reject handling applies;
#   * the request WENT OUT and no answer came back (read timeout, the
#     connection dropped mid-response, a 504 from the gateway) — the outcome
#     is UNKNOWN. The close may have filled. Re-sending it sells shares this
#     bot no longer owns, including an operator's own.
# The 15s socket read timeout is shorter than every call budget, so the third
# case surfaces as a requests `ReadTimeout` (an OSError, not a TimeoutError)
# long before `wait_for` expires. Before this classifier, that slid past every
# `except BrokerCallTimeout` into the "refused, retry it" branch.
_NEVER_SENT_MARKERS = (
    "connecttimeout",
    "connect timeout",
    "newconnectionerror",
    "failed to establish a new connection",
    "nameresolutionerror",
    "name resolution",
    "getaddrinfo",
    "nodename nor servname",
    "connection refused",
    "connectionrefused",
    # our own REST circuit breaker refused the call before it was sent
    "alpaca rest circuit open",
)
_OUTCOME_UNKNOWN_MARKERS = (
    "readtimeout",
    "read timed out",
    "remotedisconnected",
    "remote end closed connection",
    "connection aborted",
    "connectionaborted",
    "connectionreset",
    "connection reset",
    "incompleteread",
    "protocolerror",
    "chunkedencodingerror",
    "gateway timeout",
    "timed out",
    # P.100 verification V01 — a TLS or proxy failure, or a connection error
    # with no never-sent evidence, can happen AFTER the request was written.
    "sslerror",
    "ssl:",
    "proxyerror",
    "connectionerror",
    "broken pipe",
    "brokenpipe",
)


def _mutation_outcome_unknown(exc: BaseException) -> bool:
    """True when a WRITE may have reached the broker but its answer was lost.

    Conservative in the direction that protects real money: anything that
    looks like "sent, then silence" is UNKNOWN; only positive evidence that
    the request never left counts as a plain failure.
    """
    if isinstance(exc, BrokerCallTimeout):
        return True
    chain: list[BaseException] = []
    seen: set[int] = set()
    cur: BaseException | None = exc
    for _ in range(8):
        if cur is None or id(cur) in seen:
            break
        seen.add(id(cur))
        chain.append(cur)
        cur = cur.__cause__ or cur.__context__
    blobs = [f"{type(c).__name__} {c}".lower() for c in chain]
    # Positive evidence it never left wins outright.
    if any(m in blob for blob in blobs for m in _NEVER_SENT_MARKERS):
        return False
    for c in chain:
        status = getattr(c, "status_code", None)
        try:
            # P.100 verification V01 — ANY 5xx, not only 504. A 500/502/503
            # from the gateway can follow an upstream that already processed
            # the write; only a 4xx is a refusal the broker actually made.
            if status is not None and int(status) >= 500:
                return True
        except (TypeError, ValueError):
            pass
        if isinstance(c, TimeoutError):
            return True
    return any(m in blob for blob in blobs for m in _OUTCOME_UNKNOWN_MARKERS)


class BrokerAccountUnusable(RuntimeError):
    """P.77.0 — the broker returned an account whose money fields are ALL
    None (equity, portfolio_value and cash). Raised once, with the null
    fields named, instead of an opaque per-field ``float(None)`` TypeError
    on every call. Callers treat this as "account exists but is unusable
    for sizing" and degrade honestly (last-known equity / health note)."""


def _first_float(*candidates: Any) -> float | None:
    """First candidate that coerces to float, else None.

    P.77.0 — Alpaca's paper-account API can return None for individual
    money fields (observed July 2026: ``daytrading_buying_power`` and
    ``pattern_day_trader`` went null on the shared paper account, which
    made the naive ``float(raw.x)`` raise on EVERY get_account() call and
    silently stalled all sizing). This is coercion of a real broker
    response with documented fallbacks — never fabrication."""
    for c in candidates:
        if c is None:
            continue
        try:
            return float(c)
        except (TypeError, ValueError):
            continue
    return None


class AlpacaClient:
    """Async wrapper around the Alpaca Trading + Data SDK.

    All public methods are async; they run blocking SDK calls in a thread
    pool via `asyncio.to_thread` so the event loop stays responsive.
    """

    def __init__(
        self,
        *,
        api_key: str,
        secret_key: str,
        paper: bool = True,
        data_feed: str = "iex",
        data_only: bool = False,
    ):
        if not _ALPACA_AVAILABLE:
            raise RuntimeError(
                "alpaca-py is not installed. `uv pip install alpaca-py`."
            )
        self._api_key = api_key
        self._secret_key = secret_key
        self._paper = paper
        self._data_feed = data_feed.lower()  # iex | sip
        # P.49 — a data-only client (e.g. the bundled paper DATA key) builds
        # NO TradingClient. Every trading/account method goes through the
        # `_trading` property, which raises a clear RuntimeError here. This
        # makes it structurally impossible to route orders through a data
        # key — defense-in-depth on top of the lifespan channel separation.
        self._data_only = data_only
        self._trading_client = (
            None if data_only else TradingClient(api_key, secret_key, paper=paper)
        )
        self._data = StockHistoricalDataClient(api_key, secret_key)
        # P.100 review C22 — a SEPARATE TradingClient for writes (submit,
        # close, cancel) with alpaca-py's internal retry loop switched OFF.
        # That loop re-POSTs on 429/504 with 3s sleeps, inside the worker
        # thread. When `_bounded_thread_call` gives up at its deadline the
        # thread keeps running, so a close already reported as "timed out,
        # never retried" could be re-sent — and fill — with its order id
        # landing in a future nobody reads. With retry off, a detached thread
        # makes at most ONE request. Reads keep the SDK's 429 backoff on the
        # main client (the shared paper key hits rate limits across installs).
        self._trading_mutations_client = (
            None if data_only else TradingClient(api_key, secret_key, paper=paper)
        )
        self._sdk_retry_disabled_on_writes = self._disable_sdk_retry(
            self._trading_mutations_client
        )

        # P.100 P0.1 layer 1 — the SDK's own sockets get a default timeout.
        # Recorded (not asserted) so `/api/health` can say honestly whether
        # the wrap took: it is the one layer that cannot be proven by a unit
        # test against the real endpoints.
        self._session_timeouts: dict[str, bool] = {
            "trading": (
                False
                if self._trading_client is None
                else _install_session_timeout(self._trading_client, label="trading")
            ),
            "trading_writes": (
                False
                if self._trading_mutations_client is None
                else _install_session_timeout(
                    self._trading_mutations_client, label="trading_writes"
                )
            ),
            "data": _install_session_timeout(self._data, label="data"),
        }

        # Stream state
        self._trading_stream: TradingStream | None = None
        self._data_stream: StockDataStream | None = None
        self._stream_tasks: list[asyncio.Task[Any]] = []
        self._fill_handlers: list[Callable[[Fill], Awaitable[None]]] = []
        self._bar_handlers: list[Callable[[Bar], Awaitable[None]]] = []
        self._subscribed_bar_symbols: set[str] = set()
        self._stop_event = asyncio.Event()
        # P.103 (O1) — what each websocket stream has done, for /api/health
        # (the operator's only read-only proof the streams deliver): per
        # stream connects, 406 connection-limit refusals, the last error and
        # when; and the bars the data stream has delivered.
        self._stream_stats: dict[str, dict[str, Any]] = {}
        self._stream_bars_received = 0
        self._last_stream_bar_at: datetime | None = None

        # Circuit breaker
        self._cb_failures = 0
        self._cb_open_until: float = 0.0
        # P.98 review2 [C3] — the in-flight measurement-only quote read
        # (single-flight: a stuck one makes the next peek return None).
        self._peek_future: concurrent.futures.Future | None = None

        # P.79 R5 — ids of LIQUIDATION orders we minted via close_position /
        # close_all_positions (max-hold, kill switch, manual close). The
        # Reconciler consults this set so it does NOT ingest a top-level
        # close/liquidation order (whose id is never persisted on the trade
        # row) as a phantom RECONCILED "trade". Bounded (drop-oldest) so a
        # long session can't grow it unbounded.
        self._liquidation_order_ids: list[str] = []
        self._liquidation_order_id_set: set[str] = set()
        # P.101 review 6 — told (symbol, order id, qty) when a close we had
        # given up on comes back, so the executor's close guard can settle on
        # that order instead of matching the order list on symbol and qty.
        self._late_close_listener: Any = None

        # P.90 B2 — the feed watchdog was DEAD CODE in PAPER/LIVE: the
        # health surfaces read `_last_real_bar_ts` off the broker, but
        # nothing on the real AlpacaClient ever assigned it — a frozen
        # feed showed a green badge all day. Stamped on every stream bar
        # AND every non-empty REST bars() fetch (the small-cap poll path).
        self._last_real_bar_ts: datetime | None = None

    @staticmethod
    def _in_rth(now: datetime | None = None) -> bool:
        """Weekday 9:30–16:00 ET (best-effort; falls back to True so a
        tz failure can never HIDE a degraded feed during the session)."""
        try:
            from zoneinfo import ZoneInfo

            et = (now or datetime.now(UTC)).astimezone(
                ZoneInfo("America/New_York")
            )
            if et.weekday() >= 5:
                return False
            from datetime import time as _time

            return _time(9, 30) <= et.time() <= _time(16, 0)
        except Exception:
            return True

    @property
    def data_source(self) -> str:
        """P.90 B2 — live/degraded freshness state, mirroring the
        DemoBroker's field so `compute_feed_health` works in PAPER/LIVE.
        Degraded only when a bar HAS been seen, has gone stale (>10min),
        and we are inside RTH (no false alarms overnight/weekends)."""
        ts = self._last_real_bar_ts
        if ts is None:
            return "live"  # boot grace — nothing received yet
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=UTC)
        age = (datetime.now(UTC) - ts).total_seconds()
        if age > 600 and self._in_rth():
            return "degraded"
        return "live"

    @property
    def liquidation_order_ids(self) -> set[str]:
        """P.79 R5 — read-only view of liquidation order ids the reconciler
        skips in Direction-1."""
        return self._liquidation_order_id_set

    @property
    def session_timeouts_installed(self) -> dict[str, bool]:
        """P.100 P0.1 — did the SDK-session timeout wrap take, per client?

        Surfaced on `/api/health` because this layer is the one that cannot
        be proven against Alpaca's real endpoints from a test: if a future
        alpaca-py renames `_session`, the honest answer is "False" here, not
        a silent regression to unbounded sockets.
        """
        return dict(self._session_timeouts)

    async def _bounded_thread_call(
        self,
        fn: Callable[..., Any],
        *args: Any,
        timeout_s: float,
        label: str,
        future_sink: Callable[[concurrent.futures.Future], None] | None = None,
        mutating: bool = False,
        on_late_result: Callable[[Any], None] | None = None,
        **kwargs: Any,
    ) -> Any:
        """P.100 P0.1 layers 2+3 — run a blocking SDK call with a deadline,
        on its OWN daemon thread.

        `asyncio.wait_for` cancels the await, never the worker, so a call
        parked on a half-open socket would otherwise hold a slot in the
        shared default executor forever — a handful of them starve every
        other broker call, including the next attempt to flatten. A
        dedicated thread means an abandoned call leaks exactly one thread.

        Generalised from `peek_quote`'s trick (P.98 review 3), which now
        rides this helper.

        Raises `BrokerCallTimeout` on expiry; propagates the call's own
        exception otherwise. The breaker is NOT touched here — each caller
        decides, because a measurement (`peek_quote`) must stay neutral
        while a close must not.

        P.100 review C00 — `mutating=True` (closes, cancels) also converts a
        call that FAILED with an outcome-unknown transport error into
        `BrokerCallTimeout`: the socket's own read timeout fires before this
        deadline, and it is the same "sent, no answer" situation.

        P.100 review C22 — `on_late_result` runs on the event loop if the call
        finishes AFTER it was abandoned, so a close that lands late still has
        its order id recorded.
        """
        cfut: concurrent.futures.Future = concurrent.futures.Future()
        abandoned = {"v": False}
        if on_late_result is not None:
            loop = asyncio.get_running_loop()

            def _late(done: concurrent.futures.Future) -> None:
                if done.cancelled() or done.exception() is not None:
                    return

                def _deliver() -> None:
                    if not abandoned["v"]:
                        return
                    try:
                        on_late_result(done.result())
                    except Exception as e:  # noqa: BLE001
                        log.warning(
                            "alpaca.late_result_handler_err", label=label, err=str(e)
                        )

                try:
                    loop.call_soon_threadsafe(_deliver)
                except RuntimeError:
                    # Loop already closed (shutdown) — nothing to record into.
                    pass

            cfut.add_done_callback(_late)

        def _run() -> None:
            if not cfut.set_running_or_notify_cancel():
                return
            try:
                cfut.set_result(fn(*args, **kwargs))
            except BaseException as e:  # noqa: BLE001 — surfaced via the future
                cfut.set_exception(e)

        if future_sink is not None:
            future_sink(cfut)
        threading.Thread(
            target=_run, name=f"alpaca-{label}", daemon=True
        ).start()
        try:
            return await asyncio.wait_for(
                asyncio.wrap_future(cfut), timeout=timeout_s
            )
        except TimeoutError:
            # A TimeoutError raised by the CALL itself (e.g. a socket read
            # timeout from layer 1) is the broker answering, not our
            # deadline — re-raise it unchanged so the caller sees the real
            # cause. `wait_for`'s own expiry leaves the future unfinished
            # (it cannot cancel a RUNNING worker).
            if cfut.done() and not cfut.cancelled():
                inner = cfut.exception()
                if inner is not None:
                    if mutating and _mutation_outcome_unknown(inner):
                        raise BrokerCallTimeout(
                            f"{label} outcome unknown ({type(inner).__name__})"
                        ) from inner
                    raise inner from None
            # The worker thread is deliberately left running and detached.
            abandoned["v"] = True
            log.error(
                "alpaca.call_timeout", label=label, timeout_s=round(timeout_s, 2)
            )
            raise BrokerCallTimeout(
                f"{label} did not return within {timeout_s:.1f}s"
            ) from None
        except Exception as e:
            if mutating and _mutation_outcome_unknown(e):
                log.error(
                    "alpaca.write_outcome_unknown",
                    label=label,
                    err_type=type(e).__name__,
                    note="request sent, answer lost - treated as a timeout, never retried",
                )
                raise BrokerCallTimeout(
                    f"{label} outcome unknown ({type(e).__name__})"
                ) from e
            raise

    def _note_liquidation_order(self, order_id: Any) -> None:
        """P.79 R5 — remember a close/liquidation order id (bounded FIFO)."""
        oid = str(order_id or "").strip()
        if not oid or oid in self._liquidation_order_id_set:
            return
        self._liquidation_order_ids.append(oid)
        self._liquidation_order_id_set.add(oid)
        # Cap the memory: keep the most-recent ~4000 close ids.
        if len(self._liquidation_order_ids) > 4000:
            drop = self._liquidation_order_ids.pop(0)
            self._liquidation_order_id_set.discard(drop)

    def set_late_close_listener(self, fn: Any) -> None:
        """P.101 review 6 — one listener (the running executor; a rebuilt
        executor replaces the old one)."""
        self._late_close_listener = fn

    def _record_late_close(
        self, raw: Any, *, label: str, symbol: str | None = None
    ) -> None:
        """P.100 review C22 — a close we had already given up on landed.

        Record its order id so the reconciler does not ingest it as a phantom
        external fill, and say so loudly: the kill verdict (or a max-hold
        close) reported this row as unverified, and the operator can now
        match the two.
        """
        items = raw if isinstance(raw, (list, tuple)) else [raw]
        for item in items:
            body = getattr(item, "body", item)
            oid = getattr(body, "id", None)
            if oid is None:
                continue
            self._note_liquidation_order(oid)
            log.warning(
                "alpaca.late_close_landed",
                label=label,
                symbol=symbol or getattr(body, "symbol", None),
                order_id=str(oid),
                note="a close that timed out locally reached the broker",
            )
            listener = self._late_close_listener
            if listener is not None:
                try:
                    listener(
                        symbol or getattr(body, "symbol", None),
                        str(oid),
                        getattr(body, "qty", None),
                    )
                except Exception as e:  # noqa: BLE001
                    log.warning("alpaca.late_close_listener_err", err=str(e))

    async def _resolve_submit_by_coid(
        self, coid: str, *, symbol: str, qty: int, cause: BaseException
    ) -> OrderRef | None:
        """P.100 review C21 — settle an outcome-unknown submit.

        Returns the order if the broker has it, and raises
        `BrokerSubmitAmbiguous` otherwise. Never re-submits.

        P.100 verification V00 — "not found" is NOT proof the submit never
        landed. The lookup and the order write are separate services, and a
        read timeout means the write path was slow: a POST still being
        processed server-side answers 404 for as long as it takes, far longer
        than any pause we can afford here. So a 404 (checked twice, to give a
        just-accepted order a chance to appear) is booked as ambiguous too —
        counted against the caps and blocking the symbol — never as a plain
        failure. Only positive never-sent evidence, handled by the caller
        before this runs, is a plain failure.
        """
        getter = getattr(self._trading, "get_order_by_client_id", None)
        if getter is None:
            raise BrokerSubmitAmbiguous(
                f"submit outcome unknown for {symbol}: no order lookup available",
                client_order_id=coid, symbol=symbol, qty=qty,
            ) from cause
        for attempt in (1, 2):
            try:
                raw = await self._bounded_thread_call(
                    getter, coid, timeout_s=CANCEL_TIMEOUT_S, label="submit_resolve"
                )
            except Exception as e:  # noqa: BLE001
                status = getattr(e, "status_code", None)
                try:
                    not_found = status is not None and int(status) == 404
                except (TypeError, ValueError):
                    not_found = False
                if not not_found:
                    log.error(
                        "alpaca.submit_outcome_unknown",
                        symbol=symbol, qty=qty, client_order_id=coid,
                        lookup_err=type(e).__name__,
                    )
                    raise BrokerSubmitAmbiguous(
                        f"submit outcome unknown for {symbol}: lookup failed",
                        client_order_id=coid, symbol=symbol, qty=qty,
                    ) from cause
                if attempt == 1:
                    await asyncio.sleep(1.5)
                    continue
                log.error(
                    "alpaca.submit_outcome_unknown",
                    symbol=symbol, qty=qty, client_order_id=coid,
                    lookup="not_found_twice",
                    note="a slow write can still create the order after a 404",
                )
                raise BrokerSubmitAmbiguous(
                    f"submit outcome unknown for {symbol}: not found yet",
                    client_order_id=coid, symbol=symbol, qty=qty,
                ) from cause
            self._note_success()
            ref = self._map_order(raw)
            log.warning(
                "alpaca.submit_resolved_after_timeout",
                symbol=symbol, qty=qty, client_order_id=coid, order_id=ref.id,
                note="the broker accepted the order; its answer had been lost",
            )
            return ref
        return None

    @staticmethod
    def _disable_sdk_retry(client: Any) -> bool:
        """Switch off alpaca-py's internal 429/504 retry on `client`.

        `retry_attempts=0` cannot be passed to the constructor — the SDK
        treats 0 as falsy and restores its default of 3 — so this sets the
        private attribute, degrading to a warning (never a crash) if a future
        SDK renames it. Returns True only when it took.
        """
        if client is None:
            return False
        try:
            if not hasattr(client, "_retry"):
                log.warning("alpaca.sdk_retry_attr_missing")
                return False
            client._retry = 0
            return True
        except Exception as e:  # noqa: BLE001 — never block construction
            log.warning("alpaca.sdk_retry_disable_failed", err=str(e))
            return False

    @property
    def _trading_mut(self) -> "TradingClient":
        """The retry-free client every WRITE goes through (see __init__).

        Falls back to `_trading` when no separate client was built — test
        doubles that only set `_trading_client` keep working, and a data-only
        client still raises the same loud error.
        """
        client = getattr(self, "_trading_mutations_client", None)
        if client is not None:
            return client
        return self._trading

    @property
    def _trading(self) -> "TradingClient":
        """The TradingClient, or a loud failure if this is a data-only key.

        Accessed by every order/account method; a data-only client (the
        bundled paper DATA key) has no TradingClient, so any attempt to
        trade through it raises here instead of silently doing the wrong
        thing.
        """
        if self._trading_client is None:
            raise RuntimeError(
                "AlpacaClient is data-only (market data feed); trading and "
                "account access are disabled. Connect your own Alpaca key in "
                "Settings to trade."
            )
        return self._trading_client

    # ────────────────────────── REST ──────────────────────────

    async def get_account(self) -> Account:
        """P.77.0 — None-tolerant field coercion.

        Alpaca's paper API can return None for individual account fields
        (observed July 2026: `daytrading_buying_power` + `pattern_day_trader`
        went null on the shared built-in paper account). The old naive
        `float(raw.x)` raised TypeError on EVERY call, which zeroed the
        orchestrator's equity cache and silently stalled all sizing.
        Fallback policy (conservative, never fabricated):
          - equity: equity → portfolio_value → cash; ALL None → raise
            BrokerAccountUnusable (one clear typed error).
          - buying_power → equity (1×, no margin assumed — conservative).
          - daytrading_buying_power → buying_power (no 4× DT leverage
            assumed). NOTE: nothing in the app reads this field today.
          - cash → 0.0 (assume no free cash — conservative).
          - last_equity / portfolio_value → equity.
        """
        self._check_circuit()
        raw = await self._read_to_thread(self._trading.get_account, label="get_account")
        equity = _first_float(
            getattr(raw, "equity", None),
            getattr(raw, "portfolio_value", None),
            getattr(raw, "cash", None),
        )
        if equity is None:
            raise BrokerAccountUnusable(
                "broker account has no usable money fields "
                "(equity/portfolio_value/cash are all None; "
                f"status={getattr(raw, 'status', None)!r})"
            )
        buying_power = _first_float(getattr(raw, "buying_power", None))
        if buying_power is None:
            buying_power = equity
        dtbp = _first_float(getattr(raw, "daytrading_buying_power", None))
        if dtbp is None:
            dtbp = buying_power
        cash = _first_float(getattr(raw, "cash", None))
        if cash is None:
            cash = 0.0
        pv = _first_float(getattr(raw, "portfolio_value", None))
        if pv is None:
            pv = equity
        last_equity = _first_float(getattr(raw, "last_equity", None))
        if last_equity is None:
            last_equity = equity

        # P.91 — account PROFILE fields, all None-tolerant (the SDK returns
        # enums for status/options level; coerce to plain str/int).
        def _opt_int(v: Any) -> int | None:
            if v is None:
                return None
            v = getattr(v, "value", v)
            try:
                return int(v)
            except (TypeError, ValueError):
                return None

        def _opt_bool(v: Any) -> bool | None:
            return None if v is None else bool(v)

        _status = getattr(raw, "status", None)
        _status_s = (
            None if _status is None else str(getattr(_status, "value", _status))
        )
        _acct_no = getattr(raw, "account_number", None)
        return Account(
            equity=equity,
            cash=cash,
            buying_power=buying_power,
            portfolio_value=pv,
            daytrading_buying_power=dtbp,
            last_equity=last_equity,
            pattern_day_trader=bool(getattr(raw, "pattern_day_trader", None) or False),
            trading_blocked=bool(getattr(raw, "trading_blocked", None) or False),
            transfers_blocked=bool(getattr(raw, "transfers_blocked", None) or False),
            account_blocked=bool(getattr(raw, "account_blocked", None) or False),
            account_number=(str(_acct_no) if _acct_no else None),
            status=_status_s,
            daytrade_count=_opt_int(getattr(raw, "daytrade_count", None)),
            multiplier=_first_float(getattr(raw, "multiplier", None)),
            shorting_enabled=_opt_bool(getattr(raw, "shorting_enabled", None)),
            options_approved_level=_opt_int(
                getattr(raw, "options_approved_level", None)
            ),
            options_trading_level=_opt_int(
                getattr(raw, "options_trading_level", None)
            ),
        )

    @property
    def venue(self) -> str:
        """P.91 — 'paper' | 'live': which Alpaca host this client trades on."""
        return "paper" if self._paper else "live"

    @property
    def is_paper(self) -> bool:
        return bool(self._paper)

    async def list_positions(self) -> list[Position]:
        self._check_circuit()
        raw = await self._read_to_thread(
            self._trading.get_all_positions, label="list_positions"
        )
        return [self._map_position(p) for p in raw]

    @staticmethod
    def _map_position(p: Any) -> Position:
        """P.101 review 19 — one row with a None price or P&L field used
        to fail the WHOLE read (`float(None)`), and on the shared paper
        account that row can be another install's. Missing values are
        derived where they can be (price from market value, market value
        from price, P&L from the cost basis); a P&L that cannot be derived
        is flagged `pl_known=False` with a 0.0 placeholder, and a market
        value that cannot be derived falls back to the cost basis — never
        to 0 (the LIVE exposure checks read it). qty / avg entry stay
        required: without them the row is not a position.

        P.101 review 20 — a known P&L gives the market value (cost basis +
        P&L, the inverse of the P&L derivation) and from it the price; they
        fell back to the cost basis and the average entry, contradicting the
        row's own P&L. ``price_known`` is False when the broker sent neither a
        price nor a market value."""

        def _f(v: Any) -> float | None:
            if v is None:
                return None
            try:
                return float(v)
            except (TypeError, ValueError):
                return None

        qty = int(float(p.qty))
        avg = float(p.avg_entry_price)
        cost = qty * avg
        mv = _f(getattr(p, "market_value", None))
        px = _f(getattr(p, "current_price", None))
        upl = _f(getattr(p, "unrealized_pl", None))
        uplpc = _f(getattr(p, "unrealized_plpc", None))
        price_known = px is not None or mv is not None
        if px is None and mv is not None and qty:
            px = mv / qty
        if mv is None and px is not None:
            mv = px * qty
        # P.101 review 20 (SD3) — from a known P&L (Alpaca's identity
        # market value = cost basis + unrealized P&L).
        if mv is None and upl is not None:
            mv = cost + upl
            if px is None and qty:
                px = mv / qty
        if upl is None and mv is not None:
            upl = mv - cost
        pl_known = upl is not None
        if uplpc is None and upl is not None and cost:
            uplpc = upl / abs(cost)
        return Position(
            symbol=p.symbol,
            qty=qty,
            avg_entry_price=avg,
            market_value=mv if mv is not None else cost,
            unrealized_pl=upl if upl is not None else 0.0,
            unrealized_plpc=uplpc if uplpc is not None else 0.0,
            current_price=px if px is not None else avg,
            side="BUY" if qty > 0 else "SELL",
            pl_known=pl_known,
            price_known=price_known,
        )

    async def list_orders(
        self,
        *,
        status: str = "all",
        limit: int = 100,
        after: datetime | None = None,
        symbols: Iterable[str] | None = None,
        direction: str | None = None,
    ) -> list[OrderRef]:
        """P.101 review 5 — ``symbols`` narrows the list to those symbols and
        ``direction`` ("asc" / "desc") sets its order; Alpaca returns newest
        first when no direction is given."""
        self._check_circuit()
        try:
            extra: dict[str, Any] = {}
            if symbols:
                extra["symbols"] = [str(s) for s in symbols]
            if direction:
                extra["direction"] = Sort(str(direction).lower())
            req = GetOrdersRequest(
                # P.54 — enum VALUES are lowercase ("open"/"closed"/
                # "all"); `.upper()` raised ValueError on every call,
                # silently breaking the Reconciler's order sync 24/7
                # (observed in the operator's log: "'ALL' is not a
                # valid QueryOrderStatus" every 30s).
                status=QueryOrderStatus(status.lower()),
                limit=limit,
                after=after,
                nested=True,
                **extra,
            )
            raw = await asyncio.to_thread(self._trading.get_orders, filter=req)
        except Exception as e:
            self._note_failure(e)
            raise
        self._note_success()
        return [self._map_order(o) for o in raw]

    async def get_clock(self) -> MarketClock | None:
        """P.90 C3 — the broker's /v2/clock: holiday + early-close aware
        market state. Returns None on a data-only client (no TradingClient)
        so callers fall back to their hardcoded wall-clock check."""
        if self._trading is None:
            return None
        self._check_circuit()
        try:
            raw = await asyncio.to_thread(self._trading.get_clock)
        except Exception as e:
            self._note_failure(e)
            raise
        self._note_success()
        return MarketClock(
            is_open=bool(getattr(raw, "is_open", False)),
            next_open=getattr(raw, "next_open", None),
            next_close=getattr(raw, "next_close", None),
            timestamp=getattr(raw, "timestamp", None),
        )

    async def submit_bracket(self, req: BracketRequest) -> OrderRef:
        """Submit a bracket order. Defaults the entry to a market order; if
        `req.entry_type == "limit"` we send a limit + bracket combo.
        """
        self._check_circuit()
        # P.89 — stamp the order with THIS install's identity so activity
        # on the SHARED paper account is attributable per system ("which
        # machine placed this?"). Format: tra-<instance8>-<hex>.
        coid = req.client_order_id or (
            f"tra-{_instance_tag()}-{uuid.uuid4().hex[:12]}"
        )
        side = OrderSide.BUY if req.side == "BUY" else OrderSide.SELL
        tif = TimeInForce.DAY if req.tif == "day" else TimeInForce.GTC

        tp = TakeProfitRequest(limit_price=Decimal(str(req.take_profit_price)))
        sl_kwargs: dict[str, Any] = {"stop_price": Decimal(str(req.stop_price))}
        if req.stop_limit_price is not None:
            sl_kwargs["limit_price"] = Decimal(str(req.stop_limit_price))
        sl = StopLossRequest(**sl_kwargs)

        if req.entry_type == "market":
            order = MarketOrderRequest(
                symbol=req.symbol,
                qty=req.qty,
                side=side,
                time_in_force=tif,
                order_class=OrderClass.BRACKET,
                take_profit=tp,
                stop_loss=sl,
                client_order_id=coid,
                extended_hours=req.extended_hours,
            )
        else:
            if req.limit_price is None:
                raise ValueError("limit_price required for limit-entry bracket")
            order = LimitOrderRequest(
                symbol=req.symbol,
                qty=req.qty,
                side=side,
                time_in_force=tif,
                order_class=OrderClass.BRACKET,
                limit_price=Decimal(str(req.limit_price)),
                take_profit=tp,
                stop_loss=sl,
                client_order_id=coid,
                extended_hours=req.extended_hours,
            )
        try:
            raw = await asyncio.to_thread(
                self._trading_mut.submit_order, order_data=order
            )
        except Exception as e:
            self._note_failure(e)
            if _mutation_outcome_unknown(e):
                # P.100 review C21 — the POST went out and the answer was
                # lost. Ask the broker by the client order id this order
                # already carries instead of guessing "failed".
                resolved = await self._resolve_submit_by_coid(
                    coid, symbol=req.symbol, qty=req.qty, cause=e
                )
                if resolved is not None:
                    return resolved
            log.error(
                "alpaca.submit_bracket_failed",
                symbol=req.symbol,
                qty=req.qty,
                err=str(e),
            )
            raise
        self._note_success()
        log.info(
            "alpaca.bracket_submitted",
            symbol=req.symbol,
            qty=req.qty,
            client_order_id=coid,
            order_id=str(raw.id),
        )
        return self._map_order(raw)

    async def cancel_all_orders(self) -> int:
        self._check_circuit()
        try:
            # P.100 P0.1 — bounded: the kill switch's first act is a cancel,
            # and an unbounded one stalls the whole flatten.
            raw = await self._bounded_thread_call(
                self._trading_mut.cancel_orders,
                timeout_s=CANCEL_TIMEOUT_S,
                label="cancel_all_orders",
                mutating=True,
            )
        except Exception as e:
            self._note_failure(e)
            raise
        self._note_success()
        return len(raw or [])

    async def cancel_order(self, order_id: str) -> None:
        """P.89 — cancel ONE order by id. Used by the close-retry path to
        release shares a bracket child leg is holding ("insufficient qty
        available") before re-attempting close_position — without the
        blast radius of cancel_all_orders."""
        self._check_circuit()
        try:
            # P.100 P0.1 — bounded (see cancel_all_orders).
            await self._bounded_thread_call(
                self._trading_mut.cancel_order_by_id,
                order_id,
                timeout_s=CANCEL_TIMEOUT_S,
                label="cancel_order",
                mutating=True,
            )
        except Exception as e:
            if _is_order_state_reject(e):
                # P.98 review 3 — breaker-NEUTRAL: the broker answered, the
                # order just can't be cancelled (already filled / gone).
                log.info(
                    "alpaca.cancel_order_not_cancelable",
                    order_id=order_id,
                    status=getattr(e, "status_code", None),
                )
                raise
            self._note_failure(e)
            raise
        self._note_success()

    async def close_all_positions(self, cancel_orders: bool = True) -> list[OrderRef]:
        self._check_circuit()
        try:
            # P.100 P0.1 — bounded, with the widest budget of the three:
            # this one call can be liquidating an entire book.
            raw = await self._bounded_thread_call(
                self._trading_mut.close_all_positions,
                cancel_orders=cancel_orders,
                timeout_s=CLOSE_ALL_POSITIONS_TIMEOUT_S,
                label="close_all_positions",
                mutating=True,
                on_late_result=lambda late: self._record_late_close(
                    late, label="close_all_positions"
                ),
            )
        except Exception as e:
            self._note_failure(e)
            raise
        self._note_success()
        refs = [
            self._map_order(o.body) if hasattr(o, "body") else self._map_order(o)
            for o in raw
        ]
        # P.79 R5 — remember these liquidation order ids so the reconciler
        # doesn't ingest them as phantom RECONCILED "trades".
        for r in refs:
            self._note_liquidation_order(getattr(r, "id", None))
        return refs

    async def get_order(self, order_id: str, *, nested: bool = False) -> OrderRef:
        """P.90 review — single-order status fetch. The kill switch verifies
        its qty-scoped close orders by ORDER STATUS (filled or not) instead
        of by residual position qty, because on the shared paper account a
        foreign install's qty keeps the aggregate position non-empty forever
        and a position-based verify re-sold our qty against foreign shares.

        P.98 (review) — ``nested=True`` rolls a bracket's child legs up under
        the parent (Alpaca omits them otherwise), so the reconciler can book
        a stop/target fill for a position older than its list window.
        """
        self._check_circuit()
        try:
            if nested:
                from alpaca.trading.requests import GetOrderByIdRequest

                raw = await asyncio.to_thread(
                    self._trading.get_order_by_id,
                    order_id,
                    GetOrderByIdRequest(nested=True),
                )
            else:
                raw = await asyncio.to_thread(
                    self._trading.get_order_by_id, order_id
                )
        except Exception as e:
            if _is_order_not_found(e, order_id):
                # P.99 review — the broker answered "no such order", or the id
                # never left this process (a DEMO row's "demo-…" id left OPEN
                # across a mode switch). Neither is the broker failing, so
                # neither may strike the shared circuit breaker.
                log.info(
                    "alpaca.get_order_not_found",
                    order_id=order_id,
                    status=getattr(e, "status_code", None),
                )
                raise
            self._note_failure(e)
            raise
        self._note_success()
        return self._map_order(raw)

    async def close_position(self, symbol: str, qty: int | None = None) -> OrderRef:
        self._check_circuit()
        try:
            kwargs: dict[str, Any] = {}
            if qty is not None:
                kwargs["close_options"] = ClosePositionRequest(qty=str(qty))
            # P.100 P0.1 — bounded. A hang here is the failure that leaves
            # every LATER row of an emergency flatten unattempted while its
            # protective legs are already cancelled.
            raw = await self._bounded_thread_call(
                self._trading_mut.close_position,
                symbol_or_asset_id=symbol,
                timeout_s=CLOSE_POSITION_TIMEOUT_S,
                label="close_position",
                mutating=True,
                on_late_result=lambda late: self._record_late_close(
                    late, label="close_position", symbol=symbol
                ),
                **kwargs,
            )
        except Exception as e:
            if _is_held_qty_reject(e):
                # P.99 INC-1 — breaker-NEUTRAL: the broker answered; the shares
                # are still held by this position's own open orders (a leg
                # cancel that has not settled yet).
                log.info("alpaca.close_position_qty_held", symbol=symbol, qty=qty)
                raise
            self._note_failure(e)
            raise
        self._note_success()
        ref = self._map_order(raw)
        # P.79 R5 — this close/liquidation order id is never persisted on the
        # trade row (we update the existing row by its ENTRY id), so record it
        # here for the reconciler to skip in Direction-1.
        self._note_liquidation_order(getattr(ref, "id", None))
        return ref

    # ────────────────────────── REST: data ──────────────────────────

    async def bars(
        self,
        symbols: Iterable[str],
        *,
        timeframe: str = "5Min",
        start: datetime,
        end: datetime | None = None,
        limit: int | None = None,
    ) -> dict[str, list[Bar]]:
        self._check_circuit()
        tf = self._parse_tf(timeframe)
        req = StockBarsRequest(
            symbol_or_symbols=list(symbols),
            timeframe=tf,
            start=start,
            end=end,
            limit=limit,
            feed=self._data_feed,
        )
        raw = await self._read_to_thread(self._data.get_stock_bars, req, label="bars")
        out: dict[str, list[Bar]] = {}
        for sym, bars in (raw.data or {}).items():
            out[sym] = [
                Bar(
                    symbol=sym,
                    timeframe=timeframe,
                    ts=b.timestamp,
                    open=float(b.open),
                    high=float(b.high),
                    low=float(b.low),
                    close=float(b.close),
                    volume=float(b.volume),
                    vwap=float(b.vwap) if b.vwap is not None else None,
                    trade_count=int(b.trade_count) if b.trade_count is not None else None,
                )
                for b in bars
            ]
        # P.90 B2 — feed-watchdog heartbeat: a successful non-empty REST
        # fetch (the small-cap poll path + backfills) counts as fresh
        # data even when the WS stream is dead/held by another install.
        if out and timeframe != "1Day":
            self._last_real_bar_ts = datetime.now(UTC)
        return out

    async def daily(self, symbols: Iterable[str], lookback_days: int = 30) -> dict[str, list[Bar]]:
        end = datetime.now(UTC)
        start = end - timedelta(days=lookback_days)
        return await self.bars(symbols, timeframe="1Day", start=start, end=end)

    async def get_quote(self, symbol: str) -> Quote | None:
        self._check_circuit()
        req = StockLatestQuoteRequest(symbol_or_symbols=symbol, feed=self._data_feed)
        try:
            raw = await self._read_to_thread(
                self._data.get_stock_latest_quote, req, label="get_quote"
            )
        except Exception:
            return None  # _read_to_thread already noted the breaker failure
        return self._map_latest_quote(symbol, raw)

    @staticmethod
    def _map_latest_quote(symbol: str, raw: Any) -> Quote | None:
        """The SDK latest-quote response -> a platform `Quote` (None when the
        symbol is absent from it)."""
        q = (raw or {}).get(symbol)
        if q is None:
            return None
        return Quote(
            symbol=symbol,
            ts=q.timestamp,
            bid=float(q.bid_price or 0),
            ask=float(q.ask_price or 0),
            bid_size=int(q.bid_size or 0),
            ask_size=int(q.ask_size or 0),
        )

    async def peek_quote(
        self, symbol: str, *, timeout_s: float = PEEK_QUOTE_TIMEOUT_S
    ) -> Quote | None:
        """P.98 review2 [C3] — a MEASUREMENT-ONLY latest-quote read.

        `get_quote` shares the REST circuit breaker with the trading half: a
        data feed failing three times opened the breaker, and the executor's
        cancels + close_position that followed were refused — an exit blocked
        by the quote it only wanted as a slippage reference. This read is:

          * breaker-NEUTRAL: it never notes a failure or a success;
          * skipped while the circuit is already open (no request is sent);
          * BOUNDED: at most `timeout_s`, on its own daemon thread, so a hung
            data socket can neither stall the caller nor occupy the default
            executor the trading calls run on;
          * single-flight: while a previous peek is still stuck, a new one
            returns None at once instead of queueing behind it.

        Returns None on any failure. Never raises (cancellation propagates).
        """
        try:
            loop = asyncio.get_running_loop()
            if float(getattr(self, "_cb_open_until", 0.0) or 0.0) > loop.time():
                return None
            prior = getattr(self, "_peek_future", None)
            if prior is not None and not prior.done():
                started = float(getattr(self, "_peek_started_at", 0.0) or 0.0)
                if loop.time() - started < PEEK_QUOTE_ABANDON_S:
                    return None
                # P.98 review 3 — stuck past the abandon window: stop waiting
                # on it so peeks don't stay disabled for the whole process.
                log.warning(
                    "alpaca.peek_quote_abandoned",
                    stuck_s=round(loop.time() - started, 1),
                )
            req = StockLatestQuoteRequest(
                symbol_or_symbols=symbol, feed=self._data_feed
            )

            def _track(fut: concurrent.futures.Future) -> None:
                self._peek_future = fut
                self._peek_started_at = loop.time()

            # P.100 P0.1 — the dedicated-daemon-thread trick this method
            # pioneered now lives in `_bounded_thread_call`; the close and
            # cancel paths ride the same helper.
            raw = await self._bounded_thread_call(
                self._data.get_stock_latest_quote,
                req,
                timeout_s=timeout_s,
                label="peek-quote",
                future_sink=_track,
            )
            return self._map_latest_quote(symbol, raw)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 — a measurement never breaks its caller
            return None

    # ────────────────────────── Options (T1.E / pivot plan §P.13.5) ──────────────────────────
    #
    # Three thin wrappers for `EarningsShortVolStrategy` (P.D):
    #
    #   - `list_option_contracts(...)`  → chain discovery for spread building
    #   - `get_option_chain_snapshot(underlying)` → quotes for the chain
    #   - `submit_option_spread(req)`   → multi-leg credit spread via MLEG
    #
    # All three degrade to empty results / RuntimeError when the
    # alpaca-py options SDK isn't present (older versions); strategies
    # using them must guard via `requires=["options_chain"]`.

    @property
    def supports_options(self) -> bool:
        return bool(_ALPACA_OPTIONS_AVAILABLE)

    async def list_option_contracts(
        self,
        underlying: str,
        *,
        expiration_after: datetime | None = None,
        expiration_before: datetime | None = None,
        strike_min: float | None = None,
        strike_max: float | None = None,
        contract_type: str | None = None,  # "call" | "put" | None
        limit: int = 200,
    ) -> list[OptionContract]:
        """Return tradable option contracts on `underlying` matching the filters.

        Returns `[]` when alpaca-py options SDK is unavailable, when the
        circuit is open, or on transport errors.
        """
        if not _ALPACA_OPTIONS_AVAILABLE:
            return []
        self._check_circuit()
        try:
            kwargs: dict[str, Any] = {
                "underlying_symbols": [underlying.upper()],
                "status": _AlpacaAssetStatus.ACTIVE,
                "limit": limit,
            }
            if expiration_after is not None:
                kwargs["expiration_date_gte"] = expiration_after.date()
            if expiration_before is not None:
                kwargs["expiration_date_lte"] = expiration_before.date()
            if strike_min is not None:
                kwargs["strike_price_gte"] = str(strike_min)
            if strike_max is not None:
                kwargs["strike_price_lte"] = str(strike_max)
            if contract_type is not None:
                kwargs["type"] = (
                    _AlpacaContractType.CALL
                    if contract_type.lower() == "call"
                    else _AlpacaContractType.PUT
                )
            req = GetOptionContractsRequest(**kwargs)
            raw = await asyncio.to_thread(
                self._trading.get_option_contracts, req
            )
        except Exception as e:
            # P.55 — options failures must NOT feed the shared REST
            # circuit (see get_option_chain_snapshot).
            log.warning("alpaca.option_contracts_err", err=str(e))
            return []

        out: list[OptionContract] = []
        contracts = (
            raw.option_contracts if hasattr(raw, "option_contracts") else raw
        )
        for c in contracts or []:
            try:
                out.append(
                    OptionContract(
                        occ_symbol=str(c.symbol),
                        underlying=str(c.underlying_symbol).upper(),
                        expiration=datetime.combine(
                            c.expiration_date, datetime.min.time(),
                            tzinfo=UTC,
                        ),
                        strike=float(c.strike_price),
                        right=("call" if str(c.type).lower().endswith("call") else "put"),
                        multiplier=int(getattr(c, "size", 100) or 100),
                        exchange=getattr(c, "underlying_asset_id", None) and None,
                    )
                )
            except Exception:
                continue
        return out

    async def get_option_chain_snapshot(
        self, underlying: str
    ) -> dict[str, OptionQuote]:
        """Return `{occ_symbol: OptionQuote}` for the underlying's chain.

        Lazy-creates the OptionHistoricalDataClient on first use.
        """
        if not _ALPACA_OPTIONS_AVAILABLE:
            return {}
        self._check_circuit()
        if not hasattr(self, "_option_data") or self._option_data is None:
            self._option_data = OptionHistoricalDataClient(
                self._api_key, self._secret_key
            )
        try:
            req = OptionChainRequest(
                underlying_symbol=underlying.upper(),
                feed=None,  # default
            )
            raw = await asyncio.to_thread(
                self._option_data.get_option_chain, req
            )
        except Exception as e:
            # P.55 — options failures must NOT feed the shared REST
            # circuit (`_note_failure`): a missing options entitlement
            # would open the circuit and starve QUOTES/BARS for 30s.
            log.warning("alpaca.option_chain_err", err=str(e))
            return {}

        out: dict[str, OptionQuote] = {}
        if not isinstance(raw, dict):
            return out
        for sym, snap in raw.items():
            try:
                latest_q = getattr(snap, "latest_quote", None)
                latest_t = getattr(snap, "latest_trade", None)
                greeks = getattr(snap, "greeks", None)
                # P.55 — the OCC symbol encodes expiry/right/strike;
                # parse it for REAL contract fields. (The old
                # strike=0.0/right="call" stubs made the credit-spread
                # leg-picker structurally unable to find legs.)
                try:
                    _under, _exp, _right, _strike = parse_occ_symbol(
                        str(sym)
                    )
                except ValueError:
                    continue
                contract = OptionContract(
                    occ_symbol=str(sym),
                    underlying=underlying.upper(),
                    expiration=_exp,
                    strike=_strike,
                    right=_right,
                )
                bid = float(getattr(latest_q, "bid_price", 0) or 0)
                ask = float(getattr(latest_q, "ask_price", 0) or 0)
                last = (
                    float(latest_t.price)
                    if latest_t is not None and getattr(latest_t, "price", None) is not None
                    else None
                )
                out[str(sym)] = OptionQuote(
                    contract=contract,
                    bid=bid,
                    ask=ask,
                    last=last,
                    bid_size=int(getattr(latest_q, "bid_size", 0) or 0),
                    ask_size=int(getattr(latest_q, "ask_size", 0) or 0),
                    iv=(float(getattr(greeks, "iv", 0)) if greeks else None),
                    delta=(float(getattr(greeks, "delta", 0)) if greeks else None),
                    gamma=(float(getattr(greeks, "gamma", 0)) if greeks else None),
                    theta=(float(getattr(greeks, "theta", 0)) if greeks else None),
                    vega=(float(getattr(greeks, "vega", 0)) if greeks else None),
                    open_interest=int(getattr(snap, "open_interest", 0) or 0) or None,
                    volume=int(getattr(snap, "implied_volatility", 0) or 0) or None,
                    ts=datetime.now(UTC),
                )
            except Exception:
                continue
        return out

    async def submit_option_spread(
        self, req: OptionSpreadRequest
    ) -> OrderRef:
        """Submit a multi-leg defined-risk options order.

        Uses Alpaca's `OrderClass.MLEG`. Returns a single `OrderRef`
        whose `legs` field contains the per-leg refs Alpaca echoes back.

        Raises `RuntimeError` when the alpaca-py options SDK isn't
        available — strategies must check `supports_options` first.
        """
        if not _ALPACA_OPTIONS_AVAILABLE:
            raise RuntimeError(
                "alpaca-py options SDK not available; install alpaca-py >= 0.30"
            )
        if not req.legs:
            raise ValueError("OptionSpreadRequest must have at least one leg")
        self._check_circuit()

        leg_reqs = [
            OptionLegRequest(
                symbol=leg.contract.occ_symbol,
                ratio_qty=str(leg.qty),
                side=(
                    OrderSide.SELL if leg.side == "SELL" else OrderSide.BUY
                ),
            )
            for leg in req.legs
        ]
        coid = req.client_order_id or (
            f"tra-{_instance_tag()}-s{uuid.uuid4().hex[:11]}"
        )
        try:
            order_req = MarketOrderRequest(
                qty=str(req.n_contracts),
                time_in_force=(
                    TimeInForce.DAY if req.tif == "day" else TimeInForce.GTC
                ),
                order_class=_AlpacaOrderClass.MLEG,
                legs=leg_reqs,
                client_order_id=coid,
            )
            order = await asyncio.to_thread(
                self._trading_mut.submit_order, order_req
            )
        except Exception as e:
            self._note_failure(e)
            raise
        self._note_success()

        legs_out = [
            OrderRef(
                id=str(getattr(child, "id", "")),
                client_order_id=str(getattr(child, "client_order_id", "") or coid),
                symbol=str(getattr(child, "symbol", req.legs[i].contract.occ_symbol)),
                side=req.legs[i].side,
                qty=req.legs[i].qty,
                status=self._status_str(getattr(child, "status", None), "new"),
                submitted_at=datetime.now(UTC),
            )
            for i, child in enumerate(getattr(order, "legs", []) or [])
        ]
        return OrderRef(
            id=str(getattr(order, "id", "")),
            client_order_id=coid,
            symbol=req.underlying.upper(),
            side="SELL" if req.net_credit > 0 else "BUY",
            qty=req.n_contracts,
            status=self._status_str(getattr(order, "status", None), "new"),
            submitted_at=datetime.now(UTC),
            legs=legs_out,
        )

    # ────────────────────────── WS streams ──────────────────────────

    def on_fill(self, fn: Callable[[Fill], Awaitable[None]]) -> None:
        self._fill_handlers.append(fn)

    def on_bar(self, fn: Callable[[Bar], Awaitable[None]]) -> None:
        self._bar_handlers.append(fn)

    async def start_streams(self, *, bar_symbols: Iterable[str] = ()) -> None:
        """Start the trading-update + market-data WS streams.

        Idempotent: a second call replaces the symbol set without bouncing
        the connection (the SDK supports incremental subscribe).
        """
        self._stop_event.clear()
        wanted = set(bar_symbols)
        if self._data_stream is not None:
            # P.102 — the old assignment-only path left the live stream's
            # handler table (what actually gets subscribed) out of sync.
            await self.update_bar_subscriptions(wanted)
        self._subscribed_bar_symbols = wanted

        # P.49 — a data-only client never opens the trading-update stream
        # (it has no trading account). Only the market-data stream runs.
        if self._trading_stream is None and not self._data_only:
            self._trading_stream = TradingStream(
                self._api_key, self._secret_key, paper=self._paper
            )
            self._trading_stream.subscribe_trade_updates(self._on_trade_update)
            self._stream_tasks.append(
                asyncio.create_task(
                    self._supervise(self._trading_stream, "trading_stream"),
                    name="alpaca_trading_stream",
                )
            )
            log.info("alpaca.trade_stream_started")

        if self._data_stream is None:
            # P.53 — StockDataStream requires the DataFeed ENUM (it does
            # `feed.value` internally); passing the raw string crashed
            # stream construction for EVERY keyed user since day one —
            # lifespan's try/except swallowed it, so keyed PAPER/LIVE
            # silently never received streaming bars. (The historical
            # request models are pydantic and coerce the string fine.)
            from alpaca.data.enums import DataFeed

            _feed = (
                DataFeed.SIP if self._data_feed == "sip" else DataFeed.IEX
            )
            self._data_stream = StockDataStream(
                self._api_key, self._secret_key, feed=_feed
            )
            if self._subscribed_bar_symbols:
                self._data_stream.subscribe_bars(
                    self._on_bar, *self._subscribed_bar_symbols
                )
            self._stream_tasks.append(
                asyncio.create_task(
                    self._supervise(
                        self._data_stream, "data_stream", send_subscriptions=True
                    ),
                    name="alpaca_data_stream",
                )
            )
            log.info(
                "alpaca.data_stream_started",
                symbols=len(self._subscribed_bar_symbols),
            )

    async def update_bar_subscriptions(self, symbols: Iterable[str]) -> None:
        """Replace bar subscriptions on the live data stream.

        P.102 — never the SDK's `subscribe_bars` / `unsubscribe_bars` here:
        once the stream is connected they block on
        `run_coroutine_threadsafe(...).result()`, and this coroutine runs ON
        that loop, so the loop would wait on itself forever (the strategy
        warmups call this). The handler table — what every (re)connect
        subscribes — is edited with no await in between, and the delta goes
        out on the loop. A failed send is only logged: the socket is then
        dead, and the reconnect re-sends the whole table.
        """
        wanted = set(symbols)
        added = wanted - self._subscribed_bar_symbols
        removed = self._subscribed_bar_symbols - wanted
        self._subscribed_bar_symbols = wanted
        stream = self._data_stream
        if stream is None:
            return
        if added or removed:
            bar_handlers = stream._handlers["bars"]
            for sym in added:
                bar_handlers[sym] = self._on_bar
            for sym in removed:
                bar_handlers.pop(sym, None)
            if stream._running:
                try:
                    if added:
                        await asyncio.wait_for(
                            stream._send_subscribe_msg(),
                            timeout=STREAM_SUBSCRIBE_TIMEOUT_S,
                        )
                    if removed:
                        await asyncio.wait_for(
                            stream._send_unsubscribe_msg("bars", sorted(removed)),
                            timeout=STREAM_SUBSCRIBE_TIMEOUT_S,
                        )
                except Exception as e:
                    log.warning(
                        "alpaca.bar_subs_send_err", err=str(e) or type(e).__name__
                    )
        log.info(
            "alpaca.bar_subs_updated",
            total=len(wanted),
            added=len(added),
            removed=len(removed),
        )

    async def stop_streams(self) -> None:
        """Tear down both WS streams and release their sockets.

        P.102 — cancellation is the stop signal: each supervised cycle closes
        its own socket on the way out (see `_run_stream_cycle`). The SDK's
        synchronous `stop()` is not used; it blocks on
        `run_coroutine_threadsafe(...).result()` against the loop the stream
        runs on.
        """
        self._stop_event.set()
        self._trading_stream = None
        self._data_stream = None
        tasks = list(self._stream_tasks)
        self._stream_tasks.clear()
        for t in tasks:
            t.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        log.info("alpaca.streams_stopped")

    def _live_stream_task_count(self) -> int:
        # P.102 — a supervisor that gave up (e.g. insufficient subscription)
        # is no longer "running".
        return sum(1 for t in self._stream_tasks if not t.done())

    def _stream_stat(self, name: str) -> dict[str, Any]:
        """P.103 (O1) — the stats record of one stream (created on first use)."""
        stats = getattr(self, "_stream_stats", None)
        if stats is None:
            stats = {}
            self._stream_stats = stats
        return stats.setdefault(
            name,
            {
                "connects": 0,
                "last_connected_at": None,
                "reconnects_406": 0,
                "last_error_kind": None,
                "last_error_at": None,
            },
        )

    def _note_stream_error(self, name: str, kind: str) -> None:
        with contextlib.suppress(Exception):
            rec = self._stream_stat(name)
            rec["last_error_kind"] = kind
            rec["last_error_at"] = datetime.now(UTC).isoformat()
            if kind == "connection_limit_406":
                rec["reconnects_406"] = int(rec.get("reconnects_406") or 0) + 1

    def stream_report(self) -> dict[str, Any]:
        """P.103 (O1) — the websocket streams, read-only, for /api/health:
        per stream whether its supervisor runs and the socket is up, its
        connects, 406 connection-limit refusals and last error; the data
        stream's delivered bars; the REST circuit's failures. Never raises."""
        try:
            running = {
                t.get_name(): not t.done() for t in list(self._stream_tasks)
            }
            connected = self.streams_connected()
            streams: dict[str, Any] = {}
            for name in ("trading_stream", "data_stream"):
                if name not in connected and f"alpaca_{name}" not in running:
                    continue
                rec = dict(self._stream_stat(name))
                rec["running"] = bool(running.get(f"alpaca_{name}", False))
                rec["connected"] = bool(connected.get(name, False))
                streams[name] = rec
            last = getattr(self, "_last_stream_bar_at", None)
            return {
                "streams": streams,
                "stream_bars_received": int(getattr(self, "_stream_bars_received", 0) or 0),
                "last_stream_bar_at": last.isoformat() if last is not None else None,
                "circuit_failures": int(self._cb_failures),
            }
        except Exception as e:  # noqa: BLE001
            return {"error": type(e).__name__}

    def streams_connected(self) -> dict[str, bool]:
        """P.102 — per-stream "socket up and authenticated" for /api/health.
        `streams_running` only says a supervisor task exists; this says the
        stream is actually delivering."""
        out: dict[str, bool] = {}
        for name, stream in (
            ("trading_stream", getattr(self, "_trading_stream", None)),
            ("data_stream", getattr(self, "_data_stream", None)),
        ):
            if stream is not None:
                out[name] = bool(getattr(stream, "_running", False))
        return out

    async def _supervise(
        self, stream: Any, name: str, *, send_subscriptions: bool = False
    ) -> None:
        """Keep one websocket stream connected until `stop_streams`.

        Each attempt is one `_run_stream_cycle`. However a cycle ends — a 406
        "connection limit exceeded" (several installs sharing the built-in
        paper key), an auth failure, a DNS/socket error, a dropped socket —
        we wait with exponential backoff and try again. A cycle that stayed
        connected ≥ STREAM_STABLE_S restarts the backoff at the base; one that
        didn't keeps climbing, so a connect-then-drop flap cannot hammer the
        endpoint. "insufficient subscription" (e.g. SIP feed on a free plan)
        cannot heal by retrying, so that stream stops, loudly.
        """
        attempt = 0
        loop = asyncio.get_running_loop()
        while not self._stop_event.is_set():
            if send_subscriptions and not self._subscribed_bar_symbols:
                # Nothing to subscribe → nothing to connect for. (The SDK's
                # own `_run_forever` busy-waits on `sleep(0)` in this state.)
                if await self._stop_requested_within(1.0):
                    break
                continue
            state: dict[str, float] = {}
            try:
                await self._run_stream_cycle(
                    stream, name, send_subscriptions=send_subscriptions, state=state
                )
                if self._stop_event.is_set():
                    break
                log.warning("alpaca.ws_stream_ended", stream=name)
            except asyncio.CancelledError:
                raise
            except ValueError as e:
                msg = str(e)
                if "insufficient subscription" in msg.lower():
                    self._note_stream_error(name, "insufficient_subscription")
                    log.error(
                        "alpaca.ws_insufficient_subscription",
                        stream=name,
                        err=msg,
                        hint="the key's data plan does not cover this feed; "
                        "stream stopped (retrying cannot fix it)",
                    )
                    break
                if "406" in msg or "connection limit" in msg.lower():
                    self._note_stream_error(name, "connection_limit_406")
                    log.error("alpaca.ws_406_reconnect", stream=name, attempt=attempt + 1)
                else:
                    self._note_stream_error(name, "value_error")
                    log.error("alpaca.ws_value_err", stream=name, err=msg)
            except (_WebSocketException, OSError) as e:
                # OSError covers DNS (gaierror), refused/reset and TimeoutError.
                self._note_stream_error(name, "disconnected")
                log.warning(
                    "alpaca.ws_disconnected",
                    stream=name,
                    err=str(e) or type(e).__name__,
                )
            except Exception as e:
                self._note_stream_error(name, "unexpected")
                log.exception("alpaca.ws_unexpected", stream=name, err=str(e))

            connected_at = state.get("connected_at")
            stable = (
                connected_at is not None
                and loop.time() - connected_at >= STREAM_STABLE_S
            )
            attempt = 1 if stable else attempt + 1
            if self._stop_event.is_set():
                break
            delay = self._backoff_delay(attempt)
            log.info(
                "alpaca.ws_reconnect_sleep",
                stream=name,
                attempt=attempt,
                delay=round(delay, 2),
            )
            if await self._stop_requested_within(delay):
                break

    async def _run_stream_cycle(
        self,
        stream: Any,
        name: str,
        *,
        send_subscriptions: bool,
        state: dict[str, float],
    ) -> None:
        """One connect → subscribe → consume pass of an alpaca-py stream,
        awaited on THIS loop (P.102 — see the module docstring for why not
        `_run_forever`).

        Returns when the SDK's consume loop exits on its own; raises whatever
        ended the connection. Always closes the socket on the way out,
        cancellation included — the SDK's loop never does, and a leaked
        socket counts against Alpaca's connection limit (→ 406).
        """
        # The SDK's thread-safe helpers target `_loop`; `_should_run` gates
        # nothing in `_consume` but mirrors what `_run_forever` sets.
        stream._loop = asyncio.get_running_loop()
        stream._should_run = True
        try:
            await asyncio.wait_for(stream._start_ws(), timeout=STREAM_CONNECT_TIMEOUT_S)
            # Flag BEFORE the initial subscribe: an update_bar_subscriptions
            # landing during that send then sends its own delta instead of
            # being lost.
            stream._running = True
            if send_subscriptions:
                await asyncio.wait_for(
                    stream._send_subscribe_msg(), timeout=STREAM_SUBSCRIBE_TIMEOUT_S
                )
            state["connected_at"] = asyncio.get_running_loop().time()
            with contextlib.suppress(Exception):
                _rec = self._stream_stat(name)
                _rec["connects"] = int(_rec.get("connects") or 0) + 1
                _rec["last_connected_at"] = datetime.now(UTC).isoformat()
            log.info(
                "alpaca.ws_connected",
                stream=name,
                symbols=len(self._subscribed_bar_symbols) if send_subscriptions else None,
            )
            await stream._consume()
        finally:
            stream._running = False
            if getattr(stream, "_ws", None) is not None:
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(stream.close(), timeout=STREAM_CLOSE_TIMEOUT_S)

    async def _stop_requested_within(self, timeout: float) -> bool:
        """Wait up to `timeout` seconds; True as soon as a stop is requested."""
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._stop_event.wait(), timeout=timeout)
        return self._stop_event.is_set()

    @staticmethod
    def _backoff_delay(attempt: int) -> float:
        if attempt <= 0:
            return RECONNECT_BASE
        exp = min(RECONNECT_CAP, RECONNECT_BASE * (2 ** (attempt - 1)))
        return max(RECONNECT_BASE, exp + (random.random() - 0.5) * exp * JITTER)

    # ────────────────────────── WS handlers ──────────────────────────

    async def _on_trade_update(self, data: Any) -> None:
        ev = getattr(data, "event", "")
        order = getattr(data, "order", None)
        if order is None:
            return
        # Trigger handlers for fills / partial fills only.
        if ev not in {"fill", "partial_fill"}:
            return
        try:
            fill = Fill(
                order_id=str(order.id),
                client_order_id=str(order.client_order_id or ""),
                symbol=str(order.symbol),
                side="BUY" if str(order.side).upper().endswith("BUY") else "SELL",
                qty=int(float(getattr(data, "qty", order.filled_qty or 0))),
                price=float(getattr(data, "price", order.filled_avg_price or 0)),
                ts=getattr(data, "timestamp", datetime.now(UTC)),
                # P.90 C2 — cumulative filled qty (authoritative) so a
                # partial entry corrects the book row's position size.
                order_filled_qty=(
                    int(float(order.filled_qty))
                    if getattr(order, "filled_qty", None) is not None
                    else None
                ),
                order_filled_avg_price=(
                    float(order.filled_avg_price)
                    if getattr(order, "filled_avg_price", None)
                    else None
                ),
            )
        except Exception as e:
            log.warning("alpaca.fill_decode_err", err=str(e))
            return
        for h in self._fill_handlers:
            try:
                await h(fill)
            except Exception as e:
                log.exception("alpaca.fill_handler_err", err=str(e))

    async def _on_bar(self, data: Any) -> None:
        try:
            bar = Bar(
                symbol=str(data.symbol),
                timeframe="1Min",  # alpaca live stream emits 1m bars
                ts=data.timestamp,
                open=float(data.open),
                high=float(data.high),
                low=float(data.low),
                close=float(data.close),
                volume=float(data.volume),
                # P.72 — alpaca-py's live Bar.vwap/trade_count are Optional and
                # are None on sparse-trade intervals. Because the attribute
                # EXISTS with value None, getattr's default never applies, so
                # the old `float(getattr(..., 0.0))` raised TypeError(None) and
                # the whole bar was dropped as bar_decode_err. Guard None
                # explicitly (mirrors the REST bars() path).
                vwap=(
                    float(data.vwap)
                    if getattr(data, "vwap", None) is not None
                    else None
                ),
                trade_count=(
                    int(data.trade_count)
                    if getattr(data, "trade_count", None) is not None
                    else None
                ),
            )
        except Exception as e:
            log.warning("alpaca.bar_decode_err", err=str(e))
            return
        # P.90 B2 — feed-watchdog heartbeat (receipt time, not bar ts).
        self._last_real_bar_ts = datetime.now(UTC)
        # P.103 (O1) — bars the STREAM delivered (REST fetches never count).
        self._stream_bars_received = int(getattr(self, "_stream_bars_received", 0) or 0) + 1
        self._last_stream_bar_at = self._last_real_bar_ts
        for h in self._bar_handlers:
            try:
                await h(bar)
            except Exception as e:
                log.exception("alpaca.bar_handler_err", err=str(e))

    # ────────────────────────── helpers ──────────────────────────

    def _parse_tf(self, tf: str) -> TimeFrame:
        """`5Min`, `15Min`, `1H`, `1Day` → alpaca-py TimeFrame."""
        s = tf.strip().lower()
        if s.endswith("min"):
            n = int(s[:-3])
            return TimeFrame(n, TimeFrameUnit.Minute)
        if s.endswith(("h", "hour")):
            n = int(s.rstrip("hour").rstrip("h"))
            return TimeFrame(n, TimeFrameUnit.Hour)
        if s.endswith(("day", "d")):
            return TimeFrame(1, TimeFrameUnit.Day)
        raise ValueError(f"Unsupported timeframe: {tf}")

    @staticmethod
    def _status_str(value: Any, default: str = "unknown") -> str:
        """P.80 — normalize an order status to its lowercase WIRE value.

        alpaca-py returns the ``OrderStatus`` ENUM here, and
        ``str(OrderStatus.FILLED)`` is ``"OrderStatus.FILLED"`` (Enum.__str__
        includes the class name), so ``str(...).lower()`` produced
        ``"orderstatus.filled"`` — which NEVER matched the ``"filled"`` /
        ``"canceled"`` checks downstream. That silently disabled the
        Reconciler's Direction-1 foreign-order ingestion (``inserted:0``
        forever) AND the P.57.F terminal-no-fill guard for the app's whole
        life. Same bug class as P.54's ``QueryOrderStatus`` crash. Read the
        enum's ``.value`` when present; plain strings pass through.
        """
        if value is None:
            return default
        return str(getattr(value, "value", value)).lower() or default

    @staticmethod
    def _map_order(raw: Any) -> OrderRef:
        legs = []
        for leg_raw in (getattr(raw, "legs", None) or []):
            try:
                legs.append(AlpacaClient._map_order(leg_raw))
            except Exception:
                continue
        return OrderRef(
            id=str(raw.id),
            client_order_id=str(getattr(raw, "client_order_id", "") or ""),
            symbol=str(raw.symbol),
            side="BUY" if str(getattr(raw, "side", "buy")).upper().endswith("BUY") else "SELL",
            qty=int(float(getattr(raw, "qty", 0) or 0)),
            status=AlpacaClient._status_str(getattr(raw, "status", None)),
            submitted_at=getattr(raw, "submitted_at", datetime.now(UTC)) or datetime.now(UTC),
            filled_at=getattr(raw, "filled_at", None),
            filled_avg_price=(
                float(raw.filled_avg_price) if getattr(raw, "filled_avg_price", None) else None
            ),
            # P.90 C2 — cumulative filled qty for partial-fill accounting.
            filled_qty=(
                int(float(raw.filled_qty))
                if getattr(raw, "filled_qty", None) is not None
                else None
            ),
            legs=legs,
            # P.80 — normalized order TYPE (alpaca-py exposes the OrderType
            # enum as both `.order_type` and `.type`); lets the Reconciler
            # tell a bracket's take-profit (limit) leg from its stop leg.
            order_type=(
                AlpacaClient._status_str(
                    getattr(raw, "order_type", None) or getattr(raw, "type", None),
                    "",
                )
                or None
            ),
        )

    # ────────────────────────── circuit breaker ──────────────────────────

    def _check_circuit(self) -> None:
        if self._cb_open_until > asyncio.get_event_loop().time():
            raise AlpacaCircuitOpen(
                f"Alpaca REST circuit open ({self._cb_failures} failures)"
            )

    def _note_failure(self, exc: Exception) -> None:
        self._cb_failures += 1
        log.warning(
            "alpaca.rest_failure", failures=self._cb_failures, err=str(exc)
        )
        if self._cb_failures >= CB_FAILURE_THRESHOLD:
            self._cb_open_until = asyncio.get_event_loop().time() + CB_OPEN_DURATION
            log.error(
                "alpaca.circuit_open",
                cooldown_s=CB_OPEN_DURATION,
                failures=self._cb_failures,
            )

    def _note_success(self) -> None:
        if self._cb_failures > 0:
            log.info("alpaca.circuit_recovered", prev_failures=self._cb_failures)
        self._cb_failures = 0
        self._cb_open_until = 0.0

    async def _read_to_thread(self, fn: Callable[..., Any], *args: Any, label: str) -> Any:
        """P.62 — run an IDEMPOTENT broker read in a thread with ONE transient
        connection-drop retry before the circuit counts a failure; notes
        success/failure on the breaker. NEVER use for order submission
        (`submit_bracket` stays single-shot — a retry could double-place)."""
        try:
            result = await asyncio.to_thread(fn, *args)
        except Exception as e:
            if _is_transient_drop(e):
                log.warning("alpaca.read_retry", label=label, err=type(e).__name__)
                try:
                    result = await asyncio.to_thread(fn, *args)
                except Exception as e2:
                    self._note_failure(e2)
                    raise
            else:
                self._note_failure(e)
                raise
        self._note_success()
        return result

    async def health(self) -> dict[str, Any]:
        """Quick liveness probe. Returns a small dict suitable for /api/health."""
        ok = True
        details: dict[str, Any] = {}
        # P.49 — a data-only client has no account to probe; report its
        # role + feed and skip the get_account() call (which would raise).
        if self._data_only:
            details["data_only"] = True
            details["paper"] = self._paper
            details["data_feed"] = self._data_feed
            details["circuit_failures"] = self._cb_failures
            details["streams_running"] = self._live_stream_task_count()
            details["streams_connected"] = self.streams_connected()
            # P.100 P0.1 — honest report of whether the SDK-session timeout
            # wrap took (the one layer no test can prove against the real
            # endpoints).
            details["session_timeouts"] = self.session_timeouts_installed
            details["status"] = "OK"
            return details
        try:
            acct = await asyncio.wait_for(self.get_account(), timeout=5.0)
            details["equity"] = acct.equity
            details["paper"] = self._paper
            details["data_feed"] = self._data_feed
        except Exception as e:
            ok = False
            details["error"] = str(e)
        details["circuit_failures"] = self._cb_failures
        details["streams_running"] = self._live_stream_task_count()
        details["streams_connected"] = self.streams_connected()
        details["session_timeouts"] = self.session_timeouts_installed
        # P.100 review C22 — writes must go out at most once per call.
        details["sdk_retry_disabled_on_writes"] = bool(
            getattr(self, "_sdk_retry_disabled_on_writes", False)
        )
        details["status"] = "OK" if ok else "DOWN"
        return details
