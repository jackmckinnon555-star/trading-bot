"""P.98 review2 group E — the hold horizon, reported honestly everywhere.

  * C14 — a trade row's `hold_truncated` uses the ONE shared rule
    (`risk.config.hold_truncation`): only a PLATFORM ceiling shorter than the
    design counts as truncation. A hold the strategy chose itself (PAIRS sizes
    its hold to the pair's half-life) is not the platform's doing.
  * C12 — the report's designed/applied hold columns follow the hold toggle IN
    FORCE, not a Settings() default frozen at first use.
  * C11 — the report renders the designed/applied pair.
  * K1 — a validation-book order records the ceiling it was placed under and a
    restore clamps against THAT, so flipping the toggle never re-cuts an
    already-open position.
"""
from __future__ import annotations

import ast
import json
from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.api.strategies import honor_multi_day_from
from app.api.trades import _HoldDesigns
from app.modules.market_data.baseline_broker import BaselineBroker
from app.modules.market_data.models import BracketRequest
from app.modules.reports import report_file_writer as rfw
from app.modules.reports.deep_sections import (
    _hold_design_columns,
    build_deep_sections,
    build_turnover_cost_rows,
)
from app.modules.risk.config import (
    MAX_HOLD_CAP_MULTI_DAY_SECONDS,
    MAX_HOLD_CAP_SECONDS,
)

DAY = 86_400
BACKEND = Path(__file__).resolve().parents[2]


def _strategy(sid: str, *, timeframe: str = "MULTI_DAY", **cfg):
    return SimpleNamespace(
        id=sid,
        timeframe=timeframe,
        config=SimpleNamespace(**cfg) if cfg else None,
    )


QUALITY = _strategy("QUALITY_LARGECAP_TILT", hold_days=30)
PAIRS = _strategy("PAIRS_STAT_ARB", max_hold_days=10, min_hold_days=2)
LONG = _strategy("LONG_DESIGN", hold_days=40)
ORB = _strategy("ORB_BREAKOUT", timeframe="INTRADAY", max_hold_seconds=4 * 3600)


def _orch(strategies, *, honor: bool = True):
    return SimpleNamespace(
        tenant_id="default",
        paused=False,
        running=True,
        slots={s.id: SimpleNamespace(strategy=s) for s in strategies},
        sizing_flags={"honor_registered_holds_multi_day": bool(honor)},
    )


def _designs(strategies, *, honor: bool = True) -> _HoldDesigns:
    state = SimpleNamespace(orchestrator=_orch(strategies, honor=honor), settings=None)
    return _HoldDesigns(SimpleNamespace(app=SimpleNamespace(state=state)))


def _truncated(designs: _HoldDesigns, sid: str, applied: int):
    return designs.truncated(max_hold_seconds=applied, signal_tags=[f"strat:{sid}"])


# ═════════════════════ C14 — trade rows, one shared rule ═════════════════════


def test_pairs_half_life_hold_is_not_blamed_on_the_platform():
    # 4 d is below PAIRS' 10-day design but matches no platform ceiling: the
    # strategy chose it. `applied < design` alone used to call this truncated.
    assert _truncated(_designs([PAIRS]), "PAIRS_STAT_ARB", 4 * DAY) is False


def test_a_hold_the_strategy_chose_below_a_long_design_is_not_truncated():
    assert _truncated(_designs([QUALITY]), "QUALITY_LARGECAP_TILT", 20 * DAY) is False


def test_intraday_hold_below_the_design_matches_no_ceiling():
    assert _truncated(_designs([ORB]), "ORB_BREAKOUT", 2 * 3600) is False


def test_hold_at_or_above_the_design_is_not_truncated():
    d = _designs([PAIRS, QUALITY])
    assert _truncated(d, "PAIRS_STAT_ARB", 10 * DAY) is False
    assert _truncated(d, "QUALITY_LARGECAP_TILT", 45 * DAY) is False


