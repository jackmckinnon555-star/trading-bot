"""P.61 — Conviction gate.

Only strategies with a PROVEN positive realized record place real (primary)
capital. Unproven strategies still emit proposals (visible in the thought feed)
and shadow-trade the baseline books, but their PRIMARY orders are suppressed to
$0 until their realized record earns it — then they graduate automatically, and
demote again if the edge decays.

This is the structural fix for "the bot hemorrhages money": PromotionGate
bypasses DEMO/PAPER, so every registered strategy traded full capital regardless
of edge, and ~10 no-edge strategies bled. The gate stands aside on strategies
that have not proven an edge. LIVE keeps the stricter PromotionGate; this gate is
a DEMO/PAPER overlay.
"""
from __future__ import annotations

import contextlib
import os
import statistics
from collections.abc import Iterable
from dataclasses import dataclass, field

import structlog

from app.modules.strategies.base import is_scored_strategy

log = structlog.get_logger("strategy.conviction_gate")

# Strategies known profitable from the operator's realized record (PAIRS 68% WR
# +$700, ORB 58% WR +$306) — seeded PROVEN on first run so the primary book
# trades from boot (no cold-start where nothing trades). The evaluator re-derives
# every strategy's status from real data within the first cycle.
CONVICTION_SEED_PROVEN: frozenset[str] = frozenset(
    {"PAIRS_STAT_ARB", "ORB_BREAKOUT"}
)


def _envf(name: str, default: float) -> float:
    try:
        v = os.environ.get(name)
        return float(v) if v not in (None, "") else default
    except (TypeError, ValueError):
        return default


# P.69 — graduation now requires a real signal-to-noise edge, not just a
# barely-positive mean. The bar is calibrated on the operator's ACTUAL realized
# records (per-trade Sharpe = mean/pstdev; t-stat = Sharpe*sqrt(n)):
#   PAIRS_STAT_ARB   n=28  Sharpe 0.287  t 1.52  -> PROVEN (real edge)
#   ORB_BREAKOUT     n=31  Sharpe 0.171  t 0.95  -> PROVEN (real edge)
#   SMALL_CAP_RUNNER n=28  Sharpe 0.007  t 0.04  -> NOISE (must NOT graduate)
# A Sharpe floor of 0.10 + a t-stat floor of 0.5 cleanly separates the two real
# edges from noise; MIN_TRADES stays <= the proven strategies' samples (28/31) so
# the bar judges significance, not raw sample count. Env-overridable.
MIN_TRADES: int = 25          # minimum closed-trade sample to judge an edge
GRAD_SHARPE_MIN: float = _envf("TRA_CONVICTION_GRAD_SHARPE_MIN", 0.10)
GRAD_T_MIN: float = _envf("TRA_CONVICTION_GRAD_T_MIN", 0.5)
# Hysteresis: graduate at Sharpe>=0.10, demote when it falls below 0.09.
# A barely-positive mean with noise-level Sharpe (SMALL_CAP 0.007) demotes
# even though its expectancy>0. P.90 B6 — the old 0.05 floor left a
# [0.05, 0.10) ZOMBIE BAND: a decayed strategy inside it kept its capital
# indefinitely (couldn't demote) despite a record that could never re-earn
# it fresh (couldn't graduate). 0.09 keeps a whisker of hysteresis against
# flap at the 0.10 boundary while closing the band.
DEMOTE_SHARPE_MIN: float = _envf("TRA_CONVICTION_DEMOTE_SHARPE_MIN", 0.09)
# P.69 — fast slow-bleed stand-down. The other controls only react to an acute
# crash (DrawdownThrottle 20% / DailyLossBreaker daily-reset) or need a full
# 25-trade window to flip; a strategy that starts bleeding in its recent trades
# should be stood down within ~10 trades. Demote a PROVEN strategy when its last
# FAST_DEMOTE_N closed trades are CLEARLY negative (t-stat <= FAST_DEMOTE_T) —
# significance, so a single unlucky loss in a choppy window doesn't flap it.
FAST_DEMOTE_N: int = 10
FAST_DEMOTE_T: float = _envf("TRA_CONVICTION_FAST_DEMOTE_T", -1.0)
TRAIL_WINDOW: int = 30        # trailing window for demotion / acute-loss
PRIMARY_TRUST_N: int = 20     # once a strategy has this many PRIMARY (real)
                              # fills, judge it on those alone — the baseline
                              # sim is rosier than live fills.
