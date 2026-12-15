"""Risk configuration constants — IntradayAtmConfig + per-tier guardrails.

Pulled from the LinkedIn screenshots + plan §3.

`IntradayAtmConfig` is the optimizer-mutable triple (atr_stop_mult,
atr_target_mult, hold_mult). Defaults match the LinkedIn screenshot's
"INTRADAY ATM CONFIG: 2.00x / 4.00x / 2.0".
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

PriceTier = Literal["CHEAP", "MID", "EXPENSIVE"]


@dataclass(slots=True, frozen=True)
class IntradayAtmConfig:
    atr_stop_mult: float = 2.0
    atr_target_mult: float = 4.0
    hold_mult: float = 2.0
    min_score: float = 1.5

    def with_(
        self,
        *,
        atr_stop_mult: float | None = None,
        atr_target_mult: float | None = None,
        hold_mult: float | None = None,
        min_score: float | None = None,
    ) -> IntradayAtmConfig:
        return IntradayAtmConfig(
            atr_stop_mult=atr_stop_mult if atr_stop_mult is not None else self.atr_stop_mult,
            atr_target_mult=atr_target_mult if atr_target_mult is not None else self.atr_target_mult,
            hold_mult=hold_mult if hold_mult is not None else self.hold_mult,
            min_score=min_score if min_score is not None else self.min_score,
        )


@dataclass(slots=True, frozen=True)
class TierGuardrail:
    """Per-tier hard guardrails — see plan Step 23."""
    tier: PriceTier
    stop_pct: float        # e.g. -0.025 = -2.5%
    target_pct: float      # e.g. +0.04 = +4%
    max_hold_seconds: int


GUARDRAILS: dict[PriceTier, TierGuardrail] = {
    "CHEAP":     TierGuardrail("CHEAP",     -0.025, 0.040, 45 * 60),
    "MID":       TierGuardrail("MID",       -0.025, 0.030, 60 * 60),
    "EXPENSIVE": TierGuardrail("EXPENSIVE", -0.010, 0.035, 70 * 60),
}


def classify_price_tier(price: float) -> PriceTier:
    """LinkedIn-post tier breakpoints: $25, $100."""
    if price < 25.0:
        return "CHEAP"
    if price < 100.0:
        return "MID"
    return "EXPENSIVE"


# 10-gate constants — referenced by entry_gates.py (Step 23).
COOLDOWN_SECONDS = 5 * 60
MAX_CONCURRENT_POSITIONS = 5    # paper; live uses live_ceilings.py
MAX_PER_SECTOR = 3
CORRELATION_CAP = 0.85
DAILY_LOSS_PCT = 0.05
MAX_SPREAD_BPS = 8.0
EARNINGS_WINDOW_HOURS = 24

# P.90 A3 — PAPER position ceilings. PAPER previously had NO notional
# caps (live_ceilings is LIVE-only) and single positions reached 103% of
# equity. Scoped to the install's OWN book (shared paper account).
PAPER_MAX_POSITION_VALUE_PCT = 0.10   # one position ≤ 10% of equity
PAPER_MAX_EXPOSURE_RATIO = 1.00       # own total notional ≤ 1× equity

# P.98 review 3 — the orchestrator sizes its notional caps (P.98 A1) on the
# TICK-START equity cache, while the executor ceilings re-read the broker
# account at submit. A plan trimmed to within one share of the cap was
# rejected when equity dipped by a few dollars in between ($85,000 → $84,990
# made a $8,500 order fail `cap:8499`). The sizer therefore prices both caps
# on equity × (1 − this margin): a capped order lands at 9.9% of equity
# instead of 10%. Conservative by construction — it only ever shrinks an
# order; the executor ceilings are unchanged and remain the backstop for a
# larger move.
NOTIONAL_CAP_EQUITY_MARGIN = 0.01

# P.90 — platform-wide ceiling on ANY position's holding horizon.
# 7 calendar days ≈ 5 trading days across a weekend (operator decision,
# Aug 13 2026: "restore multi-day, capped at ~5 trading days"). A
# strategy may design a longer horizon (CROSS_ASSET_DUAL_MOM's 35-day
# rotation) but the platform deliberately truncates it here — bounding
# how long any single position can ride.
MAX_HOLD_CAP_SECONDS = 7 * 86400

# P.98 C — the operator's Sep 9 2026 decision: honor a MULTI_DAY strategy's
# REGISTERED hold up to 35 calendar days when `honor_registered_holds_multi_day`
# is ON (default ON). The reasons for the flat 7-day cap (day-TIF legs, no
# restart-proof sweep) were addressed by P.90 A1 (GTC legs), P.89/P.97 (the DB
# max-hold sweep + restart-proof records). INTRADAY / EVENT_DRIVEN plans and
# the toggle-OFF case keep MAX_HOLD_CAP_SECONDS. Rows persisted under the old
# cap keep their value (no retroactive extension).
MAX_HOLD_CAP_MULTI_DAY_SECONDS = 35 * 86400


# P.98 C (review) — the operator-settable risk postures and the ONE function
# that copies a persisted choice onto Settings. Settings is the source every
# engine is BUILT from (registry.build_orchestrator's sizing_flags, the
# baseline runner + broker constructors, every soft_restart rebuild), so the
# persisted choice must land there BEFORE anything is constructed — not
# after, and not only inside an optional subsystem.
RISK_FLAG_KEYS: tuple[str, ...] = ("honor_registered_holds_multi_day",)


def risk_flags_onto_settings(settings, flags) -> bool:
    """Copy the operator's persisted risk flags onto ``settings``.

    Returns True when at least one key was applied. Never raises: a missing
    settings object or a malformed stored value leaves the shipped default.
    """
    if settings is None or not isinstance(flags, dict):
        return False
    applied = False
    for key in RISK_FLAG_KEYS:
        if key not in flags:
            continue
        try:
            setattr(settings, key, bool(flags[key]))
            applied = True
        except Exception:  # noqa: BLE001
            continue
    return applied


def hold_cap_seconds(timeframe: str | None, *, honor_multi_day: bool) -> int:
    """The platform hold ceiling that applies to a plan of `timeframe`."""
    tf = str(timeframe or "INTRADAY").upper()
    if honor_multi_day and tf == "MULTI_DAY":
        return MAX_HOLD_CAP_MULTI_DAY_SECONDS
    return MAX_HOLD_CAP_SECONDS


@dataclass(slots=True, frozen=True)
class HoldResolution:
    """P.98 C — how a registered hold became the applied hold (audit-ready).

    `source` is one of `registered` (the design horizon fit under the cap),
    `platform_cap_multi_day` (the 35-day cap bound), `platform_cap_intraday`
    (the 7-day cap bound — INTRADAY/EVENT_DRIVEN, or the toggle is OFF) or
    `tier_default` (no registered hold; the sizer's price-tier default
    applies). `truncated` is True only when the cap SHORTENED the design.
    """
    registered_seconds: int | None
    applied_seconds: int | None
    cap_seconds: int
    source: str
    truncated: bool


def resolve_hold_cap(
    registered_seconds: int | None,
    timeframe: str | None,
    *,
    honor_multi_day: bool,
) -> HoldResolution:
    cap = hold_cap_seconds(timeframe, honor_multi_day=honor_multi_day)
    tf = str(timeframe or "INTRADAY").upper()
    cap_source = (
        "platform_cap_multi_day"
        if (honor_multi_day and tf == "MULTI_DAY")
        else "platform_cap_intraday"
    )
    try:
        reg = int(registered_seconds) if registered_seconds else 0
    except (TypeError, ValueError):
        reg = 0
    if reg <= 0:
        return HoldResolution(None, None, cap, "tier_default", False)
    if reg > cap:
        return HoldResolution(reg, cap, cap, cap_source, True)
    return HoldResolution(reg, reg, cap, "registered", False)


# P.98 C — where a strategy DECLARES its holding horizon. Concrete
# strategies express it on their config dataclass under one of these names
# (seconds / days / hours / minutes); a couple set it on the instance
# itself (MOMENTUM). Order matters: the seconds form wins, and
# `max_hold_days` is read before `hold_days` so a strategy that carries a
# `min_hold_days` alongside it (PAIRS_STAT_ARB) still reports its MAX.
# (Moved here from api/strategies.py in P.98 review round 3 so the
# orchestrator's max-hold exit audit reads it without importing the API
# layer; api/strategies.py re-exports both names.)
_HOLD_ATTR_SECONDS: tuple[tuple[str, int], ...] = (
    ("max_hold_seconds", 1),
    ("max_hold_days", 86_400),
    ("hold_days", 86_400),
    ("max_hold_hours", 3_600),
    ("hold_minutes", 60),
)


def registered_hold_seconds(strategy: object) -> int | None:
    """P.98 C — the strategy's DESIGNED holding horizon, in seconds.

    Read off the REGISTERED instance (its config dataclass first, then the
    instance itself) — the only honest source, since a strategy stamps the
    horizon onto each proposal's bracket at emit time. Returns None when it
    isn't discoverable without running the strategy; the caller then emits
    null rather than a guessed number.
    """
    for holder in (getattr(strategy, "config", None), strategy):
        if holder is None:
            continue
        for attr, mult in _HOLD_ATTR_SECONDS:
            v = getattr(holder, attr, None)
            if v is None or isinstance(v, bool):
                continue
            try:
                n = float(v)
            except (TypeError, ValueError):
                continue
            if n > 0:
                return int(round(n * mult))
    return None


def hold_truncation(
    applied_seconds: int | None,
    registered_seconds: int | None,
    timeframe: str | None,
    *,
    honor_multi_day: bool,
) -> tuple[str | None, bool | None]:
    """P.98 review round 3 — `(hold_cap_source, hold_truncated)` for a
    position whose applied hold is known, judged against its design.

    ONE rule for every surface that reports a row's truncation (the trade
    API rows and the max-hold exit audit):

      * unknown design or unknown applied hold -> (None, None), never a guess;
      * applied == design -> ("registered", False);
      * applied > design -> (None, False) (the design moved since entry);
      * applied < design AND equal to a platform ceiling that is shorter than
        the design -> (that ceiling's source, True). The live ceiling is
        checked first, then the one the OTHER toggle state applies: rows
        opened under the pre-P.98 flat 7-day cap, or before the operator
        flipped the toggle, were cut by that ceiling;
      * applied < design AND equal to no ceiling -> (None, False): the
        strategy chose a shorter hold for that signal (PAIRS sizes its hold
        to the pair's half-life), so the platform did not truncate it.

    Residual (documented): a per-signal strategy that happens to pick exactly
    a ceiling value reads as truncated.
    """
    try:
        applied = int(applied_seconds) if applied_seconds else 0
        registered = int(registered_seconds) if registered_seconds else 0
    except (TypeError, ValueError):
        return (None, None)
    if applied <= 0 or registered <= 0:
        return (None, None)
    if applied == registered:
        return ("registered", False)
    if applied > registered:
        return (None, False)
    for honor in (bool(honor_multi_day), not bool(honor_multi_day)):
        res = resolve_hold_cap(registered, timeframe, honor_multi_day=honor)
        if res.truncated and applied == res.cap_seconds:
            return (res.source, True)
    return (None, False)
