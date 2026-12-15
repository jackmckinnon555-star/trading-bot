"""P.91 Batch 4 — the ONE path that arms a strategy for REAL money.

Day-1 LIVE posture (operator decision): every strategy starts OFF in LIVE.
A strategy is enabled ONLY through `guarded_enable()`:

  1. the strategy exists in the running orchestrator (LIVE only);
  2. structural refusals — `requires_options_routing` (no options routing
     exists in ANY mode) and `requires_shorting` while LIVE is long-only;
  3. an alert channel must be VERIFIED within `ALERT_MAX_AGE_DAYS` (7) AND
     that channel must still be configured (SMTP creds present for e-mail,
     a webhook present for Slack) — a real-money strategy can never be
     armed with nobody reachable on a CRITICAL;
  4. the PromotionGate verdict is computed from REAL PAPER data
     (`promotion_inputs.build_promotion_inputs`); it is a PAPER-CONSISTENCY
     gate (30 days / 30 trades / realized ≥ 0.5× backtest / backtest ≥ 0.5),
     NOT an edge claim;
  5. verdict allowed → the operator must still pass `confirm=True`
     (the UI shows the criteria + the week-1 ramp size in $ first);
     verdict failing → the operator may OVERRIDE only with
     `override=True AND typed == strategy_id` → a CRITICAL audit
     `LIVE_PROMOTION_OVERRIDE` with the failing reasons;
  6. success → `orchestrator.enable`, the LiveRampAllocator is
     started (fresh) or resumed (previously paused), the ramp is persisted,
     and `engine_state.strategy_enabled_overrides_live[sid]` records
     {enabled, override, reasons, at} so the boot replay can re-gate it.

`guarded_disable()` mirrors it: disable + `ramp.pause` + persist.

`live_verdict()` is the read-only half — the same evidence shaped for the
readiness panel + `GET /api/strategies/{id}/promotion-verdict`.

Honesty: every number this module returns is either a persisted count /
date / P&L or the PromotionGate's own reason string. Nothing is estimated.
Nothing is called "proven". The ConvictionGate is BYPASSED in LIVE
(`ConvictionGate.is_proven` returns True for everything in LIVE by design —
this module + the seven-gate lock + the LIVE ceilings are the LIVE controls).
"""
from __future__ import annotations

import asyncio
import contextlib
import weakref
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import structlog

from app.modules.strategies.promotion_gate import (
    PromotionDecision,
    PromotionGate,
    PromotionPolicy,
    StrategyPromotionInputs,
)
from app.modules.strategies.promotion_inputs import (
    PaperRecord,
    build_promotion_inputs,
    load_paper_records,
    record_summary,
)
from app.modules.strategies.track_record_writer import load_backtest_records

log = structlog.get_logger("strategies.live_enable")

ALERT_MAX_AGE_DAYS = 7
LIVE_OVERRIDES_KEY = "strategy_enabled_overrides_live"

# P.100 B4 — how long a typed promotion override stays valid.
#
# The override waives EVERY gate criterion at once and is the only path to
# arming a strategy the evidence refuses. It had no TTL, needed no fresh
# confirmation, and its replay emitted only `log.info` — so the single
# CRITICAL `LIVE_PROMOTION_OVERRIDE` row fell out of the 1-hour badge
# window and nothing recorded that a later boot re-armed real-money
# trading on a decision made weeks earlier.
OVERRIDE_MAX_AGE_DAYS: float = 7.0


def override_is_valid(entry: Any, *, now: datetime | None = None) -> bool:
    """Is a persisted arming record's OVERRIDE marker still in force?

    Non-override records are unaffected (True). An explicit `expires_at`
    wins; otherwise the `at` stamp ages out after OVERRIDE_MAX_AGE_DAYS. A
    pre-p50.1 record with neither is treated as EXPIRED — an override whose
    age cannot be established is exactly the one not to trust.
    """
    if not isinstance(entry, dict) or not entry.get("override"):
        return True
    now = now or datetime.now(UTC)
    exp = _parse_iso(entry.get("expires_at"))
    if exp is not None:
        return now < exp
    at = _parse_iso(entry.get("at"))
    if at is None:
        return False
    return (now - at).total_seconds() <= OVERRIDE_MAX_AGE_DAYS * 86400.0

# Reason strings surfaced verbatim (the UI + tests key off these).
REASON_NOT_LIVE = "not_live_mode"
REASON_UNKNOWN_STRATEGY = "unknown_strategy"
REASON_OPTIONS = "requires_options_routing"
REASON_SHORTING = "requires_shorting_live_long_only"
REASON_ALERT_UNVERIFIED = "alert_channel_unverified"
REASON_ALERT_STALE = "alert_channel_verification_stale"
REASON_ALERT_UNCONFIGURED = "alert_channel_not_configured"
REASON_NEEDS_CONFIRM = "needs_confirm"
REASON_NEEDS_OVERRIDE = "needs_override"
REASON_TYPED_MISMATCH = "override_typed_mismatch"

# P.91 Batch 4 review R1 — which orchestrator disable reasons are mere
# BOOKKEEPING and must NOT overwrite the operator's persisted arming
# intent. Everything NOT listed here (and not structural) is treated as a
# SAFETY stand-down and is persisted as `enabled: False`, so the boot
# replay cannot re-arm real money that an automated control just switched
# off. Fail-safe by construction: a disable path added later persists
# unless it is explicitly named here.
DISABLE_REASON_BOOKKEEPING: frozenset[str] = frozenset(
    {
        # registry: LIVE registers everything OFF, awaiting the operator.
        "live_operator_enable_required",
        # replay applying an ALREADY-persisted disable (no new fact).
        "restored_operator_override",
        # replay refusing to restore — the operator's intent stands; the
        # refusal is audited (LIVE_ENABLE_REPLAY_REFUSED) and re-evaluated
        # on the next boot, so it must not erase the arming record.
        "live_replay_refused",
        # P.100 review C06 — the in-process expiry enforcer standing down a
        # strategy whose typed override lapsed. The arming record is kept on
        # purpose: the boot replay re-derives the same answer (an expired
        # override re-arms nothing; a passing gate still does), so writing
        # `enabled: False` here would make a strategy that has since EARNED
        # its promotion stay off after a restart for no reason.
        "promotion_override_expired",
    }
)


