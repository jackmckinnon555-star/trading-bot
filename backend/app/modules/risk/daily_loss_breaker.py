"""DailyLossBreaker — 5-tier auto-shutdown.

Per plan Step 49:
  -2%  → WARN  (notify Slack + log NOTIFY level)
  -3%  → PAUSE (block new entries; existing positions/exits still run)
  -5%  → FLATTEN ALL + cancel all orders (kill switch engage)
  -7%  → KILL with 24h lockout (writes data/live_trading_kill.flag with `until=` next session open)
  -10% → KILL with 7-day lockout

Cron-driven: runs continuously during RTH at 5-second intervals. Cannot be
overridden by an admin command — operator must edit the kill flag file
manually after a 24h/7d lockout. The audit log records every breaker fire.
"""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import IntEnum

import structlog

from app.modules.executor.live_trading_lock import LiveTradingLock

log = structlog.get_logger("risk.daily_loss_breaker")


class BreakerTier(IntEnum):
    OK = 0
    WARN = 1
    PAUSE = 2
    FLATTEN = 3
    KILL_24H = 4
    KILL_7D = 5


TIER_THRESHOLDS: list[tuple[BreakerTier, float]] = [
    (BreakerTier.KILL_7D, -0.10),
    (BreakerTier.KILL_24H, -0.07),
    (BreakerTier.FLATTEN, -0.05),
    (BreakerTier.PAUSE, -0.03),
    (BreakerTier.WARN, -0.02),
]


@dataclass(slots=True)
class BreakerOutcome:
    tier: BreakerTier
    loss_pct: float
    actions_taken: list[str]
    notes: str = ""


def classify(loss_pct: float) -> BreakerTier:
    """`loss_pct` is signed: -0.05 means -5%."""
    for tier, threshold in TIER_THRESHOLDS:
        if loss_pct <= threshold:
            return tier
    return BreakerTier.OK


class OwnPositionPnLUnknown(RuntimeError):
    """P.101 review 19 — the broker returned no P&L for a position THIS
    install holds; the loss ladder cannot be evaluated honestly."""


def own_book_unrealized(
    positions: object,
    own_symbols: "set[str] | dict[str, float]",
    *,
    strict: bool = False,
) -> dict[str, float]:
    """P.90 A4 — per-symbol unrealized P/L for THIS install's own book.

    The shared paper account carries other installs' positions; only
    account positions whose symbol has an OPEN row in OUR trades table
    count toward OUR daily loss (June 24: a foreign −$9.2k open loss
    tripped this bot's KILL_24H/KILL_7D while it held zero positions).

    P.90 review — Alpaca returns ONE aggregate position per symbol per
    account, so a symbol held by BOTH this install and a foreign install
    carries the foreign qty's P/L in the same `unrealized_pl`. Pass
    `own_symbols` as a dict {symbol: own_qty} (from our OPEN rows — the
    same qty the kill switch scopes its closes with) and the position's
    P/L is pro-rated by own_qty/position_qty. A plain set keeps the
    legacy full-charge behavior (fail direction: over-count = fail-safe).

    P.101 review 19 — a position the broker returned without a P&L
    (`pl_known=False`) is skipped for a FOREIGN symbol; for an own symbol
    `strict=True` (the breaker) raises OwnPositionPnLUnknown so the cycle is
    skipped and reported, and the default (display paths) leaves it out.
    """
    qty_map: dict[str, float] = (
        own_symbols if isinstance(own_symbols, dict) else {}
    )
    own: dict[str, float] = {}
    for p in positions or []:  # type: ignore[union-attr]
        sym = getattr(p, "symbol", None)
        if sym not in own_symbols:
            continue
        if not getattr(p, "pl_known", True):
            if strict:
                raise OwnPositionPnLUnknown(
                    f"the broker returned no P&L for own position {sym}"
                )
            continue
        upl = float(getattr(p, "unrealized_pl", 0) or 0)
        own_qty = qty_map.get(str(sym))
        pos_qty = abs(float(getattr(p, "qty", 0) or 0))
        if own_qty is not None and pos_qty > 0:
            upl *= min(1.0, abs(float(own_qty)) / pos_qty)
        own[str(sym)] = own.get(str(sym), 0.0) + upl
    return own


