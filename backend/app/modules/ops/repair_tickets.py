"""P.92 Part C — self-repair tickets: the GUARDED "reads its own autopsy".

When the incident ledger shows the SAME fingerprint recurring (count >= N
within the trailing M days), draft ONE deterministic repair ticket for it:
which module the action implicates, the occurrence timeline, the payload's
own reason fields, and a suggested next step. That is the honest version of
the article's "rewrites its own code until the test turns green" — the
diagnosis is automatic, the FIX never is:

  * tickets are drafted, never applied;
  * the optional LLM patch draft is OPERATOR-TRIGGERED via its endpoint
    (503 without an Anthropic key — the deterministic ticket must be fully
    useful keyless, and it is);
  * application stays the existing human-approved support-agent flow;
  * tickets deliberately do NOT ride the pending_review queue — its
    proposal_kind CHECK guards real-money proposals and is not widened.

Storage: engine_state KV `repair_tickets` (fingerprint -> ticket). Tickets
are bounded by distinct fingerprints, so a table is overkill; the KV also
gives per-fingerprint dedupe for free.
"""
from __future__ import annotations

import asyncio
import os
from datetime import UTC, datetime
from typing import Any

import structlog

log = structlog.get_logger("ops.repair")

TICKETS_KEY = "repair_tickets"

# P.92 diff review (confirmed 2/2) — every mutation of the tickets dict is
# a whole-dict read-modify-write on the engine_state KV, and the generator
# holds awaited audit writes between its read and its write. Without a
# lock, an operator dismissing a ticket mid-generation was silently
# reverted to OPEN by the generator's stale write-back (last-writer-wins).
# One process, one event loop → one lock serializes every writer.
_TICKETS_LOCK = asyncio.Lock()


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, "") or default)
    except (TypeError, ValueError):
        return default


def min_count() -> int:
    return max(2, _env_int("TRA_REPAIR_TICKET_MIN_COUNT", 3))


def window_days() -> int:
    return max(1, _env_int("TRA_REPAIR_TICKET_WINDOW_DAYS", 14))


# Audit-action prefix -> the module it implicates. Deterministic; extended
# as new critical actions appear. WIRING_GAP* is special-cased: the gap's
# own key/label already names the exact seam.
_MODULE_MAP: tuple[tuple[str, str], ...] = (
    ("WIRING_GAP", "app wiring (the gap's own key names the seam)"),
    ("RECONCILER", "backend/app/modules/executor/reconciler.py"),
    ("RECONCILED", "backend/app/modules/executor/reconciler.py"),
    ("LIVE_BROKER", "backend/app/modules/strategies/orchestrator.py (account cache)"),
    ("LIVE_ACCOUNT", "broker account state (not app code — check Alpaca)"),
    ("LIVE_VENUE", "backend/app/modules/executor/paper.py (venue assertion)"),
    ("PAPER_VENUE", "backend/app/modules/executor/paper.py (venue assertion)"),
    ("LIVE_PDT", "backend/app/modules/executor/paper.py (PDT headroom)"),
    ("LIVE_STANDDOWN", "backend/app/modules/strategies/live_enable.py"),
    ("LIVE_ARMING", "backend/app/modules/strategies/live_enable.py"),
    ("DAILY_LOSS", "backend/app/modules/risk/daily_loss_breaker.py"),
    ("DRAWDOWN", "backend/app/modules/risk/drawdown_throttle.py"),
    ("KILL", "backend/app/modules/executor/kill_switch.py"),
    ("TRADE_CLOSE", "backend/app/modules/executor/paper.py (close path)"),
    ("REPORT", "backend/app/modules/reports/"),
    ("DATA_FEED", "backend/app/modules/market_data/"),
    ("STRATEGY_EMIT_STORM", "backend/app/modules/strategies/emit_watchdog.py"),
)


def module_for(action: str, payload: dict | None = None) -> str:
    a = str(action or "").upper()
    if a.startswith("WIRING_GAP"):
        key = (payload or {}).get("key")
        base = _MODULE_MAP[0][1]
        return f"{base}: {key}" if key else base
    for prefix, module in _MODULE_MAP:
        if a.startswith(prefix):
            return module
    return "unmapped — start from the audit trail for this action"


def build_diagnosis(incident: Any) -> str:
    """Deterministic, fully-keyless diagnosis text from the incident row."""
    action = getattr(incident, "action", "?")
    count = getattr(incident, "count", 0)
    first = getattr(incident, "first_seen", None)
    last = getattr(incident, "last_seen", None)
    payload = getattr(incident, "last_payload_json", None) or {}
    span = ""
    if first is not None and last is not None:
        days = max(0, (last - first).days)
        span = f" across {days} day(s)"
    reason_bits = [
        f"{k}={payload[k]}"
        for k in ("reason", "detail", "note", "error", "tier", "key")
        if payload.get(k)
    ]
    reasons = ("; last payload: " + ", ".join(reason_bits)) if reason_bits else ""
    return (
        f"{action} recurred {count}x{span} "
        f"(first {getattr(first, 'isoformat', lambda: '?')()}, "
        f"last {getattr(last, 'isoformat', lambda: '?')()}). "
        f"Implicated: {module_for(action, payload)}{reasons}."
    )