def test_the_live_ceiling_below_the_design_is_truncation():
    # Toggle OFF: the flat 7-day cap cuts QUALITY's 30-day design.
    assert _truncated(_designs([QUALITY], honor=False), "QUALITY_LARGECAP_TILT", 7 * DAY) is True
    # Toggle ON: the 35-day MULTI_DAY ceiling cuts a 40-day design.
    assert _truncated(_designs([LONG], honor=True), "LONG_DESIGN", 35 * DAY) is True


def test_the_other_toggle_states_ceiling_is_truncation_too():
    # A row opened under the pre-P.98 flat 7-day cap (or before the operator
    # turned the toggle on) was cut by that ceiling.
    assert _truncated(_designs([QUALITY], honor=True), "QUALITY_LARGECAP_TILT", 7 * DAY) is True
    # …and one opened while the toggle was ON, read after it was turned OFF.
    assert _truncated(_designs([LONG], honor=False), "LONG_DESIGN", 35 * DAY) is True


def test_documented_residual_a_chosen_hold_equal_to_a_ceiling_reads_truncated():
    # PAIRS picking exactly 7 d by half-life is indistinguishable from a row
    # cut by the flat cap. Documented in risk.config.hold_truncation.
    assert _truncated(_designs([PAIRS], honor=True), "PAIRS_STAT_ARB", 7 * DAY) is True


def test_unknown_design_stays_null():
    d = _designs([QUALITY, _strategy("NO_DESIGN")])
    assert _truncated(d, "NO_DESIGN", 4 * DAY) is None
    assert _truncated(d, "NOT_REGISTERED", 4 * DAY) is None
    assert d.truncated(max_hold_seconds=None, signal_tags=["strat:QUALITY_LARGECAP_TILT"]) is None


def test_real_pairs_instance_half_life_hold_is_not_truncated():
    from app.modules.strategies.pairs_stat_arb import PairsStatArbStrategy

    real = PairsStatArbStrategy(universe=SimpleNamespace())
    d = _designs([real])
    assert _truncated(d, real.id, 4 * DAY) is False
    assert _truncated(d, real.id, int(real.config.max_hold_days) * DAY) is False


@pytest.mark.asyncio
async def test_api_trades_row_for_a_pairs_half_life_hold_is_not_truncated(db):
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient

    from app.api.trades import router as trades_router
    from app.db.models import TradeModel

    async with db.session() as s:
        s.add(
            TradeModel(
                symbol="KO",
                side="BUY",
                entry_time=datetime(2026, 9, 1, 14, 30),
                entry_price=60.0,
                qty=10,
                status="OPEN",
                source="PAPER",
                max_hold_seconds=4 * DAY,
                signal_tags=["strat:PAIRS_STAT_ARB"],
            )
        )
        await s.commit()
    app = FastAPI()
    app.include_router(trades_router)
    app.state.db = db
    app.state.orchestrator = _orch([PAIRS])
    app.state.settings = SimpleNamespace(honor_registered_holds_multi_day=True)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.get("/api/trades?include_baseline=0")
    assert r.status_code == 200
    row = r.json()[0]
    assert row["max_hold_seconds"] == 4 * DAY
    assert row["hold_truncated"] is False
    assert row["hold_deadline"].startswith("2026-09-05T14:30:00")


# ═════════════════ C12 — report columns follow the LIVE toggle ═════════════════


def test_honor_multi_day_from_prefers_the_orchestrator_flag():
    on = SimpleNamespace(honor_registered_holds_multi_day=True)
    off = SimpleNamespace(honor_registered_holds_multi_day=False)
    orch_off = SimpleNamespace(sizing_flags={"honor_registered_holds_multi_day": False})
    orch_on = SimpleNamespace(sizing_flags={"honor_registered_holds_multi_day": True})
    assert honor_multi_day_from(orch_off, on) is False
    assert honor_multi_day_from(orch_on, off) is True
    # No flag on the orchestrator → the app's settings.
    assert honor_multi_day_from(SimpleNamespace(sizing_flags={}), off) is False
    assert honor_multi_day_from(None, off) is False
    # A malformed flags object is ignored, not trusted.
    assert honor_multi_day_from(SimpleNamespace(sizing_flags="junk"), off) is False
    # Nothing known → the shipped default.
    assert honor_multi_day_from(None, None) is True


