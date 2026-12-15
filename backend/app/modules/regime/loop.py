"""P.98 F — regime detector loop (MEASURE-ONLY).

Before this loop existed `RegimeDetector.classify()` and
`RegimeHistory.note()` had zero callers: `ctx.regime` was always None and
every registered regime gate was inert. This module PRODUCES readings
only — it never gates a trade. Enforcement stays behind
`settings.regime_enforce_gates`, which the orchestrator consumes; this
loop does not read that flag at all.

Inputs per cycle (all read FRESH from `app.state`, so a soft_restart
that rebuilds `market_data` / `yfinance` is picked up on the next tick):

  vix         — `YFinanceClient.vix()`; module-cached for 15 minutes
                because yfinance is rate-limited and the loop ticks every
                5 minutes inside RTH.
  spy_pct     — SPY last close vs EMA(50) of daily closes, from
                `market_data.daily_bars_cached("SPY", 60)`.
  breadth_pct — share of the 11 SPDR sector ETFs with a positive 5-day
                return; dispersion = population stdev of those returns
                (the 11 sectors ARE the population, not a sample). The
                sectors ride `registry.daily_cache_symbols` (the daily-cache
                BACKFILL universe, never the websocket set). A sector
                missing from the cache is skipped; fewer than 6 resolved
                sectors -> breadth/dispersion = None. There is NO
                VIX+SPY-only fallback: without breadth the detector returns
                RISK_OFF when VIX > 30 and UNKNOWN otherwise; spy_pct is
                recorded but cannot move the label. BULL / BEAR / CHOPPY
                need breadth.

Freshness (P.98 review2 K2): every reading — a repeat of the same label
included — keeps the label current in `RegimeHistory`; a skipped cycle
does not. After `history.STALE_AFTER_CYCLES` unmeasured cycles `current`
is None (the pre-P.98 "no label" state), measured against the cadence in
force at READ time (review 3: a 09:29 reading no longer stays current for
90 minutes of the session). Note the VIX input is cached for 15 minutes,
so in an outage readings keep coming for up to 15 minutes before the
window starts counting down. "Fresh" means the loop measured; it does not
check how old the cached daily bars are (measure-only, documented). With
the detector disabled each cycle clears the in-memory label, and boot
restores nothing.

Cadence: 300 s inside RTH, 1800 s outside (weekday 09:30-16:00 ET
wall-clock; holiday-naive on purpose — this is a polling interval, not a
trading gate), but an off-hours sleep never runs past the next 09:30 ET
open (`next_sleep_s`). Heartbeat name "regime_loop", bumped with the
interval the loop is about to sleep so the health alive-window follows the
cadence.

Never raises: any data failure logs a warning and the cycle yields None
(no reading, no history row). "CRASH" is never emitted — the detector's
label set is BULL / BEAR / CHOPPY / RISK_OFF / BACKTEST / UNKNOWN and this
module passes exactly the detector's `RegimeInputs` fields.
"""
from __future__ import annotations

import asyncio
import math
import statistics
import time
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from datetime import time as dtime
from zoneinfo import ZoneInfo

import structlog

from app.modules.regime.detector import RegimeDetector, RegimeInputs, RegimeReading

log = structlog.get_logger("regime.loop")

# The 11 GICS sector SPDRs. Breadth resolves only for symbols present in
# the per-symbol DAILY cache (backfill universe; never the websocket set).
SPDR_SECTORS: tuple[str, ...] = (
    "XLB", "XLC", "XLE", "XLF", "XLI", "XLK", "XLP", "XLRE", "XLU", "XLV", "XLY",
)

HEARTBEAT_NAME = "regime_loop"
INTERVAL_RTH_S = 300
INTERVAL_OFF_HOURS_S = 1800
# P.98 review 3 — an off-hours sleep is cut so the loop wakes this many
# seconds after 09:30 ET instead of sleeping through the open.
OPEN_WAKE_SLACK_S = 5
BOOT_SETTLE_S = 20
VIX_CACHE_TTL_S = 15 * 60
MIN_SECTORS_FOR_BREADTH = 6
SPY_EMA_SPAN = 50
SPY_LOOKBACK_BARS = 60
SECTOR_RETURN_DAYS = 5

ET = ZoneInfo("America/New_York")
RTH_OPEN = dtime(9, 30)
RTH_CLOSE = dtime(16, 0)

# (vix, monotonic_ts). Module-level on purpose: it survives a soft_restart
# that swaps `app.state.yfinance` and never writes anything onto state.
_vix_cache: tuple[float, float] | None = None


def reset_vix_cache() -> None:
    """Test hook / explicit invalidation of the module VIX cache."""
    global _vix_cache
    _vix_cache = None


# ────────────────────────── clock / cadence ──────────────────────────


def _now_et() -> datetime:
    return datetime.now(UTC).astimezone(ET)


