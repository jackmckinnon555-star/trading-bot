"""P.101 review 6 — reconciler regressions pinned.

confirmed#12 — Direction 3 re-opened a CLOSED row while the bot's OWN close
of it was still working at the broker (queued after hours, status
'accepted'): only FILLED sells counted as "sold after entry", so the queued
close was invisible, the row came back OPEN, and the next close() sent a
second liquidation that filled alongside the first. The fix counts this
install's own working close (id in the liquidation ids, status not terminal
no-fill, submitted after entry or with no submitted_at) as a sale.

confirmed#13 — Direction 2 closed an OPEN row from "position gone" while
close() of that same row was still reading back its residual fill, booking
the residual close's price for the whole qty (a bracket leg had already
sold part of it) and fanning the wrong pnl out through on_close. The fix
gives the Reconciler a `close_in_flight(trade_id) -> bool` hook, skips such
rows for the pass, and lifespan / settings.soft_restart wire it to a closure
that reads the executor fresh and calls `executor.close_in_flight`.
"""
from __future__ import annotations

import ast
import textwrap
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from app.db.repos.slippage_repo import SlippageRepo
from app.db.repos.trades_repo import TradesRepo
from app.modules.executor.paper import PaperExecutor
from app.modules.executor.reconciler import Reconciler
from app.modules.risk.sizing import OrderPlan

_BACKEND = Path(__file__).resolve().parents[2]


# ───────────────────────────── shared fakes ─────────────────────────────


def _plan(symbol="AAPL", side="BUY", qty=10):
    return OrderPlan(
        symbol=symbol, side=side, qty=qty, entry_price=100.0,
        stop_price=98.0, target_price=104.0, stop_limit_price=97.9,
        max_hold_seconds=3600, price_tier="MID", atr_stop_mult=1.5,
        atr_target_mult=3.0, hold_mult=1.0, binding_cap="risk",
    )


class _SubmitAlpaca:
    """Accepts the bracket submit (row creation only)."""

    def __init__(self, order_id="ord-x"):
        self._id = order_id

    async def submit_bracket(self, req):
        return SimpleNamespace(id=self._id, legs=[])

    # PAPER submits pass the paper-ceilings gate (needs a big equity).
    async def get_account(self):
        return SimpleNamespace(equity=10_000_000.0)

    async def get_quote(self, symbol):
        return None


class _Broker:
    """The exact Reconciler read surface, plus the recorded liquidation ids
    AlpacaClient keeps for close_position orders."""

    def __init__(self, *, orders=(), positions=(), liquidation_ids=()):
        self.orders = list(orders)
        self.positions = list(positions)
        self.liquidation_order_ids = set(liquidation_ids)

    async def list_orders(self, *, status="all", limit=200):
        return list(self.orders)

    async def list_positions(self):
        return list(self.positions)

    async def get_quote(self, symbol):
        return None


class _AuditRec:
    def __init__(self):
        self.rows: list[tuple[str, dict]] = []

    async def record(self, *, action, user="system", payload=None):
        self.rows.append((action, payload or {}))

    def actions(self):
        return [a for a, _ in self.rows]


def _order(oid, *, symbol="AAPL", side="BUY", qty=10, status="filled",
           price=100.0, filled_at=None, submitted_at=None, legs=(),
           order_type="market", filled_qty=None):
    return SimpleNamespace(
        id=oid, symbol=symbol, side=side, qty=qty, status=status,
        order_type=order_type, filled_avg_price=price, filled_at=filled_at,
        submitted_at=submitted_at if submitted_at is not None else filled_at,
        filled_qty=filled_qty if filled_qty is not None else (
            qty if price is not None else 0
        ),
        legs=list(legs), client_order_id="",
    )


# ───────────── confirmed#12 — Direction 3 vs our own working close ─────────────


_ENTRY_AT = datetime.now(UTC) - timedelta(days=1)