def is_safety_disable_reason(reason: str | None) -> bool:
    """P.91 Batch 4 review R1 — True when `reason` represents a runtime
    SAFETY stand-down whose effect must survive a restart (Tier-3 lifecycle
    auto-disable, LLM cost governor, emit-storm watchdog, an approved
    self-refine disable, an operator disable). False for bookkeeping and
    for STRUCTURAL reasons (those are re-derived at every registration)."""
    r = str(reason or "").strip()
    if not r:
        return False
    if r.lower() in DISABLE_REASON_BOOKKEEPING:
        return False
    try:
        from app.modules.strategies.orchestrator import is_structural_disable_reason
    except Exception:  # noqa: BLE001 — never break a disable on an import
        return True
    return not is_structural_disable_reason(r)


# ───────────────────────── verdict shaping ─────────────────────────


@dataclass(slots=True)
class LiveVerdict:
    strategy_id: str
    mode: str
    registered: bool
    enabled: bool
    structural_blockers: list[str] = field(default_factory=list)
    alert: dict[str, Any] = field(default_factory=dict)
    gate: dict[str, Any] = field(default_factory=dict)      # PromotionDecision as dict
    record: dict[str, Any] = field(default_factory=dict)    # record_summary()
    ramp: dict[str, Any] = field(default_factory=dict)
    inputs: dict[str, Any] = field(default_factory=dict)

    @property
    def gate_allowed(self) -> bool:
        return bool(self.gate.get("allowed"))

    @property
    def can_enable_without_override(self) -> bool:
        return (
            self.registered
            and not self.structural_blockers
            and bool(self.alert.get("ok"))
            and self.gate_allowed
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "strategy_id": self.strategy_id,
            "mode": self.mode,
            "registered": self.registered,
            "enabled": self.enabled,
            "structural_blockers": list(self.structural_blockers),
            "alert": dict(self.alert),
            "gate": dict(self.gate),
            "gate_label": "paper-consistency gate (30d / 30 trades / realized ≥ 0.5× backtest / backtest ≥ 0.5) — not an edge claim",
            "record": dict(self.record),
            "ramp": dict(self.ramp),
            "inputs": dict(self.inputs),
            "can_enable_without_override": self.can_enable_without_override,
        }


def _decision_dict(d: PromotionDecision) -> dict[str, Any]:
    return {
        "allowed": bool(d.allowed),
        "reasons": list(d.reasons),
        # P.100 P0.6 — the arming screen must not parse reason STRINGS to
        # decide what to tick. `criteria` is already resolved to
        # pass / fail / not_evaluated per criterion; `reason_codes` is the
        # flat list for anything that only needs the stable identifiers.
        "criteria": list(d.criteria),
        "reason_codes": list(d.reason_codes),
        "realized_sharpe": d.realized_sharpe,
        "backtest_sharpe": d.backtest_sharpe,
        "paper_days": int(d.paper_days),
        "paper_trades": int(d.paper_trades),
    }


def _inputs_dict(inp: StrategyPromotionInputs) -> dict[str, Any]:
    return {
        "paper_start_date": inp.paper_start_date.isoformat() if inp.paper_start_date else None,
        "paper_trades_count": int(inp.paper_trades_count),
        "realized_sharpe": inp.realized_sharpe,
        "realized_slippage_bps_p50": inp.realized_slippage_bps_p50,
        "backtest_sharpe": inp.backtest_sharpe,
        "backtest_slippage_bps_estimate": inp.backtest_slippage_bps_estimate,
        "breaker_fires_in_window": int(inp.breaker_fires_in_window),
        # P.100 P0.6 — the two inputs the panel needs to explain criteria
        # 4 and 7 (the realized/backtest ratio and record staleness); it
        # had neither, so it could only show the criterion, never the gap.
        "realized_sharpe_annualized": inp.realized_sharpe_annualized,
        "paper_last_exit": (
            inp.paper_last_exit.isoformat() if inp.paper_last_exit else None
        ),
    }


def _mode(state: Any) -> str:
    settings = getattr(state, "settings", None)
    return str(getattr(settings, "mode", "") or "").upper()


def _backtest_dir(state: Any) -> Path | None:
    """The same directory the nightly TrackRecordWriter reads."""
    trw = getattr(state, "track_record_writer", None)
    d = getattr(trw, "backtest_results_dir", None) if trw is not None else None
    if isinstance(d, Path):
        return d
    try:
        from app import paths as _paths

        return _paths.user_data_dir() / "backtest"
    except Exception:  # noqa: BLE001
        return None


# ───────────────────────── alert channel ─────────────────────────


def _parse_iso(s: Any) -> datetime | None:
    if not isinstance(s, str) or not s:
        return None
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt


def _slack_configured(state: Any) -> bool:
    sink = getattr(state, "alert_sink", None)
    return bool(getattr(sink, "slack_webhook_url", None)) if sink is not None else False


def _ntfy_configured(state: Any) -> bool:
    """P.100 — a verified ntfy stamp only counts while a topic is still
    set. Changing the topic clears the stamp, but a DELETED topic would
    otherwise leave the gate green with nowhere to push."""
    sink = getattr(state, "alert_sink", None)
    if sink is not None and (getattr(sink, "ntfy_topic", None) or ""):
        return True
    with contextlib.suppress(Exception):
        from app.modules import secrets as _secrets

        return bool((_secrets.get("default", "ntfy_topic") or "").strip())
    return False


def _email_configured(state: Any) -> bool:
    """SMTP sender + password present in the keychain AND at least one
    recipient the sink would route CRITICAL alerts to."""
    try:
        from app.modules.notifier.email_sender import load_email_config

        sink = getattr(state, "alert_sink", None)
        override = (getattr(sink, "email_alerts_to", None) or "") if sink is not None else ""
        cfg = load_email_config(getattr(state, "settings", None), recipients_override=override or None)
        return bool(cfg.enabled)
    except Exception:  # noqa: BLE001
        return False


