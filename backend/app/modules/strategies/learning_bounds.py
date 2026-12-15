"""Learning bounds — single source of truth for what auto-applies.

Per pivot plan §P.26.6, the bot has four learning tiers (per-trade IC
weights, daily within-band param tuning, weekly lifecycle automation,
periodic Claude meta-critique). The hardest design constraint is that
"auto-fix as it goes" must NOT become "the bot drifted into trading
5% per trade because it learned to."

This module is the single authoritative source of:

  * Hard ceilings (per-trade risk, daily loss cap, etc.) — never
    auto-changed even by Tier 4.
  * Per-tier max-change-per-cycle bounds — how much each tier can
    move a value in a single application.
  * The bands per tunable parameter — Tier 2 stays inside ±BAND_PCT;
    anything outside escalates to Tier 4 (HITL).

Every tier (param_tuner.py, lifecycle_manager.py, self_refine_analyzer.py,
adaptive/learner.py) imports from here. Tests assert that no tier ever
writes a value outside its declared bound.
"""
from __future__ import annotations

from dataclasses import dataclass

# ─────────────────────────── hard ceilings ───────────────────────────


@dataclass(slots=True, frozen=True)
class HardCeilings:
    """Values learning can NEVER auto-change. Operator-only.

    Codifies §P.26.6 "Cannot (HITL or hardcoded)" matrix.
    """

    max_per_trade_risk_pct_live: float = 0.01  # 1.0%
    max_per_trade_risk_pct_paper: float = 0.01
    max_concurrent_positions_live: int = 3
    max_concurrent_positions_paper: int = 5
    daily_loss_breaker_pct_floor: float = 0.05  # tier 1 of 5 — operator-only
    kill_flag_overridable: bool = False


HARD = HardCeilings()


# ─────────────────────────── per-tier bounds ───────────────────────────


@dataclass(slots=True, frozen=True)
class TierBounds:
    """Per-cycle change limits. A tuner that proposes more than the
    bound for its tier is rejected at write-time."""

    name: str
    max_factor_weight_change_pct: float  # of current weight
    max_param_change_pct: float          # of default value
    max_sleeve_change_pct: float         # of current sleeve %
    can_disable_strategy: bool
    can_enable_strategy: bool
    can_promote_to_live: bool


TIER_1 = TierBounds(
    name="TIER_1_FACTOR_WEIGHTS",
    max_factor_weight_change_pct=0.05,  # 5% per close
    max_param_change_pct=0.0,           # tier 1 doesn't touch strategy params
    max_sleeve_change_pct=0.0,
    can_disable_strategy=False,
    can_enable_strategy=False,
    can_promote_to_live=False,
)

TIER_2 = TierBounds(
    name="TIER_2_PARAM_TUNING",
    max_factor_weight_change_pct=0.0,   # tier 2 doesn't touch factor weights
    max_param_change_pct=0.20,          # ±20% of default
    max_sleeve_change_pct=0.0,
    can_disable_strategy=False,
    can_enable_strategy=False,
    can_promote_to_live=False,
)

TIER_3 = TierBounds(
    name="TIER_3_LIFECYCLE",
    max_factor_weight_change_pct=0.0,
    max_param_change_pct=0.0,           # tier 3 doesn't touch params
    max_sleeve_change_pct=0.50,         # halve a sleeve in one move
    can_disable_strategy=True,
    can_enable_strategy=False,          # re-enable always operator-manual
    can_promote_to_live=False,          # PAPER → LIVE always operator-manual
)

TIER_4 = TierBounds(
    name="TIER_4_META_LLM",
    # Tier 4 doesn't directly write — it only proposes via HITL.
    # The bounds below describe the BIGGEST change a Tier-4 proposal
    # is allowed to suggest. Anything bigger needs operator manual edit.
    max_factor_weight_change_pct=0.30,
    max_param_change_pct=1.00,          # up to 100% (i.e. doubling)
    max_sleeve_change_pct=1.00,
    can_disable_strategy=True,
    can_enable_strategy=True,
    can_promote_to_live=False,          # never; promotion stays manual
)


def bounds_for_tier(tier: str) -> TierBounds:
    """Lookup helper — `tier in {"TIER_1", "TIER_2", "TIER_3", "TIER_4"}`."""
    t = tier.upper()
    if t in ("TIER_1", "TIER_1_FACTOR_WEIGHTS", "1"):
        return TIER_1
    if t in ("TIER_2", "TIER_2_PARAM_TUNING", "2"):
        return TIER_2
    if t in ("TIER_3", "TIER_3_LIFECYCLE", "3"):
        return TIER_3
    if t in ("TIER_4", "TIER_4_META_LLM", "4"):
        return TIER_4
    raise ValueError(f"unknown tier: {tier!r}")


# ─────────────────────────── tunable parameter registry ───────────────────────────