SCAN_WINDOW_DAYS: int = 180   # P.62 — trailing window for BOTH conviction
                              # scans so they don't grow with the tables.
# P.77.B1 — cadence-aware graduation. The standard n>=25-in-180-days bar is
# structurally UNREACHABLE for the daily roster (real emission cadence per the
# honest backtests: IBS ~18 trades/180d, RSI2 ~11, 52WK ~8, CROSS_ASSET ~2-3),
# so the gate could only ever DEMOTE them, never graduate — the exact zombie
# critique registry.py applied to the retired monthly strategies. The
# alternative low-cadence bar trades sample size for STRICTLY HIGHER per-trade
# evidence (Sharpe 0.15 vs 0.10, t-stat 1.0 vs 0.5) plus a minimum record SPAN
# so a lucky fortnight can't graduate. These constants were PRE-REGISTERED in
# the approved P.77 plan before any record was inspected and must not be
# adjusted after seeing which strategies clear (honesty mandate).
LOW_CADENCE_MIN_N: int = int(_envf("TRA_CONVICTION_LOW_CADENCE_MIN_N", 12))
LOW_CADENCE_MIN_DAYS: float = _envf("TRA_CONVICTION_LOW_CADENCE_MIN_DAYS", 90.0)
LOW_CADENCE_SHARPE_MIN: float = _envf(
    "TRA_CONVICTION_LOW_CADENCE_SHARPE_MIN", 0.15
)
LOW_CADENCE_T_MIN: float = _envf("TRA_CONVICTION_LOW_CADENCE_T_MIN", 1.0)
# P.90 B6 — probation sizing. The P.76 start-unlocked seed hands every scored
# strategy capital with ZERO evidence, and demote can't fire below the
# judgeable sample (n>=12 span-qualified / n>=25 standard) — so a zero-trade
# strategy held FULL size forever. Until a strategy's judged record reaches
# PROBATION_MIN_N closed trades or clears the graduation bar outright, it
# trades at PROBATION_RISK_MULT of its normal size (a sizing lever in the
# orchestrator's risk_mult chain — never an entry block).
PROBATION_MIN_N: int = int(_envf("TRA_CONVICTION_PROBATION_MIN_N", 12))
# P.90 review — clamp to [0, 1]: probation exists to SHRINK zero-evidence
# strategies; a config typo (e.g. "25" for 0.25) must never invert the
# lever into a 25x up-size. Same posture as the sleeve clamp.
PROBATION_RISK_MULT: float = max(
    0.0, min(1.0, _envf("TRA_CONVICTION_PROBATION_RISK_MULT", 0.25))
)


def conviction_stats(pnls: list[float]) -> tuple[int, float, float]:
    """Return (n, expectancy_per_trade, unitless_sharpe) for a closed-pnl list.

    Sharpe is mean/pstdev (the same unitless per-trade ratio the sleeve
    allocator uses); requires >=5 points or it returns 0.0."""
    n = len(pnls)
    if n == 0:
        return 0, 0.0, 0.0
    expectancy = statistics.mean(pnls)
    if n < 5:
        return n, expectancy, 0.0
    sd = statistics.pstdev(pnls)
    sharpe = (expectancy / sd) if sd > 0 else 0.0
    return n, expectancy, sharpe


def _t_stat(n: int, sharpe: float) -> float:
    """Significance of the per-trade edge: t = mean/(sd/sqrt(n)) = Sharpe*sqrt(n).
    A small positive Sharpe over a small sample is not distinguishable from
    zero — the t-stat is what catches that."""
    return sharpe * (n ** 0.5) if n > 0 else 0.0


