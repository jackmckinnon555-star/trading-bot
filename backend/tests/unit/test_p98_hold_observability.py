"""P.98 C — the multi-day hold cap, made observable on the two API surfaces.

The operator's decision was "honor the registered hold, but make that easy to
observe in all relevant areas". These are the two read surfaces that carry it:

  * `/api/trades`      — per row: `hold_deadline` (entry_time +
                         max_hold_seconds) and `hold_truncated` (the APPLIED
                         hold is shorter than the strategy's REGISTERED
                         design).
  * `/api/strategies`  — per strategy: `registered_hold_days`,
                         `applied_hold_cap_days`, `hold_truncated`.

The honesty pin these tests exist for: NULL is the answer whenever the design
is not discoverable (row not attributable to a strategy, strategy not
registered, strategy declares no horizon). A guessed number — or a `false`
standing in for "unknown" — would tell the operator a position is riding its
full designed horizon when nobody knows that.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.api.strategies import (
    hold_horizon_row,
    registered_hold_seconds,
    router as strategies_router,
)
from app.api.trades import (
    _HoldDesigns,
    _hold_deadline,
    _strategy_id_of,
    router as trades_router,
)
from app.db.models import TradeModel

# ───────────────────────────── fakes ─────────────────────────────


class _Cfg(SimpleNamespace):
    """Stand-in for a strategy's config dataclass."""


def _strategy(sid: str, *, timeframe: str = "MULTI_DAY", **cfg):
    return SimpleNamespace(
        id=sid,
        timeframe=timeframe,
        sleeve_pct=0.1,
        config=_Cfg(**cfg) if cfg else None,
        health=lambda: {
            "id": sid,
            "last_emit_at": None,
            "n_emitted": 0,
            "n_open": 0,
            "errors_24h": 0,
        },
    )


class _Orch:
    """The smallest orchestrator the two routers actually read."""

    tenant_id = "default"
    paused = False
    running = True

    def __init__(self, strategies, *, honor: bool = True) -> None:
        self.slots = {
            s.id: SimpleNamespace(
                strategy=s,
                enabled=True,
                open_trade_ids=set(),
                last_emit_at=None,
                error_count=0,
                last_error=None,
            )
            for s in strategies
        }
        self.sizing_flags = {"honor_registered_holds_multi_day": bool(honor)}

    def list_strategies(self):
        return [
            {
                "id": s.strategy.id,
                "sleeve_pct": s.strategy.sleeve_pct,
                "timeframe": s.strategy.timeframe,
                "enabled": s.enabled,
                "open_trades": 0,
                "last_emit_at": None,
                "error_count": 0,
                "last_error": None,
                "health": s.strategy.health(),
            }
            for s in self.slots.values()
        ]


# The four strategies the operator's decision named, at their registered
# designs (calendar days as the strategy declares them).
QUALITY = _strategy("QUALITY_LARGECAP_TILT", hold_days=30)
CROSS_ASSET = _strategy("CROSS_ASSET_DUAL_MOM", max_hold_days=35)
PAIRS = _strategy("PAIRS_STAT_ARB", max_hold_days=10, min_hold_days=2)
RSI2 = _strategy("RSI2_REVERSION", max_hold_days=3)
ORB = _strategy("ORB_BREAKOUT", timeframe="INTRADAY", max_hold_seconds=4 * 3600)
NO_DESIGN = _strategy("MYSTERY_STRAT")


def _app(orch, *, db=None) -> FastAPI:
    a = FastAPI()
    a.include_router(trades_router)
    a.include_router(strategies_router)
    a.state.db = db
    a.state.orchestrator = orch
    a.state.settings = SimpleNamespace(honor_registered_holds_multi_day=True)
    return a


async def _get(app: FastAPI, url: str):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        return await c.get(url)


# ───────────────── registered-hold discovery (no guessing) ─────────────────


def test_registered_hold_seconds_reads_every_declared_shape():
    assert registered_hold_seconds(QUALITY) == 30 * 86_400        # hold_days
    assert registered_hold_seconds(CROSS_ASSET) == 35 * 86_400    # max_hold_days
    assert registered_hold_seconds(ORB) == 4 * 3600               # seconds
    assert registered_hold_seconds(_strategy("H", max_hold_hours=18)) == 18 * 3600