async def alert_channel_status(state: Any, *, now: datetime | None = None) -> dict[str, Any]:
    """{ok, channel, verified_at, age_days, configured, reason}. `ok` is
    True only when a channel was verified ≤ ALERT_MAX_AGE_DAYS ago AND that
    channel is still configured RIGHT NOW."""
    now = now or datetime.now(UTC)
    es = getattr(state, "engine_state_repo", None)
    stamp: Any = None
    if es is not None:
        with contextlib.suppress(Exception):
            stamp = await es.get("alert_channel_verified")
    out: dict[str, Any] = {
        "ok": False,
        "channel": None,
        "verified_at": None,
        "age_days": None,
        # P.100 — ntfy joins the channel map. Every consumer looks this
        # dict up generically (`configured.get(channel)`), so the gate, the
        # readiness panel and the replay all learn it with no other change.
        "configured": {
            "slack": _slack_configured(state),
            "email": _email_configured(state),
            "ntfy": _ntfy_configured(state),
        },
        "reason": None,
        "max_age_days": ALERT_MAX_AGE_DAYS,
    }
    if not isinstance(stamp, dict):
        out["reason"] = REASON_ALERT_UNVERIFIED
        return out
    channel = str(stamp.get("channel") or "").lower()
    at = _parse_iso(stamp.get("at"))
    out["channel"] = channel or None
    out["verified_at"] = at.isoformat() if at else None
    if at is None:
        out["reason"] = REASON_ALERT_UNVERIFIED
        return out
    age_days = (now - at).total_seconds() / 86_400.0
    out["age_days"] = round(age_days, 2)
    if age_days > ALERT_MAX_AGE_DAYS or age_days < -1:
        out["reason"] = REASON_ALERT_STALE
        return out
    configured = out["configured"].get(channel, False)
    if not configured:
        out["reason"] = REASON_ALERT_UNCONFIGURED
        return out
    out["ok"] = True
    return out


# ───────────────────────── structural refusals ─────────────────────────


def structural_blockers(state: Any, strategy: Any, *, orchestrator: Any = None) -> list[str]:
    """`requires_options_routing` blocks in every mode; `requires_shorting`
    blocks while the shared LiveCeilingConfig keeps LIVE long-only.

    Review C6 — ALSO honours the orchestrator slot's STICKY structural
    disable reason (recorded by the registry at registration): a runtime
    `allow_shorts` flip does not un-stick a slot registered long-only —
    the strategy comes back only through a re-registration (soft_restart)
    that re-evaluates the fact. Without this the verdict would say "no
    blockers" while `orchestrator.enable()` refuses, and the operator would
    see an opaque `orchestrator_enable_failed`."""
    out: list[str] = []
    if bool(getattr(strategy, "requires_options_routing", False)):
        out.append(REASON_OPTIONS)
    if bool(getattr(strategy, "requires_shorting", False)):
        cfg = getattr(state, "live_ceiling_config", None)
        allow = bool(getattr(cfg, "allow_shorts", False)) if cfg is not None else False
        if not allow:
            out.append(REASON_SHORTING)
    # Sticky slot reason (orchestrator-side truth).
    orch = orchestrator if orchestrator is not None else getattr(state, "orchestrator", None)
    dr = getattr(orch, "disabled_reason_for", None) if orch is not None else None
    if callable(dr):
        try:
            sticky = dr(getattr(strategy, "id", None))
        except Exception:  # noqa: BLE001
            sticky = None
        if sticky:
            try:
                from app.modules.strategies.orchestrator import (
                    OPTIONS_ROUTING_UNAVAILABLE,
                    REQUIRES_SHORTING_LIVE_LONG_ONLY,
                )
            except Exception:  # noqa: BLE001
                OPTIONS_ROUTING_UNAVAILABLE = "options_routing_unavailable"  # noqa: N806
                REQUIRES_SHORTING_LIVE_LONG_ONLY = "requires_shorting: LIVE is long-only"  # noqa: N806
            if sticky == OPTIONS_ROUTING_UNAVAILABLE and REASON_OPTIONS not in out:
                out.append(REASON_OPTIONS)
            elif sticky == REQUIRES_SHORTING_LIVE_LONG_ONLY and REASON_SHORTING not in out:
                out.append(REASON_SHORTING)
    return out


# ───────────────────────── verdict ─────────────────────────


async def live_verdict(
    state: Any,
    strategy_id: str,
    *,
    now: datetime | None = None,
    orchestrator: Any = None,
    _paper: PaperRecord | None = None,
    _backtests: dict | None = None,
) -> LiveVerdict:
    """The read-only LIVE verdict for one strategy, from REAL data. Works in
    ANY mode (the readiness surface shows it in PAPER too); the gate is
    evaluated with mode="LIVE" so no bypass applies. `orchestrator` overrides
    `state.orchestrator` (soft_restart evaluates against the REBUILT engine
    before publishing it on app.state)."""
    now = now or datetime.now(UTC)
    mode = _mode(state)
    orch = orchestrator if orchestrator is not None else getattr(state, "orchestrator", None)
    slot = None
    if orch is not None:
        with contextlib.suppress(Exception):
            slot = orch.slots.get(strategy_id)
    strategy = getattr(slot, "strategy", None)
    registered = slot is not None
    enabled = bool(getattr(slot, "enabled", False)) if slot is not None else False

    blockers = (
        structural_blockers(state, strategy, orchestrator=orch)
        if strategy is not None else []
    )
    alert = await alert_channel_status(state, now=now)

    db = getattr(state, "db", None)
    bt_dir = _backtest_dir(state)
    bts = _backtests if _backtests is not None else load_backtest_records(bt_dir)
    paper = _paper
    if paper is None:
        recs = await load_paper_records(db, strategy_ids=[strategy_id])
        paper = recs.get(strategy_id) or PaperRecord(strategy_id=strategy_id)
    inp = await build_promotion_inputs(
        db,
        strategy_id=strategy_id,
        mode="LIVE",
        backtest_results_dir=bt_dir,
        risk_breaches_repo=getattr(state, "risk_breaches_repo", None),
        now=now,
        _paper=paper,
        _backtests=bts,
    )
    gate = getattr(state, "promotion_gate", None)
    if not isinstance(gate, PromotionGate):
        gate = PromotionGate(PromotionPolicy())
    decision = gate.can_promote(inp)

    ramp_d: dict[str, Any] = {}
    ramp = getattr(state, "live_ramp", None)
    if ramp is not None:
        with contextlib.suppress(Exception):
            st = ramp.status([strategy_id])
            ramp_d = dict(st[0]) if st else {}
        with contextlib.suppress(Exception):
            ramp_d.setdefault("week1_pct", float(ramp.week_caps[0]) if ramp.week_caps else None)
            ramp_d["current_pct"] = float(ramp.current_pct(strategy_id))

    return LiveVerdict(
        strategy_id=strategy_id,
        mode=mode,
        registered=registered,
        enabled=enabled,
        structural_blockers=blockers,
        alert=alert,
        gate=_decision_dict(decision),
        record=record_summary(paper, bts.get(strategy_id)),
        ramp=ramp_d,
        inputs=_inputs_dict(inp),
    )


# ───────────────────────── enable / disable ─────────────────────────


