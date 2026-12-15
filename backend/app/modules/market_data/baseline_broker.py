"""BaselineBroker — per-book virtual broker for the P.41.H baseline subsystem.

Unlike `DemoBroker` (which IS the broker when mode=DEMO), this class
runs alongside whatever the primary broker is. Each strategy gets its
own virtual book, and this broker namespaces orders + positions by
`book_id` so multiple strategies' virtual books are fully isolated.

Design:
  * Submit a `BracketRequest` against `(book_id, symbol)` → virtual
    OrderRef stored in-memory.
  * `tick()` is called by the BaselineRunner; it marks each open virtual
    order to the latest REAL market price (5-min bar close, falling back to
    the latest daily close) and decides whether it hit stop / target /
    max-hold. P.73 — before this, `tick()` advanced a Gaussian RANDOM WALK
    instead of real prices, so every virtual P&L was noise and the
    conviction gate graduated strategies to real capital off that noise.
    The validation book now validates against the actual market.
  * Fill callbacks fire `(book_id, Fill)` so the runner can persist to
    `baseline_trades` + update `baseline_books.current_equity`.
  * No broker calls, no real money. Always safe.

Slippage uses the existing `CostModel`'s per-trade bps estimate so the
virtual P&L reflects realistic friction — not idealized fills.
"""
from __future__ import annotations

import asyncio
import random
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import structlog

from app.modules.market_data.models import BracketRequest, Fill, OrderRef

log = structlog.get_logger("md.baseline_broker")


@dataclass(slots=True)
class _VirtualOrder:
    """One open virtual bracket order keyed by (book_id, order_id)."""

    book_id: int
    order_id: str
    strategy_id: str
    symbol: str
    side: str           # BUY | SELL
    qty: int
    entry_price: float
    stop_price: float | None
    target_price: float | None
    submitted_at: datetime
    max_hold_seconds: int | None = None
    filled_entry: bool = False
    closed: bool = False
    # P.97 post-ship audit — True once a REAL market price has marked this
    # order (a restored order carries only its entry seed until then).
    marked_real: bool = False
    # P.98 review2 [K1] — the platform hold CEILING this order was placed (or
    # restored) under. A restore re-clamps against it, never against the
    # toggle in force at the restart, so turning the operator's hold toggle
    # OFF can no longer cut an already-open 30-day validation hold to 7 d.
    max_hold_cap_seconds: int | None = None


@dataclass(slots=True)
class _BookState:
    """Per-book in-memory state. Persisted only via baseline_trades + books."""

    book_id: int
    strategy_id: str
    orders: dict[str, _VirtualOrder] = field(default_factory=dict)
    last_price: dict[str, float] = field(default_factory=dict)
    synth_offset: dict[str, int] = field(default_factory=dict)


FillCallback = Callable[[int, Fill], Awaitable[None]]


def _cap_max_hold(v, cap=None):
    """Clamp a requested max-hold to the platform ceiling.

    P.98 C — the ceiling is now per-plan rather than global: a MULTI_DAY
    strategy may hold up to `MAX_HOLD_CAP_MULTI_DAY_SECONDS` (35 d) when the
    operator's `honor_registered_holds_multi_day` toggle is on, while
    INTRADAY / EVENT_DRIVEN plans keep the flat 7-day cap. The RUNNER resolves
    which applies (it knows the strategy's timeframe) and passes it here.
    `cap=None` keeps the pre-P.98 flat cap, so every other caller — and the
    p49.7 pins on this helper — are unchanged.
    """
    if v is None:
        return None
    if cap is None:
        try:
            from app.modules.risk.sizing import MAX_HOLD_CAP_SECONDS as cap
        except Exception:  # noqa: BLE001 — never let an import break the broker
            cap = 7 * 86_400
    try:
        return int(min(int(v), int(cap)))
    except (TypeError, ValueError):
        return v


def _applied_hold_cap(cap) -> int:
    """P.98 review2 [K1] — the ceiling `_cap_max_hold(v, cap)` applies: the
    given cap, or the flat platform cap when None."""
    try:
        if cap:
            return int(cap)
    except (TypeError, ValueError):
        pass
    try:
        from app.modules.risk.sizing import MAX_HOLD_CAP_SECONDS as flat
    except Exception:  # noqa: BLE001
        flat = 7 * 86_400
    return int(flat)