def test_registered_hold_prefers_max_over_min_hold_days():
    # PAIRS declares BOTH max_hold_days=10 and min_hold_days=2; the design
    # horizon is the MAX.
    assert registered_hold_seconds(PAIRS) == 10 * 86_400


def test_registered_hold_is_none_when_not_discoverable():
    assert registered_hold_seconds(NO_DESIGN) is None
    assert registered_hold_seconds(None) is None


def test_registered_hold_reads_the_instance_when_there_is_no_config():
    # MOMENTUM sets max_hold_seconds on the instance itself.
    inst = SimpleNamespace(id="MOMENTUM", timeframe="INTRADAY", max_hold_seconds=3600)
    assert registered_hold_seconds(inst) == 3600


# ───────────────── hold_horizon_row — the /api/strategies triple ─────────────


def test_horizon_row_multi_day_designs_are_honored_under_the_35d_ceiling():
    q = hold_horizon_row(QUALITY, honor_multi_day=True)
    assert q == {
        "registered_hold_days": 30.0,
        "applied_hold_cap_days": 30.0,
        "hold_truncated": False,
    }
    x = hold_horizon_row(CROSS_ASSET, honor_multi_day=True)
    assert x["registered_hold_days"] == 35.0
    assert x["applied_hold_cap_days"] == 35.0
    assert x["hold_truncated"] is False
    p = hold_horizon_row(PAIRS, honor_multi_day=True)
    assert (p["registered_hold_days"], p["applied_hold_cap_days"]) == (10.0, 10.0)
    assert p["hold_truncated"] is False


def test_horizon_row_truncates_when_the_operator_toggle_is_off():
    q = hold_horizon_row(QUALITY, honor_multi_day=False)
    assert q["registered_hold_days"] == 30.0
    assert q["applied_hold_cap_days"] == 7.0   # the flat platform cap
    assert q["hold_truncated"] is True
    # A design already inside the flat cap is untouched either way.
    r = hold_horizon_row(RSI2, honor_multi_day=False)
    assert (r["registered_hold_days"], r["applied_hold_cap_days"]) == (3.0, 3.0)
    assert r["hold_truncated"] is False


def test_horizon_row_intraday_ignores_the_multi_day_ceiling():
    o = hold_horizon_row(ORB, honor_multi_day=True)
    assert o["registered_hold_days"] == round(4 * 3600 / 86_400, 3)
    assert o["applied_hold_cap_days"] == o["registered_hold_days"]
    assert o["hold_truncated"] is False


def test_horizon_row_is_all_null_when_the_design_is_unknown():
    assert hold_horizon_row(NO_DESIGN, honor_multi_day=True) == {
        "registered_hold_days": None,
        "applied_hold_cap_days": None,
        "hold_truncated": None,
    }
    # Not-registered (no slot at all) is the same honest answer.
    assert hold_horizon_row(None, honor_multi_day=True)["hold_truncated"] is None


# ─────────────────────── /api/strategies rows ───────────────────────


@pytest.mark.asyncio
async def test_strategies_rows_carry_the_three_hold_fields():
    app = _app(_Orch([QUALITY, CROSS_ASSET, PAIRS, RSI2, ORB, NO_DESIGN]))
    r = await _get(app, "/api/strategies")
    assert r.status_code == 200
    by_id = {row["id"]: row for row in r.json()["strategies"]}

    assert by_id["QUALITY_LARGECAP_TILT"]["registered_hold_days"] == 30.0
    assert by_id["QUALITY_LARGECAP_TILT"]["applied_hold_cap_days"] == 30.0
    assert by_id["QUALITY_LARGECAP_TILT"]["hold_truncated"] is False
    assert by_id["CROSS_ASSET_DUAL_MOM"]["applied_hold_cap_days"] == 35.0
    assert by_id["PAIRS_STAT_ARB"]["registered_hold_days"] == 10.0
    assert by_id["RSI2_REVERSION"]["registered_hold_days"] == 3.0
    # Undiscoverable design → three nulls, never a substituted cap.
    assert by_id["MYSTERY_STRAT"]["registered_hold_days"] is None
    assert by_id["MYSTERY_STRAT"]["applied_hold_cap_days"] is None
    assert by_id["MYSTERY_STRAT"]["hold_truncated"] is None