@dataclass(slots=True)
class EnableOutcome:
    ok: bool
    status: str                     # "enabled" | "refused" | "needs_confirm" | "needs_override" | "error"
    reasons: list[str] = field(default_factory=list)
    verdict: LiveVerdict | None = None
    override_used: bool = False
    # P.91 Batch 7 second-pass review — did the ARMING record actually land?
    # The enable itself is in-memory and real either way, but if the write
    # failed the strategy silently reverts to DISABLED on the next boot (the
    # replay finds no record). Reporting a bare "enabled" hid that: the
    # operator armed a real-money strategy, watched it trade, and would have
    # found it quietly off after a restart with no explanation.
    persisted: bool = True

    def as_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "status": self.status,
            "reasons": list(self.reasons),
            "override_used": self.override_used,
            "persisted": self.persisted,
            "verdict": self.verdict.as_dict() if self.verdict is not None else None,
        }


# P.100 verification V15 — every read-modify-write of the arming record is
# serialised. Two concurrent writers (an operator override of A while an
# automated stand-down of B lands) both read {B: ...}; the later set dropped
# A's record while both calls reported success, so A stayed armed in memory
# with no record for the expiry enforcer to find. One lock per state repo
# (not one global asyncio.Lock) so separate event loops in tests never share.
_OVERRIDES_LOCKS: "weakref.WeakKeyDictionary[Any, asyncio.Lock]" = weakref.WeakKeyDictionary()


def _overrides_lock(es: Any) -> asyncio.Lock:
    try:
        lock = _OVERRIDES_LOCKS.get(es)
        if lock is None:
            lock = asyncio.Lock()
            _OVERRIDES_LOCKS[es] = lock
        return lock
    except TypeError:  # an object that cannot be weak-referenced
        lock = getattr(es, "_tra_overrides_lock", None)
        if lock is None:
            lock = asyncio.Lock()
            with contextlib.suppress(Exception):
                setattr(es, "_tra_overrides_lock", lock)
        return lock


# P.101 review M1 — strategies whose arming is being written right now.
# `guarded_enable` arms the slot, then awaits the ramp persist and the record
# write; in that window the in-process enforcer saw "armed, no record" and
# could stand the arming down with a false LIVE_ARMING_RECORD_MISSING.
_ARMING_INFLIGHT: "weakref.WeakKeyDictionary[Any, set[str]]" = weakref.WeakKeyDictionary()


def _arming_inflight(es: Any) -> set[str]:
    try:
        cur = _ARMING_INFLIGHT.get(es)
        if cur is None:
            cur = set()
            _ARMING_INFLIGHT[es] = cur
        return cur
    except TypeError:  # an object that cannot be weak-referenced
        cur = getattr(es, "_tra_arming_inflight", None)
        if cur is None:
            cur = set()
            with contextlib.suppress(Exception):
                setattr(es, "_tra_arming_inflight", cur)
        return cur


async def _persist_live_override(
    state: Any, strategy_id: str, entry: dict[str, Any] | None
) -> bool:
    """Serialised write of the `_live` arming record (see V15 above)."""
    es = getattr(state, "engine_state_repo", None)
    if es is None:
        return True
    async with _overrides_lock(es):
        return await _persist_live_override_unlocked(state, strategy_id, entry)


async def _persist_live_override_unlocked(
    state: Any, strategy_id: str, entry: dict[str, Any] | None
) -> bool:
    """Write the `_live` arming record. Returns True only when the write
    actually landed. The caller holds `_overrides_lock`.

    P.91 Batch 7 review — this used to swallow every exception and return
    None, and `guarded_disable` / `record_live_safety_disable` returned True
    regardless. A stand-down whose persist FAILED therefore reported success
    while the stored record still said `enabled: True` — so the next boot
    replayed it and re-armed real money. That is the exact Batch-4 R1
    failure mode arriving through a swallowed write, so the write's verdict
    is now surfaced to the caller.
    """
    es = getattr(state, "engine_state_repo", None)
    if es is None:
        # No store wired (tests / DEMO): nothing to persist, nothing lost.
        return True
    try:
        cur = await es.get(LIVE_OVERRIDES_KEY)
        d = dict(cur) if isinstance(cur, dict) else {}
        if entry is None:
            d.pop(strategy_id, None)
        else:
            d[strategy_id] = entry
        await es.set(LIVE_OVERRIDES_KEY, d)
        return True
    except Exception as e:  # noqa: BLE001
        log.warning(
            "live_enable.override_persist_err",
            strategy_id=strategy_id,
            err=str(e),
        )
        return False


async def _warn_unpersisted_standdown(
    state: Any, strategy_id: str, *, reason: str, user: str
) -> None:
    """The in-memory disable held but the record did NOT. Containment is
    real for THIS process; the next boot could re-arm. Say so loudly."""
    log.error(
        "live_enable.standdown_not_persisted",
        strategy_id=strategy_id,
        reason=reason,
    )
    await _audit(
        state,
        "LIVE_STANDDOWN_NOT_PERSISTED",
        {
            "strategy_id": strategy_id,
            "reason": reason,
            "note": (
                "the strategy is disabled in this process but the arming "
                "record could NOT be written — a restart may re-arm it; "
                "disable it again from the readiness panel"
            ),
        },
        user=user,
    )


async def _persist_ramp(state: Any) -> None:
    ramp = getattr(state, "live_ramp", None)
    es = getattr(state, "engine_state_repo", None)
    if ramp is None or es is None:
        return
    with contextlib.suppress(Exception):
        await es.set("live_ramp_state", ramp.dump())


async def _audit(state: Any, action: str, payload: dict[str, Any], *, user: str) -> None:
    al = getattr(state, "audit_logger", None)
    if al is None:
        return
    with contextlib.suppress(Exception):
        await al.record(action=action, user=user, payload=payload)


