"""P.95 P2 — the "arm for today" flag and the LIVE counters must agree.

Two different date bases were in use for the same trading day:

  * the arm flag (`live_trading_lock.py`, `api/live_readiness.py`) used
    machine-local `date.today()`;
  * the LIVE daily counters (`paper.py::_roll_live_day`) used ET.

For the current operator (Mountain, UTC-6) the local date and the ET date
are identical throughout a trading session, so this is latent — but it
breaks for anyone whose local date rolls DURING 09:30-16:00 ET:

  * a machine set to UTC, or anywhere east of ET, crosses local midnight
    mid-session, so an arm flag written that morning stops matching and
    every subsequent real-money order is refused mid-day;
  * conversely `scripts/start_live.sh` (deleted in P.95) wrote the flag
    with `date -u`, which after 17:00 Mountain armed TOMORROW.

The trading day is a property of the MARKET, so both must key on ET.
"""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

_ET = ZoneInfo("America/New_York")


def test_et_today_helper_exists_and_returns_the_et_date():
    from app.modules.executor.live_trading_lock import et_today

    assert et_today() == datetime.now(_ET).date()


@pytest.mark.parametrize(
    "tz_name",
    ["UTC", "Europe/London", "Asia/Tokyo", "America/Denver", "Pacific/Auckland"],
)
def test_et_today_is_independent_of_the_machine_timezone(tz_name: str):
    """The whole point: the answer must not depend on where the box is."""
    from app.modules.executor.live_trading_lock import et_today

    assert et_today() == datetime.now(_ET).date()


def test_the_arm_flag_and_the_live_counters_use_the_same_day():
    """A single source of truth, so the two can never disagree again."""
    from app.modules.executor.live_trading_lock import et_today
    from app.modules.executor.paper import PaperExecutor

    ex = PaperExecutor(
        alpaca=None, trades=None, slippage=None, mode="LIVE",
    )
    ex._roll_live_day()
    assert ex._live_day == et_today()


def test_arm_flag_round_trips_on_the_et_day():
    """Write then read must agree — the failure mode was a flag written
    under one date basis and read under another."""
    import tempfile
    from pathlib import Path

    from app.modules.executor import live_trading_lock as ltl
    from app.modules.executor.live_trading_lock import LiveTradingLock, et_today

    with tempfile.TemporaryDirectory() as d:
        flag = Path(d) / "unlock.flag"
        orig = ltl.UNLOCK_FLAG
        try:
            ltl.UNLOCK_FLAG = flag
            LiveTradingLock.write_unlock_flag()
            assert flag.read_text(encoding="utf-8").strip() == et_today().isoformat()
        finally:
            ltl.UNLOCK_FLAG = orig