def is_rth(now_et: datetime | None = None) -> bool:
    """Weekday 09:30-16:00 ET wall-clock check. Local on purpose: the
    orchestrator's `_is_rth` is an instance method bound to its broker
    clock, and importing the orchestrator module into this leaf would
    pull the whole strategy graph in. A holiday tick is just one wasted
    5-minute poll — cadence is not a trading gate."""
    now_et = now_et if now_et is not None else _now_et()
    if now_et.weekday() >= 5:
        return False
    return RTH_OPEN <= now_et.time() <= RTH_CLOSE


def cadence_s(now_et: datetime | None = None) -> int:
    """Seconds until the next reading: 300 inside RTH, 1800 outside."""
    return INTERVAL_RTH_S if is_rth(now_et) else INTERVAL_OFF_HOURS_S


def seconds_until_rth_open(now_et: datetime | None = None) -> float | None:
    """Seconds until the next weekday 09:30 ET, or None inside RTH.

    Measured in UTC so a daylight-time change between now and the open is
    counted correctly."""
    now_et = now_et if now_et is not None else _now_et()
    if is_rth(now_et):
        return None
    target = now_et.replace(
        hour=RTH_OPEN.hour, minute=RTH_OPEN.minute, second=0, microsecond=0
    )
    if now_et.weekday() >= 5 or now_et.time() >= RTH_OPEN:
        target += timedelta(days=1)
    while target.weekday() >= 5:
        target += timedelta(days=1)
    return max(0.0, (target.astimezone(UTC) - now_et.astimezone(UTC)).total_seconds())


def next_sleep_s(now_et: datetime | None = None) -> int:
    """How long the loop sleeps after a cycle: the cadence, but never past
    the RTH open.

    P.98 review 3 — an off-hours cycle at 09:10 ET used to sleep the full
    1800 s and take its first session reading at ~09:40, leaving the opening
    range measured by a pre-open reading. It now wakes a few seconds after
    09:30."""
    now_et = now_et if now_et is not None else _now_et()
    interval = cadence_s(now_et)
    until_open = seconds_until_rth_open(now_et)
    if until_open is not None and until_open + OPEN_WAKE_SLACK_S < interval:
        return max(1, int(math.ceil(until_open)) + OPEN_WAKE_SLACK_S)
    return interval


# ────────────────────────── input helpers ──────────────────────────


def _closes(bars) -> list[float]:
    """Finite, positive closes from daily bars that may be `Bar` objects
    (Alpaca) or plain dicts (yfinance rows) — the same dual shape
    `MarketData._bar_ts_close` tolerates."""
    out: list[float] = []
    for bar in bars or ():
        c = bar.get("close") if isinstance(bar, dict) else getattr(bar, "close", None)
        try:
            f = float(c)
        except (TypeError, ValueError):
            continue
        if math.isfinite(f) and f > 0.0:
            out.append(f)
    return out


def ema(values: list[float], span: int) -> float | None:
    """EMA(span) seeded with the SMA of the first `span` values (the
    TA-lib convention). Needs at least `span` values, else None."""
    if span <= 0 or len(values) < span:
        return None
    alpha = 2.0 / (span + 1.0)
    e = sum(values[:span]) / span
    for v in values[span:]:
        e = alpha * v + (1.0 - alpha) * e
    return e


def _spy_pct_vs_ema(market_data) -> float | None:
    """SPY last close vs EMA(50) as a raw fraction (0.012 = +1.2%)."""
    bars = market_data.daily_bars_cached("SPY", SPY_LOOKBACK_BARS)
    closes = _closes(bars)
    e = ema(closes, SPY_EMA_SPAN)
    if e is None or e <= 0.0:
        return None
    return closes[-1] / e - 1.0


def _sector_5d_returns(market_data) -> dict[str, float]:
    """5-day close-to-close return per SPDR sector; a symbol absent from
    the daily cache (or with too few bars) is skipped, never invented."""
    out: dict[str, float] = {}
    need = SECTOR_RETURN_DAYS + 1
    for sym in SPDR_SECTORS:
        try:
            bars = market_data.daily_bars_cached(sym, need)
        except Exception as e:  # a broken cache getter skips the sector
            log.debug("regime_loop.sector_bars_err", sym=sym, err=str(e))
            continue
        closes = _closes(bars)
        if len(closes) < need:
            continue
        base = closes[-need]
        if base <= 0.0:
            continue
        out[sym] = closes[-1] / base - 1.0
    return out


def _breadth_and_dispersion(
    returns: dict[str, float],
) -> tuple[float | None, float | None]:
    if len(returns) < MIN_SECTORS_FOR_BREADTH:
        return None, None
    vals = list(returns.values())
    breadth = sum(1 for r in vals if r > 0.0) / len(vals)
    dispersion = statistics.pstdev(vals)
    return breadth, dispersion


async def _vix_cached(yfinance) -> float | None:
    """`YFinanceClient.vix()` behind a 15-minute module cache. Only a
    finite positive value is cached; a miss returns None (the caller
    treats that as a data failure and skips the cycle)."""
    global _vix_cache
    now = time.monotonic()
    if _vix_cache is not None and (now - _vix_cache[1]) < VIX_CACHE_TTL_S:
        return _vix_cache[0]
    if yfinance is None:
        return None
    v = await yfinance.vix()
    if v is None:
        return None
    f = float(v)
    if not math.isfinite(f) or f <= 0.0:
        return None
    _vix_cache = (f, now)
    return f