async def guarded_enable(
    state: Any,
    strategy_id: str,
    *,
    confirm: bool = False,
    override: bool = False,
    typed: str | None = None,
    user: str = "operator",
    now: datetime | None = None,
    reason_note: str | None = None,
) -> EnableOutcome:
    """Arm `strategy_id` for real money — see the module docstring for the
    exact gate order. Never raises for a gate refusal; the caller maps
    `status` to HTTP codes."""
    now = now or datetime.now(UTC)
    if _mode(state) != "LIVE":
        return EnableOutcome(ok=False, status="refused", reasons=[REASON_NOT_LIVE])
    verdict = await live_verdict(state, strategy_id, now=now)
    if not verdict.registered:
        return EnableOutcome(ok=False, status="refused", reasons=[REASON_UNKNOWN_STRATEGY], verdict=verdict)
    if verdict.structural_blockers:
        return EnableOutcome(ok=False, status="refused", reasons=list(verdict.structural_blockers), verdict=verdict)
    if not verdict.alert.get("ok"):
        return EnableOutcome(
            ok=False, status="refused",
            reasons=[str(verdict.alert.get("reason") or REASON_ALERT_UNVERIFIED)],
            verdict=verdict,
        )

    override_used = False
    if verdict.gate_allowed:
        if not confirm:
            return EnableOutcome(ok=False, status="needs_confirm", reasons=[REASON_NEEDS_CONFIRM], verdict=verdict)
    else:
        if not override:
            return EnableOutcome(
                ok=False, status="needs_override",
                reasons=[REASON_NEEDS_OVERRIDE, *verdict.gate.get("reasons", [])],
                verdict=verdict,
            )
        if (typed or "").strip() != strategy_id:
            return EnableOutcome(
                ok=False, status="needs_override",
                reasons=[REASON_TYPED_MISMATCH, *verdict.gate.get("reasons", [])],
                verdict=verdict,
            )
        override_used = True
        # CRITICAL — the operator is arming real money past a failing
        # paper-consistency gate. Red on the health badge + alert fan-out.
        await _audit(
            state,
            "LIVE_PROMOTION_OVERRIDE",
            {
                "strategy_id": strategy_id,
                "reasons": list(verdict.gate.get("reasons", [])),
                "paper_trades": verdict.gate.get("paper_trades"),
                "paper_days": verdict.gate.get("paper_days"),
                "realized_sharpe": verdict.gate.get("realized_sharpe"),
                "backtest_sharpe": verdict.gate.get("backtest_sharpe"),
                "note": reason_note,
            },
            user=user,
        )

    orch = getattr(state, "orchestrator", None)
    _es = getattr(state, "engine_state_repo", None)
    inflight = _arming_inflight(_es) if _es is not None else set()
    inflight.add(strategy_id)
    try:
        ok = bool(orch is not None and orch.enable(strategy_id))
        if not ok:
            return EnableOutcome(ok=False, status="error", reasons=["orchestrator_enable_failed"], verdict=verdict)

        ramp = getattr(state, "live_ramp", None)
        if ramp is not None:
            with contextlib.suppress(Exception):
                st = ramp.states.get(strategy_id) if hasattr(ramp, "states") else None
                if st is None or getattr(st, "started_at", None) is None:
                    ramp.start(strategy_id)
                elif getattr(st, "paused_at", None) is not None:
                    ramp.resume(strategy_id)
            await _persist_ramp(state)

        persisted = await _persist_live_override(
            state,
            strategy_id,
            {
                "enabled": True,
                "override": override_used,
                "reasons": list(verdict.gate.get("reasons", [])),
                "at": now.isoformat(),
                # P.100 B4 — an override expires; a plain (gate-allowed) arming
                # does not, because the gate itself is re-run on every replay.
                "expires_at": (
                    (now + timedelta(days=OVERRIDE_MAX_AGE_DAYS)).isoformat()
                    if override_used
                    else None
                ),
                "user": user,
            },
        )
    finally:
        inflight.discard(strategy_id)
    await _audit(
        state,
        "STRATEGY_ENABLED_LIVE",
        {
            "strategy_id": strategy_id,
            "override": override_used,
            "gate_allowed": verdict.gate_allowed,
            "reasons": list(verdict.gate.get("reasons", [])),
            "ramp_week1_pct": verdict.ramp.get("week1_pct"),
            "persisted": persisted,
        },
        user=user,
    )
    if not persisted:
        # The strategy IS armed in this process — saying the enable "failed"
        # would be its own lie. Say exactly what happened instead.
        log.error(
            "live_enable.arming_not_persisted", strategy_id=strategy_id
        )
        await _audit(
            state,
            "LIVE_ARMING_NOT_PERSISTED",
            {
                "strategy_id": strategy_id,
                "note": (
                    "the strategy is armed in this process but the arming "
                    "record could NOT be written — it will be DISABLED again "
                    "after a restart; re-arm it from the readiness panel"
                ),
            },
            user=user,
        )
    log.warning(
        "live_enable.enabled",
        strategy_id=strategy_id, override=override_used, user=user,
    )
    verdict.enabled = True
    return EnableOutcome(
        ok=True,
        status="enabled",
        verdict=verdict,
        override_used=override_used,
        persisted=persisted,
    )


@dataclass
class DisableOutcome:
    """Why a LIVE disable did or did not fully succeed.

    P.91 Batch 7 second-pass review — `guarded_disable` returned a bare
    bool, and after this batch made a failed PERSIST return False the
    endpoint mapped that to HTTP 404 "strategy {id} not found". Two untrue
    statements at once on the real-money arming surface: the strategy exists,
    and it WAS disabled in this process — the operator just lost the record.
    Truthy on `ok` so existing `if not ok:` callers are unchanged.
    """

    ok: bool               # the in-memory disable happened
    persisted: bool = True # ... and the arming record was written
    unknown: bool = False  # the strategy id is not registered

    def __bool__(self) -> bool:
        return self.ok


async def guarded_disable(
    state: Any,
    strategy_id: str,
    *,
    reason: str = "manual",
    user: str = "operator",
    now: datetime | None = None,
) -> DisableOutcome:
    """LIVE disable: orchestrator.disable + ramp.pause + persist the `_live`
    override entry as disabled. Returns False when the strategy is unknown."""
    now = now or datetime.now(UTC)
    orch = getattr(state, "orchestrator", None)
    # P.91 Batch 4 review R1 — this path persists the stand-down itself (with
    # the honest operator attribution below), so suppress the automatic sink
    # for the duration; otherwise both write and an OPERATOR disable can end
    # up labelled `disabled_by: "auto"` in the audit trail.
    _sink = getattr(orch, "on_disable", None) if orch is not None else None
    try:
        if _sink is not None:
            orch.on_disable = None
        ok = bool(orch is not None and orch.disable(strategy_id, reason=reason))
    finally:
        if _sink is not None:
            orch.on_disable = _sink
    if not ok:
        return DisableOutcome(ok=False, unknown=True)
    ramp = getattr(state, "live_ramp", None)
    if ramp is not None:
        with contextlib.suppress(Exception):
            ramp.pause(strategy_id)
        await _persist_ramp(state)
    persisted = await _persist_live_override(
        state, strategy_id,
        {"enabled": False, "override": False, "reasons": [], "at": now.isoformat(), "user": user,
         "disable_reason": reason},
    )
    await _audit(
        state, "STRATEGY_DISABLED_LIVE",
        {"strategy_id": strategy_id, "reason": reason, "persisted": persisted},
        user=user,
    )
    if not persisted:
        await _warn_unpersisted_standdown(
            state, strategy_id, reason=reason, user=user
        )
        # ok=True: the strategy IS disabled right now. Only the record is
        # missing, and that is what the caller must tell the operator.
        return DisableOutcome(ok=True, persisted=False)
    return DisableOutcome(ok=True, persisted=True)


