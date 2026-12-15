"""Book-level drawdown throttle (P.27.C / §P.27.4.4 risk control).

Three threshold tiers acting on the **combined-book** equity curve:

  Level 1 — 5% DD  → halve all enabled strategies' sleeves
                     (audit DRAWDOWN_THROTTLE_50PCT)
  Level 2 — 8% DD  → halve again from current (cumulative ~25% of
                     pre-throttle); audit DRAWDOWN_THROTTLE_25PCT
  Level 3 — 10% DD → KILL switch + 7-day lockout; audit DRAWDOWN_KILL

Recovery: when DD returns < 2% for 5 consecutive evaluation calls
(default 5min cadence × 5 = ~25 min in steady-state, or 5 daily
checks at the off-RTH cadence), restore the sleeve % values
recorded in `pre_throttle_sleeves` and audit DRAWDOWN_RECOVERY.

State persisted to `engine_state.drawdown_throttle_state`:
  {
    "active_level": "DRAWDOWN_THROTTLE_50PCT" | ...,
    "engaged_at": ISO,
    "pre_throttle_sleeves": {strategy_id: float, ...},
    "consecutive_recovery_evals": int,
    "current_dd_pct": float,
    "peak_combined_pnl": float,
  }

Pure-mostly: `evaluate(equity_rows)` returns a typed `ThrottleDecision`
without side effects. `apply(decision)` is the only writer.
"""
from __future__ import annotations

import asyncio
import contextlib
import math
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import structlog

log = structlog.get_logger("risk.drawdown_throttle")

#: P.101 review 6 — every read-modify-write of `drawdown_throttle_state`
#: (this throttle's run, the lifecycle's cut cap, unlock's snapshot
#: rewrite, the operator override) holds this. One process, one event loop.
THROTTLE_STATE_LOCK = asyncio.Lock()

#: P.103 (S1) — how long the throttle may skip its evaluations while an
#: engine rebuild (soft_restart, mode switch) is in progress before its
#: loop's heartbeat reports it.
REBUILD_SKIP_ALERT_S: float = 900.0


def rebuild_skip_error(since: float | None, *, now: float) -> str | None:
    """P.103 (S1) — the loop's heartbeat error once the throttle has been
    skipping for a rebuild longer than REBUILD_SKIP_ALERT_S (monotonic
    seconds); None while it has not, or when it is not skipping."""
    if since is None:
        return None
    held = now - since
    if held <= REBUILD_SKIP_ALERT_S:
        return None
    return (
        f"an engine rebuild (mode switch or restart) has been in progress for "
        f"{int(held)}s - the drawdown throttle has not evaluated"
    )


# P.103 round 22 (tests#0) — after a run skipped for a rebuild the loop
# checks again within this many seconds, so a tier (in LIVE the kill tier)
# is decided soon after the rebuild ends.
REBUILD_RECHECK_S: float = 15.0


def rebuild_skip_step(throttle: Any, *, interval_s: float, now: float) -> tuple[float, str | None]:
    """P.103 round 22 (tests#0) — the drawdown loop's response to a run the
    throttle skipped for a rebuild: the next sleep (no longer than
    REBUILD_RECHECK_S, never longer than the loop's own interval) and the
    heartbeat error (a rebuild still running after REBUILD_SKIP_ALERT_S).
    Factored out of the lifespan loop so the loop's behaviour is tested."""
    return (
        min(float(interval_s), REBUILD_RECHECK_S),
        rebuild_skip_error(getattr(throttle, "rebuild_skipped_since", None), now=now),
    )


def loop_seconds_override(raw: str | None, *, default: float) -> float:
    """P.103 round 22 (tests#0) — a test override of one of the drawdown
    loop's waits (TRA_DRAWDOWN_BOOT_DELAY_S / TRA_DRAWDOWN_INTERVAL_S). It
    can only shorten the wait: the value is clamped to [0.1 s, default],
    and anything unreadable keeps the default.

    P.103 round 23 (claims#3) — honoured only under pytest. A shorter
    interval also shortens recovery (five healthy evaluations restore the
    sleeves), so a variable left in the environment of a real launch would
    loosen the throttle; the installed app ignores it."""
    if raw is None:
        return float(default)
    try:
        from app.paths import _running_under_pytest

        if not _running_under_pytest():
            return float(default)
    except Exception:  # noqa: BLE001
        return float(default)
    try:
        v = float(raw)
    except (TypeError, ValueError):
        return float(default)
    if v != v:  # NaN
        return float(default)
    return min(float(default), max(0.1, v))


# ─────────────────────────── policy ───────────────────────────


@dataclass(slots=True, frozen=True)
class ThrottleLevel:
    """One tier of the drawdown ladder. Higher `pct_drawdown` = more
    severe; the highest one whose threshold is crossed wins."""

    pct_drawdown: float
    sleeve_multiplier: float  # 0.5 / 0.25 / 0.0
    name: str


DEFAULT_LEVELS: tuple[ThrottleLevel, ...] = (
    ThrottleLevel(0.05, 0.50, "DRAWDOWN_THROTTLE_50PCT"),
    ThrottleLevel(0.08, 0.25, "DRAWDOWN_THROTTLE_25PCT"),
    ThrottleLevel(0.10, 0.00, "DRAWDOWN_KILL"),
)

# P.46.H — DEMO mode uses much looser thresholds. The throttle is
# measuring DD on the virtual book equity ($10k starting), not real
# money. A 5% DD here is just $500 of virtual paper P&L noise; firing
# tier-3 (sleeves to 0 + audit storm) for that locks the operator out
# of their session for no real risk. DEMO_LEVELS keeps the SAME tier
# names + sleeve multipliers but raises the thresholds: tier-1 at 20%
# real account DD, tier-2 at 35%, tier-3 (kill) at 50%. Real-money
# (PAPER/LIVE) keeps DEFAULT_LEVELS.
DEMO_LEVELS: tuple[ThrottleLevel, ...] = (
    ThrottleLevel(0.20, 0.50, "DRAWDOWN_THROTTLE_50PCT"),
    ThrottleLevel(0.35, 0.25, "DRAWDOWN_THROTTLE_25PCT"),
    ThrottleLevel(0.50, 0.00, "DRAWDOWN_KILL"),
)

# P.60.A — PAPER uses the same looser thresholds as DEMO (20/35/50),
# NOT the real-money 5/8/10. The operator's engine was KILLED on a
# 24.8% pull-back-from-peak (gave back gains from a +$13,302 peak on a
# $10k virtual account) because PAPER was mis-calibrated with
# DEFAULT_LEVELS — a 10% give-back is normal volatility on paper money,
# not a catastrophe. DEFAULT_LEVELS (5/8/10) is now reserved for LIVE
# only, where the throttle guards REAL capital. The PAPER tier-3 kill
# (50%) still engages the kill switch (unlike DEMO, which bypasses it),
# but a stale PAPER auto-kill is auto-cleared on boot (lifespan sweep).
PAPER_LEVELS: tuple[ThrottleLevel, ...] = DEMO_LEVELS

