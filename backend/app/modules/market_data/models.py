"""Pydantic models for market-data + execution objects shared across modules.

Keep these dataclass-light: they're hot-path on the trading tick loop, so we
favor simple typed structures over heavy Pydantic validation. Pydantic is
used at API boundaries; internal hot-path objects use `dataclass(slots=True)`.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Literal

Side = Literal["BUY", "SELL"]
TIF = Literal["day", "gtc"]


@dataclass(slots=True)
class Bar:
    """OHLCV bar from Alpaca (or yfinance fallback)."""
    symbol: str
    timeframe: str  # "5Min", "15Min", "1H", "1D"
    ts: datetime    # bar OPEN ts (UTC)
    open: float
    high: float
    low: float
    close: float
    volume: float
    vwap: float | None = None
    trade_count: int | None = None


@dataclass(slots=True)
class Quote:
    """Top-of-book quote from Alpaca."""
    symbol: str
    ts: datetime
    bid: float
    ask: float
    bid_size: int = 0
    ask_size: int = 0

    @property
    def mid(self) -> float:
        return (self.bid + self.ask) / 2.0

    @property
    def two_sided(self) -> bool:
        """P.71 — True only when BOTH sides of the book are populated
        (bid>0 AND ask>0), so `mid` is a real midpoint. A one-sided book
        (an after-hours / halted / illiquid name where Alpaca returns
        bid=0 or ask=0) makes `mid` HALF the true value — using that as an
        exit mark fabricates a ~50%-off realized pnl. Exit-price fallbacks
        (PaperExecutor.close + Reconciler) MUST gate on this, not just on
        `mid > 0` (which a one-sided book passes)."""
        return self.bid > 0 and self.ask > 0

    @property
    def spread_bps(self) -> float:
        if self.mid <= 0:
            return 0.0
        return ((self.ask - self.bid) / self.mid) * 10_000

    def is_fresh(self, max_age_s: float = 120.0) -> bool:
        """P.57 — True when this quote has a usable mid AND its timestamp
        is within `max_age_s` of now. Used to guard exit-price fallbacks
        (PaperExecutor.close + Reconciler) from recording a realized pnl
        off a stale after-hours / halted-name quote."""
        if self.mid <= 0:
            return False
        ts = self.ts
        if ts is None:
            return False
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=UTC)
        age = (datetime.now(UTC) - ts).total_seconds()
        return -max_age_s <= age <= max_age_s


@dataclass(slots=True)
class Account:
    """Snapshot of broker account state.

    P.91 — the trailing optional fields carry the account PROFILE a
    real-account operator needs to see (and the LIVE gates need to check):
    account number (only ever surfaced as last-4), status, the broker's
    own PDT day-trade counter, margin multiplier, shorting + options
    permissions. All default None so every existing double keeps working;
    `AlpacaClient.get_account()` fills them None-tolerantly.
    """
    equity: float
    cash: float
    buying_power: float
    portfolio_value: float
    daytrading_buying_power: float
    last_equity: float
    pattern_day_trader: bool
    trading_blocked: bool
    transfers_blocked: bool
    account_blocked: bool
    account_number: str | None = None
    status: str | None = None
    daytrade_count: int | None = None
    multiplier: float | None = None
    shorting_enabled: bool | None = None
    options_approved_level: int | None = None
    options_trading_level: int | None = None


@dataclass(slots=True, frozen=True)
class MarketClock:
    """P.90 C3 — a /v2/clock snapshot: holiday + early-close aware market
    state, consumed by the orchestrator's RTH gate + EOD flatten pass."""
    is_open: bool
    next_open: datetime | None
    next_close: datetime | None
    timestamp: datetime | None


@dataclass(slots=True)
class Position:
    symbol: str
    qty: int
    avg_entry_price: float
    market_value: float
    unrealized_pl: float
    unrealized_plpc: float
    current_price: float
    side: Side
    # P.101 review 19 — False when the broker returned no price / P&L for
    # this position (the SDK marks those fields Optional). unrealized_pl is
    # then a 0.0 placeholder that must not be read as a measured value, and
    # market_value falls back to the cost basis (qty × avg entry).
    pl_known: bool = True
    # P.101 review 20 — False when the broker returned neither a price nor a
    # market value. current_price then falls back to the average entry (a
    # placeholder, not a price) and market_value may be derived from a known
    # P&L; the LIVE margin gate refuses such a row rather than estimate.
    price_known: bool = True