@dataclass(slots=True, frozen=True)
class ParamSpec:
    """A single auto-tunable strategy parameter.

    Fields:
      strategy_id     scope of this tunable
      name            attribute name on the strategy class
      default         the in-code default (also the centre of the band)
      band_pct        Tier 2 may write [default*(1-band), default*(1+band)]
      min_value       absolute floor (Tier 4 may not propose below)
      max_value       absolute ceiling
      desc            human-readable description for the LearningCard
    """

    strategy_id: str
    name: str
    default: float
    band_pct: float
    min_value: float
    max_value: float
    desc: str


# Curated registry of what Tier 2 / Tier 4 may touch. Keep this
# conservative — every entry is something whose default we have
# defended above (see P.11.40 BetterMomentumStrategy defaults table).
#
# Expanded P.27.B-Exec from 5 to 12 entries by adding
# CALENDAR_SEASONALITY + EARNINGS_SHORT_VOL + PAIRS_STAT_ARB params.
TUNABLE_PARAMS: tuple[ParamSpec, ...] = (
    # ── MOMENTUM_V2 ───────────────────────────────────────────────
    ParamSpec(
        strategy_id="MOMENTUM_V2",
        name="min_score",
        default=1.5,
        band_pct=0.20,
        min_value=1.0,
        max_value=3.0,
        desc="z-score threshold for entry",
    ),
    ParamSpec(
        strategy_id="MOMENTUM_V2",
        name="max_spread_bps",
        # P.50.A — 8.0 → 10.0 in lockstep with the dataclass default in
        # better_momentum.py (this is the Tier-2 band centre AND the
        # walk-forward revert target; drifting from the in-code default
        # would make a revert "restore" the wrong value).
        default=10.0,
        band_pct=0.20,
        min_value=4.0,
        max_value=15.0,
        desc="median 5-min spread cap",
    ),
    ParamSpec(
        strategy_id="MOMENTUM_V2",
        name="atr_stop_mult",
        default=2.0,
        band_pct=0.20,
        min_value=1.0,
        max_value=4.0,
        desc="ATR multiplier for stop-loss",
    ),
    ParamSpec(
        strategy_id="MOMENTUM_V2",
        name="atr_target_mult",
        default=4.0,
        band_pct=0.20,
        min_value=2.0,
        max_value=8.0,
        desc="ATR multiplier for take-profit",
    ),
    # ── CALENDAR_SEASONALITY ──────────────────────────────────────
    ParamSpec(
        strategy_id="CALENDAR_SEASONALITY",
        name="min_score",
        default=0.8,
        band_pct=0.20,
        min_value=0.4,
        max_value=2.0,
        desc="composite score floor for calendar entries",
    ),
    ParamSpec(
        strategy_id="CALENDAR_SEASONALITY",
        name="atr_stop_mult",
        default=2.0,
        band_pct=0.20,
        min_value=1.0,
        max_value=4.0,
        desc="ATR multiplier for FOMC drift stop-loss",
    ),
    ParamSpec(
        strategy_id="CALENDAR_SEASONALITY",
        name="max_spread_bps",
        default=8.0,
        band_pct=0.20,
        min_value=4.0,
        max_value=15.0,
        desc="spread cap for calendar window entries",
    ),
    # ── EARNINGS_SHORT_VOL ────────────────────────────────────────
    ParamSpec(
        strategy_id="EARNINGS_SHORT_VOL",
        name="credit_to_width_ratio_min",
        default=0.20,
        band_pct=0.20,
        min_value=0.10,
        max_value=0.40,
        desc="minimum credit/width for the credit spread",
    ),
    ParamSpec(
        strategy_id="EARNINGS_SHORT_VOL",
        name="iv_rank_floor",
        default=60.0,
        band_pct=0.20,
        min_value=30.0,
        max_value=90.0,
        desc="minimum IV-rank for entry (0-100)",
    ),
    ParamSpec(
        strategy_id="EARNINGS_SHORT_VOL",
        name="cooldown_per_name_days",
        default=90.0,
        band_pct=0.20,
        min_value=30.0,
        max_value=180.0,
        desc="cooldown between trades on the same underlying (days)",
    ),
    # ── PAIRS_STAT_ARB ────────────────────────────────────────────
    ParamSpec(
        strategy_id="PAIRS_STAT_ARB",
        name="zscore_entry",
        default=2.0,
        band_pct=0.20,
        min_value=1.5,
        max_value=3.0,
        desc="|z-score| threshold for opening a pair",
    ),
    ParamSpec(
        strategy_id="PAIRS_STAT_ARB",
        name="max_hold_days",
        default=10.0,
        band_pct=0.20,
        min_value=5.0,
        max_value=20.0,
        desc="force-close timeout when half-life stretches",
    ),
)