def test_design_columns_follow_the_flag_passed_in_not_a_frozen_default():
    on = _hold_design_columns("QUALITY_LARGECAP_TILT", honor_multi_day=True)
    off = _hold_design_columns("QUALITY_LARGECAP_TILT", honor_multi_day=False)
    again = _hold_design_columns("QUALITY_LARGECAP_TILT", honor_multi_day=True)
    assert on == {
        "registered_hold_days": 30.0,
        "applied_hold_cap_days": 30.0,
        "hold_truncated": False,
    }
    assert off == {
        "registered_hold_days": 30.0,
        "applied_hold_cap_days": 7.0,
        "hold_truncated": True,
    }
    # The first call must not freeze the answer for the rest of the process.
    assert again == on


def test_design_columns_unknown_strategy_is_all_null_under_either_flag():
    for honor in (True, False, None):
        assert _hold_design_columns("NO_SUCH_STRATEGY", honor_multi_day=honor) == {
            "registered_hold_days": None,
            "applied_hold_cap_days": None,
            "hold_truncated": None,
        }


def test_turnover_rows_thread_the_flag():
    latest = {
        "QUALITY_LARGECAP_TILT": SimpleNamespace(
            metadata_json={"turnover": {"n_closed": 3, "avg_hold_days": 6.9}}
        )
    }
    off = build_turnover_cost_rows(latest, honor_multi_day=False)
    on = build_turnover_cost_rows(latest, honor_multi_day=True)
    assert off[0]["applied_hold_cap_days"] == 7.0
    assert off[0]["hold_truncated"] is True
    assert on[0]["applied_hold_cap_days"] == 30.0
    assert on[0]["hold_truncated"] is False


@pytest.mark.asyncio
async def test_build_deep_sections_threads_the_flag_into_the_turnover_rows():
    class _StratRepo:
        async def latest_per_strategy(self, *, tenant_id):
            return {
                "QUALITY_LARGECAP_TILT": SimpleNamespace(
                    backtest_sharpe=None,
                    sharpe=None,
                    expected_vs_realized_sharpe_ratio=None,
                    n_trades=3,
                    metadata_json={"turnover": {"n_closed": 3}},
                )
            }

    deep = await build_deep_sections(
        cadence="weekly",
        period_start=date(2026, 9, 7),
        period_end=date(2026, 9, 11),
        trades=[],
        strategy_repo=_StratRepo(),
        honor_multi_day=False,
    )
    row = deep["turnover_cost"][0]
    assert row["strategy_id"] == "QUALITY_LARGECAP_TILT"
    assert row["applied_hold_cap_days"] == 7.0
    assert row["hold_truncated"] is True


def test_scheduler_reads_the_live_toggle_from_the_apps_settings():
    from app.modules.reports.scheduler_runner import _honor_multi_day

    assert _honor_multi_day(
        SimpleNamespace(settings=SimpleNamespace(honor_registered_holds_multi_day=False))
    ) is False
    assert _honor_multi_day(
        SimpleNamespace(settings=SimpleNamespace(honor_registered_holds_multi_day=True))
    ) is True
    assert _honor_multi_day(SimpleNamespace(settings=None)) is True


@pytest.mark.parametrize(
    "rel",
    [
        "app/modules/reports/scheduler_runner.py",
        "app/api/baseline.py",
        "scripts/regenerate_report_files.py",
    ],
)
def test_every_deep_sections_caller_passes_the_hold_toggle(rel):
    tree = ast.parse((BACKEND / rel).read_text(encoding="utf-8"))
    calls = [
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.Call)
        and getattr(n.func, "id", getattr(n.func, "attr", None)) == "build_deep_sections"
    ]
    assert calls, f"{rel} no longer calls build_deep_sections"
    for call in calls:
        assert "honor_multi_day" in {k.arg for k in call.keywords}, rel