@dataclass(slots=True)
class OrderRef:
    """Lightweight reference to an Alpaca order — enough to track lifecycle."""
    id: str
    client_order_id: str
    symbol: str
    side: Side
    qty: int
    status: str  # "new", "filled", "canceled", "rejected", ...
    submitted_at: datetime
    filled_at: datetime | None = None
    filled_avg_price: float | None = None
    legs: list[OrderRef] = field(default_factory=list)
    # P.80 — the order TYPE ("limit" / "stop" / "stop_limit" / "market" /
    # "trailing_stop"), normalized from alpaca-py's OrderType enum. Lets the
    # Reconciler label a filled bracket child leg TARGET (limit) vs STOP
    # (stop*) when recovering an exit the dead trade stream never delivered.
    order_type: str | None = None
    # P.90 C2 — the order's cumulative FILLED qty (vs `qty` = requested).
    # A partial entry corrects the book row to the broker-actual size.
    filled_qty: int | None = None


@dataclass(slots=True)
class BracketRequest:
    """A single-shot bracket order request.

    `stop_price` is the trigger; `stop_limit_price` is a 50bps offset (per
    plan §11.2 risk #2 — gap-fill protection). Setting it makes the SL leg
    a stop-LIMIT instead of stop-market.
    """
    symbol: str
    side: Side
    qty: int
    entry_type: Literal["market", "limit"]
    limit_price: float | None
    take_profit_price: float
    stop_price: float
    stop_limit_price: float | None
    tif: TIF = "day"
    client_order_id: str | None = None
    extended_hours: bool = False
    # P.73 — the strategy's max-hold horizon, plumbed into the baseline
    # shadow broker so its TIME_MAX_HOLD exit becomes reachable (was dead
    # code: the field never existed, so every virtual trade closed only on
    # stop/target — a coin flip that erased the holding logic of the
    # designed-to-exit-on-time monthly strategies). Ignored by the real
    # Alpaca path (bracket TIF handles day orders there).
    max_hold_seconds: int | None = None


@dataclass(slots=True)
class Fill:
    """One execution from the trade-update WS stream."""
    order_id: str
    client_order_id: str
    symbol: str
    side: Side
    qty: int
    price: float
    ts: datetime
    leg: Literal["entry", "take_profit", "stop_loss"] | None = None
    # P.73 — the baseline shadow broker's exact close reason
    # (STOP / TARGET / TIME_MAX_HOLD). `leg` is a constrained 3-value
    # taxonomy that can't express TIME_MAX_HOLD, so carry the true reason
    # here; the runner prefers it over the leg→reason fallback.
    reason: str | None = None
    # P.90 C2 — the order's CUMULATIVE filled qty at this event (broker
    # authoritative). `qty` above is the event's incremental fill; a
    # partial entry (300 of 1000 shares) used to leave the book row at
    # the INTENDED qty, overstating every downstream P&L number 3.3×.
    order_filled_qty: int | None = None
    # P.102 — the order's BLENDED average fill price at this event. `price`
    # is this execution's price; once the stream is live a multi-execution
    # entry would otherwise book its LAST execution as the entry price.
    order_filled_avg_price: float | None = None


def to_decimal(v: float | str | Decimal) -> Decimal:
    """Coerce to Decimal for prices that hit Alpaca (avoids float drift)."""
    if isinstance(v, Decimal):
        return v
    return Decimal(str(v))


# ─────────────────────────── Options (T1.E / pivot plan §P.13.5) ───────────────────────────
#
# Just enough typing to support `EarningsShortVolStrategy` (P.D) — defined-risk
# credit spreads sold ~24h before earnings. We do NOT model Greeks server-side;
# the strategy reads them off `OptionQuote` when present and otherwise relies
# on per-leg implied vol from Alpaca's snapshot.


OptionType = Literal["call", "put"]
OptionLegSide = Literal["BUY", "SELL"]


@dataclass(slots=True, frozen=True)
class OptionContract:
    """An OCC-symbol option contract.

    `occ_symbol` is the canonical 21-character OCC string (e.g.
    "AAPL  260619C00200000"). Alpaca returns + accepts these for
    multi-leg orders.
    """
    occ_symbol: str
    underlying: str               # "AAPL"
    expiration: datetime          # UTC midnight on expiry date
    strike: float
    right: OptionType
    multiplier: int = 100
    exchange: str | None = None