async def _written_before_the_pass(db, trade_id):
    """Clock-robust Direction-3 fixtures: backdate the row's updated_at.

    The P.102 guard skips a position whose row was written at or after the
    pass started (`updated_at >= pass_started`). The fixture's update_fields
    and the pass start are ~3-6 ms apart, and a coarse OS clock (Windows
    GetSystemTimeAsFileTime steps ~15.6 ms) often gives them the same value;
    the whole position was then skipped, so a re-adopt control failed 0 == 1
    and a blocking test passed for the wrong reason. Setting the timestamp
    explicitly (the row was written well before any pass) lets only the rule
    under test decide.
    """
    from app.db.models import TradeModel
    from sqlalchemy import update

    before = datetime.now(UTC).replace(tzinfo=None) - timedelta(minutes=5)
    async with db.session() as s:
        await s.execute(
            update(TradeModel)
            .where(TradeModel.id == int(trade_id))
            .values(updated_at=before)
        )
        await s.commit()
    row = await TradesRepo(db).get(trade_id)
    assert row is not None
    assert row.updated_at == before


async def _closed_row_with_queued_close(db, *, symbol="AAPL", qty=10,
                                        order_id="ord-aapl"):
    """A row close() wrote CLOSED at a quote mark while its close order was
    still queued at the broker (the HUMAN_SELL-after-hours probe)."""
    trades = TradesRepo(db)
    ex = PaperExecutor(
        alpaca=_SubmitAlpaca(order_id), trades=trades,
        slippage=SlippageRepo(db), mode="PAPER",
    )
    res = await ex.submit(_plan(symbol, "BUY", qty), signal_score=0.7,
                          signal_tags=["t"])
    assert res is not None
    await trades.update_fields(
        res.trade_id,
        alpaca_order_id=order_id,
        sm_state="CLOSED",
        status="CLOSED",
        reason="HUMAN_SELL",
        pnl=5.0,
        exit_price=100.5,
        exit_time=datetime.now(UTC).replace(tzinfo=None),
        entry_time=_ENTRY_AT.replace(tzinfo=None),
    )
    await _written_before_the_pass(db, res.trade_id)
    return trades, res.trade_id


def _d3_broker(close_order, *, liquidation_ids=("close-q",)):
    return _Broker(
        orders=[
            _order("ord-aapl", filled_at=_ENTRY_AT),
            close_order,
        ],
        positions=[SimpleNamespace(symbol="AAPL", qty=10)],
        liquidation_ids=liquidation_ids,
    )


def _working_close(status="accepted", *, oid="close-q", submitted_at=None,
                   no_submitted_at=False):
    o = _order(
        oid, side="SELL", status=status, price=None, filled_at=None,
        submitted_at=(
            submitted_at
            if submitted_at is not None
            else _ENTRY_AT + timedelta(hours=6)
        ),
    )
    if no_submitted_at:
        o.submitted_at = None
    return o


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status",
    ["accepted", "new", "pending_new", "held", "partially_filled",
     "ACCEPTED", "Pending_New"],
)
async def test_own_working_close_blocks_readopt(db, status):
    """review 6 #12 — our own close still working at the broker is a sale:
    the CLOSED row is NOT re-opened under it (pre-fix: readopted=1)."""
    trades, tid = await _closed_row_with_queued_close(db)
    audit = _AuditRec()

    out = await Reconciler(
        alpaca=_d3_broker(_working_close(status)), trades=trades,
        audit_logger=audit,
    ).run_once()

    assert out["readopted"] == 0
    row = await trades.get(tid)
    assert row.status == "CLOSED"
    assert row.reason == "HUMAN_SELL"
    assert row.pnl == pytest.approx(5.0)
    assert "RECONCILED_ORPHAN_READOPTED" not in audit.actions()


@pytest.mark.asyncio
async def test_own_working_close_without_submitted_at_blocks_readopt(db):
    """review 6 #12 — an own working close with no submitted_at still counts
    (it cannot be proven older than the entry)."""
    trades, tid = await _closed_row_with_queued_close(db)

    out = await Reconciler(
        alpaca=_d3_broker(_working_close(no_submitted_at=True)),
        trades=trades, audit_logger=_AuditRec(),
    ).run_once()

    assert out["readopted"] == 0
    assert (await trades.get(tid)).status == "CLOSED"