# ────────────────────────── one reading ──────────────────────────


# P.101 review 19 — why the last run_regime_once took no reading (None when
# it took one, or the detector is off). The loop reports it on its heartbeat:
# every failure here returns None rather than raising, so the heartbeat read
# healthy for days while no reading was taken.
last_skip_reason: str | None = None


async def run_regime_once(state) -> RegimeReading | None:
    """Produce ONE regime reading and hand it to `state.regime_history`.

    Reads `settings`, `market_data`, `yfinance` and `regime_history` fresh
    from `state` on every call (soft_restart-safe). Returns the reading,
    or None when the detector is disabled or any input is unavailable.
    Never raises.
    """
    global last_skip_reason
    last_skip_reason = None
    settings = getattr(state, "settings", None)
    if not bool(getattr(settings, "regime_detector_enabled", True)):
        # P.98 review2 [K2] — detector OFF must reproduce the pre-P.98 state
        # (no label). Before this, a label restored at boot or noted before
        # the flag flipped stayed "current" forever with nothing to replace
        # it. In-memory only: no DB write, no I/O.
        history = getattr(state, "regime_history", None)
        clear = getattr(history, "clear_current", None)
        if callable(clear):
            with suppress(Exception):
                clear()
        return None

    history = getattr(state, "regime_history", None)
    market_data = getattr(state, "market_data", None)
    yfinance = getattr(state, "yfinance", None)
    if history is None or market_data is None:
        log.warning(
            "regime_loop.not_wired",
            has_history=history is not None,
            has_market_data=market_data is not None,
        )
        last_skip_reason = "not_wired"
        return None

    try:
        vix = await _vix_cached(yfinance)
        if vix is None:
            # A VIX outage must not flip RISK_OFF -> BULL on its own; skip
            # the cycle and let the next one retry.
            log.warning("regime_loop.vix_unavailable")
            last_skip_reason = "vix_unavailable"
            return None

        spy_pct = _spy_pct_vs_ema(market_data)
        if spy_pct is None:
            log.warning("regime_loop.spy_unavailable", need_bars=SPY_EMA_SPAN)
            last_skip_reason = "spy_unavailable"
            return None

        sector_returns = _sector_5d_returns(market_data)
        breadth, dispersion = _breadth_and_dispersion(sector_returns)
        if breadth is None:
            log.warning(
                "regime_loop.breadth_unavailable",
                resolved=len(sector_returns),
                need=MIN_SECTORS_FOR_BREADTH,
            )

        inputs = RegimeInputs(
            vix=vix,
            spy_pct=spy_pct,
            breadth_pct=breadth,
            dispersion=dispersion,
        )
        reading = RegimeDetector().classify(inputs)
        transitioned = await history.note(reading)
        log.debug(
            "regime_loop.reading",
            regime=reading.regime,
            score=reading.score,
            transitioned=transitioned,
            vix=vix,
            spy_pct=spy_pct,
            breadth_pct=breadth,
            dispersion=dispersion,
            sectors_resolved=len(sector_returns),
        )
        return reading
    except Exception as e:
        log.warning("regime_loop.run_err", err=f"{type(e).__name__}: {e}")
        last_skip_reason = f"run_err: {type(e).__name__}: {e}"[:200]
        return None


# ────────────────────────── lifespan task ──────────────────────────


async def regime_loop(app) -> None:
    """Supervised lifespan task — modelled on `_drawdown_throttle_loop`.

    ~20 s boot settle, then one reading per cadence tick. The heartbeat
    is bumped with the interval about to be slept so `/api/health/tasks`
    keeps reading alive across the RTH <-> off-hours cadence switch.
    """
    try:
        await asyncio.sleep(BOOT_SETTLE_S)
    except asyncio.CancelledError:
        return
    while True:
        state = app.state
        last_error: str | None = None
        try:
            await run_regime_once(state)
            # P.101 review 19 — a cycle that took no reading says why.
            last_error = last_skip_reason
        except Exception as e:
            log.exception("regime_loop.cycle_err")
            last_error = f"{type(e).__name__}: {e}"[:200]
        interval = next_sleep_s()
        heartbeat_repo = getattr(state, "heartbeat_repo", None)
        if heartbeat_repo is not None:
            with suppress(Exception):
                await heartbeat_repo.bump(
                    HEARTBEAT_NAME,
                    expected_interval_s=interval,
                    last_error=last_error,
                )
        try:
            await asyncio.sleep(interval)
        except asyncio.CancelledError:
            return


def last_vix() -> dict[str, float] | None:
    """P.101 H — the most recent VIX the regime loop read, and its age in
    seconds. Read-only; None before the first successful read."""
    if _vix_cache is None:
        return None
    return {"value": round(_vix_cache[0], 2), "age_s": round(time.monotonic() - _vix_cache[1], 1)}
