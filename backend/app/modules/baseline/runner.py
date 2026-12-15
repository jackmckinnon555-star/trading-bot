"""BaselineRunner — parallel-subsystem orchestration glue.

Owns one virtual book per registered strategy. On each tick:
  1. For each enabled strategy, build a per-book PlatformCtx (its
     virtual equity, the same market_data / regime as primary).
  2. Call `strategy.emit_proposals(ctx)`; for each proposal, size it
     against the book's current equity (using `proposal.size_hint`
     directly — Tier-2 strategies already produce a sensible fraction).
  3. Submit via BaselineBroker; the broker fires entry callbacks
     synchronously, which write the OPEN row to baseline_trades.
  4. Call `broker.tick()` so synthetic prices advance + any open
     positions hitting stop/target/max-hold fire exit callbacks. The
     exit callback marks the trade CLOSED and updates the book's
     current_equity.

The runner is independent of the primary orchestrator — it does NOT
share Slot state, PaperExecutor, or kill switch with the live trading
path. Operator can kill live trading while keeping baseline running.
"""
from __future__ import annotations

import contextlib
from datetime import UTC, datetime
from typing import Any

import structlog

from app.db.repos.baseline_book_repo import BaselineBookRepo
from app.db.repos.baseline_trade_repo import BaselineTradeRepo
from app.modules.baseline.book_manager import BookManager
from app.modules.market_data.baseline_broker import BaselineBroker
from app.modules.market_data.models import BracketRequest, Fill
from app.modules.strategies.base import PlatformCtx, TradeProposal

log = structlog.get_logger("baseline.runner")