@pytest.mark.asyncio
async def test_repeated_passes_never_readopt_under_queued_close(db):
    """review 6 #12 — the queued close stays working across passes; no pass
    re-opens the row (the probe re-opened it on the first pass)."""
    trades, tid = await _closed_row_with_queued_close(db)
    rec = Reconciler(
        alpaca=_d3_broker(_working_close("accepted")), trades=trades,
        audit_logger=_AuditRec(),
    )

    for _ in range(3):
        out = await rec.run_once()
        assert out["readopted"] == 0
    assert (await trades.get(tid)).status == "CLOSED"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status",
    ["canceled", "expired", "rejected", "cancelled", "CANCELED", "Expired"],
)
async def test_own_close_ended_without_fill_still_readopts(db, status):
    """review 6 #12 control (strengthened) — an own close that ended with no
    fill never sold anything: the P.89 phantom-close re-adopt must still fire,
    whatever the status spelling or case ('cancelled', 'CANCELED')."""
    trades, tid = await _closed_row_with_queued_close(db)
    audit = _AuditRec()

    out = await Reconciler(
        alpaca=_d3_broker(_working_close(status)), trades=trades,
        audit_logger=audit,
    ).run_once()

    assert out["readopted"] == 1
    row = await trades.get(tid)
    assert row.status == "OPEN"
    assert row.pnl is None
    assert "RECONCILED_ORPHAN_READOPTED" in audit.actions()


@pytest.mark.asyncio
async def test_foreign_working_sell_does_not_block_readopt(db):
    """review 6 #12 scope — only THIS install's recorded close counts while
    working; an unprovable working sell (not in the liquidation ids) does not
    hide a naked orphan."""
    trades, tid = await _closed_row_with_queued_close(db)

    out = await Reconciler(
        alpaca=_d3_broker(_working_close("accepted", oid="someone-else")),
        trades=trades, audit_logger=_AuditRec(),
    ).run_once()

    assert out["readopted"] == 1
    assert (await trades.get(tid)).status == "OPEN"


@pytest.mark.asyncio
async def test_own_working_close_submitted_before_entry_does_not_block(db):
    """review 6 #12 scope — a working own close submitted BEFORE this row's
    entry is not a sale of this position; re-adopt still fires."""
    trades, tid = await _closed_row_with_queued_close(db)
    stale = _working_close(
        "accepted", submitted_at=_ENTRY_AT - timedelta(hours=2)
    )

    out = await Reconciler(
        alpaca=_d3_broker(stale), trades=trades, audit_logger=_AuditRec(),
    ).run_once()

    assert out["readopted"] == 1
    assert (await trades.get(tid)).status == "OPEN"


@pytest.mark.asyncio
async def test_own_working_close_known_only_from_persisted_ids_blocks(db):
    """review 6 #12 (strengthened) — after a restart the broker client's
    in-memory liquidation set is empty; the own close is proven only by the
    persisted engine_state 'reconciler_liquidation_order_ids', and that alone
    must still block the re-adopt. Review 8 (strengthened): a second pass with
    a new in-memory close pins the saved list as the ordered union. Review 9:
    the saved id sorts AFTER the new one, so only insertion order (not a
    sorted union) gives the expected list."""
    from app.db.repos.engine_state_repo import EngineStateRepo

    trades, tid = await _closed_row_with_queued_close(db)
    state = EngineStateRepo(db)
    await state.set("reconciler_liquidation_order_ids", ["zz-close-q"])
    audit = _AuditRec()
    broker = _d3_broker(_working_close("accepted", oid="zz-close-q"),
                        liquidation_ids=())
    assert broker.liquidation_order_ids == set()
    assert sorted(["zz-close-q", "new-close"]) != ["zz-close-q", "new-close"]
    rec = Reconciler(
        alpaca=broker, trades=trades, audit_logger=audit,
        engine_state_repo=state,
    )

    out = await rec.run_once()

    assert out["readopted"] == 0
    row = await trades.get(tid)
    assert row.status == "CLOSED"
    assert row.pnl == pytest.approx(5.0)
    assert "RECONCILED_ORPHAN_READOPTED" not in audit.actions()
    assert await state.get("reconciler_liquidation_order_ids") == ["zz-close-q"]

    # A close this process sends later is appended to the saved history,
    # never written over it (a write of only the new ids would forget
    # 'zz-close-q' at the next restart), and the saved order is kept.
    broker.liquidation_order_ids = {"new-close"}
    out = await rec.run_once()

    assert out["readopted"] == 0
    assert (await trades.get(tid)).status == "CLOSED"
    assert await state.get("reconciler_liquidation_order_ids") == [
        "zz-close-q", "new-close",
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["FILLED", "Filled", "CLOSED"])
async def test_later_sale_status_case_does_not_matter(db, status):
    """review 6 #12 (strengthened) — the status is compared lowercased: an
    uppercase 'FILLED' sale after entry still blocks the re-adopt (pre-fix
    the raw status was compared, so 'FILLED' re-opened the row)."""
    trades, tid = await _closed_row_with_queued_close(db)
    sale = _order(
        "foreign-sell", side="SELL", status=status, price=101.0,
        filled_at=_ENTRY_AT + timedelta(hours=2),
    )

    out = await Reconciler(
        alpaca=_d3_broker(sale, liquidation_ids=()), trades=trades,
        audit_logger=_AuditRec(),
    ).run_once()

    assert out["readopted"] == 0
    assert (await trades.get(tid)).status == "CLOSED"