DEFAULT_RECOVERY_THRESHOLD_PCT = 0.02
DEFAULT_RECOVERY_EVALS_REQUIRED = 5
# P.90 C1 — the old value of 90 was documented "~30d at 3 snapshots/day"
# but the equity writer runs every 30 MINUTES (48 rows/day), so 90 rows
# spanned barely 2 days and a slow multi-week bleed never registered
# (the peak rolled forward with it). 1440 rows = 30 days at the real
# cadence; the DD math itself is O(rows) and cheap.
DEFAULT_LOOKBACK_ROWS = 1440  # equity snapshots; 30d at 48 snapshots/day
DEFAULT_STARTING_EQUITY = 10_000.0
# P.46.H — minimum-peak guard. Don't engage tier-3 evaluation until
# the account has actually grown at least 0.5% above starting equity.
# Below that, peak_account_value is essentially starting_equity and
# any small loss looks like a real drawdown. Prevents false fires on
# fresh boots / quiet sessions.
DEFAULT_MIN_PEAK_FRACTION = 1.005
# P.46.H — minimum rows of equity history before the throttle trusts
# its DD calculation. With <12 snapshots (~6 hours at 30min cadence),
# the curve is too sparse to be meaningful.
DEFAULT_MIN_HISTORY_ROWS = 12
# P.46.H — post-operator-override cooldown. After the operator presses
# unkill, the throttle must NOT immediately re-fire on the same equity
# data. Persist `override_until_ts` 30 min in the future, AND record
# the peak_account_value at override time — the cooldown lifts after
# either (a) 30 min has passed OR (b) account makes a NEW HIGHER peak.
DEFAULT_OVERRIDE_COOLDOWN_S = 30 * 60


# ─────────────────────────── types ───────────────────────────


@dataclass(slots=True, frozen=True)
class ThrottleDecision:
    """Output of one `evaluate()` call.

    `kind` is one of:
      * "ENGAGE_LEVEL_N"  — newly entering a tier (or stepping up)
      * "STEP_DOWN"       — DD has eased; one tier less severe
      * "RECOVERY"        — sleeves restored; throttle clears
      * "RECOVERY_PENDING" — DD low but waiting for required evals
      * "STAY"            — current state holds; no action needed
      * "NO_DATA"         — equity curve too sparse to decide
      * "SKIPPED_REBUILD" — P.103: an engine rebuild is in progress; nothing
                            was decided or persisted (run_once only)
    """

    kind: str
    new_level: ThrottleLevel | None
    prior_level: ThrottleLevel | None
    current_dd_pct: float
    peak_combined_pnl: float
    consecutive_recovery_evals: int
    pre_throttle_sleeves: dict[str, float] = field(default_factory=dict)
    new_sleeves: dict[str, float] = field(default_factory=dict)
    reasons: tuple[str, ...] = ()


# ─────────────────────────── helpers (pure) ───────────────────────────


def compute_drawdown(rows: Sequence[Any]) -> tuple[float, float]:
    """Returns (current_dd_pct, peak_combined_pnl).

    DD as fraction of peak. When peak ≤ 0, returns (0, peak). Rows
    must be in chronological order; non-chronological input falls
    back to `max()`.

    **P.46.G** — `combined_pnl` can go NEGATIVE (it's profit-and-loss,
    not equity). When `peak` is a small positive number and `current`
    crosses zero into negative territory, the raw formula
    `(peak - current) / peak` produces values > 1.0 (mathematically
    impossible "drawdown" — you can't be more than 100% drawn down).

    The operator hit this in production: peak=+$102.35, current=-$36.46
    → raw dd=1.356 (135.6%). The throttle's 10% threshold then fired
    DRAWDOWN_KILL on every boot, and `engine_state.drawdown_throttle_state`
    persisted the bad value across restarts.

    The proper fix is equity-based DD (requires schema migration) and
    is deferred. As an immediate safety net, cap the returned value at
    1.0 so audit logs + UI surface a sane number.
    """
    if not rows:
        return (0.0, 0.0)
    series: list[float] = []
    for r in rows:
        c = getattr(r, "combined_pnl", None)
        if c is None:
            continue
        try:
            series.append(float(c))
        except (TypeError, ValueError):
            continue
    if not series:
        return (0.0, 0.0)
    peak = max(series)
    current = series[-1]
    if peak <= 0:
        return (0.0, peak)
    dd = (peak - current) / peak
    # P.46.G — cap at 1.0 (100%). See docstring for the operator-
    # observed peak=$102, current=-$36 → raw 135.6% scenario.
    return (min(1.0, max(0.0, dd)), peak)


def _has_real_account_equity(rows: Sequence[Any]) -> bool:
    """P.79 — True when ANY row carries a real broker `account_equity`>0
    (the P.56 column). The real-account-equity path is authoritative; the
    `starting_equity + combined_pnl` fallback is only for legacy/DEMO/test
    rows that predate the column. Used to (a) never mix bases in the series
    build (R3) and (b) skip the static-anchor min-peak guard on the real
    path (R1)."""
    for r in rows:
        av = getattr(r, "account_equity", None)
        if av is None:
            continue
        try:
            if float(av) > 0:
                return True
        except (TypeError, ValueError):
            continue
    return False


