"""P.51 — Bot thought-process API.

Serves the in-memory ThoughtTrace to the dashboard's BOT THINKING
surface: one "current thought" line per strategy (latest per-tick
summary, primary-engine preferred) plus a newest-first stream of full
per-symbol gate detail.

Read-only, in-memory, no DB. The durable record of decisions remains
the hash-chained audit log (/api/audit/recent).
"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, HTTPException, Request

from app.modules.strategies.thought_trace import VALID_KINDS

router = APIRouter(prefix="/api/thoughts", tags=["thoughts"])

_VALID_ENGINES = ("primary", "baseline")


def _trace(request: Request):
    tr = getattr(request.app.state, "thought_trace", None)
    if tr is not None:
        return tr
    # Fall back to the module singleton (e.g. tests that build the app
    # without the full lifespan).
    try:
        from app.modules.strategies.thought_trace import get_thought_trace

        return get_thought_trace()
    except Exception:
        return None


def _stale_s(now: datetime, ts_iso: str) -> float | None:
    try:
        ts = datetime.fromisoformat(ts_iso)
        if ts.tzinfo is None:
            # Naive ISO strings are assumed UTC — every trace write path
            # stamps datetime.now(UTC).isoformat() (aware), so this
            # branch only covers defensive/foreign inputs.
            ts = ts.replace(tzinfo=UTC)
        return max(0.0, (now - ts).total_seconds())
    except Exception:
        return None


@router.get("")
async def thoughts(
    request: Request,
    limit: int = 250,
    strategy: str | None = None,
    kind: str | None = None,
    engine: str | None = None,
    since_seq: int | None = None,
) -> dict[str, Any]:
    # P.52 — reject unknown filter values loudly instead of silently
    # returning an empty stream.
    if kind is not None and kind not in VALID_KINDS:
        raise HTTPException(
            status_code=400,
            detail=f"invalid kind {kind!r}; expected one of {list(VALID_KINDS)}",
        )
    if engine is not None and engine not in _VALID_ENGINES:
        raise HTTPException(
            status_code=400,
            detail=f"invalid engine {engine!r}; expected one of {list(_VALID_ENGINES)}",
        )

    trace = _trace(request)
    now = datetime.now(UTC)
    if trace is None:
        return {
            "status": "no_trace",
            "now": now.isoformat(),
            "strategies": [],
            "stream": [],
            "max_seq": 0,
        }

    # ── per-strategy "current thought" lines ────────────────────────
    summaries = trace.latest_summaries()
    # Union with the orchestrator's registered slots so strategies that
    # have never recorded a thought still appear (thought: null) and we
    # can carry the enabled flag.
    enabled_by_id: dict[str, bool] = {}
    orch = getattr(request.app.state, "orchestrator", None)
    if orch is not None:
        try:
            for sid, slot in getattr(orch, "slots", {}).items():
                enabled_by_id[sid] = bool(getattr(slot, "enabled", True))
        except Exception:
            pass

    # P.55 — capability-skipped strategies (e.g. LLM_EVENT without an
    # Anthropic key) never enter orchestrator.slots, so they were
    # invisible here. Union them in with their blocked_reason; also
    # carry "awaiting promotion gate" reasons for registered-but-
    # disabled strategies. Both come from the registration report.
    report = getattr(request.app.state, "registration_report", None)
    skipped: dict[str, str] = dict(getattr(report, "skipped", None) or {})
    disabled_reasons: dict[str, list] = dict(
        getattr(report, "disabled", None) or {}
    )

    all_ids = sorted(
        set(enabled_by_id) | (set(summaries) - {"ENGINE"}) | set(skipped)
    )
    strategies = []
    for sid in all_ids:
        t = summaries.get(sid)
        if sid in skipped:
            blocked: str | None = skipped[sid]
        elif sid in disabled_reasons and not enabled_by_id.get(sid, True):
            blocked = "awaiting promotion gate: " + ",".join(
                str(r) for r in disabled_reasons[sid]
            )
        else:
            blocked = None
        strategies.append(
            {
                "strategy_id": sid,
                "enabled": (
                    False if sid in skipped else enabled_by_id.get(sid, True)
                ),
                "thought": (
                    {
                        "ts": t.ts,
                        "text": t.text,
                        "kind": t.kind,
                        "engine": t.engine,
                        "seq": t.seq,
                    }
                    if t is not None
                    else None
                ),
                "stale_s": _stale_s(now, t.ts) if t is not None else None,
                "blocked_reason": blocked,
            }
        )

    # ── stream (newest-first, full detail) ──────────────────────────
    stream = [
        t.as_dict()
        for t in trace.snapshot(
            limit=limit,
            strategy=strategy,
            kind=kind,
            engine=engine,
            since_seq=since_seq,
        )
    ]

    return {
        "status": "ok",
        "now": now.isoformat(),
        "strategies": strategies,
        "stream": stream,
        "max_seq": trace.max_seq,
    }