@dataclass
class ConvictionGate:
    """The hot-path object: a set of PROVEN ids + a cached stats snapshot for
    the API. `is_proven` is a single set lookup (zero added per-tick DB load)."""

    mode: str = "PAPER"
    proven: set[str] = field(
        default_factory=lambda: set(CONVICTION_SEED_PROVEN)
    )
    # strategy_id -> {"n", "expectancy", "sharpe", "source"} from the last eval.
    snapshot: dict[str, dict] = field(default_factory=dict)
    # P.63.D — strategy_id -> the combined per-strategy realized pnl series
    # (most-recent-first) from the last eval, so the PerStrategyThrottle can
    # compute a rolling drawdown without re-querying.
    last_pnls: dict[str, list[float]] = field(default_factory=dict)

    def is_proven(self, strategy_id: str | None) -> bool:
        if not strategy_id:
            return False
        # Non-scored heartbeats/stubs (MOMENTUM_DEMO, HELLO_WORLD) are not
        # conviction-gated — they have their own handling (visual_only stops
        # the heartbeat submitting; HELLO_WORLD has sleeve 0).
        if not is_scored_strategy(strategy_id):
            return True
        # LIVE is governed by the stricter PromotionGate at registration; this
        # overlay only gates DEMO/PAPER.
        if (self.mode or "").upper() == "LIVE":
            return True
        return strategy_id in self.proven

    def status_for(self, strategy_id: str) -> str:
        if (self.mode or "").upper() == "LIVE":
            return "LIVE_GATED"
        return "PROVEN" if strategy_id in self.proven else "OBSERVING"

    def risk_multiplier_for(self, strategy_id: str | None) -> float:
        """P.90 B6 — probation sizing for seed-UNLOCKED strategies.

        A strategy holding capital purely on the P.76 seed (in `proven` but
        NOT clearing the graduation bar) trades at PROBATION_RISK_MULT until
        its judged record reaches PROBATION_MIN_N closed trades — the point
        where the demote machinery has a sample it can act on. Strategies
        that genuinely cleared the bar are unaffected. Returns 1.0 whenever
        probation doesn't apply (non-scored / LIVE / not proven — the gate
        blocks those entries outright / no snapshot yet — boot grace, the
        first eval lands within minutes and the window predates any sample
        we could judge anyway)."""
        if not strategy_id or not is_scored_strategy(strategy_id):
            return 1.0
        if (self.mode or "").upper() == "LIVE":
            return 1.0
        if strategy_id not in self.proven:
            return 1.0
        snap = self.snapshot.get(strategy_id)
        if not snap:
            return 1.0
        if bool(snap.get("meets_bar")):
            return 1.0
        try:
            n = int(snap.get("n") or 0)
        except (TypeError, ValueError):
            return 1.0
        return PROBATION_RISK_MULT if n < PROBATION_MIN_N else 1.0

    def hydrate(self, stored: object) -> None:
        """Restore the proven set from engine_state. An empty/missing value
        keeps the seed (so a restart never cold-starts to zero trading)."""
        if isinstance(stored, list) and stored:
            self.proven = {str(x) for x in stored}

    def to_state(self) -> list[str]:
        return sorted(self.proven)