def compute_drawdown_equity(
    rows: Sequence[Any],
    *,
    starting_equity: float,
) -> tuple[float, float, float]:
    """P.46.H — equity-based drawdown (the mathematically correct one).

    Returns ``(dd_pct, peak_account_value, current_account_value)``.

    Background: the original `compute_drawdown` measures DD on
    `combined_pnl` (P&L can go negative). When peak is small (+$30)
    and current is negative (-$56), the raw formula produces values
    > 1.0. The P.46.G cap pulled them to 100% but they were still
    nonsensical for a $10k account that only really lost $56 (0.56%
    DD, not 100%).

    Equity-based DD: convert each PnL row to ``account_value =
    starting_equity + pnl``, then compute DD on the account series.
    Because account_value is non-negative in any realistic scenario,
    the result is always in [0.0, 1.0] WITHOUT a cap.

    For the operator's data (starting=$10k, peak_pnl=+$30, current=-$56):
      peak_account = 10030.50
      current_account = 9943.93
      DD = (10030.50 - 9943.93) / 10030.50 = 0.00863 = 0.86%
    vs. the broken PnL math which said 100%.

    When ``starting_equity <= 0``, falls back to the original PnL math
    (compute_drawdown) so existing legacy tests pass + so any caller
    that genuinely wants PnL-ratio math can opt in by passing 0.
    """
    if not rows:
        return (0.0, 0.0, 0.0)
    if starting_equity <= 0:
        # Legacy / test compatibility: degenerate to PnL math.
        dd, peak = compute_drawdown(rows)
        # current = last combined_pnl
        current = 0.0
        for r in reversed(rows):
            c = getattr(r, "combined_pnl", None)
            if c is not None:
                try:
                    current = float(c)
                    break
                except (TypeError, ValueError):
                    continue
        return (dd, peak, current)
    # P.79 R3 — decide the base ONCE. If ANY row carries a real broker
    # account_equity, build the series from ONLY those rows and NEVER mix in a
    # `starting_equity + combined_pnl` fallback row: a transient get_account
    # failure writes account_equity=None, and the ~$100k fallback for that one
    # row sits ~$8k ABOVE the real ~$92.6k series → a phantom peak → a false
    # ~8% drawdown that could fire a LIVE tier. Only when NO row is real (DEMO /
    # tests / pre-P.56 rows) do we use the all-fallback combined_pnl path.
    real_only = _has_real_account_equity(rows)
    series: list[float] = []
    for r in rows:
        # P.69 — prefer the REAL account-equity value (P.56 added the
        # `account_equity` column to equity_curve_snapshots: the live broker
        # account value, ~$92.6k in PAPER). The old path used
        # `starting_equity + combined_pnl`, which with the wrong $10k
        # starting_equity + a baseline-polluted combined_pnl produced an
        # absurd 88.65% drawdown on a FLAT account. account_equity is the
        # account's actual value, so DD on it is always meaningful. Legacy /
        # test rows without the column fall back to the combined_pnl path.
        av = getattr(r, "account_equity", None)
        if av is not None:
            try:
                fav = float(av)
                if fav > 0:
                    series.append(fav)
                    continue
            except (TypeError, ValueError):
                pass
        if real_only:
            # A non-real row inside a real-account series — skip it (R3).
            continue
        c = getattr(r, "combined_pnl", None)
        if c is None:
            continue
        try:
            series.append(starting_equity + float(c))
        except (TypeError, ValueError):
            continue
    if not series:
        return (0.0, 0.0, 0.0)
    peak = max(series)
    current = series[-1]
    if peak <= 0:
        return (0.0, peak, current)
    dd = (peak - current) / peak
    return (min(1.0, max(0.0, dd)), peak, current)


def pick_level(
    dd_pct: float, *, levels: Sequence[ThrottleLevel] = DEFAULT_LEVELS
) -> ThrottleLevel | None:
    """Most-severe level whose threshold is met. None when below all
    thresholds (i.e. healthy)."""
    chosen: ThrottleLevel | None = None
    for lvl in levels:
        if dd_pct >= lvl.pct_drawdown:
            if chosen is None or lvl.pct_drawdown > chosen.pct_drawdown:
                chosen = lvl
    return chosen


def apply_multiplier(
    sleeves: dict[str, float], *, multiplier: float
) -> dict[str, float]:
    """Multiply every sleeve by `multiplier`. Floors at 0.0."""
    return {sid: max(0.0, float(s) * multiplier) for sid, s in sleeves.items()}


# ─────────────────────────── orchestrator ───────────────────────────


def levels_for_mode(mode: str | None) -> tuple[ThrottleLevel, ...]:
    """The tier ladder the throttle uses in `mode` (DEMO and PAPER the
    looser 20/35/50, LIVE the real-money 5/8/10)."""
    m = (mode or "PAPER").upper()
    if m == "DEMO":
        return tuple(DEMO_LEVELS)
    if m == "PAPER":
        return tuple(PAPER_LEVELS)
    return tuple(DEFAULT_LEVELS)


async def reapply_active_tier(
    engine_state_repo: Any,
    orchestrator: Any,
    *,
    mode: str | None,
    audit_logger: Any = None,
) -> dict[str, tuple[float, float]]:
    """P.101 review 15 — re-apply this mode's ACTIVE drawdown tier to the
    strategy instances a relaunch or soft_restart just built.

    Fresh instances start at their design sleeves, and the rewire
    re-applies locks and the reallocator's and correlation cuts but not
    the tier; the throttle's own STAY runs never write. So after the 2 h
    keep-alive relaunch, a crash or a mode switch, every strategy ran at
    the full pre-tier size while the tier still read 'active' (in LIVE,
    twice the tier's intent inside the 5-8% band) until the drawdown
    escalated or recovered.

    Cut-only: each strategy goes to min(running, its pre-tier snapshot x
    the tier's multiplier), or running x the multiplier when it has no
    snapshot entry. Never raises a sleeve. An unreadable state changes
    nothing (logged). Returns {strategy_id: (before, after)} for each cut
    (before None when the running sleeve was not a usable number).

    P.101 review 16 — a strategy with no usable snapshot entry (registered
    after the tier engaged, or a tier engaged with no engine running) has
    the value it was cut from recorded in the tier's snapshot, so the
    tier's RECOVERY and the operator override restore it and a later
    relaunch cuts from it again rather than from the cut (round 15 cut from
    the running sleeve each time, so the cuts compounded and RECOVERY left
    them in place). A running sleeve that is not a usable number (the sizer
    reads NaN as full size) is cut from the design sleeve.

    P.101 review 17 — the read, the cuts and that record happen in one hold
    of THROTTLE_STATE_LOCK (the cuts have no awaits). Round 16 let go of the
    lock between them, so a throttle run waiting on it ran in between: an
    escalation stepped only the strategies its snapshot listed and left the
    unrecorded one above the new tier, and a recovery-pending run captured
    the re-applied cuts as the sleeves the tier would restore."""
    if engine_state_repo is None or orchestrator is None:
        return {}
    cuts: dict[str, tuple[float | None, float]] = {}
    async with THROTTLE_STATE_LOCK:
        try:
            raw = await engine_state_repo.get("drawdown_throttle_state")
        except Exception as e:  # noqa: BLE001
            log.error("drawdown_throttle.reapply_state_unreadable", err=str(e))
            return {}
        st = throttle_state_for_mode(raw, mode)
        name = st.get("active_level") if isinstance(st, dict) else None
        if not name:
            return {}
        level = next((lv for lv in levels_for_mode(mode) if lv.name == name), None)
        if level is None:
            log.warning("drawdown_throttle.reapply_unknown_level", level=name, mode=mode)
            return {}
        snap = st.get("pre_throttle_sleeves")
        snap = snap if isinstance(snap, dict) else {}
        # P.101 review 16 — the value each strategy with no usable snapshot
        # entry was cut from; recorded in the tier's snapshot below.
        missing: dict[str, float] = {}
        for sid, slot in (getattr(orchestrator, "slots", None) or {}).items():
            strat = getattr(slot, "strategy", None)
            if strat is None:
                continue
            try:
                cur = float(getattr(strat, "sleeve_pct", 0.0) or 0.0)
            except (TypeError, ValueError):
                cur = float("nan")
            cur_ok = math.isfinite(cur) and cur >= 0.0
            ref = _usable_snapshot_value(snap.get(sid))
            if ref is None:
                if cur_ok:
                    ref = cur
                else:
                    ref = _usable_snapshot_value(getattr(type(strat), "sleeve_pct", None)) or 0.0
                missing[str(sid)] = ref
            cap = max(0.0, ref * float(level.sleeve_multiplier))
            if not cur_ok or cur > cap + 1e-9:
                strat.sleeve_pct = cap
                cuts[str(sid)] = (cur if cur_ok else None, cap)
        if missing:
            await _record_reapply_snapshot(engine_state_repo, raw, mode, name, missing)
    if cuts:
        log.warning(
            "drawdown_throttle.tier_reapplied", level=name, mode=mode, n=len(cuts)
        )
        if audit_logger is not None:
            with contextlib.suppress(Exception):
                await audit_logger.record(
                    action="DRAWDOWN_TIER_REAPPLIED",
                    user="system",
                    payload={
                        "level": name,
                        "mode": mode,
                        "sleeve_multiplier": level.sleeve_multiplier,
                        "cuts": {
                            k: {
                                "before": round(b, 6) if b is not None else None,
                                "after": round(a, 6),
                            }
                            for k, (b, a) in cuts.items()
                        },
                    },
                )
    return cuts