# ───────────── confirmed#13 — Direction 2 skips a row close() is closing ─────────────


_E13 = datetime.now(UTC) - timedelta(hours=3)


async def _open_entered_row(db, *, order_id="ord-13", qty=10):
    trades = TradesRepo(db)
    ex = PaperExecutor(
        alpaca=_SubmitAlpaca(order_id), trades=trades,
        slippage=SlippageRepo(db), mode="PAPER",
    )
    res = await ex.submit(_plan("AAPL", "BUY", qty), signal_score=0.7,
                          signal_tags=["t"])
    assert res is not None
    await trades.update_fields(
        res.trade_id, sm_state="ENTERED", entry_price=100.0,
        entry_time=_E13.replace(tzinfo=None),
    )
    return ex, trades, res.trade_id


def _residual_close_broker():
    """Long 10 @ 100; the stop leg sold 6 @ 95 and was canceled by close();
    close()'s residual close for 4 filled @ 101; the position is flat."""
    stop_leg = _order(
        "leg-sl", side="SELL", status="canceled", price=95.0, qty=10,
        filled_qty=6, order_type="stop", filled_at=_E13 + timedelta(hours=1),
    )
    entry = _order("ord-13", filled_at=_E13, legs=[stop_leg])
    residual = _order(
        "close-r", side="SELL", qty=4, price=101.0,
        filled_at=_E13 + timedelta(hours=2),
    )
    return _Broker(orders=[entry, residual], positions=[],
                   liquidation_ids=("close-r",))


class _OnClose:
    def __init__(self):
        self.rows = []

    async def __call__(self, row):
        self.rows.append(row)


@pytest.mark.asyncio
async def test_external_close_skipped_while_close_in_flight(db):
    """review 6 #13 — a row whose close() is running is left alone: no
    RECONCILED_EXTERNAL close at the residual's price, no on_close fan-out
    (pre-fix: CLOSED exit 101, pnl +10 for all 10 shares)."""
    _ex, trades, tid = await _open_entered_row(db)
    seen: list = []
    rec = Reconciler(alpaca=_residual_close_broker(), trades=trades,
                     audit_logger=_AuditRec())
    on_close = _OnClose()
    rec.on_close = on_close
    rec.close_in_flight = lambda t: (seen.append(t), True)[1]

    out = await rec.run_once()

    assert out["external_closed"] == 0
    assert out["exits_closed"] == 0
    row = await trades.get(tid)
    assert row.status == "OPEN"
    assert row.pnl is None
    assert row.exit_price is None
    assert on_close.rows == []
    assert tid in seen