async def record_live_safety_disable(
    state: Any,
    strategy_id: str,
    *,
    reason: str,
    user: str = "system",
    now: datetime | None = None,
) -> bool:
    """P.91 Batch 4 review R1 — PERSIST an automated LIVE stand-down.

    `orchestrator.disable()` mutates in-memory slot state only, and LIVE
    re-registers every strategy DISABLED at boot, so a Tier-3 lifecycle
    auto-disable / LLM-cost-governor cut / emit-storm containment / approved
    self-refine disable left the operator's persisted arming record saying
    `enabled: True` -> the next boot or ~2h keep-alive relaunch replayed it
    and re-armed real money with no operator action.

    This flips that record to `enabled: False` (keeping the ORIGINAL arming
    metadata for the audit trail) and pauses the ramp, so the stand-down
    survives the restart. Bookkeeping and structural reasons are ignored —
    see `is_safety_disable_reason`. Never raises."""
    if not is_safety_disable_reason(reason):
        return False
    now = now or datetime.now(UTC)
    es = getattr(state, "engine_state_repo", None)
    if es is None:
        return False
    # P.100 verification V15 — read and write under ONE lock hold, so the
    # entry written back cannot be a stale copy of a record another writer
    # changed in between.
    async with _overrides_lock(es):
        try:
            cur = await es.get(LIVE_OVERRIDES_KEY)
        except Exception as e:  # noqa: BLE001
            log.warning("live_enable.safety_disable_read_err", strategy_id=strategy_id, err=str(e))
            return False
        if not isinstance(cur, dict):
            return False
        entry = cur.get(strategy_id)
        # Nothing armed for this strategy -> nothing to stand down.
        if not isinstance(entry, dict) or not entry.get("enabled"):
            return False
        ramp = getattr(state, "live_ramp", None)
        if ramp is not None:
            with contextlib.suppress(Exception):
                ramp.pause(strategy_id)
            await _persist_ramp(state)
        persisted = await _persist_live_override_unlocked(
            state,
            strategy_id,
            {
                **entry,
                "enabled": False,
                "disabled_by": "auto",
                "disable_reason": str(reason),
                "disabled_at": now.isoformat(),
                "armed_at": entry.get("at"),
            },
        )
    if not persisted:
        await _warn_unpersisted_standdown(
            state, strategy_id, reason=str(reason), user=user
        )
        return False
    await _audit(
        state,
        "STRATEGY_DISABLED_LIVE",
        {
            "strategy_id": strategy_id,
            "reason": reason,
            "disabled_by": "auto",
            "note": "automated LIVE stand-down persisted — the boot replay will NOT re-arm it",
        },
        user=user,
    )
    log.warning(
        "live_enable.safety_disable_persisted",
        strategy_id=strategy_id,
        reason=reason,
    )
    return True


def make_live_disable_sink(state: Any):
    """P.91 Batch 4 review R1 — the sync callable wired to
    `orchestrator.on_disable` in LIVE. `disable()` is synchronous and is
    called from sync contexts (the emit-storm watchdog callback), so the
    persist is scheduled on the running loop; containment (the in-memory
    disable) is never delayed by the write."""
    import asyncio

    def _sink(strategy_id: str, reason: str) -> None:
        if not is_safety_disable_reason(reason):
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return  # no loop (tests / shutdown) — nothing to schedule
        task = loop.create_task(
            record_live_safety_disable(state, strategy_id, reason=reason)
        )

        def _done(t: Any) -> None:
            if t.cancelled():
                return
            exc = t.exception()
            if exc is not None:
                log.warning(
                    "live_enable.safety_disable_task_err",
                    strategy_id=strategy_id,
                    reason=reason,
                    err=str(exc),
                )

        task.add_done_callback(_done)

    return _sink