def test_regenerate_script_reads_the_persisted_toggle():
    src = (BACKEND / "scripts/regenerate_report_files.py").read_text(encoding="utf-8")
    assert '"risk_flags"' in src
    assert "honor_registered_holds_multi_day" in src


# ═════════════════ C11 — the designed/applied column is rendered ═════════════════


def _render(rows):
    return rfw.render_html(
        cadence="daily",
        period_label="2026-09-11",
        payload={
            "total_pnl": 0.0,
            "trades": 0,
            "win_rate": 0.0,
            "deep": {"turnover_cost": rows},
        },
        narrative_md=None,
    )


def test_report_renders_the_designed_vs_applied_hold_column():
    rows = [
        {"strategy_id": "QUALITY_LARGECAP_TILT", "n_closed": 3,
         "registered_hold_days": 30.0, "applied_hold_cap_days": 7.0,
         "hold_truncated": True},
        {"strategy_id": "PAIRS_STAT_ARB", "n_closed": 5,
         "registered_hold_days": 10.0, "applied_hold_cap_days": 10.0,
         "hold_truncated": False},
        {"strategy_id": "HALF_KNOWN", "n_closed": 1,
         "registered_hold_days": 30.0, "applied_hold_cap_days": None,
         "hold_truncated": None},
        {"strategy_id": "MYSTERY", "n_closed": 1,
         "registered_hold_days": None, "applied_hold_cap_days": None,
         "hold_truncated": None},
    ]
    html_out = _render(rows)
    assert "Designed hold / applied cap" in html_out
    assert "30 d / 7 d (CAPPED)" in html_out
    assert "10 d / 10 d" in html_out
    assert "10 d / 10 d (CAPPED)" not in html_out
    assert "30 d / —" in html_out
    assert "CAPPED means that ceiling is shorter than the design" in html_out
    assert "src=" not in html_out and "<link" not in html_out
    assert "http://" not in html_out


def test_report_column_without_any_design_shows_dashes_and_no_note():
    # A pre-P.98 turnover row carries no hold keys at all.
    html_out = _render([{"strategy_id": "LEGACY", "n_closed": 2}])
    assert "Designed hold / applied cap" in html_out
    assert "CAPPED means" not in html_out


# ═════════════ K1 — a restore clamps against the ceiling placed under ═════════════


def _bracket(max_hold_seconds: int) -> BracketRequest:
    return BracketRequest(
        symbol="MSFT", side="BUY", qty=5, entry_type="market", limit_price=None,
        take_profit_price=520.0, stop_price=380.0, stop_limit_price=None,
        max_hold_seconds=max_hold_seconds,
    )


async def _placed(cap: int | None, hold: int) -> BaselineBroker:
    broker = BaselineBroker(slippage_bps=0.0)
    broker.register_book(book_id=1, strategy_id="QUALITY_LARGECAP_TILT")
    broker._books[1].last_price["MSFT"] = 450.0
    await broker.submit_bracket(
        book_id=1, req=_bracket(hold), strategy_id="QUALITY_LARGECAP_TILT",
        max_hold_cap_seconds=cap,
    )
    return broker


def _only_order(broker: BaselineBroker):
    (order,) = [o for b in broker._books.values() for o in b.orders.values()]
    return order


@pytest.mark.asyncio
async def test_submit_records_the_ceiling_it_applied():
    multi = await _placed(MAX_HOLD_CAP_MULTI_DAY_SECONDS, 30 * DAY)
    assert _only_order(multi).max_hold_cap_seconds == MAX_HOLD_CAP_MULTI_DAY_SECONDS
    assert _only_order(multi).max_hold_seconds == 30 * DAY
    flat = await _placed(None, 30 * DAY)
    assert _only_order(flat).max_hold_cap_seconds == MAX_HOLD_CAP_SECONDS
    assert _only_order(flat).max_hold_seconds == MAX_HOLD_CAP_SECONDS