@pytest.mark.asyncio
async def test_external_close_proceeds_when_no_close_in_flight(db):
    """review 6 #13 control — with no close running the orphan close books as
    before (P.56 external close from the own residual fill)."""
    _ex, trades, tid = await _open_entered_row(db)
    rec = Reconciler(alpaca=_residual_close_broker(), trades=trades,
                     audit_logger=_AuditRec())
    on_close = _OnClose()
    rec.on_close = on_close
    rec.close_in_flight = lambda t: False

    out = await rec.run_once()

    assert out["external_closed"] == 1
    row = await trades.get(tid)
    assert row.status == "CLOSED"
    assert row.reason == "RECONCILED_EXTERNAL"
    assert row.exit_price == pytest.approx(101.0)
    assert [r.id for r in on_close.rows] == [tid]


@pytest.mark.asyncio
async def test_exit_leg_recovery_also_skipped_while_close_in_flight(db):
    """review 6 #13 — the skip sits at the top of the Direction-2 row loop, so
    path (c) (a filled bracket leg) waits for the running close too."""
    _ex, trades, tid = await _open_entered_row(db, order_id="ord-13c")
    leg = _order("leg-sl-c", side="SELL", price=97.0, order_type="stop",
                 filled_at=_E13 + timedelta(hours=1))
    broker = _Broker(
        orders=[_order("ord-13c", filled_at=_E13, legs=[leg])],
        positions=[SimpleNamespace(symbol="AAPL", qty=10)],
    )
    rec = Reconciler(alpaca=broker, trades=trades, audit_logger=_AuditRec())

    rec.close_in_flight = lambda t: True
    out = await rec.run_once()
    assert out["exits_closed"] == 0
    assert (await trades.get(tid)).status == "OPEN"

    # The close finished without booking it → the next pass reconciles it.
    rec.close_in_flight = lambda t: False
    out = await rec.run_once()
    assert out["exits_closed"] == 1
    row = await trades.get(tid)
    assert row.status == "CLOSED"
    assert row.reason == "STOP"


@pytest.mark.asyncio
async def test_raising_close_in_flight_never_blocks_the_pass(db):
    """review 6 #13 — a broken hook fails open (treated as 'not closing'):
    reconciliation still runs rather than freezing the row forever."""
    _ex, trades, tid = await _open_entered_row(db)
    rec = Reconciler(alpaca=_residual_close_broker(), trades=trades,
                     audit_logger=_AuditRec())

    def _boom(_tid):
        raise RuntimeError("executor gone")

    rec.close_in_flight = _boom
    out = await rec.run_once()

    assert out["external_closed"] == 1
    assert (await trades.get(tid)).status == "CLOSED"


def test_reconciler_hook_defaults_to_none():
    """review 6 #13 — unwired (tests, DEMO) the hook is None and changes
    nothing."""
    rec = Reconciler(alpaca=_Broker(), trades=SimpleNamespace())
    assert rec.close_in_flight is None
    assert rec._close_running(SimpleNamespace(id=1)) is False


# ───────────── confirmed#13 — lifespan / soft_restart wiring ─────────────


def _wired_closure(rel_path: str, globals_: dict):
    """Find `reconciler.close_in_flight = <name>` in the module source and
    exec that nested def standalone so its real body can be exercised."""
    path = _BACKEND / rel_path
    src = path.read_text(encoding="utf-8")
    tree = ast.parse(src)
    names = [
        node.value.id
        for node in ast.walk(tree)
        if isinstance(node, ast.Assign)
        and isinstance(node.value, ast.Name)
        and any(
            isinstance(tg, ast.Attribute)
            and tg.attr == "close_in_flight"
            and isinstance(tg.value, ast.Name)
            and tg.value.id == "reconciler"
            for tg in node.targets
        )
    ]
    assert len(names) == 1, (
        f"{rel_path} must wire reconciler.close_in_flight exactly once "
        f"(found {names})"
    )
    defs = [
        n for n in ast.walk(tree)
        if isinstance(n, ast.FunctionDef) and n.name == names[0]
    ]
    assert len(defs) == 1, f"{names[0]} def not found in {rel_path}"
    fn_src = textwrap.dedent(ast.get_source_segment(src, defs[0]))
    ns = dict(globals_)
    exec(compile(fn_src, str(path), "exec"), ns)  # noqa: S102 — test-only
    return ns[names[0]]