async def replay_live_overrides(
    state: Any,
    *,
    now: datetime | None = None,
    orchestrator: Any = None,
) -> dict[str, str]:
    """Boot replay for LIVE — reads ONLY `strategy_enabled_overrides_live`
    (a fresh LIVE never inherits PAPER/DEMO enables). For every entry marked
    enabled: re-run the gate with REAL inputs; enable when the gate allows
    OR the entry carries an operator `override` marker (that decision was
    audited CRITICAL when it was made); otherwise leave the strategy
    DISABLED and audit LIVE_ENABLE_REPLAY_REFUSED. Returns {sid: outcome}."""
    now = now or datetime.now(UTC)
    out: dict[str, str] = {}
    es = getattr(state, "engine_state_repo", None)
    orch = orchestrator if orchestrator is not None else getattr(state, "orchestrator", None)
    if es is None or orch is None:
        return out
    try:
        ov = await es.get(LIVE_OVERRIDES_KEY)
    except Exception:  # noqa: BLE001
        return out
    if not isinstance(ov, dict):
        return out
    for sid, entry in ov.items():
        sid = str(sid)
        slot = orch.slots.get(sid)
        if slot is None:
            out[sid] = "unknown"
            continue
        want = bool(entry.get("enabled")) if isinstance(entry, dict) else bool(entry)
        if not want:
            if slot.enabled:
                orch.disable(sid, reason="restored_operator_override")
            out[sid] = "disabled"
            continue
        try:
            verdict = await live_verdict(state, sid, now=now, orchestrator=orch)
        except Exception as e:  # noqa: BLE001 — fail CLOSED
            log.warning("live_enable.replay_verdict_err", strategy_id=sid, err=str(e))
            out[sid] = "refused"
            await _audit(state, "LIVE_ENABLE_REPLAY_REFUSED",
                         {"strategy_id": sid, "reasons": [f"verdict_error({type(e).__name__})"]},
                         user="system")
            continue
        blockers = list(verdict.structural_blockers)
        # P.91 Batch 4 review R2 — the replay is an ARMING path, so it must
        # honour the same alert-channel gate `guarded_enable` enforces
        # (plan decision B: verified within ALERT_MAX_AGE_DAYS and still
        # configured). Without this a boot / mode switch / ~2h keep-alive
        # relaunch re-armed real money with nobody reachable on a CRITICAL
        # — the stamp goes stale on its own (nothing re-stamps it) and a
        # Slack webhook change clears it outright.
        if not verdict.alert.get("ok"):
            blockers.append(str(verdict.alert.get("reason") or REASON_ALERT_UNVERIFIED))
        override_marker = bool(isinstance(entry, dict) and entry.get("override"))
        # P.100 B4 — an EXPIRED override no longer re-arms anything. The
        # gate verdict still can (it is re-computed above), so a strategy
        # that has since earned its promotion is unaffected.
        #
        # P.100 review C07 — the expiry is therefore NOT a blocker. As a
        # blocker it refused the strategy even when the gate fully passed,
        # contradicting the line above; it only drops the override marker
        # and is named in the refusal reasons when the gate also refuses.
        override_expired = False
        if override_marker and not override_is_valid(entry, now=now):
            override_marker = False
            override_expired = True
            log.warning(
                "live_enable.override_expired",
                strategy_id=sid,
                at=(entry.get("at") if isinstance(entry, dict) else None),
            )
        if not blockers and (verdict.gate_allowed or override_marker):
            enabled_ok = True
            if not slot.enabled:
                # Review C6 — a sticky structural reason makes enable()
                # return False; treat that as a refusal, never report
                # "enabled" for a slot that is still off.
                enabled_ok = bool(orch.enable(sid))
            if enabled_ok:
                # P.100 verification V17 — the expiry enforcer PAUSES the
                # ramp but keeps the arming record, and this replay re-armed
                # without resuming it, so a strategy that later earned the
                # gate stayed frozen at its old ramp week forever. Mirror
                # guarded_enable: start a missing ramp, resume a paused one.
                # (An operator or safety disable writes enabled: False, so
                # such a strategy never reaches this branch.)
                ramp = getattr(state, "live_ramp", None)
                if ramp is not None:
                    changed = False
                    with contextlib.suppress(Exception):
                        st = ramp.states.get(sid) if hasattr(ramp, "states") else None
                        if st is None or getattr(st, "started_at", None) is None:
                            ramp.start(sid)
                            changed = True
                        elif getattr(st, "paused_at", None) is not None:
                            ramp.resume(sid)
                            changed = True
                    if changed:
                        await _persist_ramp(state)
                out[sid] = "enabled" if verdict.gate_allowed else "enabled_via_override"
                log.info("live_enable.replay_enabled", strategy_id=sid,
                         via="gate" if verdict.gate_allowed else "override_marker")
                if not verdict.gate_allowed:
                    # P.100 B4 — a boot that re-arms REAL-MONEY trading on a
                    # gate the evidence still refuses is an event in its own
                    # right. Before this it was a `log.info`, so the only
                    # record was the original CRITICAL row, long outside the
                    # 1-hour badge window.
                    await _audit(
                        state,
                        "LIVE_PROMOTION_OVERRIDE_REPLAYED",
                        {
                            "strategy_id": sid,
                            "override_at": (
                                entry.get("at") if isinstance(entry, dict) else None
                            ),
                            "expires_at": (
                                entry.get("expires_at")
                                if isinstance(entry, dict)
                                else None
                            ),
                            "reasons": list(verdict.gate.get("reasons", [])),
                            "note": (
                                "a persisted typed override re-armed this "
                                "strategy for real-money trading; the "
                                "promotion gate still refuses it"
                            ),
                        },
                        user="system",
                    )
                continue
            blockers = [str(orch.disabled_reason_for(sid) or "orchestrator_enable_refused")] \
                if callable(getattr(orch, "disabled_reason_for", None)) \
                else ["orchestrator_enable_refused"]
        # Refuse: leave disabled, say why.
        if slot.enabled:
            orch.disable(sid, reason="live_replay_refused")
        reasons = blockers or (
            (["promotion_override_expired"] if override_expired else [])
            + list(verdict.gate.get("reasons", []))
        )
        out[sid] = "refused"
        await _audit(
            state, "LIVE_ENABLE_REPLAY_REFUSED",
            {"strategy_id": sid, "reasons": reasons,
             "note": "persisted LIVE enable no longer passes the paper-consistency gate — left OFF"},
            user="system",
        )
        log.warning("live_enable.replay_refused", strategy_id=sid, reasons=reasons)
    return out


REASON_OVERRIDE_EXPIRED = "promotion_override_expired"
REASON_ARMING_RECORD_MISSING = "live_arming_record_missing"


