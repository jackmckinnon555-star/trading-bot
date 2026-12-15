"""P.100 P0.2 + P0.3 — the emergency flatten survives a hang, and only ever
closes the running mode's book.

P0.2. The old sequence cancelled the protective stop and target legs of
EVERY symbol first, then closed the rows one at a time. A hang on row 1
therefore meant rows 2..N were never submitted — naked positions, after
the app had already removed their broker-side protection — and
`POST /api/control/kill` never returned at all.

The flatten now:
  * engages the kill STATE before any broker I/O (entry-blocking is local
    and free; flattening is remote and fallible — they must not share a
    fate);
  * interleaves per symbol: cancel THIS row's legs, close THIS row. A hang
    leaves every remaining position still protected by its live stop;
  * never re-submits a timed-out close (the call may well have reached
    Alpaca — re-closing a position that did close opens a short);
  * stops on a phase budget checked BETWEEN rows, never mid-call, and
    counts the rows it never reached as unverified.

P0.3. `_own_book()` read EVERY mode's OPEN rows. In LIVE that meant the
two stale PAPER rows on the operator's instance would have been submitted
as real-money closes against whatever the live account happened to hold.
"""
from __future__ import annotations

import asyncio
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.modules.executor.kill_switch import KillSwitch
from app.modules.market_data.alpaca_client import BrokerCallTimeout


def _row(symbol: str, qty: int = 10):
    return SimpleNamespace(symbol=symbol, qty=qty)


class _Repo:
    """Records how `list_open` was scoped."""

    def __init__(self, rows, *, accepts_source: bool = True):
        self._rows = list(rows)
        self.source_seen: list[str | None] = []
        self._accepts_source = accepts_source

    async def list_open(self, **kwargs):
        if not self._accepts_source and "source" in kwargs:
            raise TypeError("list_open() got an unexpected keyword 'source'")
        self.source_seen.append(kwargs.get("source"))
        return list(self._rows)


class _Broker:
    """Broker fake that records the ORDER of cancels and closes."""

    def __init__(self, *, hang_symbols=(), orders=(), close_delay_s=0.0):
        self.events: list[tuple[str, str]] = []  # (kind, symbol/oid)
        self.close_calls: list[tuple[str, int]] = []
        self.canceled: list[str] = []
        self._hang = set(hang_symbols)
        self._orders = list(orders)
        self._close_delay_s = close_delay_s
        self._n = 0

    async def list_orders(self, *, status="all", limit=100):
        return list(self._orders)

    async def cancel_order(self, oid):
        self.canceled.append(str(oid))
        self.events.append(("cancel", str(oid)))

    async def close_position(self, symbol, qty=None):
        self.events.append(("close", symbol))
        self.close_calls.append((symbol, int(qty or 0)))
        if symbol in self._hang:
            raise BrokerCallTimeout(f"close_position hung on {symbol}")
        if self._close_delay_s:
            await asyncio.sleep(self._close_delay_s)
        self._n += 1
        return SimpleNamespace(id=f"close-{self._n}")

    async def get_order(self, oid, *, nested=False):
        return SimpleNamespace(status="filled", filled_qty=10)

    async def list_positions(self):
        return []


def _ks(broker, repo=None, *, mode="LIVE", executor=None) -> KillSwitch:
    ks = KillSwitch(
        alpaca=broker,  # type: ignore[arg-type]
        trades_repo=repo,
        mode=mode,
        executor=executor,
    )
    ks._verify_delay_s = 0.0
    return ks


def _order(oid: str, *, symbol: str, coid: str):
    return SimpleNamespace(id=oid, symbol=symbol, client_order_id=coid)


def _our_prefix() -> str:
    from app.modules.market_data.alpaca_client import _instance_tag

    return f"tra-{_instance_tag()}-"


# ───────────────────── P0.2 — the flatten survives a hang ─────────────────


@pytest.mark.asyncio
async def test_a_hung_close_does_not_block_the_remaining_rows():
    broker = _Broker(hang_symbols={"AAA"})
    repo = _Repo([_row("AAA"), _row("BBB"), _row("CCC")])
    res = await _ks(broker, repo).engage(reason="TEST")
    assert [s for s, _ in broker.close_calls] == ["AAA", "BBB", "CCC"]
    assert res["timeouts"] == 1
    assert res["positions_closed"] == 2  # BBB + CCC actually submitted


@pytest.mark.asyncio
async def test_a_hung_row_leaves_the_later_rows_stops_untouched():
    """The whole point of the interleave: BBB's protective leg must still
    be live at the broker while AAA is hanging."""
    p = _our_prefix()
    orders = [
        _order("o-aaa", symbol="AAA", coid=p + "a"),
        _order("o-bbb", symbol="BBB", coid=p + "b"),
    ]
    broker = _Broker(hang_symbols={"AAA"}, orders=orders)
    repo = _Repo([_row("AAA"), _row("BBB")])
    await _ks(broker, repo).engage(reason="TEST")
    # AAA's cancel precedes AAA's close; BBB's cancel comes only AFTER
    # AAA's close was attempted — never before it.
    assert broker.events[0] == ("cancel", "o-aaa")
    assert broker.events[1] == ("close", "AAA")
    assert broker.events[2] == ("cancel", "o-bbb")
    assert broker.events[3] == ("close", "BBB")


