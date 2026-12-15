"""P.101 C8 — the one mapping between runtime strategy ids and the backtest
CLI's class names.

Before this module the CLI (`scripts/backtest.py`) and the dashboard's
backtest API (`app/api/backtest.py`) each kept their own table. The CLI's
covered every strategy; the API's covered only the seven oldest, so the
Strategy Lab could not find or run a backtest for any strategy added since
P.60 — the result files existed on disk but the lookup never matched them.

Runtime ids are the `strat:` tag live trades carry. The `_BT` ids are
backtest-only research candidates: deliberately distinct so a research run
can never join to a live strategy's track record.
"""
from __future__ import annotations

CLI_TO_RUNTIME_ID: dict[str, str] = {
    "BetterMomentumStrategy": "MOMENTUM_V2",
    "CalendarSeasonalityStrategy": "CALENDAR_SEASONALITY",
    "MomentumStrategy": "MOMENTUM_BASELINE",
    "LlmEventStrategy": "LLM_EVENT",
    "EarningsShortVolStrategy": "EARNINGS_SHORT_VOL",
    "PairsStatArbStrategy": "PAIRS_STAT_ARB",
    "OvernightDriftStrategy": "OVERNIGHT_DRIFT",
    "ETFRotationStrategy": "ETF_ROTATION",
    "RSI2ReversionStrategy": "RSI2_REVERSION",
    "DonchianSwingStrategy": "DONCHIAN_SWING",
    "CrossAssetDualMomStrategy": "CROSS_ASSET_DUAL_MOM",
    "LowVolFactorStrategy": "LOW_VOL_FACTOR",
    "IBSReversionStrategy": "IBS_REVERSION",
    "FiftyTwoWeekHighStrategy": "FIFTY_TWO_WEEK_HIGH",
    "TurnOfMonthStrategy": "TURN_OF_MONTH",
    # P.82.C — distinct from the live FIFTY_TWO_WEEK_HIGH id on purpose.
    "FiftyTwoWeekHighXSStrategy": "FIFTY_TWO_WEEK_HIGH_XS",
    # P.95 / P.97 — backtest-only research candidates.
    "WeeklyIndexReversionStrategy": "WEEKLY_INDEX_REVERSION_BT",
    "QualityLargeCapTiltStrategy": "QUALITY_LARGECAP_TILT_BT",
    "SectorPairRelValueStrategy": "SECTOR_PAIR_RELVALUE_BT",
    "VolManagedSpyStrategy": "VOL_MANAGED_SPY_BT",
    "TsmomEtfStrategy": "TSMOM_ETF_BT",
}

# Older dashboard ids that still arrive from saved links / tests.
_LEGACY_RUNTIME_ALIASES: dict[str, str] = {
    "BETTER_MOMENTUM": "BetterMomentumStrategy",
}

RUNTIME_ID_TO_CLI: dict[str, str] = {
    **{rid: cli for cli, rid in CLI_TO_RUNTIME_ID.items()},
    **_LEGACY_RUNTIME_ALIASES,
}


def runtime_id_for(cli_name: str) -> str:
    """CLI class name → runtime id; an unknown name maps to itself."""
    return CLI_TO_RUNTIME_ID.get(cli_name, cli_name)


def cli_name_for(strategy_id: str) -> str | None:
    """Runtime id (any case) → CLI class name, or None when unknown."""
    return RUNTIME_ID_TO_CLI.get((strategy_id or "").strip().upper())
