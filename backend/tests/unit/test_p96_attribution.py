"""P.96 — the money numbers must reconcile and name their book.

The operator, down $6k+ on the shared paper account, opened the weekly
report and saw −$4.10. Two distinct defects:

C. Five of six report cadences rendered ONLY the baseline validation
   book (virtual money) under a title that read like the account. Their
   real week 2026-W34: 3 trades, −$1,139.99. The weekly report: 2
   virtual trades, −$4.10.

D. The header's "Bot · today" summed EVERY position on the account —
   no ownership check, no pro-rating, lifetime open P/L — so it showed
   −$1,389.02 from a broker position with ZERO matching OPEN row in the
   bot's book. The daily-loss breaker had all three fixes since P.90
   (`own_book_unrealized` + `session_unrealized_delta`); the header
   never received them.
"""
from __future__ import annotations

from datetime import date, datetime
from types import SimpleNamespace

import pytest

from app.modules.analytics.account_equity import account_snapshot
from app.modules.reports.report_file_writer import render_html
from app.modules.reports.scheduler_runner import _account_section
from app.modules.notifier.daily_report import compute_digest


# ═════════════════ helpers ═════════════════


def _trade(symbol, pnl, *, qty=10, status="CLOSED", exit_time=None):
    return SimpleNamespace(
        id=1,
        symbol=symbol,
        side="BUY",
        qty=qty,
        pnl=pnl,
        status=status,
        slippage_bps=None,
        signal_tags=[],
        reason="MAX_HOLD",
        entry_time=datetime(2026, 8, 18, 14, 0),
        exit_time=exit_time or datetime(2026, 8, 21, 14, 0),
        source="PAPER",
    )


def _position(symbol, unrealized, qty=100):
    return SimpleNamespace(symbol=symbol, unrealized_pl=unrealized, qty=qty)


class _Alpaca:
    def __init__(self, equity=86514.79, positions=None):
        self._equity = equity
        self._positions = positions or []

    async def get_account(self):
        return SimpleNamespace(equity=self._equity, last_equity=self._equity)

    async def list_positions(self):
        return self._positions


class _Trades:
    def __init__(self, open_rows=None, realized=0.0):
        self._open = open_rows or []
        self._realized = realized

    async def list_open(self, source=None):
        return self._open

    async def realized_pnl_today(self, source=None):
        return self._realized


class _EngineState:
    def __init__(self, data=None):
        self.data = dict(data or {})

    async def get(self, key):
        return self.data.get(key)

    async def set(self, key, value):
        self.data[key] = value


def _settings(mode="PAPER"):
    return SimpleNamespace(mode=mode, account_equity_baseline_default=100_000.0)


async def _snap(*, positions, open_rows, realized=0.0, engine_extra=None,
                credential_origin="builtin"):
    es = _EngineState(
        {"account_equity_baselines": {"PAPER": {"baseline": 84_887.71}},
         **(engine_extra or {})}
    )
    return await account_snapshot(
        alpaca=_Alpaca(positions=positions),
        engine_state_repo=es,
        settings=_settings(),
        trades_repo=_Trades(open_rows=open_rows, realized=realized),
        credential_origin=credential_origin,
    )


# ═════════════════ D — the header is own-book only ═════════════════


@pytest.mark.asyncio
async def test_foreign_position_no_longer_counts_as_bot_today():
    """THE operator reproduction: 1 broker position at −$1,389.02, ZERO
    OPEN rows in the bot's book → bot_today must be 0.00, not −1389.02."""
    snap = await _snap(
        positions=[_position("QQQ", -1389.02)], open_rows=[]
    )
    assert snap.bot_today == 0.0, (
        f"a position the bot does not hold leaked into 'Bot · today': "
        f"{snap.bot_today}"
    )
    assert snap.unrealized_open == 0.0
    assert snap.own_open_positions == 0
    # The whole-account picture is NOT hidden — it stays on its own line.
    assert snap.open_positions == 1
    assert snap.shared_key is True


@pytest.mark.asyncio
async def test_shared_symbol_is_pro_rated_by_own_qty():
    """Bot owns 50 of an aggregate 115-share position → 50/115 of the
    P/L, never all of it (P.90 A4's pro-rating, now on the header)."""
    own_row = SimpleNamespace(symbol="SPY", qty=50)
    snap = await _snap(
        positions=[_position("SPY", -115.0, qty=115)], open_rows=[own_row]
    )
    assert snap.unrealized_open == pytest.approx(-50.0)
    assert snap.own_open_positions == 1