class BaselineBroker:
    def __init__(
        self,
        *,
        slippage_bps: float = 5.0,
        synth_seed: int = 0xBADBA5E,
        market_data: Any = None,
        restore_hold_cap_seconds: int | None = None,
    ) -> None:
        self.slippage_bps = float(slippage_bps)
        # P.98 C — the ceiling a RESTORED virtual order may carry. The value
        # on a persisted row was already clamped to its own plan's cap when it
        # was written, so re-clamping every row to the flat 7-day cap here
        # would silently truncate a legitimately-honoured 30-day QUALITY hold
        # on the next restart — reopening exactly the primary-vs-validation
        # divergence P.97 closed. Lifespan passes the MULTI_DAY ceiling while
        # the operator's toggle is on; None keeps the flat cap, so every other
        # caller (and the p49.7 pin on this behaviour) is unchanged.
        # P.98 review2 [K1] — this now governs LEGACY export rows only (written
        # before orders recorded their own ceiling); a row that carries
        # `max_hold_cap_seconds` restores against that.
        self.restore_hold_cap_seconds = (
            int(restore_hold_cap_seconds)
            if restore_hold_cap_seconds
            else None
        )
        self._books: dict[int, _BookState] = {}
        self._fill_callbacks: list[FillCallback] = []
        self._synth_seed = synth_seed
        # P.73 — real market-data facade for marking open virtual orders.
        # When None (unit tests may omit it) the broker cannot mark to
        # market and open orders only close on max-hold (at the entry seed,
        # 0 P&L) — honest: no data → no fabricated stop/target close.
        self.market_data = market_data
        # P.97 post-ship audit — TIME_MAX_HOLD is deferred for an order that
        # has never been marked to a real price until this grace after the
        # broker started (the daily cache needs a moment to warm after a
        # boot); after it, an unpriceable order closes at its seed exactly
        # as P.73 documents (no data → no fabricated stop/target close).
        self._started_at = datetime.now(UTC)
        self._unmarked_hold_grace_s = 15 * 60
        self._deferred_hold_logged: set[str] = set()
        self._lock = asyncio.Lock()

    # ── public API ──

    def register_book(self, *, book_id: int, strategy_id: str) -> None:
        """Idempotent. Call once per book before submit_bracket."""
        if book_id not in self._books:
            self._books[book_id] = _BookState(
                book_id=book_id, strategy_id=strategy_id,
            )

    def on_fill(self, cb: FillCallback) -> None:
        """Subscribe to virtual fills. Called once per leg (entry + exit)."""
        self._fill_callbacks.append(cb)

    # ── P.97 A5 — open-order persistence ──
    # The broker's state is memory-only, so every restart destroyed every
    # open multi-day virtual position (the runner's warmup then orphan-
    # cancelled its row). A 7-day TURN_OF_MONTH hold could not survive a
    # restart-prone PC — the strategy had 4 CANCELED / 0 CLOSED rows
    # forever and could never build the record the conviction gate needs.
    # The runner persists this export to engine_state and restores it at
    # warmup.

    def export_open_orders(self) -> list[dict]:
        """JSON-safe snapshot of every live (entry-filled, not-closed)
        virtual order."""
        out: list[dict] = []
        for book in self._books.values():
            for o in book.orders.values():
                if o.closed or not o.filled_entry:
                    continue
                out.append({
                    "book_id": o.book_id,
                    "order_id": o.order_id,
                    "strategy_id": o.strategy_id,
                    "symbol": o.symbol,
                    "side": o.side,
                    "qty": o.qty,
                    "entry_price": o.entry_price,
                    "stop_price": o.stop_price,
                    "target_price": o.target_price,
                    "submitted_at": o.submitted_at.isoformat(),
                    "max_hold_seconds": o.max_hold_seconds,
                    "max_hold_cap_seconds": o.max_hold_cap_seconds,
                })
        return out

    def restore_open_orders(self, rows: list[dict]) -> set[str]:
        """Rebuild virtual orders from a prior process's export. Returns
        the set of order_ids actually rebuilt (P.97 post-ship audit — the
        runner maps + orphan-cancel exclusion follow THIS, not the
        candidate list, so a per-row failure can no longer keep an OPEN
        row the broker does not know about). Max-hold is enforced
        naturally by the next tick (submitted_at survives the round-trip),
        so an over-held restore closes as TIME_MAX_HOLD rather than
        vanishing."""
        rebuilt: set[str] = set()
        for r in rows or []:
            try:
                book_id = int(r["book_id"])
                if book_id not in self._books:
                    self.register_book(
                        book_id=book_id,
                        strategy_id=str(r["strategy_id"]),
                    )
                book = self._books[book_id]
                sub = datetime.fromisoformat(str(r["submitted_at"]))
                if sub.tzinfo is None:
                    sub = sub.replace(tzinfo=UTC)
                restore_cap = self._restore_cap_for(r)
                o = _VirtualOrder(
                    book_id=book_id,
                    order_id=str(r["order_id"]),
                    strategy_id=str(r["strategy_id"]),
                    symbol=str(r["symbol"]).upper(),
                    side=str(r["side"]).upper(),
                    qty=int(r["qty"]),
                    entry_price=float(r["entry_price"]),
                    stop_price=(
                        float(r["stop_price"])
                        if r.get("stop_price") is not None
                        else None
                    ),
                    target_price=(
                        float(r["target_price"])
                        if r.get("target_price") is not None
                        else None
                    ),
                    submitted_at=sub,
                    # Review round 2 — a platform ceiling binds on restore
                    # too, so a stale persisted hold cannot outlive the rule
                    # the primary enforces. P.98 C — that ceiling is the
                    # MULTI_DAY maximum: the value on the row was already
                    # clamped to the plan's own cap when it was written, and
                    # re-clamping every row to 7 d here would silently
                    # truncate a legitimately-honoured 30-day QUALITY hold on
                    # the next restart — reopening exactly the primary-vs-
                    # validation divergence P.97 closed.
                    max_hold_seconds=_cap_max_hold(
                        int(r["max_hold_seconds"])
                        if r.get("max_hold_seconds")
                        else None,
                        restore_cap,
                    ),
                    filled_entry=True,
                    max_hold_cap_seconds=restore_cap,
                )
                book.orders[o.order_id] = o
                # Seed the mark so the first tick can evaluate the
                # bracket even before fresh data lands.
                book.last_price.setdefault(o.symbol, o.entry_price)
                rebuilt.add(o.order_id)
            except Exception as e:  # noqa: BLE001 — restore best-effort
                log.warning("baseline_broker.restore_order_err", err=str(e))
        return rebuilt

    def _restore_cap_for(self, row: dict) -> int:
        """P.98 review2 [K1] — the ceiling a restored order is clamped to.

        A row that recorded the ceiling it was placed under restores against
        THAT (bounded by the platform maximum), whatever the operator's toggle
        says now: the toggle governs NEW positions, never one already open. A
        legacy row without the record keeps the P.98 C behaviour
        (`restore_hold_cap_seconds`, else the flat cap)."""
        from app.modules.risk.config import (
            MAX_HOLD_CAP_MULTI_DAY_SECONDS,
            MAX_HOLD_CAP_SECONDS,
        )

        recorded = row.get("max_hold_cap_seconds") if isinstance(row, dict) else None
        try:
            rec = (
                int(recorded)
                if recorded is not None and not isinstance(recorded, bool)
                else 0
            )
        except (TypeError, ValueError):
            rec = 0
        if rec > 0:
            return min(rec, int(MAX_HOLD_CAP_MULTI_DAY_SECONDS))
        if self.restore_hold_cap_seconds:
            return int(self.restore_hold_cap_seconds)
        return int(MAX_HOLD_CAP_SECONDS)

    async def submit_bracket(
        self,
        *,
        book_id: int,
        req: BracketRequest,
        strategy_id: str,
        max_hold_cap_seconds: int | None = None,
    ) -> OrderRef:
        """Place a virtual bracket. Entry fills immediately at the seeded
        entry mark (the runner seeds last_price to the real bracket entry
        before submit) plus slippage; stop/target are evaluated on
        subsequent ticks against the REAL market price (P.73).
        """
        async with self._lock:
            book = self._books.get(book_id)
            if book is None:
                self.register_book(book_id=book_id, strategy_id=strategy_id)
                book = self._books[book_id]

            now = datetime.now(UTC)
            order_id = f"baseline-{book_id}-{uuid.uuid4().hex[:10]}"

            # Determine entry price. P.73 — the runner seeds last_price to the
            # real bracket entry before submit, so `_latest_price` returns that
            # real entry; a market order fills there + adverse slippage.
            ref_price = self._latest_price(book, req.symbol)
            side = req.side.upper()
            fill_price = self._apply_slippage(ref_price, side, entry=True)

            order = _VirtualOrder(
                book_id=book_id,
                order_id=order_id,
                strategy_id=strategy_id,
                symbol=req.symbol.upper(),
                side=side,
                qty=int(req.qty),
                entry_price=fill_price,
                stop_price=req.stop_price,
                target_price=req.take_profit_price,
                submitted_at=now,
                # P.97 post-ship audit — apply the platform's max-hold cap
                # (the P.90 operator decision, MAX_HOLD_CAP_SECONDS) exactly as
                # the primary's sizer does, so both engines run ONE exit rule
                # (the validation book used to hold QUALITY's requested 30 days
                # while the primary was force-closed at 7).
                max_hold_seconds=_cap_max_hold(
                    getattr(req, "max_hold_seconds", None),
                    max_hold_cap_seconds,
                ),
                # P.98 review2 [K1] — record the ceiling actually applied.
                max_hold_cap_seconds=_applied_hold_cap(max_hold_cap_seconds),
                filled_entry=True,
                # A fresh submit fills at the REAL entry mark the runner
                # seeded (P.73), so it is marked by construction; only a
                # RESTORED order starts unmarked (its seed may be stale).
                marked_real=True,
            )
            book.orders[order_id] = order

            # Fire the entry fill callback so the runner writes the
            # baseline_trades OPEN row.
            fill = Fill(
                order_id=order_id,
                client_order_id=order_id,
                symbol=order.symbol,
                side=order.side,
                qty=order.qty,
                price=order.entry_price,
                ts=now,
                leg="entry",
            )
        # Fire callbacks outside the lock to avoid deadlock if a
        # callback itself calls back into the broker.
        await self._fire_fill(book_id, fill)
        return OrderRef(
            id=order_id,
            client_order_id=order_id,
            symbol=order.symbol,
            side=order.side,
            qty=order.qty,
            status="filled",
            submitted_at=now,
            filled_at=now,
            filled_avg_price=order.entry_price,
        )

    async def cancel_book(self, book_id: int) -> int:
        """Cancel every open order on a book. Returns count canceled."""
        async with self._lock:
            book = self._books.get(book_id)
            if book is None:
                return 0
            n = 0
            for oid, order in list(book.orders.items()):
                if order.closed:
                    continue
                order.closed = True
                n += 1
            return n

    def list_open_orders(self, book_id: int) -> list[str]:
        book = self._books.get(book_id)
        if book is None:
            return []
        return [
            oid for oid, o in book.orders.items() if not o.closed
        ]

    def open_symbols(self, book_id: int) -> set[str]:
        """P.97 review [18]/[34] — the set of symbols this book currently
        holds an open virtual position in. Feeds the baseline ctx's
        `open_positions` so a strategy's own 'not already held' / holding
        checks work in the validation book (they used to see {} and
        re-enter every day, stacking positions — the VOL_MANAGED_SPY /
        QUALITY / TOM 'already held' guards were inert)."""
        book = self._books.get(book_id)
        if book is None:
            return set()
        return {
            o.symbol
            for o in book.orders.values()
            if o.filled_entry and not o.closed
        }

    async def tick(self) -> None:
        """Mark every open virtual order to the latest REAL market price;
        fire exit fills for stop/target/max-hold hits.

        P.73 — was a Gaussian random walk. Now `_real_price` reads the live
        5-min bar close (falling back to the latest daily close). When no
        real price is available the order is NOT marked (its last mark, the
        entry seed, stands) and stop/target can't fire — only max-hold can
        close it, at that seed (≈0 P&L). No data → no fabricated close.
        """
        async with self._lock:
            now = datetime.now(UTC)
            # 1) mark each (book, symbol) with open orders to real price.
            for book in self._books.values():
                for order in list(book.orders.values()):
                    if order.closed:
                        continue
                    rp = self._real_price(order.symbol)
                    if rp is not None and rp > 0:
                        book.last_price[order.symbol] = rp
                        order.marked_real = True
            # 2) check each open order against its current mark.
            exit_fills: list[tuple[int, Fill]] = []
            for book in self._books.values():
                for order in list(book.orders.values()):
                    if order.closed or not order.filled_entry:
                        continue
                    price = book.last_price.get(order.symbol)
                    if price is None:
                        continue
                    reason = self._check_exit(order, price, now)
                    if reason is None:
                        continue
                    # Build exit fill with slippage on the adverse side
                    # of the exit type. Fills at the crossing mark, so a
                    # gap-through the stop books the real gapped price
                    # (honest — not the un-crossable stop level).
                    exit_price = self._apply_slippage(
                        price, order.side, entry=False,
                    )
                    # Fill.leg is constrained to entry/take_profit/stop_loss;
                    # `reason` carries the true close cause (incl.
                    # TIME_MAX_HOLD, which the leg taxonomy can't express).
                    leg = (
                        "take_profit"
                        if reason == "TARGET"
                        else "stop_loss"
                    )
                    fill = Fill(
                        order_id=order.order_id,
                        client_order_id=order.order_id,
                        symbol=order.symbol,
                        side="SELL" if order.side == "BUY" else "BUY",
                        qty=order.qty,
                        price=exit_price,
                        ts=now,
                        leg=leg,
                        reason=reason,
                    )
                    order.closed = True
                    exit_fills.append((order.book_id, fill))
        for book_id, fill in exit_fills:
            await self._fire_fill(book_id, fill)

    # ── internals ──

    def _check_exit(
        self, order: _VirtualOrder, price: float, now: datetime,
    ) -> str | None:
        """Return a non-None reason when the order should close."""
        # Review round 2 — STOP/TARGET are evaluated only against a REAL
        # mark. A restored order's book-level seed is the FIRST restored
        # order's entry price (last_price is per symbol), so a sibling
        # restored on the same symbol saw a price that could cross ITS
        # bracket on the first unmarked tick — a fabricated close at the
        # other order's entry. A fresh submit is marked by construction,
        # and a seed can never legitimately cross its own bracket, so
        # gating loses nothing.
        if order.marked_real:
            if order.side == "BUY":
                if order.stop_price is not None and price <= order.stop_price:
                    return "STOP"
                if order.target_price is not None and price >= order.target_price:
                    return "TARGET"
            else:
                if order.stop_price is not None and price >= order.stop_price:
                    return "STOP"
                if order.target_price is not None and price <= order.target_price:
                    return "TARGET"
        if order.max_hold_seconds:
            elapsed = (now - order.submitted_at).total_seconds()
            if elapsed >= order.max_hold_seconds:
                # P.97 post-ship audit — a restored over-held order whose
                # symbol has NOT yet been marked to a real price would close
                # at its entry seed (a fabricated ~0 P&L). Defer while the
                # feed warms (grace after broker start), then fall through
                # to the documented close-at-seed.
                if not order.marked_real:
                    since_start = (now - self._started_at).total_seconds()
                    if since_start < self._unmarked_hold_grace_s:
                        if order.order_id not in self._deferred_hold_logged:
                            self._deferred_hold_logged.add(order.order_id)
                            log.info(
                                "baseline_broker.max_hold_deferred_unmarked",
                                order_id=order.order_id,
                                symbol=order.symbol,
                            )
                        return None
                return "TIME_MAX_HOLD"
        return None

    def _apply_slippage(
        self, ref_price: float, side: str, *, entry: bool,
    ) -> float:
        """Move the fill price adverse-to-trade by slippage_bps."""
        adj = (self.slippage_bps / 10_000.0) * ref_price
        if entry:
            # Entry buy fills higher; entry sell fills lower.
            return round(
                ref_price + adj if side == "BUY" else ref_price - adj, 4,
            )
        # Exit closes the position — adverse direction is reversed.
        return round(
            ref_price - adj if side == "BUY" else ref_price + adj, 4,
        )

    def _latest_price(self, book: _BookState, symbol: str) -> float:
        cur = book.last_price.get(symbol)
        if cur is not None:
            return cur
        # Seed at a deterministic default so virtual books are reproducible.
        seed = (self._synth_seed ^ hash(symbol)) & 0xFFFFFFFF
        rng = random.Random(seed)
        seed_price = max(20.0, rng.gauss(150.0, 50.0))
        book.last_price[symbol] = seed_price
        return seed_price

    def _real_price(self, symbol: str) -> float | None:
        """Latest REAL market price for `symbol`, or None if unavailable.

        P.73 — replaces the synthetic random walk. Prefers the freshest
        intraday mark (5-min bar close) so intraday strategies mark on the
        5-min cadence; falls back to the latest daily close so daily
        strategies (whose symbols aren't WS-subscribed) still mark once a
        day. All reads are SYNCHRONOUS (no await under the tick lock).
        """
        md = self.market_data
        if md is None:
            return None
        try:
            bar = md.last_bar(symbol, timeframe="5Min")
            c = getattr(bar, "close", None) if bar is not None else None
            if c is not None and float(c) > 0:
                return float(c)
        except Exception:
            pass
        try:
            daily = md.daily_bars_cached(symbol, 1)
            if daily:
                last = daily[-1]
                c = (
                    last.get("close")
                    if isinstance(last, dict)
                    else getattr(last, "close", None)
                )
                if c is not None and float(c) > 0:
                    return float(c)
        except Exception:
            pass
        return None

    async def _fire_fill(self, book_id: int, fill: Fill) -> None:
        for cb in self._fill_callbacks:
            try:
                await cb(book_id, fill)
            except Exception as e:
                log.warning(
                    "baseline_broker.fill_callback_err",
                    book_id=book_id,
                    order_id=fill.order_id,
                    err=str(e),
                )

    async def health(self) -> dict[str, Any]:
        return {
            "broker": "baseline",
            "books": len(self._books),
            "open_orders": sum(
                1
                for b in self._books.values()
                for o in b.orders.values()
                if not o.closed
            ),
        }