@pytest.mark.asyncio
async def test_export_carries_the_recorded_ceiling_and_stays_json_safe():
    broker = await _placed(MAX_HOLD_CAP_MULTI_DAY_SECONDS, 30 * DAY)
    (row,) = broker.export_open_orders()
    assert row["max_hold_cap_seconds"] == MAX_HOLD_CAP_MULTI_DAY_SECONDS
    json.dumps(row)  # engine_state persists this export verbatim


@pytest.mark.asyncio
async def test_turning_the_toggle_off_does_not_cut_an_open_30_day_hold_on_restart():
    placed = await _placed(MAX_HOLD_CAP_MULTI_DAY_SECONDS, 30 * DAY)
    rows = placed.export_open_orders()
    # The operator turned the toggle OFF, then the app restarted.
    restarted = BaselineBroker(slippage_bps=0.0, restore_hold_cap_seconds=None)
    assert restarted.restore_open_orders(rows) == {rows[0]["order_id"]}
    order = _only_order(restarted)
    assert order.max_hold_seconds == 30 * DAY
    assert order.max_hold_cap_seconds == MAX_HOLD_CAP_MULTI_DAY_SECONDS


def _row(**over) -> dict:
    row = {
        "book_id": 1, "order_id": "o1", "strategy_id": "QUALITY_LARGECAP_TILT",
        "symbol": "MSFT", "side": "BUY", "qty": 5, "entry_price": 450.0,
        "stop_price": 380.0, "target_price": 520.0,
        "submitted_at": datetime.now(UTC).isoformat(),
        "max_hold_seconds": 30 * DAY,
    }
    row.update(over)
    return row


def test_a_corrupt_recorded_ceiling_is_bounded_by_the_platform_maximum():
    broker = BaselineBroker(slippage_bps=0.0)
    broker.restore_open_orders(
        [_row(max_hold_seconds=50 * DAY, max_hold_cap_seconds=60 * DAY)]
    )
    order = _only_order(broker)
    assert order.max_hold_seconds == MAX_HOLD_CAP_MULTI_DAY_SECONDS
    assert order.max_hold_cap_seconds == MAX_HOLD_CAP_MULTI_DAY_SECONDS


@pytest.mark.parametrize(
    ("restore_cap", "expected"),
    [
        (None, MAX_HOLD_CAP_SECONDS),
        (MAX_HOLD_CAP_MULTI_DAY_SECONDS, 30 * DAY),
    ],
)
def test_a_legacy_row_keeps_the_restore_cap_behaviour(restore_cap, expected):
    broker = BaselineBroker(slippage_bps=0.0, restore_hold_cap_seconds=restore_cap)
    broker.restore_open_orders([_row()])  # no max_hold_cap_seconds key
    order = _only_order(broker)
    assert order.max_hold_seconds == expected
    # Once restored, the order records the ceiling it now lives under, so
    # the NEXT restart no longer depends on the toggle either.
    ceiling = restore_cap or MAX_HOLD_CAP_SECONDS
    assert order.max_hold_cap_seconds == ceiling
    assert broker.export_open_orders()[0]["max_hold_cap_seconds"] == ceiling


@pytest.mark.parametrize("bad", [True, 0, -5, "junk", None])
def test_a_malformed_recorded_ceiling_falls_back_to_the_legacy_rule(bad):
    broker = BaselineBroker(slippage_bps=0.0, restore_hold_cap_seconds=None)
    broker.restore_open_orders([_row(max_hold_cap_seconds=bad)])
    assert _only_order(broker).max_hold_seconds == MAX_HOLD_CAP_SECONDS