async def apply_start_unlocked_seed(
    gate: ConvictionGate,
    slot_ids: Iterable[str],
    engine_state_repo,
    audit_logger=None,
    *,
    enabled: bool = True,
) -> list[str]:
    """P.76 — start every scored strategy UNLOCKED (holding paper capital),
    then let the evaluator's demote logic LOCK the ones that prove poor.

    Idempotent + one-time PER STRATEGY. A persisted
    ``conviction_unlock_seeded_ids`` set records which ids have already had their
    one-time unlock, so:
      - a restart never re-unlocks a strategy the demote loop has since LOCKED
        (its id is already in ``seeded``);
      - a strategy added in a future build still gets its single unlock.

    PAPER/DEMO only by construction — ``is_proven`` short-circuits ``True`` in
    LIVE, so the proven set is never consulted there; this can't touch a
    real-money control. Returns the freshly-unlocked ids (empty when disabled,
    no scored slots, or everything already seeded)."""
    if not enabled or gate is None or engine_state_repo is None:
        return []
    scored = {sid for sid in slot_ids if is_scored_strategy(sid)}
    if not scored:
        return []
    seeded: set[str] = set()
    with contextlib.suppress(Exception):
        stored = await engine_state_repo.get("conviction_unlock_seeded_ids")
        if isinstance(stored, list):
            seeded = {str(x) for x in stored}
    fresh = sorted(scored - seeded)
    if not fresh:
        return []
    gate.proven |= set(fresh)
    with contextlib.suppress(Exception):
        await engine_state_repo.set("conviction_proven_ids", gate.to_state())
    with contextlib.suppress(Exception):
        await engine_state_repo.set(
            "conviction_unlock_seeded_ids", sorted(seeded | scored)
        )
    if audit_logger is not None:
        with contextlib.suppress(Exception):
            await audit_logger.record(
                action="CONVICTION_UNLOCK_SEEDED",
                user="system",
                payload={
                    "unlocked": fresh,
                    "note": "start-unlocked seed (P.76) — trades paper capital "
                    "until it proves an edge (PROVEN) or proves poor (LOCKED)",
                },
            )
    log.info("conviction.start_unlocked_seeded", unlocked=fresh)
    return fresh