def session_marks_for_mode(
    snap, *, day: str, mode: str, current: dict[str, float]
) -> tuple[dict | None, dict[str, float]]:
    """P.100 verification V09/V24 — today's session-open unrealized marks
    for ONE mode, kept side by side with every other mode's.

    The marks were one shared record stamped with a single mode, so a
    same-day LIVE -> PAPER -> LIVE round trip re-seeded LIVE's marks at the
    CURRENT (already losing) unrealized, and the breaker forgot today's LIVE
    loss. Marks are now kept per mode for the day; a mode's marks are seeded
    once, the first time that mode is evaluated that day, and never
    overwritten by another mode. A legacy single-mode record for today is
    carried into the new shape.

    Returns (record_to_write or None, marks_for_mode)."""
    mode = str(mode or "").upper()
    if not isinstance(snap, dict) or snap.get("date") != day:
        return {"date": day, "by_mode": {mode: dict(current)}}, dict(current)
    by_mode = {
        str(k).upper(): dict(v)
        for k, v in (snap.get("by_mode") or {}).items()
        if isinstance(v, dict)
    }
    converted = False
    if isinstance(snap.get("marks"), dict):
        legacy_mode = str(snap.get("mode") or "").upper()
        if legacy_mode not in by_mode:
            by_mode[legacy_mode] = dict(snap["marks"])
        converted = True
    if mode in by_mode:
        marks = by_mode[mode]
        record = {"date": day, "by_mode": by_mode} if converted else None
        return record, marks
    by_mode[mode] = dict(current)
    return {"date": day, "by_mode": by_mode}, dict(current)


def session_marks_read(snap, *, day: str, mode: str) -> dict[str, float]:
    """Read-only view of `session_marks_for_mode` (the header never seeds)."""
    mode = str(mode or "").upper()
    if not isinstance(snap, dict) or snap.get("date") != day:
        return {}
    by_mode = snap.get("by_mode")
    if isinstance(by_mode, dict):
        for k, v in by_mode.items():
            if str(k).upper() == mode and isinstance(v, dict):
                return dict(v)
    if isinstance(snap.get("marks"), dict):
        legacy_mode = str(snap.get("mode") or "").upper()
        if not legacy_mode or legacy_mode == mode:
            return dict(snap["marks"])
    return {}


def session_unrealized_delta(
    own_upl: dict[str, float], marks: dict[str, float]
) -> float:
    """P.90 C1 — TODAY's unrealized contribution: (now − session-open
    mark) per own position. A multi-day position's lifetime open P/L
    used to count in full against every day's −5/−7/−10% budget; the
    "daily" ladder was really a cumulative limit. Positions opened
    today have no mark → their full value counts.
    """
    total = 0.0
    for sym, upl in own_upl.items():
        total += upl - float(marks.get(sym, 0.0) or 0.0)
    return total


