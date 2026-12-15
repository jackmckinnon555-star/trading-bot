"""LiveCeilings — terminal-level hard caps for live mode.

P.91 (Batch 3) — the caps are EQUITY-RELATIVE and operator-editable:

  - max position value:  ``max_position_pct`` × equity      (default 5%)
  - max daily $-risk:    ``max_daily_risk_pct`` × equity    (default 1%)
  - max concurrent:      ``max_concurrent_positions``       (default 3;
                          seeded from ``settings.max_concurrent_positions_live``)
  - max trades/day:      ``max_trades_per_day``             (default 10)
  - max qty per trade:   ``max_qty_per_trade``              (default 1,000 sh)
  - optional ABSOLUTE caps (``max_position_value_abs`` /
    ``max_daily_dollar_risk_abs``): when set, the binding cap is the
    MIN of the pct-derived dollar cap and the absolute one — an operator
    with a large account can still pin a hard dollar ceiling.
  - ``allow_shorts`` (default False → LIVE is long-only; the orchestrator
    vetoes SELL entries and the registry disables shorting-dependent
    strategies) and ``pdt_rule_active`` (default True; seeded from
    ``settings.pdt_rule_active`` — the sub-$25k margin-account PDT
    headroom check on intraday plans).

The pre-P.91 config was ABSOLUTE dollars ($5k / $500 / 3 / 10) tuned for
a ~$100k paper account; on a real sub-$25k margin account a fixed $5k
position is 20%+ of equity — the wrong shape entirely.

These are NOT optimizable. They sit downstream of every other check so a
runaway optimizer / corrupted weight bag cannot bypass them. The
persisted operator config lives in ``engine_state["live_limits"]``
(``to_dict`` / ``from_dict``) and is edited through
``PUT /api/risk/live-limits`` (``apply`` — validated + audited).
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from typing import Any

# Operator-editable bounds (PUT /api/risk/live-limits refuses outside these).
POSITION_PCT_MAX = 0.25      # a single position may never be > 25% of equity
DAILY_RISK_PCT_MAX = 0.05    # never risk > 5% of equity per day
CONCURRENT_MIN, CONCURRENT_MAX = 1, 10
TRADES_PER_DAY_MIN, TRADES_PER_DAY_MAX = 1, 50
QTY_PER_TRADE_MIN, QTY_PER_TRADE_MAX = 1, 100_000


@dataclass(slots=True)
class LiveCeilingConfig:
    # equity-relative caps
    max_position_pct: float = 0.05
    max_daily_risk_pct: float = 0.01
    max_concurrent_positions: int = 3
    max_trades_per_day: int = 10
    max_qty_per_trade: int = 1_000
    # P.100 C5 — BACKSTOP for the LIVE ramp. The ramp's week cap now binds
    # inside the sizer as a ceiling, but a ceiling in one component is not
    # a control: this refuses at the broker boundary any single order whose
    # stop-distance risk exceeds `max_risk_pct_per_trade` of equity,
    # whatever produced it. Never allowed to exceed the DAILY budget — a
    # per-trade cap above it would be decorative.
    max_risk_pct_per_trade: float = 0.01
    # optional absolute dollar caps (None = pct-only)
    max_position_value_abs: float | None = None
    max_daily_dollar_risk_abs: float | None = None
    # posture flags
    allow_shorts: bool = False
    pdt_rule_active: bool = True

    # ───────────────────────── derived $ caps ─────────────────────────

    def max_position_value(self, equity: float) -> float:
        """The binding per-position dollar cap at ``equity``."""
        pct_cap = max(0.0, float(equity)) * float(self.max_position_pct)
        if self.max_position_value_abs is not None:
            return min(pct_cap, float(self.max_position_value_abs))
        return pct_cap

    def effective_max_risk_pct_per_trade(self) -> float:
        """P.100 C5 — the per-trade risk cap, never above the daily one."""
        return min(
            max(0.0, float(self.max_risk_pct_per_trade)),
            max(0.0, float(self.max_daily_risk_pct)),
        )

    def max_dollar_risk_per_trade(self, equity: float) -> float:
        """The per-ORDER dollar risk cap — never above the DAILY budget,
        including when an absolute daily cap binds below the percentage."""
        return min(
            max(0.0, float(equity)) * self.effective_max_risk_pct_per_trade(),
            self.max_daily_dollar_risk(equity),
        )

    def max_daily_dollar_risk(self, equity: float) -> float:
        """The binding daily dollar-risk cap at ``equity``."""
        pct_cap = max(0.0, float(equity)) * float(self.max_daily_risk_pct)
        if self.max_daily_dollar_risk_abs is not None:
            return min(pct_cap, float(self.max_daily_dollar_risk_abs))
        return pct_cap

    def dollars_at(self, equity: float) -> dict[str, float]:
        """Operator-facing view: what the caps mean in dollars right now."""
        return {
            "equity": float(equity),
            "max_position_value": round(self.max_position_value(equity), 2),
            "max_daily_dollar_risk": round(self.max_daily_dollar_risk(equity), 2),
            "max_dollar_risk_per_trade": round(
                self.max_dollar_risk_per_trade(equity), 2
            ),
        }

    # ───────────────────────── validation ─────────────────────────

    def validate(self) -> list[str]:
        """Bounds check. Returns a list of human-readable problems (empty
        = valid). Never raises."""
        errs: list[str] = []
        if not (0.0 < float(self.max_position_pct) <= POSITION_PCT_MAX):
            errs.append(
                f"max_position_pct must be in (0, {POSITION_PCT_MAX}] "
                f"(got {self.max_position_pct})"
            )
        if not (0.0 < float(self.max_daily_risk_pct) <= DAILY_RISK_PCT_MAX):
            errs.append(
                f"max_daily_risk_pct must be in (0, {DAILY_RISK_PCT_MAX}] "
                f"(got {self.max_daily_risk_pct})"
            )
        if not (CONCURRENT_MIN <= int(self.max_concurrent_positions) <= CONCURRENT_MAX):
            errs.append(
                f"max_concurrent_positions must be {CONCURRENT_MIN}..{CONCURRENT_MAX} "
                f"(got {self.max_concurrent_positions})"
            )
        if not (TRADES_PER_DAY_MIN <= int(self.max_trades_per_day) <= TRADES_PER_DAY_MAX):
            errs.append(
                f"max_trades_per_day must be {TRADES_PER_DAY_MIN}..{TRADES_PER_DAY_MAX} "
                f"(got {self.max_trades_per_day})"
            )
        if not (QTY_PER_TRADE_MIN <= int(self.max_qty_per_trade) <= QTY_PER_TRADE_MAX):
            errs.append(
                f"max_qty_per_trade must be {QTY_PER_TRADE_MIN}..{QTY_PER_TRADE_MAX} "
                f"(got {self.max_qty_per_trade})"
            )
        if not (0.0 < float(self.max_risk_pct_per_trade) <= DAILY_RISK_PCT_MAX):
            errs.append(
                f"max_risk_pct_per_trade must be in (0, {DAILY_RISK_PCT_MAX}] "
                f"(got {self.max_risk_pct_per_trade})"
            )
        if self.max_position_value_abs is not None and float(self.max_position_value_abs) <= 0:
            errs.append("max_position_value_abs must be > 0 or null")
        if (
            self.max_daily_dollar_risk_abs is not None
            and float(self.max_daily_dollar_risk_abs) <= 0
        ):
            errs.append("max_daily_dollar_risk_abs must be > 0 or null")
        return errs

    # ───────────────────────── persistence ─────────────────────────

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(
        cls, raw: dict | None, *, defaults: LiveCeilingConfig | None = None
    ) -> LiveCeilingConfig:
        """Tolerant restore from ``engine_state["live_limits"]``: unknown
        keys ignored, malformed values fall back to ``defaults`` (or the
        class defaults), and an out-of-bounds persisted config is
        REJECTED as a whole (defaults win) so a corrupted row can never
        loosen a real-money cap. Never raises."""
        base = defaults if defaults is not None else cls()
        if not isinstance(raw, dict) or not raw:
            return replace(base)
        cfg = replace(base)
        # P.100 review C11 — the per-trade backstop is restored with the rest;
        # it used to be dropped here, so any persisted value reverted to the
        # default on every boot.
        for name in (
            "max_position_pct", "max_daily_risk_pct", "max_risk_pct_per_trade",
        ):
            if name in raw:
                try:
                    setattr(cfg, name, float(raw[name]))
                except (TypeError, ValueError):
                    pass
        for name in (
            "max_concurrent_positions", "max_trades_per_day", "max_qty_per_trade",
        ):
            if name in raw:
                try:
                    setattr(cfg, name, int(raw[name]))
                except (TypeError, ValueError):
                    pass
        for name in ("max_position_value_abs", "max_daily_dollar_risk_abs"):
            if name in raw:
                v = raw[name]
                if v is None:
                    setattr(cfg, name, None)
                else:
                    try:
                        setattr(cfg, name, float(v))
                    except (TypeError, ValueError):
                        pass
        for name in ("allow_shorts", "pdt_rule_active"):
            if name in raw and isinstance(raw[name], bool):
                setattr(cfg, name, raw[name])
        if cfg.validate():
            # A persisted config that violates the hard bounds is not
            # trusted (fail toward the SAFER defaults).
            return replace(base)
        return cfg

    def apply(self, updates: dict[str, Any]) -> LiveCeilingConfig:
        """Return a NEW config with ``updates`` applied and validated
        (raises ValueError with every problem listed). Unknown keys raise
        too — the operator API must not silently drop a typo."""
        allowed = set(asdict(self).keys())
        unknown = [k for k in updates if k not in allowed]
        if unknown:
            raise ValueError(f"unknown live-limit field(s): {', '.join(sorted(unknown))}")
        merged = {**asdict(self), **updates}
        try:
            cand = LiveCeilingConfig(
                max_position_pct=float(merged["max_position_pct"]),
                max_daily_risk_pct=float(merged["max_daily_risk_pct"]),
                max_concurrent_positions=int(merged["max_concurrent_positions"]),
                max_trades_per_day=int(merged["max_trades_per_day"]),
                max_qty_per_trade=int(merged["max_qty_per_trade"]),
                # P.100 review C11 — carried through; `apply()` rebuilt the
                # config without it, so every PUT of ANY limit silently reset
                # the per-trade backstop to its default.
                max_risk_pct_per_trade=float(merged["max_risk_pct_per_trade"]),
                max_position_value_abs=(
                    None if merged["max_position_value_abs"] is None
                    else float(merged["max_position_value_abs"])
                ),
                max_daily_dollar_risk_abs=(
                    None if merged["max_daily_dollar_risk_abs"] is None
                    else float(merged["max_daily_dollar_risk_abs"])
                ),
                allow_shorts=bool(merged["allow_shorts"]),
                pdt_rule_active=bool(merged["pdt_rule_active"]),
            )
        except (TypeError, ValueError) as e:
            raise ValueError(f"invalid live-limit value: {e}") from e
        errs = cand.validate()
        if errs:
            raise ValueError("; ".join(errs))
        return cand

    @classmethod
    def defaults_from_settings(cls, settings: Any) -> LiveCeilingConfig:
        """P.91 — ``settings.max_concurrent_positions_live`` +
        ``settings.pdt_rule_active`` seed the persisted config's DEFAULTS
        (they used to be dead config: zero readers on the submit path)."""
        cfg = cls()
        try:
            n = int(getattr(settings, "max_concurrent_positions_live", cfg.max_concurrent_positions))
            if CONCURRENT_MIN <= n <= CONCURRENT_MAX:
                cfg.max_concurrent_positions = n
        except (TypeError, ValueError):
            pass
        pdt = getattr(settings, "pdt_rule_active", None)
        if isinstance(pdt, bool):
            cfg.pdt_rule_active = pdt
        return cfg


@dataclass(slots=True)
class CeilingCheckResult:
    allowed: bool
    failed: list[str]


def check_live_ceilings(
    *,
    config: LiveCeilingConfig,
    equity: float,
    proposed_position_value: float,
    proposed_qty: int,
    current_open_positions: int,
    cumulative_dollar_risk_today: float,
    proposed_dollar_risk: float,
    trades_today: int,
) -> CeilingCheckResult:
    """P.91 — the dollar caps are computed FROM ``equity`` (min with the
    absolute caps when set). ``equity <= 0`` fails every dollar cap by
    construction (a $0 cap), which is the safe reading."""
    failed: list[str] = []

    max_pos = config.max_position_value(equity)
    max_risk = config.max_daily_dollar_risk(equity)

    if proposed_position_value > max_pos:
        failed.append(
            f"position_value(${proposed_position_value:,.0f}>${max_pos:,.0f}"
            f"={config.max_position_pct:.1%}xEq)"
        )
    if proposed_qty > config.max_qty_per_trade:
        failed.append(f"qty({proposed_qty}>{config.max_qty_per_trade})")
    if current_open_positions >= config.max_concurrent_positions:
        failed.append(
            f"concurrent({current_open_positions}>={config.max_concurrent_positions})"
        )
    if cumulative_dollar_risk_today + proposed_dollar_risk > max_risk:
        failed.append(
            f"daily_dollar_risk(${cumulative_dollar_risk_today + proposed_dollar_risk:,.0f}"
            f">${max_risk:,.0f}={config.max_daily_risk_pct:.1%}xEq)"
        )
    # P.100 C5 — per-ORDER risk backstop (see `max_risk_pct_per_trade`).
    max_trade_risk = config.max_dollar_risk_per_trade(equity)
    if proposed_dollar_risk > max_trade_risk:
        failed.append(
            f"risk_pct_per_trade(${proposed_dollar_risk:,.0f}>"
            f"${max_trade_risk:,.0f}="
            f"{config.effective_max_risk_pct_per_trade():.2%}xEq)"
        )
    if trades_today >= config.max_trades_per_day:
        failed.append(f"trades_today({trades_today}>={config.max_trades_per_day})")

    return CeilingCheckResult(allowed=not failed, failed=failed)