def _usable_snapshot_value(v: Any) -> float | None:
    """A finite, non-negative sleeve value (a bool is not one)."""
    if isinstance(v, bool) or v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError, OverflowError):
        return None
    return f if math.isfinite(f) and f >= 0.0 else None


async def _record_reapply_snapshot(
    engine_state_repo: Any, raw: Any, mode: str | None, level_name: str,
    missing: dict[str, float],
) -> None:
    """P.101 review 16 — record in this mode's still-active tier snapshot
    the value `reapply_active_tier` cut each strategy with no usable entry
    from. Nothing is written for a state that is not this mode's own stamped
    record, and an entry that is usable is kept.

    P.101 review 17 — called with THROTTLE_STATE_LOCK already held by the
    re-apply, on the state it read under that same hold (round 16 re-took
    the lock here, and a throttle run slipped in between)."""
    try:
        st = throttle_state_for_mode(raw, mode)
        if not isinstance(raw, dict) or st is not raw or (
            st.get("active_level") != level_name
        ):
            return
        snap = raw.get("pre_throttle_sleeves")
        snap = dict(snap) if isinstance(snap, dict) else {}
        added = {
            k: float(v) for k, v in missing.items()
            if _usable_snapshot_value(snap.get(k)) is None
        }
        if not added:
            return
        snap.update(added)
        new_state = dict(raw)
        new_state["pre_throttle_sleeves"] = snap
        await engine_state_repo.set("drawdown_throttle_state", new_state)
        log.info(
            "drawdown_throttle.reapply_snapshot_recorded",
            level=level_name, mode=mode, strategies=sorted(added),
        )
    except Exception as e:  # noqa: BLE001
        log.error("drawdown_throttle.reapply_snapshot_write_err", err=str(e))


def throttle_state_for_mode(stored: Any, mode: str | None) -> dict[str, Any]:
    """P.100 C9 — the persisted throttle state, or {} when it belongs to a
    DIFFERENT mode.

    `drawdown_throttle_state` is a single engine_state key shared by
    DEMO/PAPER/LIVE. A PAPER-engaged tier restored into LIVE read as
    "already at this level", so the LIVE tier silently did nothing. Only
    the tier NAME ever crossed (the names are identical in every ladder),
    so no threshold leaked — but a risk control that no-ops is the failure.

    A legacy record with no `mode` is adopted by whichever mode reads it
    first and re-written stamped, so no migration is needed — EXCEPT by
    LIVE. P.100 review S02: LIVE never ran before this release, so an
    unstamped record can only have been written by PAPER or DEMO. Adopting
    it carried a PAPER tier (the same no-op C9 removed) and a PAPER
    post-override cooldown into real money. LIVE starts clean instead —
    the stricter direction: a tier that should engage, engages.
    """
    if not isinstance(stored, dict):
        return {}
    stamped = stored.get("mode")
    if stamped is None:
        if str(mode or "").upper() == "LIVE":
            log.info(
                "drawdown_throttle.legacy_state_ignored_live",
                active_level=stored.get("active_level"),
            )
            return {}
        return stored
    if str(stamped).upper() == str(mode or "").upper():
        return stored
    log.info(
        "drawdown_throttle.state_ignored_other_mode",
        stored_mode=stamped,
        running_mode=mode,
    )
    return {}


