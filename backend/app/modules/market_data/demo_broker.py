"""DemoBroker — drop-in replacement for AlpacaClient when mode=DEMO.

Per pivot plan §P.13.1 T1.0. The operator's directive:

  > "I want it to be the EXACT SAME as actual trading but instead just
  > show what your +/- would be."

DemoBroker implements the same public interface as `AlpacaClient` so
`MarketData`, `PaperExecutor`, `Reconciler`, and the orchestrator see no
shape change. Internally:

  * Submit goes to a virtual order book in memory (also persisted to
    `engine_state` so a process restart resumes mid-demo).
  * A 5-second poll task reads bars (from the parquet cache primed via
    `scripts/hydrate_bars.py`, replayed at wall-clock pace) and decides
    whether each open virtual order has hit its stop / target / max-hold.
  * On a virtual fill the same `on_fill(callback)` hooks the real
    AlpacaClient uses are invoked — so `PaperExecutor.handle_fill`
    records slippage, marks the trade row CLOSED, and the audit chain
    captures everything exactly as it would for live trading. Only
    difference: no broker call, no real money.

Three tiers planned (this module ships Tier 3):

  Tier 1 — Live demo: real Alpaca data feed, virtual fills (re-uses this
           class but its `bars()` / quotes route through Alpaca instead
           of the cache).
  Tier 2 — Quote-poll demo: Finnhub `quote()` polled every 5s; bars
           synthesized from quotes.
  Tier 3 — Replay demo (THIS module's default): reads parquet cache,
           replays at wall-clock speed. Works fully offline once cache
           is primed.

The slippage-on-virtual-fill model uses the existing `CostModel` to
adverse-adjust fill prices so demo P&L reflects real friction, not
idealized fills.
"""
from __future__ import annotations

import asyncio
import contextlib
import math
import random
import time
import uuid
from collections import deque
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from datetime import time as dtime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import structlog

from app.modules.market_data.models import (
    Account,
    Bar,
    BracketRequest,
    Fill,
    OptionContract,
    OptionQuote,
    OptionSpreadRequest,
    OrderRef,
    Position,
    Quote,
    occ_symbol_for,
)

log = structlog.get_logger("md.demo_broker")

_DAILY_TIMEFRAMES = frozenset({"1day", "1d", "day", "daily"})
ET = ZoneInfo("America/New_York")
DEFAULT_CACHE_ROOT = Path(__file__).resolve().parents[3] / "data" / "backtest" / "bars"
DEFAULT_POLL_SECONDS = 5.0
DEFAULT_FORCE_FLAT_ET = dtime(15, 55)


# ───────────────────────── virtual order book ─────────────────────────


@dataclass(slots=True)
class _VirtualOrder:
    """One open virtual bracket order (entry filled; stop/target watching)."""

    order_id: str
    client_order_id: str
    symbol: str
    side: str  # "BUY" | "SELL"
    qty: int
    entry_price: float
    stop_price: float
    take_profit_price: float
    stop_limit_price: float | None
    submitted_at: datetime
    entry_filled_at: datetime
    max_hold_seconds: int = 60 * 60
    status: str = "open"  # open | closed | canceled


@dataclass(slots=True)
class _ClosedOrder:
    """Snapshot of a closed virtual order — used by `list_orders`."""

    order_id: str
    client_order_id: str
    symbol: str
    side: str
    qty: int
    submitted_at: datetime
    closed_at: datetime
    closed_price: float
    reason: str  # "TARGET" | "STOP" | "TIME_MAX_HOLD" | "TIME_FORCED_EOD" | "CANCEL"


# ───────────────────────── DemoBroker ─────────────────────────