class DailyLossBreaker:
    def __init__(
        self,
        *,
        engage_kill: Callable[[str], Awaitable[None]],     # async — full kill switch
        pause: Callable[[], Awaitable[None]],              # async — pause new entries
        broadcaster=None,
        notifier: Callable[[str, str], Awaitable[None]] | None = None,  # (severity, message)
        mode: str = "PAPER",
        audit_logger=None,
        risk_breaches_repo=None,
    ):
        self.engage_kill = engage_kill
        self.pause = pause
        self.broadcaster = broadcaster
        self.notifier = notifier
        # P.45.AA — mode awareness. The KILL_24H / KILL_7D tiers persist a
        # real-money kill flag on disk; in DEMO that has no semantics
        # (virtual money, no real risk) and just leaves the operator
        # staring at a 7-day lockdown they can't explain. When mode is
        # DEMO we still log + audit + broadcast (so the breaker tripping
        # is visible) but we DO NOT write the persistent flag.
        self.mode = (mode or "PAPER").upper()
        self.audit_logger = audit_logger
        # Daily-routine plan: structured persistence of every tier change so
        # the daily report's Alerts section can SELECT WHERE breach_ts
        # BETWEEN ? without scraping audit JSON. Optional — None means the
        # breaker still runs normally, just without the queryable row.
        self.risk_breaches_repo = risk_breaches_repo
        self.last_tier_fired: BreakerTier = BreakerTier.OK
        # P.50.E2 — ET day this breaker session belongs to. The tier
        # idempotency guard (`tier <= last_tier_fired`) is meant to be
        # per-DAY, but nothing ever reset it: a WARN fired Tuesday
        # suppressed Wednesday's WARN (and the persisted tier state
        # stayed stale) on a long-running instance. Track the ET date
        # and reset on rollover.
        self._session_day: str | None = None

    def _reset_if_new_day(self) -> None:
        from zoneinfo import ZoneInfo

        try:
            today_et = (
                datetime.now(UTC)
                .astimezone(ZoneInfo("America/New_York"))
                .date()
                .isoformat()
            )
        except Exception:
            today_et = datetime.now(UTC).date().isoformat()
        if self._session_day != today_et:
            if (
                self._session_day is not None
                and self.last_tier_fired != BreakerTier.OK
            ):
                log.info(
                    "breaker.new_day_tier_reset",
                    prior_tier=self.last_tier_fired.name,
                    day=today_et,
                )
            self._session_day = today_et
            self.last_tier_fired = BreakerTier.OK

    async def evaluate(
        self,
        *,
        starting_equity: float,
        realized_pnl_today: float,
        unrealized_pnl_today: float,
    ) -> BreakerOutcome:
        self._reset_if_new_day()
        if starting_equity <= 0:
            return BreakerOutcome(BreakerTier.OK, 0.0, [], "no_starting_equity")

        loss = (realized_pnl_today + unrealized_pnl_today) / starting_equity
        tier = classify(loss)
        actions: list[str] = []

        # Idempotency: don't refire WARN/PAUSE if already past it.
        if tier <= self.last_tier_fired:
            return BreakerOutcome(tier, loss, [], "already_at_or_past_tier")

        if tier == BreakerTier.WARN:
            msg = f"DAILY LOSS WARN — {loss:.2%} of starting equity"
            actions.append("warn_logged")
            log.warning("breaker.warn", loss_pct=loss)
            await self._notify("WARN", msg)

        elif tier == BreakerTier.PAUSE:
            msg = f"DAILY LOSS PAUSE — {loss:.2%}; new entries blocked"
            actions.append("engine_paused")
            try:
                await self.pause()
            except Exception as e:
                log.warning("breaker.pause_err", err=str(e))
            await self._notify("WARN", msg)

        elif tier == BreakerTier.FLATTEN:
            msg = f"DAILY LOSS FLATTEN — {loss:.2%}; closing all positions"
            actions.append("kill_engaged")
            try:
                # P.46.G — DEMO bypass extends to the kill engagement
                # itself (P.45.AA only bypassed the persistent flag).
                # In DEMO we still call pause() so no new positions,
                # but we DON'T touch the kill switch — kill is a real-
                # money safety device.
                if self.mode == "DEMO":
                    log.warning(
                        "breaker.flatten_kill_skipped_demo",
                        loss_pct=loss,
                    )
                    try:
                        await self.pause()
                    except Exception as e:
                        log.warning("breaker.pause_err", err=str(e))
                    actions.append("kill_skipped_demo")
                    if self.audit_logger is not None:
                        try:
                            await self.audit_logger.record(
                                action="DAILY_LOSS_KILL_SKIPPED_DEMO",
                                user="system",
                                payload={
                                    "tier": "FLATTEN",
                                    "loss_pct": round(loss, 6),
                                    "reason": "DAILY_LOSS_5PCT",
                                    "mode": self.mode,
                                    "note": "DEMO bypass — kill switch "
                                    "is a real-money safety device",
                                },
                            )
                        except Exception:
                            log.exception("breaker.audit_skip_err")
                else:
                    await self.engage_kill("DAILY_LOSS_5PCT")
                # P.100 P0.5 — FLATTEN now leaves a PERSISTENT trace too.
                # Before this it engaged the kill switch and paused the
                # engine but wrote no flag, and the seven-gate lock reads the
                # FILE: a `soft_restart`, or one press of Start, cleared
                # the in-memory kill while every gate still reported green
                # — a -5% day could resume placing real-money orders.
                # Short-dated (the next session open) so -5% stays
                # distinct from -7%'s 24h and -10%'s 7 days, and clears
                # itself without an extra operator step.
                await self._write_or_skip_kill_flag(
                    tier=tier,
                    until=_next_session_open_utc(),
                    loss_pct=loss,
                    reason="DAILY_LOSS_5PCT",
                    actions=actions,
                )
            except Exception as e:
                log.error("breaker.kill_err", err=str(e))
            await self._notify("CRITICAL", msg)

        elif tier == BreakerTier.KILL_24H:
            msg = f"DAILY LOSS KILL 24H — {loss:.2%}; locked until next session"
            until = datetime.now(UTC) + timedelta(hours=24)
            try:
                # P.46.G — same DEMO bypass for the kill engagement;
                # the persistent flag is already bypassed in DEMO by
                # _write_or_skip_kill_flag (P.45.AA).
                if self.mode == "DEMO":
                    try:
                        await self.pause()
                    except Exception:
                        pass
                    actions.append("kill_skipped_demo")
                else:
                    await self.engage_kill("DAILY_LOSS_7PCT_24H")
                await self._write_or_skip_kill_flag(
                    tier=tier,
                    until=until,
                    loss_pct=loss,
                    reason="DAILY_LOSS_7PCT_24H",
                    actions=actions,
                )
            except Exception as e:
                log.error("breaker.kill24_err", err=str(e))
            await self._notify("CRITICAL", msg)

        elif tier == BreakerTier.KILL_7D:
            msg = f"DAILY LOSS KILL 7D — {loss:.2%}; locked for 7 days"
            until = datetime.now(UTC) + timedelta(days=7)
            try:
                if self.mode == "DEMO":
                    try:
                        await self.pause()
                    except Exception:
                        pass
                    actions.append("kill_skipped_demo")
                else:
                    await self.engage_kill("DAILY_LOSS_10PCT_7D")
                await self._write_or_skip_kill_flag(
                    tier=tier,
                    until=until,
                    loss_pct=loss,
                    reason="DAILY_LOSS_10PCT_7D",
                    actions=actions,
                )
            except Exception as e:
                log.error("breaker.kill7_err", err=str(e))
            await self._notify("CRITICAL", msg)

        self.last_tier_fired = tier
        if self.broadcaster is not None:
            self.broadcaster.publish(
                "HEALTH",
                {
                    "event": "DAILY_LOSS_BREAKER",
                    "tier": tier.name,
                    "loss_pct": loss,
                    "actions": actions,
                    "ts": datetime.now(UTC).isoformat(),
                },
            )
        # Persist a structured breach row for the daily report (best-effort).
        # Idempotency guard above already filters re-fires of the same tier;
        # the row only gets written on a real tier escalation.
        if self.risk_breaches_repo is not None:
            try:
                tier_threshold = next(
                    (t for tt, t in TIER_THRESHOLDS if tt == tier), None
                )
                await self.risk_breaches_repo.insert(
                    breach_type="daily_loss",
                    tier=tier.name,
                    limit_value=tier_threshold,
                    current_value=round(loss, 6),
                    action_taken=",".join(actions) if actions else None,
                    payload_json={
                        "starting_equity": starting_equity,
                        "realized_pnl_today": realized_pnl_today,
                        "unrealized_pnl_today": unrealized_pnl_today,
                        "mode": self.mode,
                    },
                )
            except Exception as e:
                log.warning("breaker.risk_breach_persist_err", err=str(e))
        return BreakerOutcome(tier, loss, actions)

    async def _notify(self, severity: str, message: str) -> None:
        if self.notifier is not None:
            try:
                await self.notifier(severity, message)
            except Exception as e:
                log.warning("breaker.notify_err", err=str(e))
        if self.broadcaster is not None:
            self.broadcaster.publish(
                "LOGS",
                {
                    "ts": datetime.now(UTC).isoformat(),
                    "level": severity,
                    "module": "risk.daily_loss_breaker",
                    "message": message,
                },
            )

    def reset_for_new_session(self) -> None:
        self.last_tier_fired = BreakerTier.OK

    async def _write_or_skip_kill_flag(
        self,
        *,
        tier: BreakerTier,
        until: datetime,
        loss_pct: float,
        reason: str,
        actions: list[str],
    ) -> None:
        """P.45.AA — DEMO-aware persistent kill-flag writer.

        In DEMO: skip the write (it's a real-money safety device) but
        emit a persistent audit row so the operator can still see the
        breaker fired. In PAPER/LIVE: write the flag AND emit a matching
        audit row.
        """
        # P.91 — resolve the flag path through the module helper (user_data_dir
        # + test-time overrides), not a CWD-relative constant.
        from app.modules.executor.live_trading_lock import kill_flag_file  # local import keeps cycle out of module load

        KILL_FLAG = kill_flag_file()

        tier_name = tier.name
        if self.mode == "DEMO":
            log.warning(
                "breaker.kill_flag_skipped_demo",
                tier=tier_name,
                loss_pct=loss_pct,
                would_have_written_to=str(KILL_FLAG),
                until=until.isoformat(),
            )
            actions.append(f"{tier_name.lower()}_flag_skipped_demo")
            if self.audit_logger is not None:
                try:
                    await self.audit_logger.record(
                        action="DAILY_LOSS_KILL_FLAG_SKIPPED_DEMO",
                        user="system",
                        payload={
                            "tier": tier_name,
                            "until": until.isoformat(),
                            "loss_pct": round(loss_pct, 6),
                            "reason": reason,
                            "mode": self.mode,
                            "note": "DEMO bypass — no persistent kill flag written",
                        },
                    )
                except Exception as e:
                    log.warning("breaker.audit_skip_err", err=str(e))
            return

        # PAPER / LIVE — actually write the flag. `mode=` lets the DEMO boot
        # sweep tell a PAPER-era stale flag (clearable) from a LIVE lockout
        # (never cleared by a DEMO relaunch — P.91 review B2-23).
        outcome = LiveTradingLock.write_kill_flag(
            until=until,
            tier=tier_name,
            reason=reason,
            loss_pct=loss_pct,
            mode=self.mode,
        )
        # P.100 review C03 — a longer lockout already in force is kept; say so
        # rather than claiming this tier's shorter expiry took effect.
        kept = outcome == "kept_stricter"
        actions.append(
            f"{tier_name.lower()}_flag_kept_stricter" if kept
            else f"{tier_name.lower()}_flag_written"
        )
        log.warning(
            "breaker.kill_flag_kept_stricter" if kept else "breaker.kill_flag_written",
            tier=tier_name,
            loss_pct=loss_pct,
            path=str(KILL_FLAG),
            until=until.isoformat(),
        )
        if self.audit_logger is not None:
            try:
                await self.audit_logger.record(
                    action="DAILY_LOSS_KILL_FLAG_WRITTEN",
                    user="system",
                    payload={
                        "tier": tier_name,
                        "until": until.isoformat(),
                        "loss_pct": round(loss_pct, 6),
                        "reason": reason,
                        "mode": self.mode,
                        "path": str(KILL_FLAG),
                        "kept_stricter_existing_flag": kept,
                    },
                )
            except Exception as e:
                log.warning("breaker.audit_write_err", err=str(e))