class _Exec:
    def __init__(self, closing=()):
        self.closing = set(closing)
        self.calls: list = []

    def close_in_flight(self, tid):
        self.calls.append(tid)
        return tid in self.closing


@pytest.mark.parametrize(
    ("rel_path", "state_name"),
    [("app/lifespan.py", "app"), ("app/api/settings.py", "state")],
)
def test_close_in_flight_wiring_reads_executor_fresh(rel_path, state_name):
    """review 6 #13 wiring — both lifespan and soft_restart wire the hook to
    the CURRENT executor's close_in_flight (pre-fix: never wired)."""
    boot = _Exec(closing={1})
    st = SimpleNamespace(executor=boot)
    holder = SimpleNamespace(state=st) if state_name == "app" else st
    fn = _wired_closure(
        rel_path, {state_name: holder, "paper_executor": _Exec(closing={99})}
    )

    assert fn(1) is True
    assert fn(2) is False
    assert boot.calls == [1, 2]

    # A soft_restart swaps the executor — the hook follows it.
    rebuilt = _Exec(closing={2})
    st.executor = rebuilt
    assert fn(2) is True
    assert fn(1) is False
    assert rebuilt.calls == [2, 1]


@pytest.mark.parametrize(
    ("rel_path", "state_name"),
    [("app/lifespan.py", "app"), ("app/api/settings.py", "state")],
)
def test_close_in_flight_wiring_fallbacks(rel_path, state_name):
    """review 6 #13 wiring — no executor on state falls back to the local
    paper_executor; an executor without the method reads as not closing."""
    st = SimpleNamespace(executor=None)
    holder = SimpleNamespace(state=st) if state_name == "app" else st
    local = _Exec(closing={7})
    fn = _wired_closure(rel_path, {state_name: holder, "paper_executor": local})

    assert fn(7) is True
    assert local.calls == [7]

    st.executor = SimpleNamespace()  # no close_in_flight attribute
    assert fn(7) is False


# Enclosing `if <name> is not None:` guards the wiring may sit under. Lifespan
# builds and nulls `reconciler` and `orchestrator` together (one try whose
# except clears both), so its `if orchestrator is not None:` block always
# runs when a reconciler exists.
_WIRING_GUARDS = {
    "app/lifespan.py": frozenset({"reconciler", "orchestrator"}),
    "app/api/settings.py": frozenset({"reconciler"}),
}

_FN_NODES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)