@pytest.mark.asyncio
async def test_strategies_rows_show_truncation_when_the_toggle_is_off():
    app = _app(_Orch([QUALITY, CROSS_ASSET], honor=False))
    r = await _get(app, "/api/strategies")
    by_id = {row["id"]: row for row in r.json()["strategies"]}
    assert by_id["QUALITY_LARGECAP_TILT"]["applied_hold_cap_days"] == 7.0
    assert by_id["QUALITY_LARGECAP_TILT"]["hold_truncated"] is True
    assert by_id["CROSS_ASSET_DUAL_MOM"]["hold_truncated"] is True


@pytest.mark.asyncio
async def test_blocked_strategy_rows_carry_null_hold_fields():
    app = _app(_Orch([QUALITY]))
    app.state.registration_report = SimpleNamespace(
        skipped={"EARNINGS_SHORT_VOL": "needs Finnhub key — add in Settings"}
    )
    r = await _get(app, "/api/strategies")
    blocked = next(
        x for x in r.json()["strategies"] if x["id"] == "EARNINGS_SHORT_VOL"
    )
    assert blocked["registered_hold_days"] is None
    assert blocked["applied_hold_cap_days"] is None
    assert blocked["hold_truncated"] is None


@pytest.mark.asyncio
async def test_strategy_detail_carries_the_same_triple():
    app = _app(_Orch([CROSS_ASSET]))
    r = await _get(app, "/api/strategies/CROSS_ASSET_DUAL_MOM")
    assert r.status_code == 200
    body = r.json()
    assert body["registered_hold_days"] == 35.0
    assert body["applied_hold_cap_days"] == 35.0
    assert body["hold_truncated"] is False


# ─────────────────────── hold_deadline arithmetic ───────────────────────


def test_hold_deadline_is_entry_plus_applied_hold():
    entry = datetime(2026, 9, 1, 14, 30, tzinfo=UTC)
    assert _hold_deadline(entry, 30 * 86_400) == entry + timedelta(days=30)


def test_hold_deadline_treats_a_naive_stamp_as_utc():
    # The DB stores NAIVE UTC; the deadline must not drift into local time.
    naive = datetime(2026, 9, 1, 14, 30)
    out = _hold_deadline(naive, 3600)
    assert out == datetime(2026, 9, 1, 15, 30, tzinfo=UTC)
    assert out.tzinfo is not None


@pytest.mark.parametrize(
    ("entry", "hold"),
    [
        (None, 3600),                                   # no entry stamp
        (datetime(2026, 9, 1, tzinfo=UTC), None),       # no applied hold
        (datetime(2026, 9, 1, tzinfo=UTC), 0),          # "no horizon"
        (None, None),
    ],
)
def test_hold_deadline_is_null_when_either_input_is_missing(entry, hold):
    assert _hold_deadline(entry, hold) is None


# ─────────────────── strategy attribution + truncation ───────────────────


def test_strategy_id_of_reads_the_strat_tag_then_the_explicit_column():
    assert _strategy_id_of(["regime:BULL", "strat:PAIRS_STAT_ARB"]) == "PAIRS_STAT_ARB"
    assert _strategy_id_of(None, "MOMENTUM_V2") == "MOMENTUM_V2"   # baseline row
    assert _strategy_id_of([], None) is None
    assert _strategy_id_of(["strat:"], None) is None


def test_truncated_compares_the_applied_hold_against_the_design():
    designs = _HoldDesigns(SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        orchestrator=_Orch([QUALITY]), settings=None,
    ))))
    tags = ["strat:QUALITY_LARGECAP_TILT"]
    # persisted under the OLD flat 7-day cap → shorter than the 30-day design
    assert designs.truncated(max_hold_seconds=7 * 86_400, signal_tags=tags) is True
    # opened at the full design → not truncated
    assert designs.truncated(max_hold_seconds=30 * 86_400, signal_tags=tags) is False


