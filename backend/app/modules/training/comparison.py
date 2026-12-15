"""Bot-only vs Bot+Override win-rate comparison.

The training panel shows two win rates:
  - Bot Only        — trades with NO HUMAN_SELL / TARGET_ADJUST / STOP_ADJUST overrides
  - With Override   — trades that had at least one override

Used by the right-rail TRAINING tab on PaperTradingPage.
"""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from app.db.models import OverrideModel, TradeModel


@dataclass(slots=True)
class ComparisonResult:
    bot_only_n: int
    bot_only_wins: int
    bot_only_win_rate: float
    overridden_n: int
    overridden_wins: int
    overridden_win_rate: float


def compute_comparison(
    trades: Iterable[TradeModel],
    overrides: Iterable[OverrideModel],
) -> ComparisonResult:
    overridden_ids = {o.trade_id for o in overrides if o.trade_id is not None}

    bot_only_n = bot_only_wins = 0
    over_n = over_wins = 0

    for t in trades:
        if t.status != "CLOSED" or t.pnl is None:
            continue
        is_win = t.pnl > 0
        if t.id in overridden_ids:
            over_n += 1
            if is_win:
                over_wins += 1
        else:
            bot_only_n += 1
            if is_win:
                bot_only_wins += 1

    return ComparisonResult(
        bot_only_n=bot_only_n,
        bot_only_wins=bot_only_wins,
        bot_only_win_rate=(bot_only_wins / bot_only_n) if bot_only_n > 0 else 0.0,
        overridden_n=over_n,
        overridden_wins=over_wins,
        overridden_win_rate=(over_wins / over_n) if over_n > 0 else 0.0,
    )