@pytest.mark.asyncio
async def test_multiday_position_contributes_only_the_session_delta():
    """A position opened days ago whose session-open mark is −80 and now
    −100 contributes −20 to TODAY, not −100 (the breaker's C1 fix)."""
    from zoneinfo import ZoneInfo

    today = datetime.now(ZoneInfo("America/New_York")).date().isoformat()
    own_row = SimpleNamespace(symbol="NVDA", qty=100)
    snap = await _snap(
        positions=[_position("NVDA", -100.0, qty=100)],
        open_rows=[own_row],
        engine_extra={
            "breaker_session_unrealized": {
                "date": today, "marks": {"NVDA": -80.0},
            }
        },
    )
    assert snap.unrealized_open == pytest.approx(-20.0)


@pytest.mark.asyncio
async def test_fully_owned_book_matches_the_old_number():
    """No-regression: when the bot genuinely owns every position and no
    marks exist yet, the new number equals the old sum — the change
    subtracts foreign money and nothing else."""
    own = [SimpleNamespace(symbol="AAPL", qty=100)]
    snap = await _snap(
        positions=[_position("AAPL", -250.0, qty=100)], own_rows=None,
        open_rows=own, realized=100.0,
    ) if False else await _snap(
        positions=[_position("AAPL", -250.0, qty=100)],
        open_rows=own, realized=100.0,
    )
    assert snap.unrealized_open == pytest.approx(-250.0)
    assert snap.bot_today == pytest.approx(-150.0)


@pytest.mark.asyncio
async def test_display_path_never_writes_the_breaker_key():
    """The breaker owns `breaker_session_unrealized`; the header may READ
    it, never mutate it."""
    es = _EngineState(
        {"account_equity_baselines": {"PAPER": {"baseline": 84_887.71}}}
    )
    writes_before = dict(es.data)
    await account_snapshot(
        alpaca=_Alpaca(positions=[_position("QQQ", -50.0)]),
        engine_state_repo=es,
        settings=_settings(),
        trades_repo=_Trades(open_rows=[SimpleNamespace(symbol="QQQ", qty=10)]),
        credential_origin="user",
    )
    assert "breaker_session_unrealized" not in es.data or (
        es.data.get("breaker_session_unrealized")
        == writes_before.get("breaker_session_unrealized")
    ), "the display path mutated a risk control's state"


# ═════════════════ C — reports name their book ═════════════════


def _w34_real_trades():
    """The operator's actual week 2026-W34."""
    return [
        _trade("AVGO", 399.23, exit_time=datetime(2026, 8, 17, 14, 41)),
        _trade("SPY", -409.62, exit_time=datetime(2026, 8, 21, 13, 42)),
        _trade("QQQ", -1129.60, exit_time=datetime(2026, 8, 21, 13, 42)),
    ]


def _periodic_payload_with_account():
    digest = compute_digest(_w34_real_trades(), day=date(2026, 8, 23))
    return {
        "period_label": "2026-W34",
        "period_start": "2026-08-17",
        "period_end": "2026-08-23",
        "aggregate": {
            "diversified_book_pnl_at_50k_total": -4.10,
            "n_strategies_positive": 0,
            "n_strategies_total": 17,
        },
        "strategies": [
            {"strategy_id": "SMALL_CAP_RUNNER", "n_trades": 2,
             "win_rate": 0.5, "realized_pnl_sleeve": -4.10,
             "sharpe_observed": -0.179, "max_drawdown_pct": 0.001},
        ],
        "account": _account_section(digest),
    }


def test_account_section_carries_the_real_week():
    acct = _periodic_payload_with_account()["account"]
    assert acct["trades"] == 3
    assert acct["total_pnl"] == pytest.approx(-1139.99)


def test_periodic_report_headlines_the_account_not_the_virtual_book():
    """THE acceptance render: W34 must lead with −$1,139.99 (3 real
    trades), with the −$4.10 virtual book inside a labelled section."""
    html = render_html(
        cadence="weekly",
        period_label="2026-W34",
        payload=_periodic_payload_with_account(),
    )
    # The account leads.
    assert "Account P&amp;L" in html
    assert "-$1,139.99" in html
    # The virtual book is still present — and unmistakably labelled.
    assert "VALIDATION BOOK" in html
    assert "NOT your account" in html
    assert "-$4.10" in html
    # The virtual headline no longer leads: the account KPI strip comes
    # before any "Book P&L @ $50k" occurrence.
    assert html.index("Account P&amp;L") < html.index("Book P&amp;L @ $50k")