def test_truncated_is_null_whenever_the_design_is_unknown():
    designs = _HoldDesigns(SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        orchestrator=_Orch([QUALITY, NO_DESIGN]), settings=None,
    ))))
    # no applied hold on the row
    assert designs.truncated(max_hold_seconds=None, signal_tags=["strat:QUALITY_LARGECAP_TILT"]) is None
    # unattributable row
    assert designs.truncated(max_hold_seconds=600, signal_tags=["regime:BULL"]) is None
    # strategy not registered
    assert designs.truncated(max_hold_seconds=600, signal_tags=["strat:GONE"]) is None
    # registered, but declares no horizon
    assert designs.truncated(max_hold_seconds=600, signal_tags=["strat:MYSTERY_STRAT"]) is None


def test_truncated_is_null_with_no_orchestrator_wired():
    designs = _HoldDesigns(None)
    assert designs.truncated(
        max_hold_seconds=600, signal_tags=["strat:QUALITY_LARGECAP_TILT"]
    ) is None


# ──────────────────────────── /api/trades rows ────────────────────────────


async def _seed(db, **over) -> int:
    row = TradeModel(
        symbol="AAPL",
        side="BUY",
        entry_time=over.pop("entry_time", datetime(2026, 9, 1, 14, 30)),
        entry_price=100.0,
        qty=10,
        status=over.pop("status", "OPEN"),
        source="PAPER",
        **over,
    )
    async with db.session() as s:
        s.add(row)
        await s.commit()
        await s.refresh(row)
        return int(row.id)


