"""P.107 — leaving a mode must never silently abandon open positions.

The defect (audit, 3/3): `_switch_mode_inner` persists the new mode and
soft-restarts. It does not flatten, does not confirm and did not warn — and
EVERY exit path downstream is mode-scoped (`orchestrator._own_mode_rows`,
`reconciler.list_open(source=...)`, `KillSwitch(mode=...)`), so a row left
open in the old mode stops being managed by this app at all. Only the
broker-side bracket legs remain, and an intraday bracket's legs are DAY
orders that expire at the close.

The fix deliberately does NOT refuse the switch: blocking the way OUT of
LIVE would be its own hazard. It makes the abandonment *visible* — before
(GET /api/mode carries the open book), during (a CRITICAL audit row) and
after (a standing amber reason on the health summary for as long as the
rows are open).
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest


class _Row:
    def __init__(self, symbol: str, source: str) -> None:
        self.symbol = symbol
        self.source = source


class _Trades:
    def __init__(self, rows: list[_Row]) -> None:
        self._rows = rows
        self.calls: list[str | None] = []

    async def list_open(self, *, symbol=None, source=None):
        self.calls.append(source)
        if source is None:
            return list(self._rows)
        return [r for r in self._rows if r.source == source]


def _state(rows: list[_Row], mode: str = "LIVE") -> SimpleNamespace:
    return SimpleNamespace(
        settings=SimpleNamespace(mode=mode),
        trades_repo=_Trades(rows),
    )


# ───────────────────── the pre-switch brief ─────────────────────


@pytest.mark.asyncio
async def test_brief_reports_the_open_book_for_the_mode_being_left():
    from app.api.mode import _open_position_brief

    st = _state([_Row("AAPL", "LIVE"), _Row("MSFT", "LIVE"), _Row("CRM", "PAPER")])
    brief = await _open_position_brief(st, "LIVE")
    assert brief.count == 2
    assert brief.symbols == ["AAPL", "MSFT"]
    assert brief.virtual is False


@pytest.mark.asyncio
async def test_brief_marks_demo_as_virtual_so_no_alarm_is_raised():
    # DEMO positions have no broker order and no real money behind them;
    # abandoning one is not an event worth a CRITICAL row.
    from app.api.mode import _open_position_brief

    brief = await _open_position_brief(_state([_Row("AAPL", "DEMO")], "DEMO"), "DEMO")
    assert brief.count == 1
    assert brief.virtual is True


@pytest.mark.asyncio
async def test_brief_dedupes_symbols_but_counts_every_row():
    from app.api.mode import _open_position_brief

    st = _state([_Row("AAPL", "LIVE"), _Row("AAPL", "LIVE")])
    brief = await _open_position_brief(st, "LIVE")
    assert brief.count == 2
    assert brief.symbols == ["AAPL"]


@pytest.mark.asyncio
async def test_brief_never_raises_when_the_repo_is_missing_or_broken():
    # It runs on the way out of LIVE; it must never be the reason a switch
    # fails.
    from app.api.mode import _open_position_brief

    assert (await _open_position_brief(SimpleNamespace(), "LIVE")).count == 0

    class _Boom:
        async def list_open(self, **_):
            raise RuntimeError("db gone")

    st = SimpleNamespace(settings=SimpleNamespace(mode="LIVE"), trades_repo=_Boom())
    assert (await _open_position_brief(st, "LIVE")).count == 0


# ───────────────── the standing health signal ─────────────────


def test_orphan_event_is_registered_critical():
    # It must colour the badge, open an incident and reach the alert
    # channel like any other real-money event — not sit in the log.
    from app.api.health import is_critical_audit_action

    assert is_critical_audit_action("MODE_SWITCH_ORPHANED_POSITIONS") is True