def _close_in_flight_wiring_problems(src: str, guards: frozenset) -> list[str]:
    """Why `reconciler.close_in_flight = ...` might NOT run on the reconciler
    the function builds and stores. Empty list = wired unconditionally."""
    tree = ast.parse(src)
    parent: dict = {}
    for node in ast.walk(tree):
        for field, value in ast.iter_fields(node):
            if isinstance(value, list):
                for i, child in enumerate(value):
                    if isinstance(child, ast.AST):
                        parent[child] = (node, field, i)
            elif isinstance(value, ast.AST):
                parent[value] = (node, field, None)

    def enclosing_fn(node):
        cur = parent.get(node, (None,))[0]
        while cur is not None and not isinstance(cur, _FN_NODES):
            cur = parent.get(cur, (None,))[0]
        return cur

    wires = [
        n for n in ast.walk(tree)
        if isinstance(n, ast.Assign)
        and any(
            isinstance(tg, ast.Attribute) and tg.attr == "close_in_flight"
            and isinstance(tg.value, ast.Name) and tg.value.id == "reconciler"
            for tg in n.targets
        )
    ]
    if len(wires) != 1:
        return [f"expected one reconciler.close_in_flight wiring, found {len(wires)}"]
    wire = wires[0]
    fn = enclosing_fn(wire)
    if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return ["the wiring is not in a function body"]
    own = [n for n in ast.walk(fn) if enclosing_fn(n) is fn]
    problems: list[str] = []

    if not any(
        isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
        and n.func.id == "Reconciler" and n.lineno < wire.lineno
        for n in own
    ):
        problems.append("no Reconciler( built before the wiring in its function")

    stores = [
        n for n in own
        if isinstance(n, ast.Assign) and n.lineno < wire.lineno
        and isinstance(n.value, ast.Name) and n.value.id == "reconciler"
        and any(
            isinstance(tg, ast.Attribute) and tg.attr == "reconciler"
            for tg in n.targets
        )
    ]
    if not stores:
        problems.append("no <state>.reconciler = reconciler before the wiring")
        return problems
    store = max(stores, key=lambda n: n.lineno)
    s_parent, s_field, s_idx = parent[store]

    node = wire
    while True:
        p, field, idx = parent[node]
        if p is s_parent and field == s_field:
            if idx <= s_idx:
                problems.append("the wiring precedes the stored reconciler")
            break
        if p is fn or p is None:
            problems.append(
                "the wiring is not in the statement list that stores the "
                "reconciler"
            )
            break
        guard_ok = (
            isinstance(p, ast.If) and field == "body"
            and isinstance(p.test, ast.Compare)
            and isinstance(p.test.left, ast.Name)
            and p.test.left.id in guards
            and len(p.test.ops) == 1
            and isinstance(p.test.ops[0], ast.IsNot)
            and isinstance(p.test.comparators[0], ast.Constant)
            and p.test.comparators[0].value is None
        )
        plain_block = (
            isinstance(p, (ast.Try, ast.With, ast.AsyncWith)) and field == "body"
        )
        if not (guard_ok or plain_block):
            problems.append(
                f"the wiring is conditional: under {type(p).__name__}.{field} "
                f"(line {getattr(p, 'lineno', '?')})"
            )
        node = p

    if any(
        isinstance(n, ast.Name) and n.id == "reconciler"
        and isinstance(n.ctx, ast.Store)
        and store.lineno < n.lineno < wire.lineno
        for n in own
    ):
        problems.append("`reconciler` is rebound between the store and the wiring")

    # Review 8 — an early exit between the store and the wiring leaves a
    # stored reconciler unwired (`if reconciler is not None: return`, or a
    # `raise` earlier in the try body that holds the wiring). A `return`
    # anywhere in the function's own scope counts; a `raise` counts unless it
    # sits in an except handler (a re-raise fails the whole build).
    def in_handler(node) -> bool:
        cur = parent.get(node, (None,))[0]
        while cur is not None and cur is not fn:
            if isinstance(cur, ast.ExceptHandler):
                return True
            cur = parent.get(cur, (None,))[0]
        return False

    for n in own:
        if not isinstance(n, (ast.Return, ast.Raise)):
            continue
        if not store.lineno < n.lineno < wire.lineno:
            continue
        if isinstance(n, ast.Return) or not in_handler(n):
            problems.append(
                f"an early {type(n).__name__.lower()} (line {n.lineno}) "
                "between the store and the wiring can skip it"
            )

    # Review 8 — the one assignment must also be the last word: no
    # setattr/delattr of close_in_flight on the reconciler anywhere.
    for n in ast.walk(tree):
        if (
            isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
            and n.func.id in ("setattr", "delattr") and len(n.args) >= 2
            and isinstance(n.args[0], ast.Name) and n.args[0].id == "reconciler"
            and isinstance(n.args[1], ast.Constant)
            and n.args[1].value == "close_in_flight"
        ):
            problems.append(
                f"{n.func.id}(reconciler, 'close_in_flight', ...) at line "
                f"{n.lineno} overrides the wiring"
            )
    return problems


@pytest.mark.parametrize("rel_path", ["app/lifespan.py", "app/api/settings.py"])
def test_close_in_flight_wiring_runs_whenever_the_reconciler_is_stored(rel_path):
    """review 6 #13 wiring (strengthened) — the hook assignment is not
    skippable: no enclosing If/While/For/except/else other than a
    `reconciler is not None` style guard, and it follows the Reconciler(
    build and the `<state>.reconciler = reconciler` store in the same block
    (an `if False:`-wrapped wiring passed the closure-only tests)."""
    src = (_BACKEND / rel_path).read_text(encoding="utf-8")
    assert _close_in_flight_wiring_problems(src, _WIRING_GUARDS[rel_path]) == []


_WIRE_OK = """
async def boot(app):
    reconciler = Reconciler(alpaca=None)
    app.state.reconciler = reconciler
    if reconciler is not None:
        def _cif(tid):
            return False
{wire}
"""