@pytest.mark.asyncio
async def test_a_timed_out_close_is_never_resubmitted():
    """Re-submitting a close that may have reached Alpaca would open a
    short at real money."""
    broker = _Broker(hang_symbols={"AAA"})
    repo = _Repo([_row("AAA")])
    res = await _ks(broker, repo).engage(reason="TEST")
    assert broker.close_calls == [("AAA", 10)]  # exactly once
    assert res["retries"] == 0
    assert res["timeouts"] == 1
    assert res["unverified"] == 1


@pytest.mark.asyncio
async def test_the_kill_state_engages_before_any_broker_io():
    """Entry-blocking is local and free; flattening is remote and
    fallible. A broker that never answers must not leave the engine
    accepting new entries."""
    seen: list[bool] = []

    class _Watcher(_Broker):
        async def close_position(self, symbol, qty=None):
            seen.append(ks.killed)
            return await super().close_position(symbol, qty=qty)

    broker = _Watcher()
    repo = _Repo([_row("AAA")])
    ks = _ks(broker, repo)
    await ks.engage(reason="TEST")
    assert seen == [True]


@pytest.mark.asyncio
async def test_kill_paused_is_persisted_before_broker_io():
    persisted: list[bool] = []

    class _State:
        async def set(self, key, value):
            persisted.append(bool(value.get("killed")))

    seen_at_close: list[list[bool]] = []

    class _Watcher(_Broker):
        async def close_position(self, symbol, qty=None):
            # P.100 review C26 — RECORD, don't assert: an AssertionError in
            # here is an Exception, which the flatten's own `except` swallowed
            # (logged as kill.close_own_err) — so this test could never fail.
            seen_at_close.append(list(persisted))
            return await super().close_position(symbol, qty=qty)

    ks = KillSwitch(
        alpaca=_Watcher(),  # type: ignore[arg-type]
        trades_repo=_Repo([_row("AAA")]),
        engine_state_repo=_State(),
        mode="LIVE",
    )
    ks._verify_delay_s = 0.0
    res = await ks.engage(reason="TEST")
    assert seen_at_close == [[True]], "kill not persisted before the flatten"
    assert res["unverified"] == 0


@pytest.mark.asyncio
async def test_budget_expiry_leaves_the_rest_not_attempted_and_unverified(
    monkeypatch,
):
    import app.modules.executor.kill_switch as ksm

    monkeypatch.setattr(ksm, "KILL_FLATTEN_BUDGET_S", 0.01)
    broker = _Broker(close_delay_s=0.05)
    repo = _Repo([_row("A"), _row("B"), _row("C"), _row("D")])
    res = await _ks(broker, repo).engage(reason="TEST")
    assert res["budget_expired"] is True
    assert res["not_attempted"] >= 1
    # Rows we never reached can never read as "flat".
    assert res["unverified"] >= res["not_attempted"]


@pytest.mark.asyncio
async def test_the_budget_is_checked_between_rows_never_mid_call(monkeypatch):
    """A slow broker may be cut short; a slow single CALL is never
    interrupted, because an abandoned close is the one thing we cannot
    safely retry."""
    import app.modules.executor.kill_switch as ksm

    monkeypatch.setattr(ksm, "KILL_FLATTEN_BUDGET_S", 0.01)
    broker = _Broker(close_delay_s=0.05)
    res = await _ks(broker, _Repo([_row("A")])).engage(reason="TEST")
    assert broker.close_calls == [("A", 10)]
    assert res["positions_closed"] == 1
    assert res["not_attempted"] == 0


@pytest.mark.asyncio
async def test_engage_reports_the_full_outcome_shape():
    broker = _Broker(hang_symbols={"AAA"})
    repo = _Repo([_row("AAA"), _row("BBB")])
    res = await _ks(broker, repo).engage(reason="TEST")
    for key in (
        "timeouts",
        "not_attempted",
        "budget_expired",
        "cancel_timeouts",
        "unverified",
        "own_book_unscoped",
    ):
        assert key in res, key


@pytest.mark.asyncio
async def test_a_clean_flatten_still_reports_complete():
    broker = _Broker()
    repo = _Repo([_row("AAA"), _row("BBB")])
    res = await _ks(broker, repo).engage(reason="TEST")
    assert res["unverified"] == 0
    assert res["timeouts"] == 0
    assert res["not_attempted"] == 0
    assert res["budget_expired"] is False


# ───────────────────────── P0.3 — mode scoping ────────────────────────────


@pytest.mark.asyncio
async def test_a_live_kill_reads_only_live_rows():
    repo = _Repo([_row("AAA")])
    res = await _ks(_Broker(), repo, mode="LIVE").engage(reason="TEST")
    assert repo.source_seen == ["LIVE"]
    assert res["own_book_unscoped"] is False