def _next_session_open_utc(now: datetime | None = None) -> datetime:
    """P.100 P0.5 — when a -5% FLATTEN lockout expires: the first weekday
    09:30 ET AFTER the current ET date, in UTC.

    P.100 review C04 — always the open after today, never today's own open.
    The breaker evaluates around the clock and a pre-market gap can fire it;
    a flag written at 08:10 ET that expired at 09:30 the same morning blocked
    no session at all. Anchoring to the ET date the loss is charged to keeps
    the tier to "the rest of this trading day", whenever it fires.

    Weekday-aware, not holiday-aware: on a holiday the flag expires a session
    early, which errs toward LESS lockout — the right direction for the
    softest of the three kill tiers."""
    from zoneinfo import ZoneInfo

    et = ZoneInfo("America/New_York")
    cur = (now or datetime.now(UTC)).astimezone(et)
    nxt = (cur + timedelta(days=1)).replace(hour=9, minute=30, second=0, microsecond=0)
    while nxt.weekday() >= 5:  # Sat/Sun
        nxt = nxt + timedelta(days=1)
    return nxt.astimezone(UTC)


def _kill_incomplete(counts: dict) -> bool:
    """P.100 P0.2 — True when a kill engaged but could NOT be proven flat.

    `positions_closed` counts SUBMISSIONS. A timed-out close is never
    re-submitted (re-closing a position that did close would open a short),
    and a blown phase budget leaves rows unattempted — both are positions
    whose state at the broker is unknown."""
    # One definition, owned by the kill switch (P.100 verification V11).
    from app.modules.executor.kill_switch import kill_result_incomplete

    return kill_result_incomplete(counts)