class DrawdownThrottle:
    """Periodic evaluator. Lifespan instantiates one + awaits
    `run_once()` every 5 minutes during RTH (hourly off-RTH)."""

    def __init__(
        self,
        *,
        equity_repo,
        engine_state_repo,
        orchestrator=None,
        kill_switch=None,
        audit_logger=None,
        sleeve_setter=None,
        levels: Sequence[ThrottleLevel] | None = None,
        recovery_threshold_pct: float = DEFAULT_RECOVERY_THRESHOLD_PCT,
        recovery_evals_required: int = DEFAULT_RECOVERY_EVALS_REQUIRED,
        lookback_rows: int = DEFAULT_LOOKBACK_ROWS,
        mode: str = "PAPER",
        starting_equity: float = DEFAULT_STARTING_EQUITY,
        min_peak_fraction: float = DEFAULT_MIN_PEAK_FRACTION,
        min_history_rows: int = DEFAULT_MIN_HISTORY_ROWS,
        override_cooldown_s: int = DEFAULT_OVERRIDE_COOLDOWN_S,
        rebuild_in_progress: Callable[[], bool] | None = None,
    ) -> None:
        self.equity_repo = equity_repo
        # P.103 (S1) — True while soft_restart or a mode switch is rebuilding
        # the engine. soft_restart re-points the sleeves at the NEW engine,
        # then awaits several steps before it swaps `state.orchestrator`; a
        # RECOVERY landing there wrote the OLD engine (the setter follows
        # `state.orchestrator`), saved the tier as recovered and audited
        # sleeves the running engine never got. While it is True a run
        # decides and persists nothing (SKIPPED_REBUILD). A probe that raises
        # is ignored.
        self.rebuild_in_progress = rebuild_in_progress
        #: monotonic time the current run of rebuild skips began, else None.
        self.rebuild_skipped_since: float | None = None
        self.engine_state_repo = engine_state_repo
        self.orchestrator = orchestrator
        self.kill_switch = kill_switch
        self.audit_logger = audit_logger
        self.sleeve_setter = sleeve_setter
        # P.46.G — mode awareness. In DEMO, the level-3 DRAWDOWN_KILL
        # tier still throttles sleeves to 0 + emits an audit row, but
        # SKIPS the persistent `kill_switch.engage()` call. The kill
        # switch is a real-money safety device; in DEMO (virtual money)
        # it just locks the operator out for no reason.
        self.mode = (mode or "PAPER").upper()
        # P.46.H / P.60.A — DEMO **and PAPER** get the looser thresholds
        # (20/35/50 vs 5/8/10): both trade virtual / paper money, so a
        # 10% pull-back-from-peak is normal volatility, not a catastrophe.
        # DEFAULT_LEVELS (5/8/10) is reserved for LIVE only, where the
        # throttle guards REAL capital. Caller can override `levels`
        # explicitly to break out of this default.
        if levels is None:
            if self.mode == "DEMO":
                levels = DEMO_LEVELS
            elif self.mode == "PAPER":
                levels = PAPER_LEVELS
            else:
                levels = DEFAULT_LEVELS
        self.levels = tuple(levels)
        self.recovery_threshold_pct = recovery_threshold_pct
        self.recovery_evals_required = recovery_evals_required
        self.lookback_rows = lookback_rows
        # P.46.H — equity-based DD math anchor.
        self.starting_equity = float(starting_equity)
        # P.46.H — minimum-peak + minimum-history guards.
        self.min_peak_fraction = float(min_peak_fraction)
        self.min_history_rows = int(min_history_rows)
        # P.46.H — post-override cooldown duration.
        self.override_cooldown_s = int(override_cooldown_s)

    def _rebuilding(self) -> bool:
        """P.103 (S1) — the rebuild probe; a probe that raises reads False
        (the throttle then evaluates as it always did)."""
        probe = self.rebuild_in_progress
        if probe is None:
            return False
        try:
            return bool(probe())
        except Exception as e:  # noqa: BLE001
            log.warning("drawdown_throttle.rebuild_probe_err", err=str(e))
            return False

    # ─────────────────────── pure decision ───────────────────────

    def evaluate(
        self,
        equity_rows: Sequence[Any],
        *,
        prior_state: dict[str, Any] | None = None,
        current_sleeves: dict[str, float] | None = None,
    ) -> ThrottleDecision:
        """Compute drawdown + decide what action (if any) to take.

        Pure: no DB writes, no side effects. Caller passes the latest
        equity rows + the persisted prior state + the current sleeves.
        """
        prior_state = prior_state or {}
        current_sleeves = current_sleeves or {}

        if not equity_rows:
            return ThrottleDecision(
                kind="NO_DATA",
                new_level=None,
                prior_level=_level_by_name(
                    prior_state.get("active_level"), self.levels
                ),
                current_dd_pct=0.0,
                peak_combined_pnl=0.0,
                consecutive_recovery_evals=int(
                    prior_state.get("consecutive_recovery_evals", 0)
                ),
                reasons=("no equity_curve_snapshot rows",),
            )

        # P.46.H — minimum-history guard. With <12 snapshots (~6h at
        # 30min cadence), the equity curve is too thin to derive a
        # reliable DD. Return STAY.
        if len(equity_rows) < self.min_history_rows:
            return ThrottleDecision(
                kind="STAY",
                new_level=_level_by_name(
                    prior_state.get("active_level"), self.levels
                ),
                prior_level=_level_by_name(
                    prior_state.get("active_level"), self.levels
                ),
                current_dd_pct=0.0,
                peak_combined_pnl=0.0,
                consecutive_recovery_evals=int(
                    prior_state.get("consecutive_recovery_evals", 0)
                ),
                pre_throttle_sleeves=dict(current_sleeves),
                reasons=(
                    f"insufficient_history: {len(equity_rows)} rows "
                    f"< min {self.min_history_rows}",
                ),
            )

        # P.46.H — switch to equity-based DD. Returns (dd, peak_account, current_account).
        dd_pct, peak_account, current_account = compute_drawdown_equity(
            equity_rows, starting_equity=self.starting_equity,
        )
        # Compatibility — `peak` for the rest of this function still
        # refers to the same equity-based peak (account value).
        peak = peak_account

        # P.46.H — minimum-peak guard. If the account has not actually
        # GROWN above starting equity by min_peak_fraction (default
        # 0.5%), the throttle's DD math is unreliable — peak is
        # essentially flat at starting_equity and any loss looks like
        # the FULL DD. Return STAY (no tier change, no audit storm).
        #
        # P.79 R1 — apply this guard ONLY on the legacy fallback path (no row
        # carries real account_equity — DEMO / tests / pre-P.56 rows). The
        # guard compares the peak against a STATIC config anchor
        # (starting_equity * min_peak_fraction). On the P.69 real-account-equity
        # path the peak IS the account's genuine broker peak, so comparing it to
        # a fixed $100k anchor PERMANENTLY disables the throttle whenever the
        # real account trades below the anchor (~$92.6k < $100.5k) — the whole
        # book-level DD control silently inert. The min_history guard above +
        # the equity math itself already keep the real path honest.
        if not _has_real_account_equity(equity_rows):
            min_peak_required = self.starting_equity * self.min_peak_fraction
            if peak_account < min_peak_required:
                return ThrottleDecision(
                    kind="STAY",
                    new_level=_level_by_name(
                        prior_state.get("active_level"), self.levels
                    ),
                    prior_level=_level_by_name(
                        prior_state.get("active_level"), self.levels
                    ),
                    current_dd_pct=dd_pct,
                    peak_combined_pnl=peak_account,
                    consecutive_recovery_evals=int(
                        prior_state.get("consecutive_recovery_evals", 0)
                    ),
                    pre_throttle_sleeves=dict(current_sleeves),
                    reasons=(
                        f"peak_below_starting: peak_account ${peak_account:.2f} "
                        f"< required ${min_peak_required:.2f} "
                        f"(starting=${self.starting_equity:.2f} × {self.min_peak_fraction})",
                    ),
                )

        # P.46.H — post-override cooldown. If the operator overrode a
        # throttle event in the past `override_cooldown_s`, do not
        # re-fire UNLESS the account has made a new peak above the
        # override-time peak.
        override_until_ts = prior_state.get("override_until_ts")
        override_until_peak = prior_state.get("override_until_peak")
        if override_until_ts:
            try:
                cooldown_end = datetime.fromisoformat(override_until_ts)
                now = datetime.now(UTC)
                if cooldown_end.tzinfo is None:
                    cooldown_end = cooldown_end.replace(tzinfo=UTC)
                if now < cooldown_end and (
                    override_until_peak is None
                    or peak_account <= float(override_until_peak) * 1.001
                ):
                    return ThrottleDecision(
                        kind="STAY",
                        new_level=_level_by_name(
                            prior_state.get("active_level"), self.levels
                        ),
                        prior_level=_level_by_name(
                            prior_state.get("active_level"), self.levels
                        ),
                        current_dd_pct=dd_pct,
                        peak_combined_pnl=peak_account,
                        consecutive_recovery_evals=int(
                            prior_state.get("consecutive_recovery_evals", 0)
                        ),
                        pre_throttle_sleeves=dict(current_sleeves),
                        reasons=(
                            f"post_override_cooldown: ends {override_until_ts} "
                            f"(or new peak > ${override_until_peak})",
                        ),
                    )
            except Exception:
                pass

        prior_level = _level_by_name(
            prior_state.get("active_level"), self.levels
        )
        prior_sleeves = (
            dict(prior_state.get("pre_throttle_sleeves") or {})
            if prior_state.get("pre_throttle_sleeves")
            else dict(current_sleeves)
        )
        prior_recovery = int(prior_state.get("consecutive_recovery_evals", 0))

        # Healthy zone — DD below recovery threshold.
        if dd_pct < self.recovery_threshold_pct and prior_level is not None:
            new_recovery = prior_recovery + 1
            if new_recovery >= self.recovery_evals_required:
                # Restore — return RECOVERY decision with the original
                # pre-throttle sleeves.
                return ThrottleDecision(
                    kind="RECOVERY",
                    new_level=None,
                    prior_level=prior_level,
                    current_dd_pct=dd_pct,
                    peak_combined_pnl=peak,
                    consecutive_recovery_evals=0,
                    pre_throttle_sleeves=prior_sleeves,
                    new_sleeves=prior_sleeves,
                    reasons=(
                        f"DD {dd_pct:.4f} < {self.recovery_threshold_pct} "
                        f"for {new_recovery} evaluations — restoring "
                        f"pre-throttle sleeves",
                    ),
                )
            return ThrottleDecision(
                kind="RECOVERY_PENDING",
                new_level=prior_level,
                prior_level=prior_level,
                current_dd_pct=dd_pct,
                peak_combined_pnl=peak,
                consecutive_recovery_evals=new_recovery,
                pre_throttle_sleeves=prior_sleeves,
                reasons=(
                    f"DD {dd_pct:.4f} healthy; "
                    f"{new_recovery}/{self.recovery_evals_required} "
                    f"evals before restore",
                ),
            )

        # Pick the level for the current DD.
        new_level = pick_level(dd_pct, levels=self.levels)

        if new_level is None:
            # Below the lowest threshold and either:
            #   * already healthy (prior_level=None) → STAY
            #   * we were throttled but DD eased above recovery
            #     threshold but below first tier → still STAY
            #     (DD is between recovery_threshold and first tier).
            return ThrottleDecision(
                kind="STAY",
                new_level=prior_level,
                prior_level=prior_level,
                current_dd_pct=dd_pct,
                peak_combined_pnl=peak,
                consecutive_recovery_evals=0,  # reset; not in recovery zone
                pre_throttle_sleeves=prior_sleeves,
            )

        # DD crossed at least one tier. Are we engaging or stepping up?
        if prior_level is None:
            kind = "ENGAGE_LEVEL_N"
            reason = (
                f"DD {dd_pct:.4f} ≥ {new_level.pct_drawdown} — engaging "
                f"{new_level.name}"
            )
            new_sleeves = apply_multiplier(
                current_sleeves, multiplier=new_level.sleeve_multiplier
            )
            return ThrottleDecision(
                kind=kind,
                new_level=new_level,
                prior_level=None,
                current_dd_pct=dd_pct,
                peak_combined_pnl=peak,
                consecutive_recovery_evals=0,
                pre_throttle_sleeves=dict(current_sleeves),
                new_sleeves=new_sleeves,
                reasons=(reason,),
            )

        # Already in some level.
        if new_level.pct_drawdown > prior_level.pct_drawdown:
            # Stepping UP — apply multiplier from the original
            # pre-throttle sleeves so each tier compounds correctly.
            kind = "ENGAGE_LEVEL_N"
            reason = (
                f"DD {dd_pct:.4f} ≥ {new_level.pct_drawdown} — escalating "
                f"{prior_level.name} → {new_level.name}"
            )
            new_sleeves = apply_multiplier(
                prior_sleeves, multiplier=new_level.sleeve_multiplier
            )
            return ThrottleDecision(
                kind=kind,
                new_level=new_level,
                prior_level=prior_level,
                current_dd_pct=dd_pct,
                peak_combined_pnl=peak,
                consecutive_recovery_evals=0,
                pre_throttle_sleeves=prior_sleeves,
                new_sleeves=new_sleeves,
                reasons=(reason,),
            )
        if new_level.pct_drawdown < prior_level.pct_drawdown:
            # Stepping DOWN to a less severe tier.
            kind = "STEP_DOWN"
            reason = (
                f"DD {dd_pct:.4f} eased — stepping {prior_level.name} → "
                f"{new_level.name}"
            )
            new_sleeves = apply_multiplier(
                prior_sleeves, multiplier=new_level.sleeve_multiplier
            )
            return ThrottleDecision(
                kind=kind,
                new_level=new_level,
                prior_level=prior_level,
                current_dd_pct=dd_pct,
                peak_combined_pnl=peak,
                consecutive_recovery_evals=0,
                pre_throttle_sleeves=prior_sleeves,
                new_sleeves=new_sleeves,
                reasons=(reason,),
            )
        # Same level.
        return ThrottleDecision(
            kind="STAY",
            new_level=new_level,
            prior_level=prior_level,
            current_dd_pct=dd_pct,
            peak_combined_pnl=peak,
            consecutive_recovery_evals=0,
            pre_throttle_sleeves=prior_sleeves,
            new_sleeves=apply_multiplier(
                prior_sleeves, multiplier=new_level.sleeve_multiplier
            ),
        )

    # ─────────────────────── side-effects ───────────────────────

    async def apply(self, decision: ThrottleDecision) -> None:
        """Apply `decision` to engine_state + (when applicable) trigger
        the kill switch, sleeve setter, and audit logger."""
        await self._apply(decision, defer_kill=False)

    async def _apply(
        self, decision: ThrottleDecision, *, defer_kill: bool
    ) -> str | None:
        """The body of `apply`. With `defer_kill`, the kill switch is not
        engaged here; its reason is returned for the caller to engage once
        the state lock is released (a flatten can take a minute)."""
        kill_reason: str | None = None
        if decision.kind in {"NO_DATA", "STAY"}:
            return None

        # P.46.H — rich audit payload. Every fire carries the FULL
        # math context (peak/current account, raw vs capped DD,
        # starting equity, absolute $ loss, threshold, equity tail)
        # so the operator can decode why immediately.
        # Note: decision.peak_combined_pnl from compute_drawdown_equity
        # is already an account value (starting_equity + max PnL), so:
        peak_account = decision.peak_combined_pnl  # equity-based interpretation
        current_account = peak_account * (1.0 - decision.current_dd_pct)
        absolute_loss_dollars = current_account - self.starting_equity
        # Audit + new state shape per decision kind.
        action: str | None = None
        payload: dict[str, Any] = {
            "current_dd_pct": decision.current_dd_pct,
            "peak_combined_pnl": decision.peak_combined_pnl,
            # P.46.H — rich forensics.
            "peak_account_value": round(peak_account, 2),
            "current_account_value": round(current_account, 2),
            "starting_equity": round(self.starting_equity, 2),
            "absolute_loss_dollars": round(absolute_loss_dollars, 2),
            "absolute_loss_pct_of_start": (
                round(100.0 * absolute_loss_dollars / self.starting_equity, 2)
                if self.starting_equity > 0
                else None
            ),
            "mode": self.mode,
            "threshold_levels": [
                {"name": lv.name, "pct_drawdown": lv.pct_drawdown}
                for lv in self.levels
            ],
        }

        if decision.kind == "ENGAGE_LEVEL_N":
            assert decision.new_level is not None
            action = decision.new_level.name
            payload.update(
                {
                    "level": decision.new_level.name,
                    "sleeve_multiplier": decision.new_level.sleeve_multiplier,
                    "prior_level": (
                        decision.prior_level.name
                        if decision.prior_level
                        else None
                    ),
                }
            )
            # Apply sleeve multiplications on every strategy.
            await self._set_sleeves(decision.new_sleeves)
            # Level-3 fires the kill switch + 7-day lockout.
            if decision.new_level.sleeve_multiplier == 0.0:
                # P.46.G — DEMO bypass. The kill switch is a real-money
                # safety device. In DEMO it just locks the operator out
                # of their virtual session — and the persisted
                # `drawdown_throttle_state` keeps re-engaging it on every
                # boot. Skip the kill in DEMO; sleeves are already 0 so
                # no new positions; the audit row records the would-be
                # kill so it's still visible in LIVE DECISIONS.
                if self.mode == "DEMO":
                    log.warning(
                        "drawdown_throttle.kill_skipped_demo",
                        current_dd_pct=decision.current_dd_pct,
                        peak_combined_pnl=decision.peak_combined_pnl,
                    )
                    action = "DRAWDOWN_KILL_SKIPPED_DEMO"
                    payload["skipped_reason"] = (
                        "DEMO bypass — kill switch is a real-money "
                        "safety device"
                    )
                elif self.kill_switch is not None:
                    if defer_kill:
                        kill_reason = f"drawdown_kill: {decision.current_dd_pct:.3f}"
                    else:
                        try:
                            await self._maybe_engage_kill_switch(
                                f"drawdown_kill: {decision.current_dd_pct:.3f}"
                            )
                        except Exception as e:
                            log.error("drawdown_throttle.kill_err", err=str(e))

        elif decision.kind == "STEP_DOWN":
            assert decision.new_level is not None
            action = "DRAWDOWN_THROTTLE_STEP_DOWN"
            payload.update(
                {
                    "from_level": (
                        decision.prior_level.name
                        if decision.prior_level
                        else None
                    ),
                    "to_level": decision.new_level.name,
                    "sleeve_multiplier": decision.new_level.sleeve_multiplier,
                }
            )
            await self._set_sleeves(decision.new_sleeves)

        elif decision.kind == "RECOVERY":
            action = "DRAWDOWN_RECOVERY"
            # P.101 review 20 — what each strategy runs at after the restore,
            # as the sleeve setter wrote it (None: nothing written, or the
            # setter reported no value). The setter never raises a sleeve
            # above a held operator lock, so a locked strategy runs at its
            # lock (`held_by_lock`); the audit named the recorded sleeve as
            # restored. Read from the writes, not from `self.orchestrator`:
            # during a soft_restart the setter writes the new engine while
            # this still points at the old one.
            written = await self._set_sleeves(decision.pre_throttle_sleeves)
            held = {
                sid: v
                for sid, v in written.items()
                if v is not None
                and (r := _usable_snapshot_value(decision.pre_throttle_sleeves.get(sid)))
                is not None
                and v < r - 1e-9
            }
            payload.update(
                {
                    "restored_sleeves": written,
                    "recorded_sleeves": decision.pre_throttle_sleeves,
                    "held_by_lock": held,
                    "from_level": (
                        decision.prior_level.name
                        if decision.prior_level
                        else None
                    ),
                }
            )

        elif decision.kind == "RECOVERY_PENDING":
            # No side-effect — just persist the recovery counter.
            pass

        # Persist new state.
        new_state = {
            "active_level": (
                decision.new_level.name
                if decision.new_level and decision.kind != "RECOVERY"
                else None
            ),
            "engaged_at": (
                datetime.now(UTC).isoformat()
                if decision.kind == "ENGAGE_LEVEL_N"
                else None
            ),
            "pre_throttle_sleeves": (
                {} if decision.kind == "RECOVERY"
                else decision.pre_throttle_sleeves
            ),
            "consecutive_recovery_evals": decision.consecutive_recovery_evals,
            "current_dd_pct": decision.current_dd_pct,
            "peak_combined_pnl": decision.peak_combined_pnl,
            # P.100 C9 — WHICH MODE engaged this. One global key served
            # DEMO/PAPER/LIVE, so a PAPER-engaged throttle restored into
            # LIVE and made the LIVE tier a silent no-op ("already at this
            # level"). Only the tier NAME crossed, so no threshold leaked —
            # but the control did nothing.
            "mode": self.mode,
        }
        if self.engine_state_repo is not None:
            try:
                await self.engine_state_repo.set(
                    "drawdown_throttle_state", new_state
                )
            except Exception as e:
                log.error("drawdown_throttle.persist_err", err=str(e))

        if action is not None and self.audit_logger is not None:
            try:
                await self.audit_logger.record(
                    action=action,
                    user="drawdown_throttle",
                    payload=payload,
                )
            except Exception as e:
                log.warning("drawdown_throttle.audit_err", err=str(e))

        log.info(
            "drawdown_throttle.applied",
            kind=decision.kind,
            level=(
                decision.new_level.name if decision.new_level else None
            ),
            dd_pct=decision.current_dd_pct,
        )
        return kill_reason

    async def run_once(self) -> ThrottleDecision:
        """Wire-and-go: pull equity, pull prior state, pull sleeves,
        evaluate, apply. Lifespan calls this on a 5-minute cron."""
        equity_rows: list[Any] = []
        # P.101 review 19 — what this run could and could not read, for the
        # loop's heartbeat: a failed equity read (or no rows) returned
        # NO_DATA every cycle behind a green heartbeat, so the LIVE tiers —
        # the kill-switch tier included — could never fire unnoticed.
        self.last_equity_error = None
        self.last_newest_row_ts = None
        if self.equity_repo is not None:
            try:
                # P.91 release review (CRITICAL) — scope the series to THIS
                # mode's account. One SQLite file serves DEMO, PAPER and
                # LIVE; unscoped, a PAPER history at ~$100k followed by a
                # real $10k LIVE account computed a ~90% drawdown that never
                # happened and, in LIVE (5/8/10 tiers), reached the level
                # that ENGAGES THE KILL SWITCH on real positions.
                # Tolerant of a repo double that predates the kwarg.
                try:
                    equity_rows = await self.equity_repo.list_recent(
                        limit=self.lookback_rows, mode=self.mode
                    )
                except TypeError:
                    equity_rows = await self.equity_repo.list_recent(
                        limit=self.lookback_rows
                    )
            except Exception as e:
                log.warning("drawdown_throttle.equity_err", err=str(e))
                self.last_equity_error = (str(e) or type(e).__name__)[:200]
        try:
            _stamps = [
                getattr(r, "ts", None) for r in equity_rows or []
            ]
            _stamps = [t for t in _stamps if isinstance(t, datetime)]
            if _stamps:
                _newest = max(
                    t if t.tzinfo is not None else t.replace(tzinfo=UTC)
                    for t in _stamps
                )
                self.last_newest_row_ts = _newest
        except Exception:  # noqa: BLE001 — telemetry only
            self.last_newest_row_ts = None

        # P.101 review 6 — read the prior state, decide and write the new
        # state under one lock shared by every writer of the key (the
        # lifecycle's cut cap, unlock's snapshot rewrite, the operator
        # override). Unlocked, a write-back of a stale copy brought back a
        # tier this run had just cleared, and this run's own write dropped a
        # cap that landed after its read. The kill switch, when this run
        # engages it, runs after the lock is released.
        async with THROTTLE_STATE_LOCK:
            # P.103 (S1) — decide nothing while the engine is being rebuilt
            # (see `rebuild_in_progress`); the loop re-checks within seconds.
            if self._rebuilding():
                if self.rebuild_skipped_since is None:
                    self.rebuild_skipped_since = time.monotonic()
                log.info("drawdown_throttle.skipped_rebuild")
                return ThrottleDecision(
                    kind="SKIPPED_REBUILD",
                    new_level=None,
                    prior_level=None,
                    current_dd_pct=0.0,
                    peak_combined_pnl=0.0,
                    consecutive_recovery_evals=0,
                    reasons=("rebuild_in_progress",),
                )
            self.rebuild_skipped_since = None
            prior_state: dict[str, Any] = {}
            if self.engine_state_repo is not None:
                try:
                    v = await self.engine_state_repo.get("drawdown_throttle_state")
                    # P.100 C9 — another mode's state is not this mode's state.
                    prior_state = throttle_state_for_mode(v, self.mode)
                except Exception:
                    prior_state = {}

            current_sleeves: dict[str, float] = {}
            if self.orchestrator is not None and hasattr(
                self.orchestrator, "slots"
            ):
                for sid, slot in self.orchestrator.slots.items():
                    try:
                        # p41.9.4 — the sleeve lives on the STRATEGY
                        # (orchestrator reads `slot.strategy.sleeve_pct`);
                        # StrategySlot itself has no sleeve_pct field. Reading
                        # `slot.sleeve_pct` returned 0.0 for every strategy, so the
                        # throttle's current_sleeves snapshot was all-zeros.
                        current_sleeves[sid] = float(
                            getattr(slot.strategy, "sleeve_pct", 0.0)
                        )
                    except Exception:
                        continue

            decision = self.evaluate(
                equity_rows,
                prior_state=prior_state,
                current_sleeves=current_sleeves,
            )
            kill_reason = await self._apply(decision, defer_kill=True)
        if kill_reason is not None:
            try:
                await self._maybe_engage_kill_switch(kill_reason)
            except Exception as e:
                log.error("drawdown_throttle.kill_err", err=str(e))
        # P.98 B3 — visibility only (no decision-logic change). `apply()`
        # persists `drawdown_throttle_state` ONLY on tier transitions
        # (STAY / NO_DATA return early), so the operator's persisted state
        # carried a months-old stamp and the throttle looked frozen even
        # though this ran every 5 min. Stamp a last-evaluation record on
        # EVERY run. Best-effort: never raises out of run_once.
        if self.engine_state_repo is not None:
            try:
                await self.engine_state_repo.set(
                    "drawdown_throttle_last_eval",
                    {
                        "ts": datetime.now(UTC).isoformat(),
                        "kind": decision.kind,
                        "current_dd_pct": decision.current_dd_pct,
                        "peak": decision.peak_combined_pnl,
                        "n_rows": len(equity_rows),
                        "active_level": (
                            decision.new_level.name
                            if decision.new_level is not None
                            and decision.kind != "RECOVERY"
                            else None
                        ),
                        "mode": self.mode,
                    },
                )
            except Exception as e:
                log.warning(
                    "drawdown_throttle.last_eval_persist_err", err=str(e)
                )
        return decision

    async def _set_sleeves(self, sleeves: dict[str, float]) -> dict[str, float | None]:
        """Apply per-strategy sleeve % via the operator-supplied setter
        OR fall back to writing engine_state. Idempotent for repeated
        calls within the same value.

        P.101 review 20 — returns what the setter reports it wrote for each
        strategy (None when it reports no value, raises, or no setter is
        wired: the fallback applies nothing to the strategies)."""
        written: dict[str, float | None] = {str(sid): None for sid in sleeves}
        if self.sleeve_setter is None:
            # Fallback — persist as state for downstream consumers.
            if self.engine_state_repo is not None:
                with contextlib.suppress(Exception):
                    await self.engine_state_repo.set(
                        "drawdown_throttled_sleeves", sleeves
                    )
            return written
        for sid, sl in sleeves.items():
            try:
                r = await self.sleeve_setter(sid, sl)
            except Exception as e:
                log.error(
                    "drawdown_throttle.sleeve_err",
                    strategy=sid,
                    err=str(e),
                )
                continue
            if isinstance(r, (int, float)) and not isinstance(r, bool):
                v = float(r)
                if math.isfinite(v):
                    written[str(sid)] = v
        return written

    async def _maybe_engage_kill_switch(self, reason: str) -> None:
        """Engage the kill switch if it has a coroutine API; tolerate
        either sync or async `engage()` for test fixtures."""
        ks = self.kill_switch
        if ks is None:
            return
        engage = getattr(ks, "engage", None)
        if engage is None:
            return
        result = engage(reason=reason)
        # If it returned an awaitable, await it.
        if hasattr(result, "__await__"):
            await result


# ─────────────────────────── helpers (private) ───────────────────────


def _level_by_name(
    name: str | None, levels: Sequence[ThrottleLevel]
) -> ThrottleLevel | None:
    if not name:
        return None
    for lvl in levels:
        if lvl.name == name:
            return lvl
    return None