@dataclass
class ConvictionEvaluator:
    """Periodically re-derives PROVEN/OBSERVING from the realized record and
    reconciles the gate's proven set. Never raises (risk-control telemetry: a
    failure must not break the trading engine)."""

    gate: ConvictionGate
    db: object                         # Database (primary TradeModel query)
    baseline_repo: object              # BaselineTradeRepo
    engine_state_repo: object | None = None
    audit_logger: object | None = None
    strategy_repo: object | None = None
    tenant_id: str = "default"
    min_trades: int = MIN_TRADES
    # P.69 — significance floors for the strict graduation/demotion bar.
    grad_sharpe_min: float = GRAD_SHARPE_MIN
    grad_t_min: float = GRAD_T_MIN
    demote_sharpe_min: float = DEMOTE_SHARPE_MIN
    fast_demote_n: int = FAST_DEMOTE_N
    fast_demote_t: float = FAST_DEMOTE_T
    # P.77.B1 — the alternative low-cadence bar (see the module constants for
    # the rationale + pre-registration note). Strictly-higher per-trade
    # evidence floors in exchange for a smaller sample, gated on a minimum
    # record SPAN in days.
    low_cadence_min_n: int = LOW_CADENCE_MIN_N
    low_cadence_min_days: float = LOW_CADENCE_MIN_DAYS
    low_cadence_sharpe_min: float = LOW_CADENCE_SHARPE_MIN
    low_cadence_t_min: float = LOW_CADENCE_T_MIN
    # P.73 — the "shadow book marks to real prices" cutover (naive-UTC). When
    # set, BASELINE trades before it (the synthetic random-walk era) are
    # EXCLUDED from conviction, so strategies re-prove only on real-price
    # records. None pre-cutover (all baseline counts — legacy behavior).
    baseline_since: object | None = None
    # P.62 — per-run grouped baseline cache (set by run_once from ONE grouped
    # query; None → _evaluate_one falls back to a per-strategy fetch).
    _baseline_cache: dict[str, list[float]] | None = field(default=None, repr=False)
    _base_since: object | None = field(default=None, repr=False)
    # P.77.B1 — per-run record-span bounds {sid: (min_exit, max_exit)} for the
    # low-cadence bar. Collected as a side effect of the queries that already
    # run; absent entries mean "span unknown" and the low-cadence bar simply
    # does not apply (conservative — test doubles keep working unchanged).
    _primary_spans: dict[str, tuple] = field(default_factory=dict, repr=False)
    _baseline_spans: dict[str, tuple] = field(default_factory=dict, repr=False)

    async def run_once(
        self,
        scored_ids: list[str],
        *,
        known_ids: Iterable[str] | None = None,
    ) -> dict[str, str]:
        """Evaluate each scored strategy; return {sid: "PROVEN"|"OBSERVING"}.

        `known_ids` (P.90 B6/C12) is the caller's FULL roster — registered
        slots plus capability-blocked ids. When provided, proven ids outside
        it are RETIRED strategies (roster surgery, e.g. the P.84 removals)
        and are pruned from the persisted set; a merely-blocked strategy
        (needs a key) stays in `known_ids` and keeps its state."""
        # P.62 — both scans are time-bounded to a trailing window so they don't
        # grow as the trades/baseline tables accumulate.
        from datetime import UTC, datetime, timedelta

        since = datetime.now(UTC).replace(tzinfo=None) - timedelta(
            days=SCAN_WINDOW_DAYS
        )
        try:
            primary = await self._primary_pnls(since=since)
        except Exception:
            # P.62 — surface the skip: a silently-empty primary set means the
            # cycle judges purely on baseline (or not at all), which the
            # operator should be able to see rather than infer.
            log.warning("conviction_eval.primary_query_failed", exc_info=True)
            primary = {}
            self._primary_spans = {}  # P.77.B1 — no stale spans from a prior run

        # P.73 — the baseline record only counts from the real-price cutover
        # forward (synthetic-era rows are noise, not evidence). Primary trades
        # are real, so they keep the plain 180-day window.
        base_since = since
        if self.baseline_since is not None:
            try:
                base_since = max(since, self.baseline_since)  # type: ignore[type-var]
            except Exception:
                base_since = self.baseline_since
        self._base_since = base_since

        # P.62 — ONE grouped baseline fetch for the whole run (was ~11 queries,
        # one per strategy). Falls back to the per-strategy path if the repo
        # predates `closed_pnls_by_strategy` (e.g. test doubles).
        self._baseline_cache = None
        self._baseline_spans = {}
        grouped = getattr(self.baseline_repo, "closed_pnls_by_strategy", None)
        if callable(grouped):
            try:
                # P.77.B1 — same query also collects the record-span bounds
                # for the low-cadence bar. Doubles that predate the kwarg
                # get the plain call (span stays unknown → bar doesn't apply).
                try:
                    self._baseline_cache = await grouped(
                        tenant_id=self.tenant_id,
                        since=base_since,
                        collect_spans=self._baseline_spans,
                    )
                except TypeError:
                    self._baseline_cache = await grouped(
                        tenant_id=self.tenant_id, since=base_since
                    )
            except Exception:
                log.warning("conviction_eval.baseline_query_failed", exc_info=True)
                self._baseline_cache = None

        results: dict[str, str] = {}
        try:
            for sid in scored_ids:
                if not is_scored_strategy(sid):
                    continue
                try:
                    results[sid] = await self._evaluate_one(sid, primary.get(sid, []))
                except Exception:
                    continue
        finally:
            self._baseline_cache = None  # don't let a stale window leak to a
            # later direct _evaluate_one call

        # P.90 B6/C12 — prune retired ids BEFORE persisting, so
        # conviction_proven_ids stops advertising strategies that left the
        # suite (their stale snapshots/series go with them).
        if known_ids is not None:
            stale = self.gate.proven - {str(x) for x in known_ids}
            if stale:
                self.gate.proven -= stale
                for sid in sorted(stale):
                    self.gate.snapshot.pop(sid, None)
                    self.gate.last_pnls.pop(sid, None)
                log.info(
                    "conviction_eval.pruned_retired_ids", ids=sorted(stale)
                )

        if self.engine_state_repo is not None:
            with contextlib.suppress(Exception):
                await self.engine_state_repo.set(
                    "conviction_proven_ids", self.gate.to_state()
                )
        return results

    async def _evaluate_one(self, sid: str, prim: list[float]) -> str:
        base = await self._baseline_pnls(sid)
        # Ground-truth weighting: once a strategy has enough PRIMARY fills,
        # judge it on those alone (real). Otherwise bootstrap on the baseline
        # shadow record so an OBSERVING strategy can still prove out at $0 risk.
        if len(prim) >= PRIMARY_TRUST_N:
            pnls, source = prim, "primary"
        else:
            pnls, source = list(prim) + list(base), "combined"

        n, exp, sharpe = conviction_stats(pnls)
        trail = pnls[:TRAIL_WINDOW]  # most-recent-first
        trail_n, trail_exp, _ = conviction_stats(trail)
        # P.69 — fast (small-window) significance for the slow-bleed stand-down.
        fast = pnls[: self.fast_demote_n]
        fast_n, _fast_exp, fast_sharpe = conviction_stats(fast)
        fast_t = _t_stat(fast_n, fast_sharpe)

        # P.77.B1 — record span in days, from the SAME sources the pnl series
        # is judged on. An unknown span (test doubles / repos that predate the
        # span collection) leaves the low-cadence bar inapplicable — the
        # standard bar governs, exactly as before this change.
        span_days = self._span_days_for(sid, source)
        span_qualified = (
            span_days is not None and span_days >= self.low_cadence_min_days
        )
        # Which bar governs this strategy's record. A low-cadence-only
        # graduation implies n < min_trades (the low-cadence per-trade floors
        # are strictly ABOVE the standard ones, so any record clearing them at
        # n >= min_trades clears the standard bar too).
        bar = (
            "low_cadence"
            if (span_qualified and n < self.min_trades)
            else "standard"
        )

        was = sid in self.gate.proven
        now = was
        tstat = _t_stat(n, sharpe)
        # P.69 — graduate ONLY on a real signal-to-noise edge: enough
        # sample, positive expectancy, a per-trade Sharpe floor AND a
        # significance (t-stat) floor. This is the fix for a noise record
        # (SMALL_CAP_RUNNER: n=28, exp +$0.52, Sharpe 0.007, t 0.04) being
        # auto-promoted to real capital — it now fails the Sharpe/t floors.
        # P.78.A1 — computed UNCONDITIONALLY (not only in the not-yet-proven
        # branch): the API renders PROVEN vs UNLOCKED from this exact verdict,
        # and recomputing it downstream from ROUNDED snapshot values crossed
        # the 90-day boundary (a raw 89.97-day span displayed as 90.0 rendered
        # a false PROVEN). The snapshot below carries these booleans as the
        # single source of truth.
        standard_ok = (
            n >= self.min_trades
            and exp > 0
            and sharpe >= self.grad_sharpe_min
            and tstat >= self.grad_t_min
        )
        # P.77.B1 — the alternative low-cadence bar: a smaller sample is
        # admissible ONLY with a long-enough record span AND strictly
        # HIGHER per-trade evidence (see module constants — pre-registered,
        # never adjusted after seeing results).
        low_cadence_ok = (
            span_qualified
            and n >= self.low_cadence_min_n
            and exp > 0
            and sharpe >= self.low_cadence_sharpe_min
            and tstat >= self.low_cadence_t_min
        )
        meets_bar = standard_ok or low_cadence_ok
        # P.77.B1 — SYMMETRIC effective min-sample: a span-qualified record is
        # judged on the same smaller sample it can graduate on (a strategy that
        # can earn capital at n=12 can lose it at n=12 — the bar can't be easier
        # to keep than to earn). FAST_DEMOTE is unchanged.
        eff_min = self.low_cadence_min_n if span_qualified else self.min_trades
        # P.69 — the RECENT-window acute-loss condition: a clearly-negative
        # trailing window, OR a fast stand-down (the last ~10 trades clearly
        # losing on a significant negative t-stat — don't wait for the full
        # window to flip). Kept SEPARATE from the overall-edge demote below so
        # the graduation guard (R7) reacts to recent bleeding WITHOUT coupling
        # to the grad-vs-demote floor relationship.
        recent_demote = (
            (trail_n >= eff_min and trail_exp < 0)
            or (fast_n >= self.fast_demote_n and fast_t <= self.fast_demote_t)
        )
        # Full demote condition = a gone overall edge (expectancy <= 0 OR the
        # per-trade Sharpe below the lower hysteresis demote floor) OR the
        # recent-window acute loss.
        demote_now = (
            (n >= eff_min and (exp <= 0 or sharpe < self.demote_sharpe_min))
            or recent_demote
        )
        if not was:
            # P.79 R7 — do NOT (re-)graduate while the RECENT window is in the
            # acute-loss demote state. Without this guard a strong-OVERALL but
            # recently-bleeding record oscillated LOCKED<->PROVEN every 6h eval:
            # PROVEN -> demote fires (recent loss) -> LOCKED -> graduation sees
            # meets_bar True -> PROVEN -> ... re-entering the primary paper book
            # every other cycle, defeating the P.69 stand-down. Gate ONLY on
            # `recent_demote` (not the overall-edge sub-condition), so lowering
            # the grad floors still re-admits a record purely on the floors.
            if meets_bar and not recent_demote:
                now = True
        else:
            if demote_now:
                now = False

        self.gate.snapshot[sid] = {
            "n": n,
            # P.78.A1 — store RAW values; consumers round only at display.
            # (Rounded storage let the API re-derive qualification across a
            # rounding boundary: raw span 89.97d → displayed 90.0 → false
            # "span_qualified" → false PROVEN.)
            "expectancy": exp,
            "sharpe": sharpe,
            "source": source,
            # P.97 post-ship audit (review round 2) — how many of the pnls
            # are PRIMARY (real) fills; a "combined" series is
            # list(primary) + list(baseline), so the reallocator can scale
            # each segment to the equity it was sized against.
            "n_primary": len(prim),
            # P.77.B1 — which graduation bar governs this record + the span
            # behind it (None = span unknown, low-cadence bar inapplicable).
            "bar": bar,
            "span_days": span_days,
            # P.78.A1 — the evaluator's OWN bar verdicts, computed above from
            # raw values. These are authoritative: the API must read them
            # instead of recomputing from (display-rounded) snapshot stats.
            "span_qualified": span_qualified,
            "meets_bar": meets_bar,
        }
        # P.63.D — stash the series for the per-strategy micro-throttle.
        self.gate.last_pnls[sid] = list(pnls)
        if now != was:
            if now:
                self.gate.proven.add(sid)
            else:
                self.gate.proven.discard(sid)
            await self._log_transition(sid, now, n, exp, sharpe, bar=bar)
        return "PROVEN" if now else "OBSERVING"

    def _span_days_for(self, sid: str, source: str) -> float | None:
        """P.77.B1 — the record's span in days: min→max exit_time across the
        sources feeding the judged pnl series (primary always; baseline only
        when the series is 'combined'). None when no span was collected."""
        spans = [self._primary_spans.get(sid)]
        if source == "combined":
            spans.append(self._baseline_spans.get(sid))
        lo = hi = None
        for sp in spans:
            if not sp:
                continue
            s_lo, s_hi = sp
            lo = s_lo if lo is None else min(lo, s_lo)
            hi = s_hi if hi is None else max(hi, s_hi)
        if lo is None or hi is None:
            return None
        try:
            return max(0.0, (hi - lo).total_seconds() / 86400.0)
        except Exception:
            return None

    async def _primary_pnls(self, *, since: object | None = None) -> dict[str, list[float]]:
        """Closed PRIMARY trades grouped by strategy tag, most-recent-first.
        Time-bounded by `since` (P.62) so the scan stays O(window)."""
        from sqlalchemy import select

        from app.db.models import TradeModel

        stmt = select(TradeModel).where(
            TradeModel.status == "CLOSED",
            TradeModel.pnl.isnot(None),
            # P.90 B6 — conviction evidence must be REAL fills. DEMO's
            # virtual fills (and any pre-P.57.C legacy tag drift) are not
            # evidence of an edge worth real (paper) capital; a same-DB
            # mode switch must not let DEMO rows grade a PAPER strategy.
            TradeModel.source.in_(("PAPER", "LIVE")),
        )
        # P.90 C10 — a re-adopted orphan's forced close (a position the
        # book had LOST for days) says nothing about the strategy's edge;
        # keep it out of the expectancy/Sharpe record the gate judges on.
        # P.90 C12 — estimated-mark closes (reason suffix "_EST": no broker
        # fill resolved, pnl booked off a quote mid) are not measurement-
        # grade evidence either; excluding them only SLOWS graduation
        # (conservative). The DailyLossBreaker deliberately still counts
        # them — dropping an estimated LOSS from a real-money control
        # would fail dangerous. (LIKE escape: `_` is a wildcard.)
        from sqlalchemy import and_, or_

        stmt = stmt.where(
            or_(
                TradeModel.reason.is_(None),
                and_(
                    ~TradeModel.reason.like("ORPHAN_RECOVERED%"),
                    ~TradeModel.reason.like("%\\_EST", escape="\\"),
                ),
            )
        )
        if since is not None:
            stmt = stmt.where(TradeModel.exit_time >= since)
        stmt = stmt.order_by(TradeModel.exit_time.desc()).limit(3000)

        groups: dict[str, list[float]] = {}
        self._primary_spans = {}
        async with self.db.session() as s:
            r = await s.execute(stmt)
            for trade in r.scalars().all():
                sid = _sid_from_tags(trade.signal_tags)
                if sid is None:
                    continue
                groups.setdefault(sid, []).append(float(trade.pnl))
                # P.77.B1 — record-span bounds for the low-cadence bar.
                et = getattr(trade, "exit_time", None)
                if et is not None:
                    lo, hi = self._primary_spans.get(sid, (et, et))
                    self._primary_spans[sid] = (min(lo, et), max(hi, et))
        return groups

    async def _baseline_pnls(self, sid: str) -> list[float]:
        # P.62 — prefer the per-run grouped cache (one query for the whole
        # run); fall back to a per-strategy fetch when it's absent.
        if self._baseline_cache is not None:
            return list(self._baseline_cache.get(sid, []))
        rows = await self.baseline_repo.list_for_strategy(
            sid, tenant_id=self.tenant_id, limit=2000
        )
        # P.73 — apply the real-price cutover to the fallback path too
        # (test doubles + repos that predate `closed_pnls_by_strategy`).
        cut = self._base_since
        out: list[float] = []
        for r in rows:
            if r.status != "CLOSED" or r.pnl is None:
                continue
            et = getattr(r, "exit_time", None)
            if cut is not None and et is not None:
                try:
                    if et < cut:  # type: ignore[operator]
                        continue
                except Exception:
                    pass
            out.append(float(r.pnl))
            # P.77.B1 — record-span bounds for the low-cadence bar (only rows
            # that actually count toward the record).
            if et is not None:
                lo, hi = self._baseline_spans.get(sid, (et, et))
                try:
                    self._baseline_spans[sid] = (min(lo, et), max(hi, et))
                except Exception:
                    pass
        return out

    async def _log_transition(
        self,
        sid: str,
        proven: bool,
        n: int,
        exp: float,
        sharpe: float,
        *,
        bar: str = "standard",
    ) -> None:
        action = "CONVICTION_GRADUATED" if proven else "CONVICTION_DEMOTED"
        payload = {
            "strategy_id": sid,
            "n": n,
            "expectancy": round(exp, 4),
            "sharpe": round(sharpe, 3),
            # P.77.B1 — which graduation bar the record was judged against.
            "bar": bar,
        }
        if self.audit_logger is not None:
            with contextlib.suppress(Exception):
                await self.audit_logger.record(
                    action=action, user="system", payload=payload
                )
        if self.strategy_repo is not None:
            with contextlib.suppress(Exception):
                await self.strategy_repo.log_event(
                    strategy_id=sid, event=action, payload=payload
                )


def _sid_from_tags(tags: object) -> str | None:
    if not tags or not isinstance(tags, list):
        return None
    for t in tags:
        if isinstance(t, str) and t.startswith("strat:"):
            return t.split(":", 1)[1]
    return None