def build_daily_loss_breaker(
    *,
    kill_switch,
    orchestrator,
    broadcaster=None,
    alert_sink=None,
    mode: str = "PAPER",
    audit_logger=None,
    risk_breaches_repo=None,
) -> DailyLossBreaker:
    """Construct a DailyLossBreaker wired to engage the kill switch +
    pause the orchestrator.

    P.43.A2 — single source of truth for breaker wiring. Both the
    lifespan startup path and the `soft_restart` broker-rewire path
    build the breaker; before this helper existed the rewire path
    nulled the breaker and never rebuilt it, leaving live trading
    with no -5% circuit breaker after any mode switch. Routing both
    call sites through one factory keeps the wiring from drifting.
    """
    import contextlib as _ctx

    async def _engage_kill(reason: str) -> None:
        counts = await kill_switch.engage(reason=reason) or {}
        await orchestrator.pause()
        # P.100 P0.2 — the automated path needs the same honesty as the
        # operator's button: a flatten that timed out, blew its budget, or
        # could not confirm every close leaves REAL positions in an unknown
        # state, and nothing else would have said so.
        # P.100 verification V11 — the switch records its own verdict; only
        # a switch that could not (no audit logger wired) is covered here.
        if (
            audit_logger is not None
            and _kill_incomplete(counts)
            and not counts.get("incomplete_audited")
        ):
            with _ctx.suppress(Exception):
                await audit_logger.record(
                    action="KILL_SWITCH_INCOMPLETE",
                    user="breaker",
                    payload={"reason": reason, **counts},
                )
        if alert_sink is not None:
            with _ctx.suppress(Exception):
                await alert_sink.kill_switch_engaged(
                    reason=reason, manual=False
                )

    async def _pause() -> None:
        await orchestrator.pause()

    return DailyLossBreaker(
        engage_kill=_engage_kill,
        pause=_pause,
        broadcaster=broadcaster,
        notifier=(
            alert_sink.as_breaker_notifier if alert_sink is not None else None
        ),
        mode=mode,
        audit_logger=audit_logger,
        risk_breaches_repo=risk_breaches_repo,
    )