def test_old_payloads_render_exactly_as_before():
    """Back-compat: a pre-P.96 payload (no `account` key) keeps the old
    baseline-headline rendering — the 74 already-written files and every
    pinned fixture still parse."""
    payload = _periodic_payload_with_account()
    del payload["account"]
    html = render_html(
        cadence="weekly", period_label="2026-W34", payload=payload
    )
    assert "Book P&amp;L @ $50k" in html
    assert "VALIDATION BOOK" not in html


def test_reconciliation_residual_is_labelled_never_measured():
    """C3 — the residual must sum drift − realized and carry the
    'unattributed' label; presenting foreign P&L as measured would be an
    invention."""
    payload = _periodic_payload_with_account()
    payload["deep"] = {
        "account_reconciliation": {
            "start_equity": 92_620.22,
            "end_equity": 86_514.79,
            "account_drift": -6105.43,
            "realized_by_bot": -2124.92,
            "unattributed_residual": -3980.51,
            "residual_note": (
                "unattributed — marks on open positions plus activity this "
                "bot did not place (e.g. other installs trading the shared "
                "paper key). Not a measured figure: the account moved by "
                "this much beyond the bot's own closed trades."
            ),
        }
    }
    html = render_html(
        cadence="weekly", period_label="2026-W34", payload=payload
    )
    assert "reconciliation" in html.lower()
    assert "Unattributed residual" in html
    assert "unattributed" in html and "Not a measured figure" in html
    # The parts sum to the drift.
    recon = payload["deep"]["account_reconciliation"]
    assert recon["realized_by_bot"] + recon["unattributed_residual"] == (
        pytest.approx(recon["account_drift"])
    )


def test_rendered_report_is_still_self_contained():
    """The P.94 contract is not negotiable."""
    payload = _periodic_payload_with_account()
    html = render_html(
        cadence="weekly", period_label="2026-W34", payload=payload
    )
    for needle in ("http://", "https://", "src=", "<link", "xmlns"):
        assert needle not in html, f"self-containment broken: {needle}"
    assert "<style>" in html


# ═════════════════ C — the scheduler reads the real book ═════════════════


def test_scheduler_periodic_branch_reads_the_trades_repo():
    """Structural pin of the regression that caused all of this: the
    non-daily branch must fetch REAL trades, not only baseline rows."""
    from pathlib import Path

    src = Path("app/modules/reports/scheduler_runner.py").read_text(
        encoding="utf-8"
    )
    assert "deps.trades_repo.list_closed_between" in src
    assert 'payload["account"] = _account_section(' in src


def test_narrative_names_both_books():
    from app.modules.reports.deep_sections import (
        build_deterministic_narrative,
    )

    payload = _periodic_payload_with_account()
    deep = {
        "attribution": {
            "summary": {
                "n_trades": 3, "realized_pnl": -1139.99,
                "win_rate": 1 / 3, "profit_factor": 0.26,
            }
        },
        "account_reconciliation": {"unattributed_residual": -3980.51},
    }
    text = build_deterministic_narrative(
        cadence="weekly", period_label="2026-W34", payload=payload, deep=deep
    )
    assert text.startswith("Your account"), text[:80]
    assert "VALIDATION BOOK" in text
    assert "do not explain" in text  # the residual sentence


# ────────── P.96 review round 2 — reconciliation scoping pins ──────────
#
# The completed adversarial review confirmed the recon's realized line was
# summed over ALL trades passed in (DEMO rows on the daily path, baseline
# rows on fallback paths) while the drift came from mode-scoped snapshots —
# so virtual/foreign P&L silently moved into (or out of) the "unattributed"
# residual. These tests exercise the REAL computation, not a hand-built
# dict.


class _FakeEquityRepo:
    def __init__(self, rows):
        self._rows = rows

    async def list_recent(self, limit=2000, mode=None):
        self.last_mode = mode
        return list(self._rows)


def _r2_snap(ts, eq):
    return SimpleNamespace(ts=ts, account_equity=eq)


def _r2_trade(source, pnl, *, ts, sym="AAPL"):
    return SimpleNamespace(
        id=1, symbol=sym, side="BUY", qty=1.0, status="CLOSED",
        pnl=pnl, source=source, entry_time=ts, exit_time=ts,
        entry_price=100.0, exit_price=100.0 + pnl, reason="TARGET",
    )