@pytest.mark.parametrize(
    ("wire", "ok"),
    [
        ("        reconciler.close_in_flight = _cif", True),
        ("        if False:\n            reconciler.close_in_flight = _cif", False),
        ("        if reconciler is None:\n"
         "            reconciler.close_in_flight = _cif", False),
        ("        try:\n            pass\n        except Exception:\n"
         "            reconciler.close_in_flight = _cif", False),
        ("        for _ in ():\n            reconciler.close_in_flight = _cif",
         False),
        ("        def _never():\n            reconciler.close_in_flight = _cif",
         False),
        ("        reconciler = None\n        reconciler.close_in_flight = _cif",
         False),
    ],
    ids=["plain", "if-false", "wrong-guard", "except", "for", "nested-def",
         "rebound"],
)
def test_wiring_checker_rejects_skippable_wiring(wire, ok):
    """review 6 #13 wiring (strengthened) — the AST checker itself flags the
    mutants a closure-only test let through."""
    problems = _close_in_flight_wiring_problems(
        _WIRE_OK.format(wire=wire), frozenset({"reconciler"})
    )
    assert (problems == []) is ok, problems


def test_wiring_checker_rejects_wiring_before_the_store():
    """review 6 #13 wiring (strengthened) — a hook set before the reconciler
    is built/stored is flagged."""
    src = (
        "async def boot(app):\n"
        "    reconciler = object()\n"
        "    reconciler.close_in_flight = None\n"
        "    reconciler = Reconciler(alpaca=None)\n"
        "    app.state.reconciler = reconciler\n"
    )
    assert _close_in_flight_wiring_problems(src, frozenset({"reconciler"}))


@pytest.mark.parametrize(
    ("wire", "ok"),
    [
        ("        if reconciler is not None:\n            return\n"
         "        reconciler.close_in_flight = _cif", False),
        ("        return\n        reconciler.close_in_flight = _cif", False),
        ("        raise RuntimeError('x')\n"
         "        reconciler.close_in_flight = _cif", False),
        ("        try:\n            raise RuntimeError('x')\n"
         "            reconciler.close_in_flight = _cif\n"
         "        except Exception:\n            pass", False),
        ("        reconciler.close_in_flight = _cif\n"
         "        setattr(reconciler, 'close_in_flight', None)", False),
        ("        try:\n            pass\n        except Exception:\n"
         "            raise\n        reconciler.close_in_flight = _cif", True),
        ("        def _other():\n            return None\n"
         "        reconciler.close_in_flight = _cif", True),
    ],
    ids=["cond-return", "return", "raise", "try-body-raise", "setattr-after",
         "handler-reraise-ok", "nested-def-return-ok"],
)
def test_wiring_checker_rejects_an_early_exit_before_the_wiring(wire, ok):
    """review 6 #13 wiring (review 8 strengthened) — early return/raise between the store and the wiring, or a later setattr, is flagged."""
    problems = _close_in_flight_wiring_problems(
        _WIRE_OK.format(wire=wire), frozenset({"reconciler"})
    )
    assert (problems == []) is ok, problems


@pytest.mark.asyncio
async def test_real_executor_claim_blocks_reconciler_close(db):
    """review 6 #13 end-to-end — the lifespan closure over a real
    PaperExecutor: while its close claim is held the reconciler leaves the
    row alone; once released, the next pass closes it."""
    ex, trades, tid = await _open_entered_row(db)
    fn = _wired_closure(
        "app/lifespan.py",
        {"app": SimpleNamespace(state=SimpleNamespace(executor=ex)),
         "paper_executor": None},
    )
    rec = Reconciler(alpaca=_residual_close_broker(), trades=trades,
                     audit_logger=_AuditRec())
    rec.close_in_flight = fn

    assert ex.try_claim_close(tid) is True
    try:
        out = await rec.run_once()
        assert out["external_closed"] == 0
        assert (await trades.get(tid)).status == "OPEN"
    finally:
        ex.release_close(tid)

    out = await rec.run_once()
    assert out["external_closed"] == 1
    assert (await trades.get(tid)).status == "CLOSED"