def _suggested_next_step(action: str) -> str:
    a = str(action or "").upper()
    if a.startswith("WIRING_GAP"):
        return (
            "A declared handoff is broken — read the gap's key/label, then "
            "fix the wiring at boot AND in both soft_restart branches."
        )
    if a.startswith(("LIVE_ACCOUNT", "LIVE_BROKER")):
        return (
            "Likely environmental (broker/DNS/account state). Check the "
            "network + Alpaca status before changing code."
        )
    return (
        "Read the audit trail for this fingerprint, reproduce in a unit "
        "test, then fix via the support agent (human-approved patch)."
    )


async def generate_repair_tickets(state: Any) -> int:
    """Scan open recurring incidents; draft missing tickets. Returns the
    number of NEW tickets. Best-effort — never raises into its caller."""
    try:
        repo = getattr(state, "incident_repo", None)
        es = getattr(state, "engine_state_repo", None)
        if repo is None or es is None:
            return 0
        recurring = await repo.open_recurring(
            min_count=min_count(), window_days=window_days()
        )
        if not recurring:
            return 0
        async with _TICKETS_LOCK:
            return await _generate_locked(state, es, recurring)
    except Exception:  # noqa: BLE001 — the ops loop must survive us
        log.exception("repair.generate_err")
        return 0


async def _generate_locked(state: Any, es: Any, recurring: list) -> int:
    try:
        cur = await es.get(TICKETS_KEY)
        tickets: dict[str, dict] = dict(cur) if isinstance(cur, dict) else {}
        created = 0
        for inc in recurring:
            fp = getattr(inc, "fingerprint", None)
            if not fp or fp in tickets:
                continue  # one ticket per fingerprint, ever, until dismissed+pruned
            action = getattr(inc, "action", "?")
            tickets[fp] = {
                "fingerprint": fp,
                "action": action,
                "module": module_for(
                    action, getattr(inc, "last_payload_json", None)
                ),
                "count": getattr(inc, "count", 0),
                "first_seen": getattr(
                    getattr(inc, "first_seen", None), "isoformat", lambda: None
                )(),
                "last_seen": getattr(
                    getattr(inc, "last_seen", None), "isoformat", lambda: None
                )(),
                "diagnosis": build_diagnosis(inc),
                "suggested_next_step": _suggested_next_step(action),
                "created_at": datetime.now(UTC).isoformat(),
                "status": "OPEN",
                "llm_draft": None,
            }
            created += 1
            al = getattr(state, "audit_logger", None)
            if al is not None:
                try:
                    await al.record(
                        action="REPAIR_TICKET_DRAFTED",
                        user="system",
                        payload={
                            "fingerprint": fp,
                            "action": action,
                            "count": tickets[fp]["count"],
                            "module": tickets[fp]["module"],
                        },
                    )
                except Exception as e:  # noqa: BLE001
                    log.warning("repair.audit_err", err=str(e))
        if created:
            await es.set(TICKETS_KEY, tickets)
            log.warning("repair.tickets_drafted", n=created)
        return created
    except Exception:  # noqa: BLE001 — the ops loop must survive us
        log.exception("repair.generate_err")
        return 0


async def list_tickets(state: Any) -> list[dict]:
    es = getattr(state, "engine_state_repo", None)
    if es is None:
        return []
    try:
        cur = await es.get(TICKETS_KEY)
    except Exception:  # noqa: BLE001
        return []
    if not isinstance(cur, dict):
        return []
    return sorted(
        (dict(v) for v in cur.values() if isinstance(v, dict)),
        key=lambda t: str(t.get("created_at") or ""),
        reverse=True,
    )


async def dismiss_ticket(
    state: Any, fingerprint: str, *, note: str | None = None
) -> bool:
    es = getattr(state, "engine_state_repo", None)
    if es is None:
        return False
    async with _TICKETS_LOCK:
        return await _dismiss_locked(state, es, fingerprint, note)


async def _dismiss_locked(
    state: Any, es: Any, fingerprint: str, note: str | None
) -> bool:
    cur = await es.get(TICKETS_KEY)
    tickets = dict(cur) if isinstance(cur, dict) else {}
    t = tickets.get(fingerprint)
    if not isinstance(t, dict):
        return False
    t["status"] = "DISMISSED"
    t["dismissed_at"] = datetime.now(UTC).isoformat()
    if note:
        t["dismiss_note"] = note
    tickets[fingerprint] = t
    await es.set(TICKETS_KEY, tickets)
    return True