@pytest.mark.asyncio
async def test_stale_paper_rows_are_invisible_to_a_live_kill():
    """The operator's actual instance: two stale PAPER rows left open.
    A LIVE kill must not submit real-money closes for them."""

    class _ModeRepo:
        def __init__(self):
            self.rows = {
                "PAPER": [_row("SPY", 1), _row("IWM", 27)],
                "LIVE": [],
            }

        async def list_open(self, *, symbol=None, source=None):
            return list(self.rows.get(source, []))

    broker = _Broker()
    res = await _ks(broker, _ModeRepo(), mode="LIVE").engage(reason="TEST")
    assert broker.close_calls == []
    assert res["own_rows"] == 0


@pytest.mark.asyncio
async def test_unknown_mode_keeps_the_unscoped_read_and_says_so():
    """A kill must never close NOTHING because the mode was unknown — but
    the operator has to be told the scope was not applied."""
    repo = _Repo([_row("AAA")])
    res = await _ks(_Broker(), repo, mode=None).engage(reason="TEST")
    assert repo.source_seen == [None]
    assert res["own_book_unscoped"] is True
    assert res["positions_closed"] == 1


@pytest.mark.asyncio
async def test_a_repo_without_the_source_kwarg_degrades_to_unscoped():
    repo = _Repo([_row("AAA")], accepts_source=False)
    res = await _ks(_Broker(), repo, mode="LIVE").engage(reason="TEST")
    assert res["own_book_unscoped"] is True
    assert res["positions_closed"] == 1


def test_every_production_kill_switch_is_constructed_with_a_mode():
    """Structural guard: a construction site added later without `mode=`
    silently re-opens the cross-book hole."""
    root = Path(__file__).resolve().parents[2] / "app"
    sites = 0
    for path in root.rglob("*.py"):
        src = path.read_text(encoding="utf-8", errors="replace")
        for m in re.finditer(r"KillSwitch\(", src):
            # Balance parens from the call's opening bracket.
            i = m.end() - 1
            depth = 0
            for j in range(i, len(src)):
                if src[j] == "(":
                    depth += 1
                elif src[j] == ")":
                    depth -= 1
                    if depth == 0:
                        break
            call = src[m.end() : j]
            sites += 1
            assert "mode=" in call, f"{path.name}: KillSwitch( without mode="
    assert sites >= 3, f"expected the 3 known construction sites, saw {sites}"


# ───────────── KILL_SWITCH_INCOMPLETE — the honesty surface ────────────────


def test_kill_incomplete_predicate():
    from app.modules.risk.daily_loss_breaker import _kill_incomplete

    assert _kill_incomplete({"unverified": 2}) is True
    assert _kill_incomplete({"unverified": 0}) is False
    # Verify could not run, and we DID have rows to close.
    assert _kill_incomplete({"unverified": None, "own_rows": 3}) is True
    assert _kill_incomplete({"unverified": None, "own_rows": 0}) is False
    # Legacy switch without the field.
    assert _kill_incomplete({"timeouts": 1}) is True
    assert _kill_incomplete({"budget_expired": True}) is True
    assert _kill_incomplete({}) is False


def test_kill_switch_incomplete_is_a_critical_audit_action():
    from app.api.health import is_critical_audit_action

    assert is_critical_audit_action("KILL_SWITCH_INCOMPLETE") is True


@pytest.mark.asyncio
async def test_breaker_path_audits_an_incomplete_flatten():
    from app.modules.risk.daily_loss_breaker import build_daily_loss_breaker

    rows = []

    class _Audit:
        async def record(self, *, action, user, payload):
            rows.append((action, user, payload))

    class _KS:
        async def engage(self, *, reason):
            return {"unverified": 2, "timeouts": 1, "own_rows": 3}

    class _Orch:
        async def pause(self):
            return None

    b = build_daily_loss_breaker(
        kill_switch=_KS(), orchestrator=_Orch(), audit_logger=_Audit()
    )
    await b.engage_kill("DAILY_LOSS_5PCT")
    assert [a for a, _, _ in rows] == ["KILL_SWITCH_INCOMPLETE"]
    assert rows[0][2]["timeouts"] == 1


@pytest.mark.asyncio
async def test_breaker_path_stays_quiet_on_a_clean_flatten():
    from app.modules.risk.daily_loss_breaker import build_daily_loss_breaker

    rows = []

    class _Audit:
        async def record(self, *, action, user, payload):
            rows.append(action)

    class _KS:
        async def engage(self, *, reason):
            return {"unverified": 0, "own_rows": 2}

    class _Orch:
        async def pause(self):
            return None

    b = build_daily_loss_breaker(
        kill_switch=_KS(), orchestrator=_Orch(), audit_logger=_Audit()
    )
    await b.engage_kill("DAILY_LOSS_5PCT")
    assert rows == []