async def _stand_down_unrecorded_armings(
    state: Any,
    ov: dict[str, Any],
    orch: Any,
    *,
    now: datetime,
    out: dict[str, str],
) -> None:
    """P.100 verification V15 — a scored strategy ARMED in this LIVE process
    with no `enabled: True` record is invisible to the expiry check (a lost
    write, or a persist that failed). Re-run its gate: an allowed gate keeps
    it armed and re-writes the record; a refusing gate — or an uncomputable
    verdict — stands it down and audits CRITICAL. Never raises.

    P.101 review M1 — `ov` is a snapshot taken before the gate awaits. A
    stand-down that lands during that await (operator disable, Tier-3 cut,
    cost governor) used to be overwritten by `enabled: True`, so the next
    boot re-armed real money; and an arming still being written was stood
    down with a false "record missing". The decision is now re-checked under
    the arming-record lock against the slot and the record as they are NOW."""
    try:
        from app.modules.strategies.base import is_scored_strategy
    except Exception:  # noqa: BLE001
        return
    es = getattr(state, "engine_state_repo", None)
    inflight = _arming_inflight(es) if es is not None else set()
    for sid, slot in list(getattr(orch, "slots", {}).items()):
        sid = str(sid)
        if not getattr(slot, "enabled", False) or not is_scored_strategy(sid):
            continue
        if sid in inflight:
            continue
        entry = ov.get(sid)
        if isinstance(entry, dict) and entry.get("enabled"):
            continue
        try:
            verdict = await live_verdict(state, sid, now=now, orchestrator=orch)
            allowed = bool(verdict.gate_allowed)
            reasons = list(verdict.gate.get("reasons", []))
        except Exception as e:  # noqa: BLE001 — fail CLOSED
            allowed = False
            reasons = [f"verdict_error({type(e).__name__})"]
        lock = _overrides_lock(es) if es is not None else contextlib.nullcontext()
        async with lock:
            if es is not None:
                try:
                    fresh = await es.get(LIVE_OVERRIDES_KEY)
                except Exception as e:  # noqa: BLE001
                    log.warning("live_enable.unrecorded_reread_err", strategy_id=sid, err=str(e))
                    out[sid] = "skipped_record_unreadable"
                    continue
                fresh_entry = fresh.get(sid) if isinstance(fresh, dict) else None
                if (isinstance(fresh_entry, dict) and fresh_entry.get("enabled")) or fresh_entry != entry:
                    # The record now arms it, or was rewritten while the gate
                    # was being computed; that record is the newer truth. (An
                    # UNCHANGED disabled record is exactly the "armed with no
                    # arming record" case and falls through.)
                    out[sid] = "skipped_changed_during_check"
                    continue
            # Checked AFTER the last await: from here to the disable/write
            # nothing yields, so a disable or a re-arm that started during the
            # read is seen, and one that starts later runs after this pass.
            live_slot = getattr(orch, "slots", {}).get(sid)
            if live_slot is None or not getattr(live_slot, "enabled", False) or sid in inflight:
                out[sid] = "skipped_changed_during_check"
                continue
            if allowed:
                rewritten = await _persist_live_override_unlocked(
                    state,
                    sid,
                    {"enabled": True, "override": False, "reasons": reasons,
                     "at": now.isoformat(), "expires_at": None,
                     "note": "record re-written: armed in process, gate allows"},
                )
                out[sid] = "kept_record_rewritten" if rewritten else "kept_record_unwritten"
                continue
            with contextlib.suppress(Exception):
                orch.disable(sid, reason=REASON_ARMING_RECORD_MISSING)
        ramp = getattr(state, "live_ramp", None)
        if ramp is not None:
            with contextlib.suppress(Exception):
                ramp.pause(sid)
            await _persist_ramp(state)
        out[sid] = "stood_down_unrecorded"
        await _audit(
            state,
            "LIVE_ARMING_RECORD_MISSING",
            {
                "strategy_id": sid,
                "reasons": reasons,
                "note": (
                    "this strategy was armed for real money in the running "
                    "process with no arming record on file, and the promotion "
                    "gate refuses it — it was stood down; re-arm it from the "
                    "readiness panel if intended"
                ),
            },
            user="system",
        )
        log.warning("live_enable.unrecorded_arming_stood_down", strategy_id=sid, reasons=reasons)


async def enforce_live_override_expiry(
    state: Any,
    *,
    now: datetime | None = None,
    orchestrator: Any = None,
) -> dict[str, str]:
    """P.100 review C06 — enforce the 7-day override expiry IN PROCESS.

    `override_is_valid` was only consulted by the boot replay, so a backend
    that stayed up kept a strategy armed on an override the audit row said
    had expired. This runs periodically in LIVE: every strategy that is
    ARMED in this process on an override whose stamp has lapsed has its
    promotion gate re-run. A passing gate leaves it armed (it earned the
    promotion, the same answer the boot replay gives); a refusing gate — or
    a verdict that cannot be computed — stands it down and audits CRITICAL
    `LIVE_PROMOTION_OVERRIDE_EXPIRED`. Returns {sid: outcome}. Never raises.
    """
    out: dict[str, str] = {}
    settings = getattr(state, "settings", None)
    if str(getattr(settings, "mode", "") or "").upper() != "LIVE":
        # P.101 review 20 (LOOPS19-8) — outside LIVE nothing is read or
        # enforced, so a read failure left by an earlier LIVE cycle no
        # longer describes this loop. The loop copied it into its heartbeat
        # every cycle: an 'erroring' safety loop (amber) in PAPER / DEMO for
        # as long as the app stayed out of LIVE.
        if getattr(state, "override_expiry_last_error", None) is not None:
            with contextlib.suppress(Exception):
                state.override_expiry_last_error = None
        return out
    now = now or datetime.now(UTC)
    es = getattr(state, "engine_state_repo", None)
    orch = orchestrator if orchestrator is not None else getattr(state, "orchestrator", None)
    if es is None or orch is None:
        return out
    try:
        ov = await es.get(LIVE_OVERRIDES_KEY)
    except Exception as e:  # noqa: BLE001
        log.warning("live_enable.expiry_read_err", err=str(e))
        # P.101 review 19 — the loop's heartbeat reports this; before, an
        # unreadable record skipped enforcement every cycle behind a green
        # heartbeat while an expired override stayed armed.
        with contextlib.suppress(Exception):
            state.override_expiry_last_error = (
                f"overrides record unreadable: {type(e).__name__}"
            )
        return out
    with contextlib.suppress(Exception):
        state.override_expiry_last_error = None
    if not isinstance(ov, dict):
        ov = {}
    await _stand_down_unrecorded_armings(state, ov, orch, now=now, out=out)
    for sid, entry in ov.items():
        sid = str(sid)
        if not isinstance(entry, dict) or not entry.get("enabled") or not entry.get("override"):
            continue
        if override_is_valid(entry, now=now):
            continue
        slot = getattr(orch, "slots", {}).get(sid)
        if slot is None or not getattr(slot, "enabled", False):
            continue  # nothing armed in this process
        reasons: list[str] = []
        try:
            verdict = await live_verdict(state, sid, now=now, orchestrator=orch)
            if verdict.gate_allowed:
                out[sid] = "kept_gate_allows"
                continue
            reasons = list(verdict.gate.get("reasons", []))
        except Exception as e:  # noqa: BLE001 — fail CLOSED
            log.warning("live_enable.expiry_verdict_err", strategy_id=sid, err=str(e))
            reasons = [f"verdict_error({type(e).__name__})"]
        try:
            orch.disable(sid, reason=REASON_OVERRIDE_EXPIRED)
        except Exception as e:  # noqa: BLE001
            log.warning("live_enable.expiry_disable_err", strategy_id=sid, err=str(e))
        ramp = getattr(state, "live_ramp", None)
        if ramp is not None:
            with contextlib.suppress(Exception):
                ramp.pause(sid)
            await _persist_ramp(state)
        out[sid] = "stood_down"
        await _audit(
            state,
            "LIVE_PROMOTION_OVERRIDE_EXPIRED",
            {
                "strategy_id": sid,
                "override_at": entry.get("at"),
                "expires_at": entry.get("expires_at"),
                "reasons": reasons,
                "note": (
                    "the typed promotion override expired and the gate still "
                    "refuses this strategy — it was stood down in the running "
                    "process; re-arm it from the readiness panel if intended"
                ),
            },
            user="system",
        )
        log.warning(
            "live_enable.override_expired_stood_down",
            strategy_id=sid,
            reasons=reasons,
        )
    return out