# ── P.55 — DEMO/PAPER entry-gate relaxation ─────────────────────────
# The operator's stated goal for DEMO/PAPER is COMPARISON DATA: every
# strategy should trade often enough to rank them within days, not
# months. These values loosen the entry gates in DEMO/PAPER only —
# applied as explicit constructor overrides in registry._build_suite.
# LIVE always uses the in-code dataclass defaults (strict).
#
# Tier-2 auto-tuning + the walk-forward revert SKIP these (strategy,
# param) pairs when the runtime mode != LIVE: a tuner write or revert
# lands in engine_state and would silently overwrite the relaxed value
# with a LIVE-band one mid-session. ParamSpec defaults stay at the
# LIVE values (the P.50 lockstep invariant, P.55 form — pinned by
# test_registry_relaxation.py).
RELAXED_PARAMS: dict[tuple[str, str], float] = {
    # P.84 — the MOMENTUM_V2 entry was removed with its retirement from
    # the live suite (the lockstep test pins this table against the
    # LIVE-registered roster, so entries for unregistered ids must go).
    ("CALENDAR_SEASONALITY", "min_score"): 0.6,
    ("SMALL_CAP_RUNNER", "min_rvol"): 2.0,
    ("SMALL_CAP_RUNNER", "min_gap_pct"): 0.03,
    ("EARNINGS_SHORT_VOL", "iv_rank_floor"): 30.0,
    ("EARNINGS_SHORT_VOL", "credit_to_width_ratio_min"): 0.10,
    ("EARNINGS_SHORT_VOL", "cooldown_per_name_days"): 30.0,
    ("PAIRS_STAT_ARB", "zscore_entry"): 1.75,
}


def relaxed_value(
    strategy_id: str, name: str, default: float, mode: str
) -> float:
    """The constructor value for `strategy_id.name` in `mode`:
    the relaxed override in DEMO/PAPER, the in-code default in LIVE
    (and any unknown mode — strict is the safe direction)."""
    if (mode or "").upper() in ("DEMO", "PAPER"):
        return RELAXED_PARAMS.get((strategy_id, name), default)
    return default


def lookup_param(strategy_id: str, name: str) -> ParamSpec | None:
    for p in TUNABLE_PARAMS:
        if p.strategy_id == strategy_id and p.name == name:
            return p
    return None


def tier2_band(spec: ParamSpec) -> tuple[float, float]:
    """Inclusive range (lo, hi) Tier 2 may write to for this param.

    Always intersected with the absolute (min_value, max_value) so a
    too-wide band on a small default still respects the floor/ceiling.
    """
    lo = max(spec.min_value, spec.default * (1.0 - spec.band_pct))
    hi = min(spec.max_value, spec.default * (1.0 + spec.band_pct))
    return (lo, hi)


def in_tier2_band(spec: ParamSpec, value: float) -> bool:
    lo, hi = tier2_band(spec)
    return lo <= value <= hi


def clamp_to_tier2(spec: ParamSpec, value: float) -> float:
    """Clamp a proposed value to the Tier 2 band. The tuner uses this
    to guarantee no out-of-band write reaches engine_state."""
    lo, hi = tier2_band(spec)
    return max(lo, min(hi, value))


# ─────────────────────────── safety asserts ───────────────────────────


def assert_tier_can_write(
    tier: TierBounds,
    *,
    spec: ParamSpec | None = None,
    proposed: float | None = None,
    sleeve_change_pct: float | None = None,
    is_disable: bool = False,
    is_enable: bool = False,
    is_live_promotion: bool = False,
) -> None:
    """Raise ValueError if `tier` is not allowed to make `proposed`
    change. Called at write-time inside every tier so violations fail
    loudly rather than silently corrupting state.
    """
    if is_live_promotion and not tier.can_promote_to_live:
        raise ValueError(
            f"{tier.name} cannot promote to LIVE (operator manual only)"
        )
    if is_disable and not tier.can_disable_strategy:
        raise ValueError(f"{tier.name} cannot disable strategies")
    if is_enable and not tier.can_enable_strategy:
        raise ValueError(f"{tier.name} cannot enable strategies")
    if sleeve_change_pct is not None:
        if abs(sleeve_change_pct) > tier.max_sleeve_change_pct + 1e-9:
            raise ValueError(
                f"{tier.name} sleeve change {sleeve_change_pct:.3f} "
                f"exceeds max {tier.max_sleeve_change_pct:.3f}"
            )
    if spec is not None and proposed is not None:
        if proposed < spec.min_value or proposed > spec.max_value:
            raise ValueError(
                f"{spec.strategy_id}.{spec.name}={proposed} outside "
                f"absolute bounds [{spec.min_value}, {spec.max_value}]"
            )
        if tier.max_param_change_pct == 0.0:
            raise ValueError(
                f"{tier.name} cannot change strategy params (tier "
                f"reserved for non-param actions)"
            )
        # Per-tier "max change vs default" check.
        max_delta = abs(spec.default) * tier.max_param_change_pct
        if abs(proposed - spec.default) > max_delta + 1e-9:
            raise ValueError(
                f"{tier.name} change |{proposed} - {spec.default}| > "
                f"max_delta {max_delta:.4f} for {spec.strategy_id}.{spec.name}"
            )