@pytest.mark.asyncio
@pytest.mark.parametrize("query", ["", "?include_baseline=0"])
async def test_trades_rows_carry_hold_deadline_and_truncation(db, query):
    await _seed(
        db,
        max_hold_seconds=30 * 86_400,
        signal_tags=["strat:QUALITY_LARGECAP_TILT"],
    )
    app = _app(_Orch([QUALITY]), db=db)
    r = await _get(app, f"/api/trades{query}")
    assert r.status_code == 200
    row = r.json()[0]
    assert row["max_hold_seconds"] == 30 * 86_400
    assert row["hold_deadline"].startswith("2026-10-01T14:30:00")
    assert row["hold_truncated"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("query", ["", "?include_baseline=0"])
async def test_trades_row_flags_a_hold_shorter_than_the_design(db, query):
    # Persisted under the old flat 7-day cap while the design is 30 days.
    await _seed(
        db,
        max_hold_seconds=7 * 86_400,
        signal_tags=["strat:QUALITY_LARGECAP_TILT"],
    )
    app = _app(_Orch([QUALITY]), db=db)
    row = (await _get(app, f"/api/trades{query}")).json()[0]
    assert row["hold_truncated"] is True
    assert row["hold_deadline"].startswith("2026-09-08T14:30:00")


@pytest.mark.asyncio
@pytest.mark.parametrize("query", ["", "?include_baseline=0"])
async def test_trades_row_without_a_hold_has_a_null_deadline(db, query):
    await _seed(db, signal_tags=["strat:QUALITY_LARGECAP_TILT"])
    app = _app(_Orch([QUALITY]), db=db)
    row = (await _get(app, f"/api/trades{query}")).json()[0]
    assert row["hold_deadline"] is None
    assert row["hold_truncated"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("query", ["", "?include_baseline=0"])
async def test_trades_row_unattributable_to_a_strategy_is_null_not_false(db, query):
    await _seed(db, max_hold_seconds=3600, signal_tags=["regime:BULL"])
    app = _app(_Orch([QUALITY]), db=db)
    row = (await _get(app, f"/api/trades{query}")).json()[0]
    # The deadline is still real arithmetic on the row's own columns…
    assert row["hold_deadline"].startswith("2026-09-01T15:30:00")
    # …but the design is unknown, so truncation is unknown.
    assert row["hold_truncated"] is None


@pytest.mark.asyncio
async def test_baseline_rows_carry_null_hold_fields(db):
    from app.db.models import BaselineBookModel, BaselineTradeModel

    async with db.session() as s:
        book = BaselineBookModel(
            tenant_id="default",
            strategy_id="QUALITY_LARGECAP_TILT",
            starting_equity=10_000.0,
            current_equity=10_000.0,
        )
        s.add(book)
        await s.commit()
        await s.refresh(book)
        s.add(
            BaselineTradeModel(
                tenant_id="default",
                book_id=book.id,
                strategy_id="QUALITY_LARGECAP_TILT",
                symbol="MSFT",
                side="BUY",
                entry_time=datetime(2026, 9, 1, 14, 30),
                entry_price=400.0,
                qty=5,
                status="OPEN",
            )
        )
        await s.commit()
    app = _app(_Orch([QUALITY]), db=db)
    rows = (await _get(app, "/api/trades")).json()
    baseline = [x for x in rows if x.get("source") == "BASELINE"]
    assert len(baseline) == 1
    # `baseline_trades` has no max_hold_seconds column — nothing to derive.
    assert baseline[0]["max_hold_seconds"] is None
    assert baseline[0]["hold_deadline"] is None
    assert baseline[0]["hold_truncated"] is None


@pytest.mark.asyncio
async def test_baseline_row_never_borrows_a_primary_rows_hold(db):
    """Baseline ids live in their own table and CAN collide with a primary
    trade id — a collision must not lend the baseline row a hold horizon."""
    from app.db.models import BaselineBookModel, BaselineTradeModel

    primary_id = await _seed(
        db, max_hold_seconds=30 * 86_400, signal_tags=["strat:QUALITY_LARGECAP_TILT"]
    )
    async with db.session() as s:
        book = BaselineBookModel(
            tenant_id="default",
            strategy_id="QUALITY_LARGECAP_TILT",
            starting_equity=10_000.0,
            current_equity=10_000.0,
        )
        s.add(book)
        await s.commit()
        await s.refresh(book)
        s.add(
            BaselineTradeModel(
                id=primary_id,      # deliberate id collision
                tenant_id="default",
                book_id=book.id,
                strategy_id="QUALITY_LARGECAP_TILT",
                symbol="MSFT",
                side="BUY",
                entry_time=datetime(2026, 9, 1, 14, 30),
                entry_price=400.0,
                qty=5,
                status="OPEN",
            )
        )
        await s.commit()
    app = _app(_Orch([QUALITY]), db=db)
    rows = (await _get(app, "/api/trades")).json()
    baseline = next(x for x in rows if x.get("source") == "BASELINE")
    assert baseline["id"] == primary_id
    assert baseline["hold_deadline"] is None
    assert baseline["hold_truncated"] is None


@pytest.mark.asyncio
async def test_single_trade_detail_carries_the_hold_fields(db):
    tid = await _seed(
        db, max_hold_seconds=7 * 86_400, signal_tags=["strat:QUALITY_LARGECAP_TILT"]
    )
    app = _app(_Orch([QUALITY]), db=db)
    r = await _get(app, f"/api/trades/{tid}")
    assert r.status_code == 200
    assert r.json()["hold_truncated"] is True
    assert r.json()["hold_deadline"].startswith("2026-09-08T14:30:00")


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/api/trades/today", "/api/trades/window/week"])
async def test_window_endpoints_still_route_and_carry_the_fields(db, path):
    """The window convenience routes take the same annotated Request, so the
    truncation flag is resolvable there too (they delegate to list_trades)."""
    await _seed(
        db,
        entry_time=datetime.now(UTC).replace(tzinfo=None) - timedelta(hours=1),
        max_hold_seconds=7 * 86_400,
        signal_tags=["strat:QUALITY_LARGECAP_TILT"],
    )
    app = _app(_Orch([QUALITY]), db=db)
    r = await _get(app, path)
    assert r.status_code == 200
    assert r.json()[0]["hold_truncated"] is True
    assert r.json()[0]["hold_deadline"] is not None


@pytest.mark.asyncio
async def test_existing_trade_fields_are_unchanged(db):
    """Backwards compatibility: the additive fields do not disturb the shape
    the dashboard already reads."""
    await _seed(
        db,
        max_hold_seconds=4 * 3600,   # ORB's registered design, untruncated
        signal_tags=["strat:ORB_BREAKOUT"],
        stop_price=98.0,
        target_price=104.0,
        regime="BULL",
    )
    app = _app(_Orch([ORB]), db=db)
    row = (await _get(app, "/api/trades")).json()[0]
    for key in (
        "id", "symbol", "side", "entry_time", "entry_price", "qty",
        "status", "source", "signal_tags", "regime", "stop_price",
        "target_price",
    ):
        assert key in row
    assert row["stop_price"] == 98.0
    assert row["regime"] == "BULL"
    assert row["hold_truncated"] is False