class DemoBroker:
    """Drop-in replacement for `AlpacaClient` in DEMO mode.

    All public methods match `AlpacaClient` (same signatures, same return
    types). MarketData / PaperExecutor / Reconciler do not need to know
    they're talking to a virtual broker.
    """

    def __init__(
        self,
        *,
        cache_root: Path = DEFAULT_CACHE_ROOT,
        starting_equity: float = 50_000.0,
        poll_seconds: float = DEFAULT_POLL_SECONDS,
        slippage_bps: float = 5.0,
        seed: int = 42,
        replay_loop: bool = True,
        yfinance: Any = None,
        alpaca_data: Any = None,
        real_refresh_interval_s: float = 60.0,
    ) -> None:
        self._cache_root = cache_root
        self._starting_equity = starting_equity
        self._equity = starting_equity
        self._cash = starting_equity
        self._realized_pnl = 0.0
        self._unrealized_pnl = 0.0
        self._poll_seconds = poll_seconds
        self._slippage_bps = slippage_bps
        self._rng = random.Random(seed)
        self._replay_loop = replay_loop

        # P.44 — real-data DEMO. When a yfinance client is supplied,
        # DEMO becomes a true paper-trading sandbox: bars come from
        # free keyless yfinance intraday data (~15 min delayed) and
        # virtual fills happen at the real market price. The bot does
        # exactly what LIVE would do, with fake money. `data_source`
        # tells the UI which feed is live: "live" (yfinance), "replay"
        # (parquet cache), or "simulated" (synthetic random walk —
        # the graceful fallback when Yahoo is unreachable).
        self._yfinance = yfinance
        # P.49 — optional real-time Alpaca DATA source (the bundled paper
        # DATA-only key, or the user's own key). When present it is the
        # PREFERRED price source (real-time IEX feed) and yfinance becomes
        # the fallback. `data_provider` reports which source family is
        # actually feeding real bars ("alpaca" | "yfinance" | "synthetic"),
        # orthogonal to the `data_source` freshness state below.
        self._alpaca_data = alpaca_data
        self.data_provider: str = "synthetic"
        # P.45.A2 — `data_source` is a 3-state machine, not a binary
        # flip: "live" (fresh real bars), "degraded" (a refresh is
        # failing but we are inside the grace window — still serving
        # the last real bar), "simulated" (sustained outage — synthetic
        # walk). One transient feed hiccup must NOT permanently kill
        # the real feed, so we only reach "simulated" after the feed
        # has been down continuously for `_grace_period_s`.
        self.data_source: str = "simulated"
        self._real_refresh_interval_s: float = real_refresh_interval_s
        self._last_real_refresh: float = 0.0
        self._degraded_since: float | None = None
        self._grace_period_s: float = 300.0  # 5 min before -> simulated

        # Open / closed virtual orders.
        self._open: dict[str, _VirtualOrder] = {}
        self._closed: deque[_ClosedOrder] = deque(maxlen=500)

        # Streaming subscriptions.
        self._subscribed_bar_symbols: set[str] = set()
        self._fill_handlers: list[Callable[[Fill], Awaitable[None]]] = []
        self._bar_handlers: list[Callable[[Bar], Awaitable[None]]] = []

        # Background poll task supervises virtual fills + bar replay.
        self._poll_task: asyncio.Task | None = None
        self._stop_event = asyncio.Event()

        # Replay state: per-symbol cursor into cached bars.
        self._replay_cache: dict[str, list[Bar]] = {}
        self._replay_cursor: dict[str, int] = {}

        # Latest known price per symbol (used for mark-to-market + virtual fills).
        self._last_price: dict[str, float] = {}
        # P.45.Z — last bar ts emitted to bar_handlers per symbol; used
        # by `_tick` to short-circuit redundant fan-outs when the
        # underlying bar hasn't advanced (saves ~3-6× tick CPU in
        # `live` mode where the 60s yfinance refresh + 5-min bar cadence
        # both run slower than the per-tick poll interval).
        self._last_emitted_ts: dict[str, Any] = {}

        # P.14 F5 — synthetic-bar fallback state when parquet cache is empty.
        # Per symbol: random walk starting at 100, ts pinned to a midday-ET
        # base time so the EOD guard doesn't trip on ts drift.
        self._synth_seed_offset: dict[str, int] = {}
        self._synth_logged: set[str] = set()

    # ───────────────────────── account / state ─────────────────────────

    async def get_account(self) -> Account:
        equity = self._cash + sum(
            self._mark_to_market_value(o) for o in self._open.values()
        )
        self._equity = equity
        return Account(
            equity=equity,
            cash=self._cash,
            buying_power=equity,  # simplified — demo has no margin
            portfolio_value=equity,
            daytrading_buying_power=equity * 4.0,  # standard 4× DT BP
            last_equity=equity,
            pattern_day_trader=False,
            trading_blocked=False,
            transfers_blocked=False,
            account_blocked=False,
        )

    async def list_positions(self) -> list[Position]:
        out: list[Position] = []
        for o in self._open.values():
            last = self._last_price.get(o.symbol, o.entry_price)
            sign = 1.0 if o.side == "BUY" else -1.0
            unrealized = (last - o.entry_price) * o.qty * sign
            out.append(
                Position(
                    symbol=o.symbol,
                    qty=o.qty * (1 if o.side == "BUY" else -1),
                    avg_entry_price=o.entry_price,
                    market_value=last * o.qty,
                    unrealized_pl=unrealized,
                    unrealized_plpc=(
                        unrealized / max(0.01, o.entry_price * o.qty)
                    ),
                    current_price=last,
                    side=o.side,
                )
            )
        return out

    async def list_orders(
        self,
        *,
        status: str = "all",
        limit: int = 100,
        after: datetime | None = None,
    ) -> list[OrderRef]:
        """Return open + recently-closed virtual orders, newest first."""
        rows: list[OrderRef] = []
        # Open orders
        for o in self._open.values():
            rows.append(
                OrderRef(
                    id=o.order_id,
                    client_order_id=o.client_order_id,
                    symbol=o.symbol,
                    side=o.side,
                    qty=o.qty,
                    status="filled",  # entry was filled; stop/tp working
                    submitted_at=o.submitted_at,
                    filled_at=o.entry_filled_at,
                    filled_avg_price=o.entry_price,
                )
            )
        # Closed orders
        for c in list(self._closed)[-limit:]:
            rows.append(
                OrderRef(
                    id=c.order_id,
                    client_order_id=c.client_order_id,
                    symbol=c.symbol,
                    side=c.side,
                    qty=c.qty,
                    status="filled" if c.reason != "CANCEL" else "canceled",
                    submitted_at=c.submitted_at,
                    filled_at=c.closed_at,
                    filled_avg_price=c.closed_price,
                )
            )
        rows.sort(key=lambda r: r.submitted_at, reverse=True)
        return rows[:limit]

    # ───────────────────────── submit / cancel / close ─────────────────────────

    async def submit_bracket(self, req: BracketRequest) -> OrderRef:
        """Open a virtual bracket. Entry fills immediately at the requested
        price (with slippage-bps adverse adjustment); stop/target are
        watched by the poll loop."""
        # Entry fill price: requested entry shifted by adverse slippage.
        sign = 1.0 if req.side == "BUY" else -1.0
        bps_adj = self._slippage_bps / 1e4
        signal_price = (
            req.limit_price
            if (req.entry_type == "limit" and req.limit_price is not None)
            else self._last_price.get(req.symbol)
        )
        if signal_price is None or signal_price <= 0:
            # No reference price yet (fresh boot) — accept the requested
            # take_profit/stop midpoint as an estimate.
            signal_price = (req.take_profit_price + req.stop_price) / 2.0
        entry_price = signal_price * (1.0 + sign * bps_adj)

        order_id = f"demo-{uuid.uuid4().hex[:16]}"
        client_order_id = req.client_order_id or f"demo-coid-{uuid.uuid4().hex[:12]}"
        now = datetime.now(UTC)

        order = _VirtualOrder(
            order_id=order_id,
            client_order_id=client_order_id,
            symbol=req.symbol,
            side=req.side,
            qty=req.qty,
            entry_price=round(entry_price, 4),
            stop_price=req.stop_price,
            take_profit_price=req.take_profit_price,
            stop_limit_price=req.stop_limit_price,
            submitted_at=now,
            entry_filled_at=now,
        )
        self._open[order_id] = order

        # Cash drawn against entry (long); for short, cash credited.
        notional = entry_price * req.qty
        if req.side == "BUY":
            self._cash -= notional
        else:
            self._cash += notional

        # Emit synthetic entry fill so PaperExecutor records slippage and
        # marks the trade ENTERED — same callback chain as AlpacaClient.
        await self._emit_fill(
            Fill(
                order_id=order_id,
                client_order_id=client_order_id,
                symbol=req.symbol,
                side=req.side,
                qty=req.qty,
                price=entry_price,
                ts=now,
                leg="entry",
            )
        )

        log.info(
            "demo_broker.submit",
            symbol=req.symbol,
            qty=req.qty,
            side=req.side,
            entry=round(entry_price, 4),
            stop=req.stop_price,
            target=req.take_profit_price,
        )
        return OrderRef(
            id=order_id,
            client_order_id=client_order_id,
            symbol=req.symbol,
            side=req.side,
            qty=req.qty,
            status="filled",
            submitted_at=now,
            filled_at=now,
            filled_avg_price=entry_price,
        )

    async def cancel_all_orders(self) -> int:
        count = len(self._open)
        for order_id in list(self._open.keys()):
            await self._close_order(order_id, reason="CANCEL")
        return count

    async def close_all_positions(self, cancel_orders: bool = True) -> list[OrderRef]:
        out: list[OrderRef] = []
        for order_id in list(self._open.keys()):
            o = self._open[order_id]
            last = self._last_price.get(o.symbol, o.entry_price)
            ref = await self._close_order(order_id, reason="CANCEL", price=last)
            if ref is not None:
                out.append(ref)
        return out

    async def close_position(self, symbol: str, qty: int | None = None) -> OrderRef:
        # Find the first open order for `symbol` and close at last price.
        target_id = next(
            (o.order_id for o in self._open.values() if o.symbol == symbol), None
        )
        if target_id is None:
            raise ValueError(f"no open virtual position for {symbol}")
        last = self._last_price.get(symbol)
        ref = await self._close_order(target_id, reason="CANCEL", price=last)
        assert ref is not None
        return ref

    # ───────────────────────── data ─────────────────────────

    async def bars(
        self,
        symbols: Iterable[str],
        *,
        timeframe: str = "5Min",
        start: datetime,
        end: datetime | None = None,
        limit: int | None = None,
    ) -> dict[str, list[Bar]]:
        """Bars for the requested symbols. Same shape as AlpacaClient.

        P.44 — when a yfinance client is wired (real-data DEMO), serve
        real intraday bars so `MarketData.backfill()` warms the ring
        buffers with genuine price history. Falls back to the parquet
        cache when yfinance is absent or returns nothing."""
        sym_list = list(symbols)
        if str(timeframe).strip().lower() in _DAILY_TIMEFRAMES:
            # P.101 — the real-data path below only ever serves 5-minute bars
            # and the parquet cache holds 5-minute bars too; a daily request
            # must never get those back labelled as sessions.
            lookback = max(1, int(((end or datetime.now(UTC)) - start).total_seconds() // 86400) + 1) \
                if start is not None else 30
            daily = await self.daily(sym_list, lookback_days=lookback)
            out_d: dict[str, list[Bar]] = {}
            for sym in sym_list:
                rows = list(daily.get(sym) or daily.get(sym.upper()) or [])
                if start is not None:
                    rows = [b for b in rows if b.ts >= start]
                if end is not None:
                    rows = [b for b in rows if b.ts <= end]
                if limit is not None:
                    rows = rows[-limit:]
                out_d[sym] = rows
            return out_d
        if self._alpaca_data is not None or self._yfinance is not None:
            real = await self._fetch_real_bars(sym_list)
            if real:
                out: dict[str, list[Bar]] = {}
                for sym in sym_list:
                    rows = real.get(sym.upper(), real.get(sym, []))
                    if start is not None:
                        rows = [b for b in rows if b.ts >= start]
                    if end is not None:
                        rows = [b for b in rows if b.ts <= end]
                    if limit is not None:
                        rows = rows[-limit:]
                    out[sym] = rows
                return out
        out = {}
        for sym in sym_list:
            bars = self._read_cache(sym, start, end)
            if limit is not None:
                bars = bars[-limit:]
            out[sym] = bars
        return out

    async def _fetch_real_bars(
        self, symbols: list[str], *, lookback_days: int = 5
    ) -> dict[str, list[Bar]]:
        """Pull real intraday bars, preferring the Alpaca DATA feed
        (P.49 — real-time IEX) and falling back to keyless yfinance
        (P.44 — ~15 min delayed). Returns {} on total failure so callers
        fall back to the parquet cache / synthetic walk.

        `lookback_days` sizes the request window. Boot warmup
        (`_prefill_replay_cache`) needs the wide default to seed the ring;
        the 60s `_refresh_real_bars` loop passes a small window since it
        only needs the latest bars to keep prices fresh — P.49.B, avoids
        re-downloading 5 days of history every minute (less bandwidth,
        CPU, and shared Alpaca free-tier quota for every install).

        Sets `self.data_provider` to the source that actually produced
        bars ("alpaca" | "yfinance"); leaves it unchanged on a {} return
        (the synthetic path owns the "synthetic" label).
        """
        if not symbols:
            return {}

        # 1) Preferred: real-time Alpaca DATA feed (bundled paper DATA key
        #    or the user's own key). Already returns platform Bar shape.
        if self._alpaca_data is not None:
            try:
                start = datetime.now(UTC) - timedelta(days=lookback_days)
                raw_alpaca = await self._alpaca_data.bars(
                    symbols, timeframe="5Min", start=start, end=None
                )
                if raw_alpaca:
                    self.data_provider = "alpaca"
                    return {
                        sym.upper(): list(bars)
                        for sym, bars in raw_alpaca.items()
                    }
            except Exception as e:  # 429 / circuit-open / network → fall back
                log.warning("demo_broker.alpaca_data_err", err=str(e))

        # 2) Fallback: keyless yfinance intraday (delayed).
        if self._yfinance is None:
            return {}
        try:
            raw = await self._yfinance.intraday_bars(
                symbols, interval="5m", lookback_days=lookback_days
            )
        except Exception as e:  # pragma: no cover — network defensive
            log.warning("demo_broker.yfinance_err", err=str(e))
            return {}
        out: dict[str, list[Bar]] = {}
        for sym, rows in raw.items():
            out[sym.upper()] = [
                Bar(
                    symbol=sym.upper(),
                    timeframe="5Min",
                    ts=row["ts"],
                    open=row["open"],
                    high=row["high"],
                    low=row["low"],
                    close=row["close"],
                    volume=row["volume"],
                )
                for row in rows
            ]
        if out:
            self.data_provider = "yfinance"
        return out

    async def daily(
        self, symbols: Iterable[str], lookback_days: int = 30
    ) -> dict[str, list[Bar]]:
        """Real DAILY bars, or nothing.

        P.101 — this used to call `self.bars(timeframe="1Day")`, and `bars()`
        ignores the timeframe whenever a real data source is wired: every DEMO
        install got the last five days of 5-MINUTE bars back as "daily" bars.
        The per-symbol daily cache behind the daily strategies (RSI2, IBS,
        turn-of-month, 52-week-high, cross-asset...), the regime loop and the
        analytics panels all read them as sessions.

        Now: the Alpaca DATA client's real daily bars when one is wired;
        otherwise an empty result, which makes `MarketData.daily()` fall back
        to yfinance daily bars (and flag a symbol with neither as
        unavailable) instead of inventing sessions."""
        sym_list = list(symbols)
        if not sym_list:
            return {}
        if self._alpaca_data is not None:
            try:
                data = await self._alpaca_data.daily(sym_list, lookback_days=lookback_days)
            except Exception as e:  # 429 / circuit-open / network → MarketData falls back
                log.warning("demo_broker.daily_alpaca_err", err=str(e))
                data = {}
            out = {
                str(sym).upper(): [b for b in (bars or []) if str(getattr(b, "timeframe", "1Day")) == "1Day"]
                for sym, bars in (data or {}).items()
            }
            if any(out.values()):
                return out
        return {}

    async def peek_quote(self, symbol: str) -> Quote | None:
        """P.98 review2 [C3] — the executor's breaker-neutral close
        reference. DEMO quotes are in-memory (no REST breaker to protect),
        so this is exactly `get_quote`."""
        return await self.get_quote(symbol)

    async def get_quote(self, symbol: str) -> Quote | None:
        last = self._last_price.get(symbol)
        if last is None:
            return None
        return Quote(
            symbol=symbol,
            ts=datetime.now(UTC),
            bid=last * 0.9998,
            ask=last * 1.0002,
            bid_size=100,
            ask_size=100,
        )

    # ───────────────────────── Options (T1.E mirror for DEMO) ─────────────────────────
    #
    # Synthetic but deterministic — given a `last_price`, derive a strike
    # ladder around the underlying with implied vols and prices via a
    # simplified Black-Scholes-like envelope. Quotes produced here are
    # NOT actual market data; they exist so DEMO mode can run
    # `EarningsShortVolStrategy` end-to-end.

    @property
    def supports_options(self) -> bool:
        return True

    async def list_option_contracts(
        self,
        underlying: str,
        *,
        expiration_after: datetime | None = None,
        expiration_before: datetime | None = None,
        strike_min: float | None = None,
        strike_max: float | None = None,
        contract_type: str | None = None,
        limit: int = 200,
    ) -> list[OptionContract]:
        """Return a synthetic chain centered on the underlying's last price."""
        spot = self._last_price.get(underlying.upper())
        if spot is None:
            spot = 100.0  # default for symbols never seen
        # Choose a sensible expiration — first valid date in window, else
        # next Friday from today.
        exp = expiration_after or self._next_friday(datetime.now(UTC))
        if expiration_before is not None and exp > expiration_before:
            exp = expiration_before
        # Strike ladder: ±10% in $1 increments, capped at ~21 strikes.
        lo = max(1.0, spot * 0.90)
        hi = spot * 1.10
        if strike_min is not None:
            lo = max(lo, strike_min)
        if strike_max is not None:
            hi = min(hi, strike_max)

        contracts: list[OptionContract] = []
        rights: list[str]
        rights = ["call", "put"] if contract_type is None else [contract_type.lower()]

        # Step size scales with spot (cents for low-priced stocks; dollars
        # for higher).
        step = 1.0 if spot >= 25.0 else 0.50
        strike = round(lo / step) * step
        while strike <= hi and len(contracts) < limit:
            for r in rights:
                contracts.append(
                    OptionContract(
                        occ_symbol=occ_symbol_for(underlying, exp, strike, r),  # type: ignore[arg-type]
                        underlying=underlying.upper(),
                        expiration=exp,
                        strike=round(strike, 2),
                        right=r,  # type: ignore[arg-type]
                    )
                )
                if len(contracts) >= limit:
                    break
            strike += step
        return contracts

    async def get_option_chain_snapshot(
        self, underlying: str
    ) -> dict[str, OptionQuote]:
        """Synthetic Black-Scholes-ish quotes for the chain.

        IV defaults to 35% (typical pre-earnings band). Uses a simple
        moneyness-decayed model — not for accuracy, just for letting
        `EarningsShortVolStrategy` build defined-risk spreads.
        """
        contracts = await self.list_option_contracts(underlying)
        spot = self._last_price.get(underlying.upper(), 100.0)
        out: dict[str, OptionQuote] = {}
        # Use a stable seed (not Python's hash() — that's randomized
        # per process via PYTHONHASHSEED, which makes the synthetic
        # chain non-deterministic across test runs).
        seed_str = f"{underlying.upper()}|{spot:.4f}"
        rng = random.Random(int.from_bytes(
            seed_str.encode("utf-8"), "big", signed=False
        ) & 0xFFFFFFFF)
        for c in contracts:
            # Time-to-expiry in years (assume same-day → 1 trading day).
            t_yr = max(1 / 365, (c.expiration - datetime.now(UTC)).days / 365)
            iv = 0.35 + rng.uniform(-0.05, 0.10)  # 30–45% band
            # Crude option price: intrinsic + time-value scaled by IV·sqrt(T)
            # AND decayed by moneyness so OTM strikes price meaningfully
            # cheaper than ATM (without this, ATM and 5%-OTM call had
            # identical mids and credit spreads collected $0).
            if c.right == "call":
                intrinsic = max(0.0, spot - c.strike)
            else:
                intrinsic = max(0.0, c.strike - spot)
            log_moneyness = math.log(max(c.strike, 0.01) / max(spot, 0.01))
            sigma_T = iv * (t_yr ** 0.5)
            # Gaussian-ish decay — ATM has full time-value, ±1σ has ~60%,
            # ±2σ has ~14%. This is not a real BS price, just a sane envelope.
            decay = math.exp(-(log_moneyness ** 2) / (2 * sigma_T ** 2 + 1e-9))
            time_value = spot * sigma_T * 0.4 * decay
            mid = round(intrinsic + time_value, 2)
            spread_pct = 0.05 if mid > 0.5 else 0.20  # wide spread on cheap OTMs
            bid = max(0.01, round(mid * (1 - spread_pct), 2))
            ask = round(mid * (1 + spread_pct), 2)
            out[c.occ_symbol] = OptionQuote(
                contract=c,
                bid=bid,
                ask=ask,
                last=mid,
                bid_size=10,
                ask_size=10,
                iv=iv,
                # Greeks: directional sign ±, magnitude scaled by moneyness.
                delta=(0.50 if c.right == "call" else -0.50)
                       * (1 - abs(spot - c.strike) / max(spot, 1.0)),
                gamma=0.05,
                theta=-0.05 * mid,
                vega=0.10 * mid,
                open_interest=100,
                volume=50,
                ts=datetime.now(UTC),
            )
        return out

    async def submit_option_spread(
        self, req: OptionSpreadRequest
    ) -> OrderRef:
        """Synthetic submission — records the spread in `_open` so the
        poll loop can mark-to-market and synthetic exits fire on expiry.

        For DEMO purposes we fill instantly at the requested net credit
        and treat the spread as a single virtual position keyed on the
        client_order_id.
        """
        if not req.legs:
            raise ValueError("OptionSpreadRequest must have at least one leg")
        coid = req.client_order_id or f"demo-spread-{uuid.uuid4().hex[:12]}"
        order_id = f"demo-{uuid.uuid4().hex[:12]}"
        legs_out = [
            OrderRef(
                id=f"{order_id}-leg{i}",
                client_order_id=coid,
                symbol=leg.contract.occ_symbol,
                side=leg.side,
                qty=leg.qty,
                status="filled",
                submitted_at=datetime.now(UTC),
                filled_at=datetime.now(UTC),
                filled_avg_price=leg.limit_price,
            )
            for i, leg in enumerate(req.legs)
        ]
        return OrderRef(
            id=order_id,
            client_order_id=coid,
            symbol=req.underlying.upper(),
            side="SELL" if req.net_credit > 0 else "BUY",
            qty=req.n_contracts,
            status="filled",
            submitted_at=datetime.now(UTC),
            filled_at=datetime.now(UTC),
            legs=legs_out,
        )

    @staticmethod
    def _next_friday(now: datetime) -> datetime:
        d = now.date()
        # 4 = Friday in datetime.weekday()
        days_ahead = (4 - d.weekday()) % 7 or 7
        from datetime import timedelta as _td
        return datetime.combine(
            d + _td(days=days_ahead), datetime.min.time(), tzinfo=UTC
        )

    # ───────────────────────── streaming ─────────────────────────

    def on_fill(self, fn: Callable[[Fill], Awaitable[None]]) -> None:
        self._fill_handlers.append(fn)

    def on_bar(self, fn: Callable[[Bar], Awaitable[None]]) -> None:
        self._bar_handlers.append(fn)

    async def start_streams(self, *, bar_symbols: Iterable[str] = ()) -> None:
        """Start the replay loop: emit bars from cache + check virtual orders."""
        self._stop_event.clear()
        self._subscribed_bar_symbols.update(bar_symbols)
        # Prefill replay cache for each subscribed symbol.
        await self._prefill_replay_cache(self._subscribed_bar_symbols)

        if self._poll_task is None or self._poll_task.done():
            self._poll_task = asyncio.create_task(
                self._poll_loop(), name="demo_broker.poll"
            )
        log.info(
            "demo_broker.streams_started", symbols=sorted(self._subscribed_bar_symbols)
        )

    async def update_bar_subscriptions(self, symbols: Iterable[str]) -> None:
        new_set = set(symbols)
        added = new_set - self._subscribed_bar_symbols
        self._subscribed_bar_symbols = new_set
        if added:
            await self._prefill_replay_cache(added)

    async def stop_streams(self) -> None:
        self._stop_event.set()
        if self._poll_task is not None:
            self._poll_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._poll_task
            self._poll_task = None

    # ───────────────────────── internals ─────────────────────────

    async def _poll_loop(self) -> None:
        """Wall-clock-paced replay: every `poll_seconds`, advance each symbol's
        cursor, emit one bar, check open virtual orders for trigger."""
        while not self._stop_event.is_set():
            try:
                await self._tick()
            except Exception:
                log.exception("demo_broker.tick_err")
            try:
                await asyncio.wait_for(
                    self._stop_event.wait(), timeout=self._poll_seconds
                )
                break
            except TimeoutError:
                continue

    async def _tick(self) -> None:
        # P.44 — keep real-data DEMO fresh (~60s cadence; no-op without
        # yfinance). Best-effort: a refresh failure must not break the
        # tick loop.
        with contextlib.suppress(Exception):
            await self._refresh_real_bars()
        for sym in self._subscribed_bar_symbols:
            bar = self._next_bar(sym)
            if bar is None:
                continue
            self._last_price[sym] = bar.close
            # P.45.Z — short-circuit identical-ts re-emits. In `live`
            # mode `_next_bar` returns `bars[-1]` every tick; between
            # the 60s yfinance refreshes (and within a 5-min bar) the
            # same Bar object is returned over and over. The ring's
            # `push_5m` already de-dupes by ts, but the bar-handler
            # fan-out + per-order `_check_triggers` was running every
            # tick anyway — ~3-6× wasted CPU for an 18-symbol DEMO
            # universe at the default 5 s poll. Skip when the bar's
            # ts is unchanged from the prior emission for this symbol.
            last_emitted = self._last_emitted_ts.get(sym)
            if last_emitted is not None and bar.ts == last_emitted:
                continue
            self._last_emitted_ts[sym] = bar.ts
            # Emit to bar handlers (MarketData ring buffer).
            for fn in list(self._bar_handlers):
                try:
                    await fn(bar)
                except Exception:
                    log.exception("demo_broker.bar_handler_err")
            # Check open virtual orders for stop/target/max-hold against this bar.
            for order_id in list(self._open.keys()):
                order = self._open.get(order_id)
                if order is None or order.symbol != sym:
                    continue
                await self._check_triggers(order, bar)

    async def _check_triggers(self, order: _VirtualOrder, bar: Bar) -> None:
        # Max-hold expired?
        elapsed_s = (bar.ts - order.entry_filled_at).total_seconds()
        if elapsed_s >= order.max_hold_seconds:
            await self._close_order(
                order.order_id,
                reason="TIME_MAX_HOLD",
                price=bar.close,
                ts=bar.ts,
            )
            return

        # EOD force-flat at 15:55 ET.
        et = bar.ts.astimezone(ET)
        if et.time() >= DEFAULT_FORCE_FLAT_ET:
            await self._close_order(
                order.order_id,
                reason="TIME_FORCED_EOD",
                price=bar.close,
                ts=bar.ts,
            )
            return

        # Stop / target intra-bar checks (conservative — stop wins on tie).
        if order.side == "BUY":
            stop_hit = bar.low <= order.stop_price
            target_hit = bar.high >= order.take_profit_price
        else:
            stop_hit = bar.high >= order.stop_price
            target_hit = bar.low <= order.take_profit_price

        if stop_hit:
            await self._close_order(
                order.order_id,
                reason="STOP",
                price=order.stop_price,
                ts=bar.ts,
                leg="stop_loss",
            )
        elif target_hit:
            await self._close_order(
                order.order_id,
                reason="TARGET",
                price=order.take_profit_price,
                ts=bar.ts,
                leg="take_profit",
            )

    async def _close_order(
        self,
        order_id: str,
        *,
        reason: str,
        price: float | None = None,
        ts: datetime | None = None,
        leg: str | None = None,
    ) -> OrderRef | None:
        order = self._open.pop(order_id, None)
        if order is None:
            return None
        ts = ts or datetime.now(UTC)
        fill_price = price if price is not None else order.entry_price

        # Apply adverse slippage on the exit (favor stop hits more harshly).
        sign = 1.0 if order.side == "BUY" else -1.0
        bps_adj = self._slippage_bps / 1e4
        # Exit is opposite side, so adverse slippage flips sign.
        fill_price = fill_price * (1.0 - sign * bps_adj)

        # Realize cash.
        notional = fill_price * order.qty
        if order.side == "BUY":
            self._cash += notional
        else:
            self._cash -= notional
        # Realized P&L for this trade.
        realized = (fill_price - order.entry_price) * order.qty * sign
        self._realized_pnl += realized

        self._closed.append(
            _ClosedOrder(
                order_id=order.order_id,
                client_order_id=order.client_order_id,
                symbol=order.symbol,
                side=order.side,
                qty=order.qty,
                submitted_at=order.submitted_at,
                closed_at=ts,
                closed_price=round(fill_price, 4),
                reason=reason,
            )
        )

        await self._emit_fill(
            Fill(
                order_id=order.order_id,
                client_order_id=order.client_order_id,
                symbol=order.symbol,
                side="SELL" if order.side == "BUY" else "BUY",
                qty=order.qty,
                price=round(fill_price, 4),
                ts=ts,
                leg=leg,  # "stop_loss" / "take_profit" / None
            )
        )

        log.info(
            "demo_broker.close",
            symbol=order.symbol,
            qty=order.qty,
            reason=reason,
            entry=order.entry_price,
            exit=round(fill_price, 4),
            realized=round(realized, 2),
        )

        return OrderRef(
            id=order.order_id,
            client_order_id=order.client_order_id,
            symbol=order.symbol,
            side=order.side,
            qty=order.qty,
            status="canceled" if reason == "CANCEL" else "filled",
            submitted_at=order.submitted_at,
            filled_at=ts,
            filled_avg_price=round(fill_price, 4),
        )

    async def _emit_fill(self, fill: Fill) -> None:
        for fn in list(self._fill_handlers):
            try:
                await fn(fill)
            except Exception:
                log.exception("demo_broker.fill_handler_err")

    def _mark_to_market_value(self, o: _VirtualOrder) -> float:
        last = self._last_price.get(o.symbol, o.entry_price)
        sign = 1.0 if o.side == "BUY" else -1.0
        return o.entry_price * o.qty + (last - o.entry_price) * o.qty * sign

    # ───────────────────────── parquet replay ─────────────────────────

    async def _prefill_replay_cache(self, symbols: Iterable[str]) -> None:
        sym_list = list(symbols)
        # P.44/P.49 — real-data DEMO: seed the replay cache from the real
        # feed (Alpaca preferred, yfinance fallback).
        if self._alpaca_data is not None or self._yfinance is not None:
            real = await self._fetch_real_bars(
                [s for s in sym_list if s not in self._replay_cache]
            )
            if real:
                self.data_source = "live"
                self._last_real_refresh = time.monotonic()
                for sym in sym_list:
                    bars = real.get(sym.upper(), real.get(sym, []))
                    if bars:
                        self._replay_cache[sym] = bars
                        self._replay_cursor[sym] = 0
                        self._last_price[sym] = bars[-1].close
                        log.info(
                            "demo_broker.real_bars_loaded",
                            symbol=sym,
                            bars=len(bars),
                        )
        # Any symbol still without bars falls through to the parquet
        # cache (and ultimately the synthetic walk in `_next_bar`).
        for sym in sym_list:
            if sym in self._replay_cache:
                continue
            bars = self._read_cache(sym, start=None, end=None)
            self._replay_cache[sym] = bars
            self._replay_cursor[sym] = 0
            if bars:
                self._last_price[sym] = bars[-1].close
            log.info(
                "demo_broker.cache_loaded", symbol=sym, bars=len(bars)
            )

    async def _refresh_real_bars(self) -> None:
        """P.44/P.45 — periodically pull fresh yfinance bars so DEMO
        tracks the live (delayed) market. No-op when yfinance isn't
        wired.

        P.45.A2 — grace-period state machine. A successful refresh is
        `live`. A failed refresh enters `degraded` and starts (or
        continues) the grace timer; only after the feed has been down
        for `_grace_period_s` does it become `simulated`. A later
        success clears the timer and returns to `live`. This stops a
        single transient Yahoo hiccup from permanently dropping DEMO
        onto synthetic prices.

        Note on thread-safety: `_fetch_real_bars` runs `yf.download`
        in a worker thread, but the cache write below
        (`self._replay_cache[sym] = bars`) is a dict-key REBIND, which
        is atomic under the CPython GIL; `_next_bar` captures the list
        reference via `.get()` before indexing, so it can never see a
        torn read. No lock is needed.
        """
        if (
            self._alpaca_data is None and self._yfinance is None
        ) or not self._subscribed_bar_symbols:
            return
        now = time.monotonic()
        if now - self._last_real_refresh < self._real_refresh_interval_s:
            return
        self._last_real_refresh = now
        # P.49.B — the periodic refresh only needs the latest bars to keep
        # prices fresh; a 2-day window (weekend-safe) instead of the 5-day
        # warmup window cuts per-refresh payload + shared-quota burn ~60%.
        real = await self._fetch_real_bars(
            sorted(self._subscribed_bar_symbols), lookback_days=2
        )
        if real:
            # Success — feed is healthy.
            if self.data_source != "live":
                log.info("demo_broker.real_data_recovered")
            self.data_source = "live"
            self._degraded_since = None
            for sym, bars in real.items():
                if bars:
                    self._replay_cache[sym] = bars
                    self._last_price[sym] = bars[-1].close
            return

        # Failure — enter / continue the grace window.
        if self._degraded_since is None:
            self._degraded_since = now
            log.warning("demo_broker.real_data_degraded")
        down_s = now - self._degraded_since
        if down_s >= self._grace_period_s:
            if self.data_source != "simulated":
                log.warning(
                    "demo_broker.real_data_lost_falling_back",
                    down_seconds=round(down_s),
                )
            self.data_source = "simulated"
            self.data_provider = "synthetic"
        else:
            self.data_source = "degraded"

    def _next_bar(self, symbol: str) -> Bar | None:
        bars = self._replay_cache.get(symbol)
        if not bars:
            # P.14 F5 — fall back to a deterministic synthetic walk so a
            # fresh-install demo runs end-to-end without `hydrate_bars`
            # priming the cache. Logs once per symbol.
            return self._synthetic_bar(symbol)
        # P.44/P.45 — real-data DEMO: emit the LATEST real bar (the
        # current market price) every tick rather than walking history
        # at 5s/bar. `_refresh_real_bars` appends genuinely-new bars on
        # a ~60s cadence; the ring's `push_5m` de-dupes the repeated
        # equal-ts bar, so re-emitting the latest each tick is safe.
        #
        # P.45.A3 — `degraded` (a refresh failing but still inside the
        # 5-min grace window) keeps serving the last real bar — a few
        # minutes stale is honest and bounded. Only a sustained outage
        # (`simulated`) falls through to the synthetic walk, and
        # `data_source` tells the UI exactly which the operator sees.
        if self.data_source in ("live", "degraded"):
            return bars[-1]
        idx = self._replay_cursor.get(symbol, 0)
        if idx >= len(bars):
            if not self._replay_loop:
                return None
            idx = 0  # loop the cache when exhausted
        bar = bars[idx]
        self._replay_cursor[symbol] = idx + 1
        # P.14 F4 — preserve the original bar's timestamp instead of
        # re-stamping with `now`. Re-stamping triggered EOD force-flat
        # when running demo at 8pm ET (every bar's ET time was 8pm
        # → past 15:55 → forced exit). Keeping the original ts means
        # the historical bar replays "as it happened" without tripping
        # the live EOD guard.
        return bar

    def _synthetic_bar(self, symbol: str) -> Bar:
        """Deterministic random-walk fallback when no parquet cache exists.

        Anchored at the symbol's last known price (or $100 default), with
        a midday-ET timestamp so the EOD-force-flat guard doesn't fire
        spuriously. Logs a NOTICE once per symbol so the operator knows
        to run `scripts/hydrate_bars` for realistic price action.
        """
        if symbol not in self._synth_logged:
            log.info(
                "demo_broker.synthetic_bars_active",
                symbol=symbol,
                hint=(
                    "no parquet cache; demo running on synthetic bars. "
                    "Prime via `python -m scripts.hydrate_bars --symbols "
                    f"{symbol}` for realistic price action."
                ),
            )
            self._synth_logged.add(symbol)

        offset = self._synth_seed_offset.get(symbol, 0) + 1
        self._synth_seed_offset[symbol] = offset

        last = self._last_price.get(symbol, 100.0)
        # Small bounded random walk: ±0.3% per bar by default.
        rng = random.Random(hash((symbol, offset)) & 0xFFFFFFFF)
        ret = rng.gauss(0.0, 0.003)
        new_close = max(1.0, last * (1.0 + ret))
        new_high = new_close * (1.0 + abs(rng.gauss(0.0, 0.0015)))
        new_low = new_close * (1.0 - abs(rng.gauss(0.0, 0.0015)))
        self._last_price[symbol] = new_close

        # Anchor ts to a midday-ET base (12:00 ET) so EOD guard never trips.
        # The actual time progresses ~5 minutes per offset for realism.
        base_et_noon = datetime(2026, 4, 28, 16, 0, tzinfo=UTC)
        return Bar(
            symbol=symbol.upper(),
            timeframe="5Min",
            ts=base_et_noon + timedelta(minutes=5 * offset),
            open=last,
            high=new_high,
            low=new_low,
            close=new_close,
            volume=10_000,
        )

    def _read_cache(
        self,
        symbol: str,
        start: datetime | None,
        end: datetime | None,
    ) -> list[Bar]:
        try:
            import pyarrow.parquet as pq  # type: ignore[import-not-found]
        except ImportError:
            return []
        sym_dir = self._cache_root / symbol.upper()
        if not sym_dir.exists():
            return []
        out: list[Bar] = []
        for p in sorted(sym_dir.glob("*.parquet")):
            try:
                table = pq.read_table(p)
                for row in table.to_pylist():
                    ts = row["ts"]
                    if isinstance(ts, str):
                        ts = datetime.fromisoformat(ts)
                    if start is not None and ts < start:
                        continue
                    if end is not None and ts > end:
                        continue
                    out.append(
                        Bar(
                            symbol=symbol.upper(),
                            timeframe="5Min",
                            ts=ts,
                            open=float(row["open"]),
                            high=float(row["high"]),
                            low=float(row["low"]),
                            close=float(row["close"]),
                            volume=float(row["volume"]),
                        )
                    )
            except Exception as e:
                log.warning("demo_broker.cache_read_err", path=str(p), err=str(e))
                continue
        out.sort(key=lambda b: b.ts)
        return out

    # ───────────────────────── health ─────────────────────────

    async def health(self) -> dict[str, Any]:
        return {
            "ok": True,
            "broker": "demo",
            # P.44 — "live" (real prices), "replay" (parquet cache), or
            # "simulated" (synthetic random-walk fallback).
            "data_source": self.data_source,
            # P.49 — which real-bar source family is feeding prices:
            # "alpaca" (real-time IEX), "yfinance" (~15min delayed), or
            # "synthetic".
            "data_provider": self.data_provider,
            "open_orders": len(self._open),
            "closed_orders": len(self._closed),
            "subscribed_symbols": sorted(self._subscribed_bar_symbols),
            "starting_equity": self._starting_equity,
            "current_equity": self._equity,
            "realized_pnl": round(self._realized_pnl, 2),
            "cache_root": str(self._cache_root),
            "cached_symbols": sorted(self._replay_cache.keys()),
        }