@dataclass(slots=True)
class OptionQuote:
    """Snapshot of a single option contract.

    Fields are best-effort: providers vary on which Greeks they ship.
    `iv` is decimal annualized (0.45 = 45%).
    """
    contract: OptionContract
    bid: float
    ask: float
    last: float | None
    bid_size: int = 0
    ask_size: int = 0
    iv: float | None = None
    delta: float | None = None
    gamma: float | None = None
    theta: float | None = None
    vega: float | None = None
    open_interest: int | None = None
    volume: int | None = None
    ts: datetime | None = None

    @property
    def mid(self) -> float:
        if self.bid <= 0 and self.ask <= 0:
            return self.last or 0.0
        if self.bid <= 0:
            return self.ask
        if self.ask <= 0:
            return self.bid
        return (self.bid + self.ask) / 2.0


@dataclass(slots=True, frozen=True)
class OptionLeg:
    """One leg of a multi-leg order. Multiple legs combine via Alpaca's
    `OrderClass.MLEG` to submit a single defined-risk spread."""
    contract: OptionContract
    side: OptionLegSide
    qty: int                      # contracts; underlying shares = qty * multiplier
    limit_price: float | None = None  # net debit/credit per spread leg


@dataclass(slots=True)
class OptionSpreadRequest:
    """A defined-risk multi-leg order request.

    For EarningsShortVolStrategy this represents:
      - a call spread (sell short call + buy long higher-strike call) OR
      - a put spread (sell short put + buy long lower-strike put) OR
      - an iron condor (both of the above).

    `net_credit` is positive when we're SELLING the spread (collecting
    premium up-front). Alpaca's MLEG order class accepts the legs as-is;
    the strategy is responsible for ordering legs short-first per Alpaca's
    leg-order convention.
    """
    legs: list[OptionLeg]
    net_credit: float             # > 0 for credit; < 0 for debit
    underlying: str
    tif: TIF = "day"
    client_order_id: str | None = None

    @property
    def n_legs(self) -> int:
        return len(self.legs)

    @property
    def n_contracts(self) -> int:
        if not self.legs:
            return 0
        return min(leg.qty for leg in self.legs)


def occ_symbol_for(
    underlying: str, expiration: datetime, strike: float, right: OptionType
) -> str:
    """Build a canonical OCC-21 symbol.

    Format: <ROOT 6><YYMMDD 6><C|P 1><STRIKE 8 (×1000, zero-padded)>.
    Examples:
      AAPL  260619C00200000   (AAPL Jun 19 2026 $200 call)
    """
    root = underlying.upper().ljust(6)
    yymmdd = expiration.strftime("%y%m%d")
    cp = "C" if right == "call" else "P"
    strike_int = round(strike * 1000)
    return f"{root}{yymmdd}{cp}{strike_int:08d}"


def parse_occ_symbol(
    occ_symbol: str,
) -> tuple[str, datetime, OptionType, float]:
    """P.55 — inverse of `occ_symbol_for`: (underlying, expiration,
    right, strike) from an OCC symbol.

    Accepts both the canonical padded-root form ("AAPL  260619C00200000")
    and the compact form Alpaca's chain endpoints return
    ("AAPL260619C00200000"). The tail is fixed-width — 6 date digits +
    C/P + 8 strike digits — so the root is whatever precedes it.

    Raises ValueError on anything that doesn't match; callers that
    tolerate junk symbols should catch it per-contract.
    """
    sym = (occ_symbol or "").rstrip()
    if len(sym) < 16:  # ≥1 root char + 15-char tail
        raise ValueError(f"OCC symbol too short: {occ_symbol!r}")
    tail = sym[-15:]
    date_part, cp, strike_part = tail[:6], tail[6], tail[7:]
    if cp not in ("C", "P"):
        raise ValueError(f"bad right char in OCC symbol: {occ_symbol!r}")
    if not (date_part.isdigit() and strike_part.isdigit()):
        raise ValueError(f"malformed OCC symbol: {occ_symbol!r}")
    root = sym[:-15].strip().upper()
    if not root:
        raise ValueError(f"missing root in OCC symbol: {occ_symbol!r}")
    expiration = datetime.strptime(date_part, "%y%m%d").replace(tzinfo=UTC)
    right: OptionType = "call" if cp == "C" else "put"
    strike = int(strike_part) / 1000.0
    return root, expiration, right, strike