@pytest.mark.asyncio
async def test_reconciliation_realized_scoped_to_real_sources():
    from app.modules.reports.deep_sections import build_deep_sections

    ts = datetime(2026, 8, 19, 15, 0)
    trades = [
        _r2_trade("PAPER", 100.0, ts=ts),
        _r2_trade("DEMO", 500.0, ts=ts, sym="MSFT"),       # virtual — excluded
        _r2_trade("RECONCILED", 0.0, ts=ts, sym="LUNR"),   # foreign — excluded
        SimpleNamespace(  # baseline-ish row with NO source attr — excluded
            id=9, symbol="QQQ", status="CLOSED", pnl=50.0,
            entry_time=ts, exit_time=ts,
        ),
    ]
    repo = _FakeEquityRepo([
        _r2_snap(datetime(2026, 8, 17, 14, 0), 100_000.0),
        _r2_snap(datetime(2026, 8, 21, 20, 0), 100_070.0),
    ])
    deep = await build_deep_sections(
        cadence="weekly",
        period_start=date(2026, 8, 17),
        period_end=date(2026, 8, 23),
        trades=trades,
        equity_repo=repo,
        mode="PAPER",
    )
    recon = deep["account_reconciliation"]
    # Only the PAPER fill counts as "realized by this bot" against the
    # PAPER account's drift; DEMO/RECONCILED/source-less rows do not.
    assert recon["realized_by_bot"] == pytest.approx(100.0)
    assert recon["account_drift"] == pytest.approx(70.0)
    assert recon["unattributed_residual"] == pytest.approx(-30.0)
    # And the equity read was mode-scoped.
    assert repo.last_mode == "PAPER"


@pytest.mark.asyncio
async def test_reconciliation_demo_drift_reconciles_demo_fills():
    from app.modules.reports.deep_sections import build_deep_sections

    ts = datetime(2026, 8, 19, 15, 0)
    trades = [
        _r2_trade("DEMO", 500.0, ts=ts),
        _r2_trade("PAPER", 100.0, ts=ts, sym="MSFT"),  # other account — excluded
    ]
    repo = _FakeEquityRepo([
        _r2_snap(datetime(2026, 8, 17, 14, 0), 50_000.0),
        _r2_snap(datetime(2026, 8, 21, 20, 0), 50_480.0),
    ])
    deep = await build_deep_sections(
        cadence="weekly",
        period_start=date(2026, 8, 17),
        period_end=date(2026, 8, 23),
        trades=trades,
        equity_repo=repo,
        mode="DEMO",
    )
    recon = deep["account_reconciliation"]
    assert recon["realized_by_bot"] == pytest.approx(500.0)
    assert recon["unattributed_residual"] == pytest.approx(-20.0)


@pytest.mark.asyncio
async def test_reconciliation_displayed_lines_sum_exactly():
    """The three figures the operator READS must sum to the cent — the
    residual is derived from the ROUNDED lines, never from raw floats."""
    from app.modules.reports.deep_sections import build_deep_sections

    ts = datetime(2026, 8, 19, 15, 0)
    trades = [_r2_trade("PAPER", 33.333333, ts=ts)]
    repo = _FakeEquityRepo([
        _r2_snap(datetime(2026, 8, 17, 14, 0), 100_000.005),
        _r2_snap(datetime(2026, 8, 21, 20, 0), 100_010.008),
    ])
    deep = await build_deep_sections(
        cadence="weekly",
        period_start=date(2026, 8, 17),
        period_end=date(2026, 8, 23),
        trades=trades,
        equity_repo=repo,
        mode="PAPER",
    )
    recon = deep["account_reconciliation"]
    # Exact equality on the rounded figures — not approx.
    assert recon["realized_by_bot"] + recon["unattributed_residual"] == (
        recon["account_drift"]
    )


def test_manual_generate_passes_mode_and_parity_params():
    """Structural pin (review round 2, HIGH): the POST /reports/generate
    path was the LAST build_deep_sections caller without `mode=` — the
    documented P.94 unscoped-equity bug class, which under P.96 would feed
    the reconciliation a fabricated cross-mode drift."""
    from pathlib import Path

    src = Path("app/api/baseline.py").read_text(encoding="utf-8")
    assert 'mode=getattr(settings, "mode", None)' in src
    assert 'incident_repo=getattr(request.app.state, "incident_repo", None)' in src


def test_failed_account_section_renders_an_honest_notice():
    """Review round 2: a FAILED account section must not masquerade as an
    old-format file — the renderer shows a notice naming the failure and
    saying the figures below are the validation book."""
    payload = _periodic_payload_with_account()
    del payload["account"]
    payload["account_error"] = "OperationalError"
    html = render_html(
        cadence="weekly", period_label="2026-W34", payload=payload
    )
    assert "real-account section could not be built" in html
    assert "OperationalError" in html
    # Old payloads (neither key) keep the silent old-format rendering.
    payload2 = _periodic_payload_with_account()
    del payload2["account"]
    html2 = render_html(
        cadence="weekly", period_label="2026-W34", payload=payload2
    )
    assert "could not be built" not in html2
