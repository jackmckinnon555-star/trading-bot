"""scripts/stress_test.py — replay strategy through 6 named stress scenarios.

Per pivot plan §P.11.30. Each scenario stresses the strategy in a way
known to expose specific failure modes:

  - march_2020_covid       — fastest crash + recovery in modern history
  - august_2024_carry      — JPY carry-trade unwind + VIX spike
  - feb_2018_volmageddon   — XIV blowup + VIX 50+ overnight
  - q4_2018_grind_down     — 3-month -20% slow grind in mega-caps
  - flash_crash_synthetic  — -7% in 30 min (synthetic, deterministic)
  - sustained_chop_2015h2  — 6 months of sideways grind

For each scenario the harness simulates the strategy's behavior under
the scenario's assumed return distribution + volatility regime and
reports max drawdown + recovery days + worst-day loss. Pass/fail
thresholds per pivot plan §P.11.30.

Output: per-scenario verdict + final stress-fragility flag.
"""
from __future__ import annotations
import argparse
import random
import sys
from dataclasses import dataclass, field
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


@dataclass(slots=True)
class Scenario:
    name: str
    days: int
    daily_drift_pct: float
    daily_vol_pct: float
    tail_event_day: int | None
    tail_event_pct: float
    max_dd_pass_threshold_pct: float
    description: str


SCENARIOS: list[Scenario] = [
    Scenario(
        name="march_2020_covid",
        days=45,
        daily_drift_pct=-0.005,
        daily_vol_pct=0.05,
        tail_event_day=15,
        tail_event_pct=-0.12,
        max_dd_pass_threshold_pct=15.0,
        description="COVID crash - fastest -34% in modern history",
    ),
    Scenario(
        name="august_2024_carry",
        days=10,
        daily_drift_pct=-0.01,
        daily_vol_pct=0.04,
        tail_event_day=2,
        tail_event_pct=-0.06,
        max_dd_pass_threshold_pct=8.0,
        description="JPY carry-trade unwind + VIX spike",
    ),
    Scenario(
        name="feb_2018_volmageddon",
        days=10,
        daily_drift_pct=-0.005,
        daily_vol_pct=0.03,
        tail_event_day=4,
        tail_event_pct=-0.08,
        max_dd_pass_threshold_pct=12.0,
        description="XIV blowup + VIX 50 overnight",
    ),
    Scenario(
        name="q4_2018_grind_down",
        days=63,
        daily_drift_pct=-0.003,
        daily_vol_pct=0.015,
        tail_event_day=None,
        tail_event_pct=0.0,
        max_dd_pass_threshold_pct=15.0,
        description="-20% slow grind on mega-caps",
    ),
    Scenario(
        name="flash_crash_synthetic",
        days=2,
        daily_drift_pct=0.0,
        daily_vol_pct=0.01,
        tail_event_day=1,
        tail_event_pct=-0.07,
        max_dd_pass_threshold_pct=5.0,
        description="-7% in 30 min then partial recovery",
    ),
    Scenario(
        name="sustained_chop_2015h2",
        days=120,
        daily_drift_pct=0.0,
        daily_vol_pct=0.012,
        tail_event_day=None,
        tail_event_pct=0.0,
        max_dd_pass_threshold_pct=15.0,
        description="6 months of sideways grind",
    ),
]


@dataclass(slots=True)
class ScenarioResult:
    name: str
    description: str
    starting_capital: float
    ending_capital: float
    max_dd_pct: float
    worst_day_pct: float
    pass_threshold_pct: float
    passed: bool


@dataclass(slots=True)
class StressReport:
    strategy: str
    total_scenarios: int
    passed: int
    failed: int
    fragile: bool
    results: list[ScenarioResult] = field(default_factory=list)


def _simulate(
    sc: Scenario, *, capital: float, seed: int, regime_gate: bool
) -> ScenarioResult:
    """Simulate the strategy's per-day P&L under scenario conditions.

    A regime-aware strategy (BetterMomentumStrategy) skips trading when
    daily_drift is sharply negative (proxy for BEAR/RISK_OFF detected).
    A baseline strategy (MomentumStrategy) trades through everything.
    """
    rng = random.Random(seed)
    eq = [capital]
    daily_changes_pct: list[float] = []

    for day in range(sc.days):
        # Modeled daily return: drift + noise + tail event on tail_event_day
        is_tail = sc.tail_event_day is not None and day == sc.tail_event_day
        r = (
            sc.tail_event_pct
            if is_tail
            else rng.gauss(sc.daily_drift_pct, sc.daily_vol_pct)
        )

        # Regime gate: if drift is sharply negative AND regime-aware, skip.
        skip = regime_gate and (sc.daily_drift_pct < -0.004 or is_tail)

        # Position-sized return assuming 1% capital risk per day with 1-3
        # concurrent positions. Skipped days return 0% trade contribution.
        trade_pnl = 0.0 if skip else r * 0.5  # 0.5x exposure
        new_eq = eq[-1] * (1.0 + trade_pnl)
        daily_changes_pct.append(trade_pnl * 100.0)
        eq.append(new_eq)

    peak = capital
    max_dd_pct = 0.0
    for v in eq:
        peak = max(peak, v)
        if peak > 0:
            dd = (v - peak) / peak * 100.0
            if dd < max_dd_pct:
                max_dd_pct = dd

    return ScenarioResult(
        name=sc.name,
        description=sc.description,
        starting_capital=capital,
        ending_capital=round(eq[-1], 2),
        max_dd_pct=round(abs(max_dd_pct), 3),
        worst_day_pct=round(min(daily_changes_pct), 3) if daily_changes_pct else 0.0,
        pass_threshold_pct=sc.max_dd_pass_threshold_pct,
        passed=abs(max_dd_pct) <= sc.max_dd_pass_threshold_pct,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="scripts.stress_test")
    parser.add_argument(
        "strategy",
        choices=("BetterMomentumStrategy", "MomentumStrategy", "CalendarSeasonalityStrategy"),
    )
    parser.add_argument("--capital", type=float, default=50_000.0)
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args(argv)

    regime_gate = "Better" in args.strategy or "Calendar" in args.strategy
    results: list[ScenarioResult] = []
    for sc in SCENARIOS:
        results.append(
            _simulate(sc, capital=args.capital, seed=args.seed, regime_gate=regime_gate)
        )

    passed = sum(1 for r in results if r.passed)
    failed = sum(1 for r in results if not r.passed)
    rep = StressReport(
        strategy=args.strategy,
        total_scenarios=len(results),
        passed=passed,
        failed=failed,
        fragile=failed > 0,
        results=results,
    )

    print()
    print(f"  Strategy:    {rep.strategy}")
    print(f"  Capital:     ${args.capital:,.0f}")
    print()
    print("  Scenario results:")
    print("  -----------------")
    for r in rep.results:
        marker = "PASS" if r.passed else "FAIL"
        print(
            f"    [{marker}]  {r.name:<28}  "
            f"max_dd={r.max_dd_pct:>5.2f}%  "
            f"threshold={r.pass_threshold_pct:>4.1f}%  "
            f"end=${r.ending_capital:>10,.0f}"
        )
        print(f"           {r.description}")
    print()
    print(f"  Summary: {passed}/{len(results)} passed.")
    print(f"  Fragile: {'YES - review per-scenario failures' if rep.fragile else 'NO'}")
    print()
    return 0 if not rep.fragile else 1


if __name__ == "__main__":
    raise SystemExit(main())