class BaselineRunner:
    def __init__(
        self,
        *,
        broker: BaselineBroker,
        book_manager: BookManager,
        book_repo: BaselineBookRepo,
        trade_repo: BaselineTradeRepo,
        strategies: list[Any],
        market_data: Any = None,
        anthropic: Any = None,
        finnhub: Any = None,
        audit_logger: Any = None,
        engine_state_repo: Any = None,
        tenant_id: str = "default",
        default_risk_per_trade_pct: float = 0.005,
        drawdown_pause_pct: float = 0.25,
        rth_only: bool = False,
        honor_registered_holds_multi_day: bool = True,
    ) -> None:
        # P.98 C — the validation book must run the SAME exit rule as the
        # primary: a MULTI_DAY strategy's registered hold is honoured up to
        # the 35-day ceiling, everything else keeps the flat 7-day cap. If
        # the two engines cap differently, the books diverge again (the
        # divergence P.97 closed).
        self.honor_registered_holds_multi_day = bool(
            honor_registered_holds_multi_day
        )
        # P.86 — when True, new ENTRIES only during regular trading
        # hours (weekday 9:30–16:00 ET); mark-to-market + exits keep
        # processing off-hours. Lifespan passes mode != "DEMO" (DEMO
        # deliberately trades any hour so the operator sees action —
        # same posture as the primary orchestrator's rth_only).
        self.rth_only = rth_only
        self._rth_skip_logged = False
        self.broker = broker
        self.book_manager = book_manager
        self.book_repo = book_repo
        self.trade_repo = trade_repo
        # Strategies registered for baseline. Mirrors the primary
        # orchestrator's registry but the slots here are subordinate —
        # each strategy gets its own virtual book.
        self.strategies = list(strategies)
        self.market_data = market_data
        self.anthropic = anthropic
        self.finnhub = finnhub
        self.audit_logger = audit_logger
        self.engine_state_repo = engine_state_repo
        self.tenant_id = tenant_id
        self.default_risk_per_trade_pct = float(default_risk_per_trade_pct)
        self.drawdown_pause_pct = float(drawdown_pause_pct)
        # Map order_id → baseline_trade_id so the exit callback can
        # find + update the row. The broker keeps the order in memory;
        # we keep the matching DB-row id.
        self._order_to_trade_id: dict[str, int] = {}
        self._order_to_book_id: dict[str, int] = {}
        self._paused_books: set[int] = set()
        # P.45.Z — per-book live equity cache. `_handle_exit_fill`
        # updates this whenever it persists a new `current_equity` so
        # subsequent sizing reflects gains/losses instead of always
        # using the initial seed (the prior `_fast_equity_for` always
        # returned `starting_equity`, so books never compounded or
        # throttled).
        self._book_equity: dict[int, float] = {}
        self._tick_count = 0
        # P.41.K — one-shot guard so the empty-strategies warning + audit
        # row fire exactly once per runner lifetime instead of on every
        # 5s tick.
        self._warned_empty: bool = False
        # P.97 post-ship audit — emits are suspended while a soft_restart
        # swaps in fresh (cold) strategy instances or an operator reset is
        # tearing books down; and a snapshot that FAILED to restore at boot
        # is kept so it is merged into every later persist + retried.
        self._rewiring: bool = False
        self._resetting: bool = False
        self._unrestored_snapshot: dict | None = None
        # Review round 2 — the boot READ of the snapshot itself failed (so
        # nothing could be stashed). While set, the persisted copy is the
        # only record of the prior process's open positions: persists are
        # withheld and the retry re-reads the key.
        self._restore_read_failed: bool = False
        self._persist_skip_logged: bool = False
        self.broker.on_fill(self._on_fill)

    # ── public entrypoints ──

    async def warmup(self) -> None:
        """Open books + run each strategy's warmup against its baseline ctx."""
        # P.41.K — surface silent emptiness. If no strategies are
        # registered, the runner's tick loop will iterate zero times
        # and never emit anything. That's exactly the regression
        # operators reported ("the bot isn't trading"). WARN at boot
        # so the condition shows up in `/api/health/tasks` + logs.
        await self._warn_if_empty()
        # P.97 A5 — FIRST try to restore open virtual positions from the
        # persisted broker export (engine_state), so a restart no longer
        # destroys every multi-day shadow trade. Only rows that cannot be
        # reconstructed are orphan-cancelled below (the old blanket
        # cancel gave TURN_OF_MONTH 4 CANCELED / 0 CLOSED rows forever —
        # it could never build the record the conviction gate needs).
        restored_trade_ids: set[int] = set()
        # P.97 review [23] — track whether the restore step actually
        # completed. If it RAISED (a transient engine_state read /
        # open_trade_ids query error) with a valid export present, we
        # have not proven which rows are reconstructable — so the blanket
        # orphan-cancel below must NOT run, else it destroys every
        # multi-day hold the export could have restored (the exact
        # pre-P.97 failure A5 exists to eliminate).
        restore_failed = False
        saved: Any = None
        try:
            repo = self.engine_state_repo
            saved = (
                await repo.get(self._OPEN_STATE_KEY)
                if repo is not None
                else None
            )
            if isinstance(saved, dict):
                restored_trade_ids, n_restored = await self._restore_from_snapshot(
                    saved
                )
                self._unrestored_snapshot = None
                if n_restored:
                    log.info(
                        "baseline.open_orders_restored",
                        n=n_restored,
                        tenant_id=self.tenant_id,
                    )
        except Exception as e:  # noqa: BLE001 — restore is best-effort
            log.warning("baseline.open_restore_err", err=str(e))
            restored_trade_ids = set()
            restore_failed = True
            # P.97 post-ship audit — keep the raw snapshot: the first fill's
            # `_persist_open_state` used to overwrite the only surviving copy
            # with the broker's (empty) live export, discarding every
            # un-restored multi-day hold for good. It is merged into every
            # later persist and the restore is retried from `tick()`.
            self._unrestored_snapshot = saved if isinstance(saved, dict) else None
            # Review round 2 — if the READ raised, `saved` is still None and
            # there is nothing to stash; the persisted copy must then be
            # protected until the retry can re-read it.
            self._restore_read_failed = (
                saved is None and self.engine_state_repo is not None
            )
        # P.45.Z — reconcile stale OPEN baseline trades from a prior
        # process that could NOT be reconstructed. Best-effort: log and
        # continue if the repo call fails.
        if restore_failed:
            log.warning(
                "baseline.orphan_cancel_skipped_restore_failed",
                tenant_id=self.tenant_id,
                hint="preserving OPEN rows — a transient restore error "
                "must not blanket-cancel reconstructable multi-day holds",
            )
        try:
            n_orphaned = 0
            if not restore_failed:
                n_orphaned = await self.trade_repo.mark_orphaned_open_as_canceled(
                    tenant_id=self.tenant_id,
                    exclude_ids=restored_trade_ids,
                )
            if n_orphaned > 0:
                log.info(
                    "baseline.orphaned_opens_canceled",
                    n=n_orphaned,
                    tenant_id=self.tenant_id,
                )
                if self.audit_logger is not None:
                    try:
                        await self.audit_logger.record(
                            action="BASELINE_RESTART_ORPHANED_CLEANUP",
                            user="baseline",
                            payload={
                                "source": "BASELINE",
                                "tenant_id": self.tenant_id,
                                "n_canceled": n_orphaned,
                            },
                        )
                    except Exception:
                        # P.46.B.2 — audit emit failure is non-fatal but
                        # not silent; log with stack so a real
                        # AuditLogger bug surfaces in the file log.
                        log.exception("baseline.audit_emit_failed")
        except Exception as e:
            log.warning("baseline.orphan_cleanup_err", err=str(e))
        await self._warmup_strategies()

    async def _warmup_strategies(
        self, strategies: list[Any] | None = None
    ) -> None:
        """Open a book per strategy + run each strategy's warmup (loads
        its scoped engine_state: fired-events, last_rebalance,
        emitted_today, the VMS weight state). Split out so a
        soft_restart, which swaps in FRESH baseline instances, can
        re-warm them WITHOUT re-running the A5 broker restore /
        orphan-cancel (that belongs to a process boot only).

        P.97 post-ship audit — takes the instances to warm explicitly so
        `rewire_strategies` can warm the INCOMING set before publishing
        it (a tick during the warm window used to run cold instances).
        Also seeds the per-book equity cache + pause set from the DB rows:
        both were memory-only, so after a restart every new entry was
        risk-sized off the $10k seed for a book that might hold $7k, and
        a paused book resumed."""
        strats = list(self.strategies if strategies is None else strategies)
        ids = [s.id for s in strats]
        await self.book_manager.ensure_open_for(ids)
        if strategies is None and not (
            self._restore_read_failed or self._unrestored_snapshot is not None
        ):
            # boot path only — see `_close_derostered_books`. Skipped while a
            # restore is still PENDING: the broker's emptiness is not evidence
            # yet (follow-up review — a de-rostered book was closed at boot and
            # its position then restored INTO the closed book by the retry).
            # The next clean boot closes it.
            await self._close_derostered_books(ids)
        await self._seed_book_state_from_db(ids)
        for s in strats:
            try:
                ctx = self._build_ctx(s.id)
                if ctx is None:
                    continue
                if hasattr(s, "warmup"):
                    await s.warmup(ctx)
                refresh = getattr(s, "refresh_params", None)
                if refresh is not None:
                    with contextlib.suppress(Exception):
                        await refresh(ctx)
            except Exception as e:
                log.warning(
                    "baseline.warmup_err", strategy=s.id, err=str(e),
                )

    async def _close_derostered_books(self, roster: list[str]) -> None:
        """Review round 2 — a strategy dropped from the validation roster
        (VOL_MANAGED_SPY, a retired id) left its OPEN book row alive for
        ever, so /api/baseline/state and every weekly report kept listing a
        frozen record under a label the exclusion says is not meaningful.
        Close such books at boot once the broker holds no live orders for
        them (a restored virtual position is left to run down first; the
        next boot closes the book). Best-effort."""
        try:
            rows = await self.book_repo.list_open(tenant_id=self.tenant_id)
        except Exception as e:  # noqa: BLE001
            log.warning("baseline.derostered_scan_err", err=str(e))
            return
        keep = set(roster)
        for row in rows:
            sid = getattr(row, "strategy_id", None)
            bid = getattr(row, "id", None)
            if sid is None or bid is None or sid in keep:
                continue
            try:
                if self.broker.open_symbols(int(bid)):
                    continue  # live virtual position — let it run down
                await self.book_repo.close_book(int(bid))
                log.info(
                    "baseline.derostered_book_closed",
                    strategy=sid, book_id=int(bid),
                )
            except Exception as e:  # noqa: BLE001
                log.warning(
                    "baseline.derostered_book_close_err",
                    strategy=sid, err=str(e),
                )

    async def _seed_book_state_from_db(self, strategy_ids: list[str]) -> None:
        """P.97 post-ship audit — hydrate `_book_equity` (sizing base) and
        `_paused_books` from the persisted book rows so a restart neither
        oversizes off the starting seed nor un-pauses a book in drawdown."""
        start_eq = float(getattr(self.book_manager, "starting_equity", 0.0) or 0.0)
        pause_pct = getattr(self, "drawdown_pause_pct", None)
        if pause_pct is None:
            pause_pct = getattr(self.book_manager, "drawdown_pause_pct", None)
        for sid in strategy_ids:
            try:
                book_id = self.book_manager.book_id_for(sid)
                if book_id is None:
                    continue
                row = await self.book_repo.get(book_id)
                cur = getattr(row, "current_equity", None) if row is not None else None
                if cur is None:
                    continue
                cur_f = float(cur)
                self._book_equity.setdefault(book_id, cur_f)
                # Review round 2 — pause against the ROW's own starting
                # equity (the exit path uses the same base), not the config
                # default: a raised config paused every book at boot with
                # zero real drawdown; a lowered one un-paused a 40%-down book.
                row_start = getattr(row, "starting_equity", None)
                base_eq = float(row_start) if row_start else start_eq
                if pause_pct is not None and base_eq > 0.0:
                    dd = (base_eq - cur_f) / base_eq
                    if dd > float(pause_pct):
                        self._paused_books.add(book_id)
            except Exception as e:  # noqa: BLE001 — best-effort hydrate
                log.warning("baseline.book_state_seed_err", strategy=sid, err=str(e))

    async def _restore_from_snapshot(self, saved: dict) -> tuple[set[int], int]:
        """Rebuild virtual orders (+ the runner maps) from a persisted A5
        snapshot for rows still OPEN in the DB. Returns
        (restored_trade_ids, n_rebuilt). P.97 post-ship audit — maps and
        the orphan-cancel exclusion follow what the broker ACTUALLY
        rebuilt (a per-row restore failure no longer keeps an OPEN row
        the broker does not know about)."""
        open_ids = await self.trade_repo.open_trade_ids(tenant_id=self.tenant_id)
        o2t = {
            str(k): int(v)
            for k, v in (saved.get("order_to_trade") or {}).items()
        }
        o2b = {
            str(k): int(v)
            for k, v in (saved.get("order_to_book") or {}).items()
        }
        # Restore ONLY orders whose trade row is still OPEN.
        rows = [
            r
            for r in (saved.get("orders") or [])
            if o2t.get(str(r.get("order_id"))) in open_ids
        ]
        rebuilt = self.broker.restore_open_orders(rows)
        rebuilt_ids = set(rebuilt) if not isinstance(rebuilt, int) else None
        restored: set[int] = set()
        skipped: list[int] = []
        for r in rows:
            oid = str(r.get("order_id"))
            if rebuilt_ids is not None and oid not in rebuilt_ids:
                tid = o2t.get(oid)
                if tid is not None:
                    skipped.append(tid)
                continue
            tid = o2t.get(oid)
            bid = o2b.get(oid)
            if tid is not None:
                self._order_to_trade_id[oid] = tid
                restored.add(tid)
            if bid is not None:
                self._order_to_book_id[oid] = bid
        if skipped:
            log.warning(
                "baseline.open_restore_rows_skipped",
                trade_ids=skipped,
                hint="broker could not rebuild these rows; they are "
                "orphan-cancelled like any other unreconstructable OPEN row",
            )
        n = len(rebuilt_ids) if rebuilt_ids is not None else int(rebuilt)
        return restored, n

    async def _retry_restore(self) -> None:
        saved = self._unrestored_snapshot
        if not isinstance(saved, dict) and self._restore_read_failed:
            # Review round 2 — the boot READ itself failed, so nothing was
            # stashed; re-read the persisted snapshot now.
            try:
                repo = self.engine_state_repo
                saved = (
                    await repo.get(self._OPEN_STATE_KEY)
                    if repo is not None
                    else None
                )
            except Exception as e:  # noqa: BLE001 — try again later
                log.warning("baseline.open_restore_reread_err", err=str(e))
                return
            if not isinstance(saved, dict):
                # Nothing persisted (fresh install) — nothing to restore,
                # and nothing to protect.
                self._restore_read_failed = False
                return
        if not isinstance(saved, dict):
            return
        try:
            restored, n = await self._restore_from_snapshot(saved)
            self._unrestored_snapshot = None
            self._restore_read_failed = False
            log.info(
                "baseline.open_orders_restored_on_retry",
                n=n, trade_ids=sorted(restored),
            )
            # Review round 2 — finish what warmup skipped: orphan-cancel the
            # OPEN rows nothing reconstructed. Rows opened SINCE boot are
            # OPEN but not in `restored`, so exclude the live map too.
            try:
                keep = set(restored) | set(self._order_to_trade_id.values())
                n_orph = await self.trade_repo.mark_orphaned_open_as_canceled(
                    tenant_id=self.tenant_id, exclude_ids=keep,
                )
                if n_orph:
                    log.info(
                        "baseline.orphaned_opens_canceled_on_retry", n=n_orph,
                    )
            except Exception as e:  # noqa: BLE001
                log.warning("baseline.orphan_cleanup_retry_err", err=str(e))
            await self._persist_open_state()
        except Exception as e:  # noqa: BLE001 — retry again later
            log.warning("baseline.open_restore_retry_err", err=str(e))

    async def rewire_strategies(self, strategies: list[Any]) -> None:
        """P.97 review [17] — replace the runner's strategy instances
        (soft_restart hands in FRESH engine-scoped baseline instances)
        and RE-WARM them so their per-strategy scoped state is reloaded.
        Before this, soft_restart assigned `.strategies` directly and the
        new instances never warmed — re-opening the one-shot budget-burn
        A4 exists to close, now on the baseline book. The broker's live
        virtual orders are untouched (no re-restore mid-session)."""
        # P.97 post-ship audit — warm the INCOMING instances FIRST (while
        # `self.strategies` still points at the old set), then publish with
        # ONE synchronous assignment. Assigning before the awaited warmup
        # let the un-paused tick loop emit on cold instances (default
        # one-shot state → a re-burned monthly budget).
        incoming = list(strategies)
        self._rewiring = True
        try:
            with contextlib.suppress(Exception):
                await self._warmup_strategies(incoming)
        finally:
            self.strategies = incoming
            self._rewiring = False

    @staticmethod
    def _is_rth() -> bool:
        """P.86 — same RTH definition as the primary orchestrator's
        entry gate (weekday, 9:30–16:00 ET). Imported constants so the
        two engines can never drift apart."""
        from app.modules.strategies.orchestrator import (
            ET,
            RTH_CLOSE,
            RTH_OPEN,
        )

        now_et = datetime.now(UTC).astimezone(ET)
        if now_et.weekday() >= 5:
            return False
        return RTH_OPEN <= now_et.time() <= RTH_CLOSE

    async def tick(self) -> None:
        """One iteration of the baseline tick loop. Cheap; safe to call
        on a tight cadence (default 5s)."""
        self._tick_count += 1
        # P.41.K — defensive: surface empty strategies on first tick
        # too. warmup() may have been skipped in tests; tick() is the
        # belt-and-suspenders backstop.
        await self._warn_if_empty()
        # P.97 post-ship audit — retry a boot-time restore that failed
        # (transient engine_state / open_trade_ids error) every ~5 min.
        if (
            self._unrestored_snapshot is not None or self._restore_read_failed
        ) and self._tick_count % 60 == 1:
            await self._retry_restore()
        # P.86 — ENTRY gate: the baseline runner is a separate driver
        # loop that never passes through the orchestrator's rth_only
        # choke point, so pre-market bars could open virtual positions
        # at stale/thin marks (observed: 4 pre-market entries in 21
        # days). New entries are RTH-only now; the broker tick below
        # STILL runs off-hours so mark-to-market, stop/target checks
        # and max-hold bookkeeping keep processing (which is why a
        # time-limit exit may legitimately stamp just after the close).
        emits_allowed = (not self.rth_only) or self._is_rth()
        if self._rewiring or self._resetting:
            emits_allowed = False
        if not emits_allowed and not self._rth_skip_logged:
            log.info("baseline.emits_skipped_outside_rth")
            self._rth_skip_logged = True
        elif emits_allowed:
            self._rth_skip_logged = False
        if emits_allowed:
            for s in self.strategies:
                book_id = self.book_manager.book_id_for(s.id)
                if book_id is None or book_id in self._paused_books:
                    continue
                try:
                    await self._emit_for_strategy(s, book_id)
                except Exception as e:
                    log.warning(
                        "baseline.emit_err", strategy=s.id, err=str(e),
                    )
        # Always advance broker prices + close any positions that hit
        # their levels, even when no strategy emitted this tick.
        await self.broker.tick()

    # ── internals ──

    async def _warn_if_empty(self) -> None:
        """P.41.K — surface a silent empty-strategies list exactly once.

        The regression we're guarding against: in DEMO with no Alpaca
        creds, every cited strategy declares `requires=["alpaca"]` and
        the orchestrator skips them at register time. If MOMENTUM_DEMO
        is also excluded (the bug we just fixed), the baseline runner
        ends up with `strategies=[]` and silently iterates nothing
        forever. The dashboard's tick counter still advances (the loop
        runs) but no trades ever appear. Operators report "the bot
        isn't trading" with no actionable signal anywhere.

        Fire exactly once per runner lifetime: WARN log + one audit
        row tagged `BASELINE_NO_STRATEGIES_REGISTERED`. Subsequent
        ticks no-op so we don't spam the audit chain.
        """
        if self._warned_empty:
            return
        if len(self.strategies) > 0:
            return
        self._warned_empty = True
        log.warning(
            "baseline.no_strategies_registered",
            tenant_id=self.tenant_id,
            hint=(
                "BaselineRunner constructed with strategies=[]; no "
                "trades will ever be emitted. Check the lifespan "
                "filter or strategy `requires` gates."
            ),
        )
        if self.audit_logger is not None:
            try:
                await self.audit_logger.record(
                    action="BASELINE_NO_STRATEGIES_REGISTERED",
                    user="baseline",
                    payload={
                        "tenant_id": self.tenant_id,
                        "source": "BASELINE",
                        "reason": "strategies_list_empty",
                    },
                )
            except Exception:
                # P.46.B.2 — log + suppress (audit emit failures
                # never fatally interrupt baseline trading).
                log.exception("baseline.audit_emit_failed")

    async def _emit_for_strategy(self, strategy: Any, book_id: int) -> None:
        ctx = self._build_ctx(strategy.id, book_id=book_id)
        if ctx is None:
            return
        emit = getattr(strategy, "emit_proposals", None)
        if emit is None:
            return
        # P.97 post-ship audit — a failed book read must not let a
        # strategy re-enter a symbol it already holds (fail-closed, one
        # tick, mirrors the primary's entry guard).
        if not getattr(ctx, "book_read_ok", True):
            log.info(
                "baseline.emit_skipped_book_read_failed", strategy=strategy.id
            )
            return
        # P.97 post-ship audit — parity with the primary (orchestrator
        # refreshes tuned params before every emit): the engine-scoped
        # baseline instances were running the UN-TUNED config while the
        # primary applied `strategy_<id>_tuned_params`, so the validation
        # book measured a different strategy than the one trading.
        refresh = getattr(strategy, "refresh_params", None)
        if refresh is not None:
            with contextlib.suppress(Exception):
                await refresh(ctx)
        # P.51 — the baseline runner ticks the SAME strategy instances
        # as the primary orchestrator; tag this pass's thought-trace
        # entries "baseline" so the BOT THINKING surface can tell the
        # two engines apart. ContextVars are task-local, so the
        # orchestrator's task keeps the default "primary".
        from app.modules.strategies.thought_trace import ENGINE_VAR

        token = ENGINE_VAR.set("baseline")
        try:
            async for proposal in emit(ctx):
                if not isinstance(proposal, TradeProposal):
                    continue
                await self._submit(strategy, proposal, ctx, book_id)
        finally:
            ENGINE_VAR.reset(token)

    async def _submit(
        self,
        strategy: Any,
        proposal: TradeProposal,
        ctx: PlatformCtx,
        book_id: int,
    ) -> None:
        # P.41.J — defensive symbol guard. A bug-ridden strategy that
        # emits TradeProposal(symbol=None) or symbol="" used to silently
        # produce STRATEGY_TRADE_SUBMITTED audit rows with no symbol,
        # which the DecisionFeed rendered as "Bought ?". Reject these
        # at the source — log + skip.
        symbol = getattr(proposal, "symbol", None)
        if not isinstance(symbol, str) or not symbol.strip():
            log.warning(
                "baseline.submit_rejected_empty_symbol",
                strategy=strategy.id,
                book_id=book_id,
                side=getattr(proposal, "side", None),
                reason="symbol_missing_or_empty",
            )
            return
        # P.97 post-ship audit — ONE open position per symbol per book (the
        # primary orchestrator's guard). PAIRS never consults
        # ctx.open_positions and re-arms after its internal close mark, so
        # the validation book could stack same-symbol positions.
        if not getattr(ctx, "book_read_ok", True):
            log.info(
                "baseline.submit_skipped_book_read_failed",
                strategy=strategy.id, symbol=symbol, book_id=book_id,
            )
            return
        if symbol in (getattr(ctx, "open_positions", None) or {}):
            log.info(
                "baseline.submit_skipped_symbol_already_open",
                strategy=strategy.id, symbol=symbol, book_id=book_id,
            )
            return
        # Review round 2 — the ctx is built once per emit pass, so a second
        # proposal for the same symbol in the SAME pass (two PAIRS pairs
        # sharing a leg) saw a stale snapshot. Check the broker live; a
        # failed read fails CLOSED like the ctx read above.
        try:
            live_open = set(self.broker.open_symbols(book_id))
        except Exception as e:  # noqa: BLE001
            log.info(
                "baseline.submit_skipped_book_read_failed_live",
                strategy=strategy.id, symbol=symbol, book_id=book_id, err=str(e),
            )
            return
        if str(symbol).upper() in live_open:
            log.info(
                "baseline.submit_skipped_symbol_already_open_live",
                strategy=strategy.id, symbol=symbol, book_id=book_id,
            )
            return
        # Derive stop / target FIRST — we need the stop distance to do
        # proper risk-based sizing below. Strategies emit either
        # absolute prices or ATR multiples; baseline accepts whatever
        # they provide and fills the missing piece with a conservative
        # default.
        bracket = proposal.bracket
        stop = bracket.stop_price
        target = bracket.target_price
        if stop is None:
            # Default 1.5% adverse stop so baseline runs even when the
            # strategy emits ATR-only brackets we don't compute here.
            stop = (
                bracket.entry_price * 0.985
                if proposal.side == "BUY"
                else bracket.entry_price * 1.015
            )
        if target is None:
            target = (
                bracket.entry_price * 1.03
                if proposal.side == "BUY"
                else bracket.entry_price * 0.97
            )

        # P.45.Z — risk-based sizing. `fraction_equity` is the documented
        # *risk-per-trade* fraction of equity at the stop (not a notional
        # fraction). Solve `qty × |entry - stop| = equity × risk_pct`.
        # The prior code multiplied by a flat `100.0` ("leverage to
        # position notional") which made every baseline trade ~100×
        # over-sized — a 0.5%-risk proposal became ~50%-notional, and
        # the resulting baseline P&L swings (–$91 → +$431 on $10k books)
        # were not representative of the strategy at its intended risk.
        equity = self._equity_for(book_id, ctx)
        size_hint = proposal.size_hint
        qty = 0
        if size_hint.fixed_qty is not None:
            qty = int(size_hint.fixed_qty)
        elif size_hint.target_dollars is not None:
            # `target_dollars` is already a notional figure — no
            # risk-based conversion needed.
            if proposal.bracket.entry_price > 0:
                qty = max(
                    1,
                    int(
                        float(size_hint.target_dollars)
                        / proposal.bracket.entry_price
                    ),
                )
        else:
            pct = size_hint.fraction_equity or self.default_risk_per_trade_pct
            risk_per_share = abs(proposal.bracket.entry_price - stop)
            if risk_per_share > 0:
                qty = max(1, int(equity * float(pct) / risk_per_share))
            elif proposal.bracket.entry_price > 0:
                # Stop equals entry (degenerate). Fall back to risk_pct
                # as a notional fraction so we still take SOME position.
                qty = max(
                    1,
                    int(
                        equity * float(pct) / proposal.bracket.entry_price
                    ),
                )
        if qty <= 0:
            return

        # P.73 — seed the broker's last-known mark at the real entry price so
        # the first tick's real-price comparison starts from the entry, not a
        # stale/default value (the broker then marks to live prices each tick).
        bk = self.broker._books.get(book_id)
        if bk is not None:
            bk.last_price[proposal.symbol.upper()] = bracket.entry_price

        req = BracketRequest(
            symbol=proposal.symbol,
            side=proposal.side,
            qty=qty,
            entry_type="market",
            limit_price=None,
            take_profit_price=target,
            stop_price=stop,
            stop_limit_price=None,
            # P.73 — carry the strategy's max-hold so the shadow broker can
            # honor time exits (the monthly strategies are designed to exit
            # on time, not stop/target). Was silently dropped → those
            # strategies became stop/target lottery tickets.
            max_hold_seconds=getattr(
                proposal.bracket, "max_hold_seconds", None
            ),
        )
        # P.98 C — the per-plan platform ceiling, from THIS strategy's
        # timeframe (the primary resolves the identical value in
        # `orchestrator._resolve_hold`).
        try:
            from app.modules.risk.config import hold_cap_seconds

            _hold_cap = hold_cap_seconds(
                getattr(strategy, "timeframe", "INTRADAY"),
                honor_multi_day=self.honor_registered_holds_multi_day,
            )
        except Exception:  # noqa: BLE001
            _hold_cap = None
        try:
            ref = await self.broker.submit_bracket(
                book_id=book_id,
                req=req,
                strategy_id=strategy.id,
                max_hold_cap_seconds=_hold_cap,
            )
        except Exception as e:
            log.warning(
                "baseline.submit_err",
                strategy=strategy.id,
                symbol=proposal.symbol,
                err=str(e),
            )
            return

        # Audit only the submit event — the broker's on_fill callback
        # writes the trade row.
        if self.audit_logger is not None:
            try:
                await self.audit_logger.record(
                    action="BASELINE_STRATEGY_TRADE_SUBMITTED",
                    user="baseline",
                    payload={
                        "source": "BASELINE",
                        "strategy_id": strategy.id,
                        "symbol": proposal.symbol,
                        "side": proposal.side,
                        "qty": qty,
                        "book_id": book_id,
                        "order_id": ref.id,
                        "confidence": float(proposal.confidence),
                    },
                )
            except Exception:
                # P.46.B.2 — log + suppress (audit emit failures
                # never fatally interrupt baseline trading).
                log.exception("baseline.audit_emit_failed")

    # ── P.97 A5 — open-order persistence ──

    _OPEN_STATE_KEY = "baseline_open_orders"

    async def _persist_open_state(self) -> None:
        """Durable snapshot of the broker's live virtual orders + the
        order→trade/book maps, written after every entry/exit so a
        restart can reconstruct multi-day shadow positions. Best-effort:
        a persistence failure never interrupts baseline trading."""
        repo = self.engine_state_repo
        if repo is None:
            return
        if self._restore_read_failed:
            # Review round 2 — the boot read of the snapshot failed, so the
            # persisted copy is the ONLY record of the prior process's open
            # positions. Never overwrite it until the retry has restored it
            # (the first fill used to replace it with the live export).
            if not self._persist_skip_logged:
                self._persist_skip_logged = True
                log.warning("baseline.open_persist_withheld_restore_pending")
            return
        try:
            orders = list(self.broker.export_open_orders())
            o2t = dict(self._order_to_trade_id)
            o2b = dict(self._order_to_book_id)
            # P.97 post-ship audit — merge a snapshot that FAILED to restore
            # so the un-restored rows survive until the retry succeeds.
            un = self._unrestored_snapshot
            if isinstance(un, dict):
                have = {str(o.get("order_id")) for o in orders}
                for o in un.get("orders") or []:
                    if str(o.get("order_id")) not in have:
                        orders.append(o)
                for k, v in (un.get("order_to_trade") or {}).items():
                    o2t.setdefault(str(k), v)
                for k, v in (un.get("order_to_book") or {}).items():
                    o2b.setdefault(str(k), v)
            await repo.set(self._OPEN_STATE_KEY, {
                "orders": orders,
                "order_to_trade": o2t,
                "order_to_book": o2b,
            })
        except Exception as e:  # noqa: BLE001
            log.warning("baseline.open_persist_err", err=str(e))

    async def _on_fill(self, book_id: int, fill: Fill) -> None:
        if fill.leg == "entry":
            await self._handle_entry_fill(book_id, fill)
        else:
            await self._handle_exit_fill(book_id, fill)

    async def _handle_entry_fill(self, book_id: int, fill: Fill) -> None:
        book = await self.book_repo.get(book_id)
        if book is None:
            return
        now = (
            fill.ts.replace(tzinfo=None) if fill.ts.tzinfo else fill.ts
        )
        trade_id = await self.trade_repo.insert({
            "tenant_id": self.tenant_id,
            "book_id": book_id,
            "strategy_id": book.strategy_id,
            "symbol": fill.symbol,
            "side": fill.side,
            "entry_time": now,
            "entry_price": float(fill.price),
            "qty": int(fill.qty),
            "status": "OPEN",
        })
        self._order_to_trade_id[fill.order_id] = trade_id
        self._order_to_book_id[fill.order_id] = book_id
        await self._persist_open_state()  # P.97 A5

    async def _handle_exit_fill(self, book_id: int, fill: Fill) -> None:
        trade_id = self._order_to_trade_id.pop(fill.order_id, None)
        if trade_id is None:
            return
        self._order_to_book_id.pop(fill.order_id, None)
        # Look up the OPEN trade to compute P&L.
        existing = await self.trade_repo.get(trade_id)
        if existing is None:
            return
        # Side of the EXIT fill is opposite of entry; figure direction:
        entry_side = existing.side
        qty = int(existing.qty)
        entry_price = float(existing.entry_price)
        exit_price = float(fill.price)
        if entry_side == "BUY":
            pnl = (exit_price - entry_price) * qty
        else:
            pnl = (entry_price - exit_price) * qty
        pnl_pct = pnl / (entry_price * qty) if entry_price > 0 else 0.0
        # P.73 — prefer the broker's exact reason (STOP / TARGET /
        # TIME_MAX_HOLD); the leg taxonomy can't express a time exit, so
        # without this every forced close was mislabeled STOP.
        reason = fill.reason or (
            "TARGET" if fill.leg == "take_profit" else "STOP"
        )
        now = fill.ts.replace(tzinfo=None) if fill.ts.tzinfo else fill.ts
        await self.trade_repo.mark_closed(
            trade_id,
            exit_time=now,
            exit_price=exit_price,
            pnl=pnl,
            pnl_pct=pnl_pct,
            reason=reason,
        )
        await self._persist_open_state()  # P.97 A5
        # Update the book's current_equity.
        book = await self.book_repo.get(book_id)
        # P.45.Y — audit the exit so LIVE DECISIONS shows it.
        # Without this, only `BASELINE_STRATEGY_TRADE_SUBMITTED` rows
        # surfaced and the operator saw the bot as "BUY-only" even
        # though hundreds of trades were closing in the DB.
        if self.audit_logger is not None:
            try:
                await self.audit_logger.record(
                    action="BASELINE_STRATEGY_TRADE_CLOSED",
                    user="baseline",
                    payload={
                        "source": "BASELINE",
                        "strategy_id": book.strategy_id if book else None,
                        "symbol": fill.symbol,
                        "side": existing.side,  # the original entry side
                        "qty": qty,
                        "book_id": book_id,
                        "trade_id": trade_id,
                        "entry_price": entry_price,
                        "exit_price": exit_price,
                        "pnl": round(pnl, 2),
                        "pnl_pct": round(pnl_pct, 4),
                        "reason": reason,
                    },
                )
            except Exception:
                # P.46.B.2 — log + suppress (audit emit failures
                # never fatally interrupt baseline trading).
                log.exception("baseline.audit_emit_failed")
        if book is not None:
            new_equity = float(book.current_equity) + pnl
            await self.book_repo.update_equity(book_id, new_equity)
            # P.45.Z — keep the in-memory cache in sync so the next
            # tick's sizing sees current equity, not the seed.
            self._book_equity[book_id] = new_equity
            # Drawdown breaker — pause this book for the remainder of the
            # week if it has dropped > drawdown_pause_pct from start.
            dd_pct = (
                (book.starting_equity - new_equity) / book.starting_equity
                if book.starting_equity > 0
                else 0.0
            )
            if dd_pct > self.drawdown_pause_pct:
                self._paused_books.add(book_id)
                if self.audit_logger is not None:
                    try:
                        await self.audit_logger.record(
                            action="BASELINE_BOOK_PAUSED",
                            user="baseline",
                            payload={
                                "source": "BASELINE",
                                "book_id": book_id,
                                "strategy_id": book.strategy_id,
                                "dd_pct": round(dd_pct, 4),
                                "threshold": self.drawdown_pause_pct,
                            },
                        )
                    except Exception:
                        # P.46.B.2 — audit emit failure is non-fatal but
                        # not silent; log with stack so a real
                        # AuditLogger bug surfaces in the file log.
                        log.exception("baseline.audit_emit_failed")

    def _build_ctx(
        self, strategy_id: str, *, book_id: int | None = None,
    ) -> PlatformCtx | None:
        if book_id is None:
            book_id = self.book_manager.book_id_for(strategy_id)
        if book_id is None:
            return None
        # Synchronous fetch through the broker's in-memory state for
        # equity; falls back to starting_equity if not yet seeded.
        # The book row in DB has the authoritative current_equity — but
        # for ctx purposes we want it cheap; reading per-tick from DB
        # would balloon read load. Use the broker's last-known mark as
        # a fast proxy, and refresh from DB on the post-close path.
        equity = self._cached_equity(book_id)
        # P.97 review [18]/[34] — populate the book's own open positions
        # so a strategy's "already held" / holding checks are live. An
        # empty {} made VOL_MANAGED_SPY / QUALITY / TOM re-enter every
        # day and STACK positions in the validation book.
        open_positions: dict[str, object] = {}
        book_read_ok = True
        try:
            open_positions = {
                sym: True for sym in self.broker.open_symbols(book_id)
            }
        except Exception:
            # P.97 post-ship audit — an EMPTY dict used to be
            # indistinguishable from a FAILED read; strategies (and the
            # submit guard) now see `book_read_ok=False` and stand aside.
            open_positions = {}
            book_read_ok = False
        return PlatformCtx(
            tenant_id=self.tenant_id,
            now=datetime.now(UTC),
            equity=equity,
            open_positions=open_positions,
            book_read_ok=book_read_ok,
            regime=None,
            market_data=self.market_data,
            anthropic=self.anthropic,
            finnhub=self.finnhub,
            audit_logger=self.audit_logger,
            engine_state_repo=self.engine_state_repo,
        )

    def _cached_equity(self, book_id: int) -> float:
        """P.45.Z — read the live per-book equity that
        `_handle_exit_fill` writes to `_book_equity`. Falls back to
        `starting_equity` only when no exits have run yet (warm start).
        Before this fix the runner always returned `starting_equity`,
        so books never compounded or throttled.
        """
        cached = self._book_equity.get(book_id)
        if cached is not None:
            return float(cached)
        return float(self.book_manager.starting_equity)

    def _equity_for(self, book_id: int, ctx: PlatformCtx) -> float:
        """Sizing-path equity. Prefers the runner's live cache; falls
        back to the strategy ctx's equity if (somehow) the book has
        never had an exit recorded."""
        cached = self._book_equity.get(book_id)
        if cached is not None:
            return float(cached)
        return float(ctx.equity)

    # ── observability ──

    def state(self) -> dict[str, Any]:
        return {
            "tick_count": self._tick_count,
            "books": dict(self.book_manager.book_ids),
            "paused_books": sorted(self._paused_books),
            "tracked_orders": len(self._order_to_trade_id),
        }

    def clear_pauses(self) -> None:
        """Operator-facing — clear weekly pause set (e.g. ISO week rolls)."""
        self._paused_books.clear()

    async def on_books_reset(self) -> None:
        """P.97 review [22] — after `POST /api/baseline/reset` orphans the
        open trade ROWS, tear down the matching in-memory + persisted
        broker state so a later exit fill can't resurrect an
        operator-CANCELED row (and a restart can't restore it):
          * cancel every book's open virtual orders in the broker;
          * drop the order→trade / order→book maps;
          * clear the persisted A5 open-state snapshot.
        Best-effort — a reset must never fail on cleanup."""
        try:
            for book_id in list(self.broker._books.keys()):
                with contextlib.suppress(Exception):
                    await self.broker.cancel_book(book_id)
        except Exception:
            log.warning("baseline.reset_cancel_books_err", exc_info=True)
        self._order_to_trade_id.clear()
        self._order_to_book_id.clear()
        # Review round 2 — the reset cancelled every OPEN row, so nothing in
        # a stashed / unread snapshot is restorable any more.
        self._unrestored_snapshot = None
        self._restore_read_failed = False
        repo = self.engine_state_repo
        if repo is not None:
            with contextlib.suppress(Exception):
                await repo.set(self._OPEN_STATE_KEY, {
                    "orders": [], "order_to_trade": {}, "order_to_book": {},
                })
