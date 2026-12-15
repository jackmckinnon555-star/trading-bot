"""P.51 — ThoughtTrace: the bot's live "thought process" channel.

The operator asked to see what the bot is thinking AT ALL TIMES — even
when it chooses NOT to trade. Before P.51 every strategy gate failed
silently (return/continue with no trace), so a strategy that scanned 18
symbols and liked none of them was indistinguishable from a dead one.

This module is deliberately NOT the audit log:

- The audit log is hash-chained, fsync'd, DB-persisted compliance
  evidence. Per-symbol gate detail at the ~5s tick cadence would flood
  it with thousands of rows/hour.
- ThoughtTrace is in-memory telemetry: a bounded ring buffer (deque)
  with O(1) appends, zero I/O, zero persistence. Restart = blank slate.
  The durable record of decisions remains the audit log.

Engine tagging: the BaselineRunner ticks the SAME strategy instances as
the primary orchestrator, so thoughts from both engines interleave. A
ContextVar (task-local) tags each thought "primary" or "baseline" — the
baseline runner sets it around its emit_proposals drain; the
orchestrator task keeps the default.

Safety: recording must never break trading. Every public entry point
swallows exceptions; strategies reach the trace via StrategyBase
helpers that do the same.
"""
from __future__ import annotations

import os
import time
from collections import deque
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

# Module-level clock indirection — tests patch THIS symbol instead of
# the process-global time.monotonic (which pytest-timeout's timer
# thread and asyncio loops also read).
_monotonic = time.monotonic

# Task-local engine tag. The baseline runner sets "baseline" around its
# emit_proposals drain (app/modules/baseline/runner.py); everything else
# (the primary orchestrator) records as "primary".
ENGINE_VAR: ContextVar[str] = ContextVar("tra_thought_engine", default="primary")

_DEFAULT_MAX = 4000

VALID_KINDS = ("gate", "skip", "candidate", "emit", "summary", "info")


@dataclass(slots=True)
class Thought:
    seq: int
    ts: str  # ISO-8601, precomputed so snapshots are serialization-free
    strategy_id: str
    kind: str  # one of VALID_KINDS
    symbol: str | None
    text: str
    engine: str  # "primary" | "baseline"

    def as_dict(self) -> dict[str, Any]:
        return {
            "seq": self.seq,
            "ts": self.ts,
            "strategy_id": self.strategy_id,
            "kind": self.kind,
            "symbol": self.symbol,
            "text": self.text,
            "engine": self.engine,
        }


class ThoughtTrace:
    """Bounded in-memory ring of Thought entries.

    Single-asyncio-loop access — no locks. `record` is O(1) and never
    raises (a telemetry bug must never take down a strategy tick).
    """

    def __init__(self, maxlen: int | None = None) -> None:
        if maxlen is None:
            try:
                maxlen = int(os.environ.get("TRA_THOUGHT_TRACE_MAX", _DEFAULT_MAX))
            except Exception:
                maxlen = _DEFAULT_MAX
        self._buf: deque[Thought] = deque(maxlen=max(100, maxlen))
        self._seq = 0
        # Latest kind="summary" thought per (strategy_id, engine) — kept
        # OUTSIDE the ring so the per-strategy "current thought" lines
        # survive even when full-detail entries churn the buffer.
        self._latest_summary: dict[tuple[str, str], Thought] = {}
        # P.52 — consecutive-dedupe cache for summary/gate kinds:
        # (strategy_id, engine, kind) → (text, monotonic_ts of last ring
        # append). Idle strategies repeat IDENTICAL summaries/blocks
        # every ~5s per engine 24/7 (the baseline runner has no RTH
        # gate) — ~480 thoughts/min of wallpaper that collapsed ring
        # retention to minutes and buried real decisions in the stream.
        # Bounded by strategies × engines × kinds (~108 entries).
        self._last_streamed: dict[tuple[str, str, str], tuple[str, float]] = {}
        self.enabled = os.environ.get("TRA_THOUGHTS_DISABLED", "") not in (
            "1",
            "true",
            "TRUE",
        )

    # ── write side ──────────────────────────────────────────────────

    def record(
        self,
        strategy_id: str,
        kind: str,
        text: str,
        *,
        symbol: str | None = None,
    ) -> None:
        if not self.enabled:
            return
        try:
            self._seq += 1
            t = Thought(
                seq=self._seq,
                ts=datetime.now(UTC).isoformat(),
                strategy_id=strategy_id,
                kind=kind if kind in VALID_KINDS else "info",
                symbol=symbol,
                text=text,
                engine=ENGINE_VAR.get(),
            )
            if t.kind == "summary":
                # Always refresh — keeps the per-strategy line's ts/age
                # LIVE even when the ring append below is deduped.
                self._latest_summary[(strategy_id, t.engine)] = t
                if len(self._latest_summary) > 256:
                    oldest = min(
                        self._latest_summary, key=lambda k: self._latest_summary[k].seq
                    )
                    self._latest_summary.pop(oldest, None)

            # P.52 — consecutive-dedupe: summary/gate entries with text
            # identical to the previous one for this (strategy, engine,
            # kind) skip the ring within a 60s window (a once-a-minute
            # heartbeat keeps persistent states visible in the stream).
            # Per-symbol skip/candidate/emit/info are NEVER deduped —
            # the operator chose full detail, and those texts carry
            # live values that legitimately change.
            if t.kind in ("summary", "gate"):
                key = (strategy_id, t.engine, t.kind)
                now_m = _monotonic()
                last = self._last_streamed.get(key)
                if last is not None and last[0] == text and now_m - last[1] < 60.0:
                    return  # deduped — seq consumed, ring untouched
                self._last_streamed[key] = (text, now_m)

            self._buf.append(t)
        except Exception:
            # Telemetry must never raise into a strategy tick.
            pass

    def clear(self) -> None:
        self._buf.clear()
        self._latest_summary.clear()
        self._last_streamed.clear()

    # ── read side ───────────────────────────────────────────────────

    @property
    def max_seq(self) -> int:
        return self._seq

    def latest_summaries(self) -> dict[str, Thought]:
        """Latest summary per strategy, preferring the PRIMARY engine's
        summary and falling back to baseline when primary never ran
        (e.g. EVENT_DRIVEN strategies the orchestrator gates off)."""
        out: dict[str, Thought] = {}
        for (sid, engine), t in self._latest_summary.items():
            cur = out.get(sid)
            if cur is None:
                out[sid] = t
            elif engine == "primary" and cur.engine != "primary":
                out[sid] = t
            elif engine == cur.engine and t.seq > cur.seq:
                out[sid] = t
        return out

    def snapshot(
        self,
        *,
        limit: int = 250,
        strategy: str | None = None,
        kind: str | None = None,
        engine: str | None = None,
        since_seq: int | None = None,
    ) -> list[Thought]:
        """Newest-first filtered view, capped at `limit`."""
        limit = max(1, min(int(limit), 1000))
        out: list[Thought] = []
        for t in reversed(self._buf):
            if since_seq is not None and t.seq <= since_seq:
                break  # ring is seq-ordered; everything older is excluded
            if strategy is not None and t.strategy_id != strategy:
                continue
            if kind is not None and t.kind != kind:
                continue
            if engine is not None and t.engine != engine:
                continue
            out.append(t)
            if len(out) >= limit:
                break
        return out


class TickThoughts:
    """Per-emit_proposals-pass counter that composes the tick summary.

    MUST be a local variable inside emit_proposals (or an explicit
    param to private helpers) — never stored on `self`: the primary
    orchestrator and the BaselineRunner can be inside emit_proposals on
    the SAME strategy instance concurrently, and instance state would
    cross-contaminate the two passes.
    """

    def __init__(self, trace: ThoughtTrace, strategy_id: str) -> None:
        self._trace = trace
        self.strategy_id = strategy_id
        self._blocked: str | None = None
        self._skip_counts: dict[str, int] = {}
        self._scanned = 0
        self._candidates = 0
        self._emitted = 0
        self._best: tuple[str, str] | None = None  # (label, display)

    # ── recording API (each also streams a full-detail entry) ───────

    def block(self, text: str) -> None:
        """Whole-strategy gate — the strategy is not evaluating symbols
        this tick (regime, time window, kill, missing dependency…)."""
        self._blocked = text
        self._trace.record(self.strategy_id, "gate", text)

    def scanned(self, n: int = 1) -> None:
        self._scanned += n

    def skip(self, symbol: str | None, gate: str, text: str) -> None:
        """Per-symbol gate failure — streamed in full detail."""
        self._skip_counts[gate] = self._skip_counts.get(gate, 0) + 1
        self._trace.record(self.strategy_id, "skip", text, symbol=symbol)

    def skip_quiet(self, symbol: str | None, gate: str) -> None:
        """Count-only skip for pure-timing misses that would flood the
        stream (e.g. calendar events outside their entry window)."""
        self._skip_counts[gate] = self._skip_counts.get(gate, 0) + 1

    def note(self, text: str, *, symbol: str | None = None) -> None:
        self._trace.record(self.strategy_id, "info", text, symbol=symbol)

    def candidate(self, symbol: str, text: str) -> None:
        self._candidates += 1
        self._trace.record(self.strategy_id, "candidate", text, symbol=symbol)

    def emit(self, symbol: str, text: str) -> None:
        self._emitted += 1
        self._trace.record(self.strategy_id, "emit", text, symbol=symbol)

    def best(self, label: str, display: str) -> None:
        """Record the nearest-miss ("best score 3.1 < 4.5") shown in
        the summary line."""
        self._best = (label, display)

    # ── summary composition ─────────────────────────────────────────

    def summary_text(self) -> str:
        if self._blocked is not None:
            return f"blocked: {self._blocked}"
        parts: list[str] = []
        if self._scanned:
            parts.append(f"scanned {self._scanned}")
        for gate, n in self._skip_counts.items():
            parts.append(f"{gate} ×{n}")
        if self._best is not None:
            parts.append(f"best {self._best[0]} {self._best[1]}")
        if self._emitted:
            parts.append(f"emitted {self._emitted}")
        elif self._candidates:
            parts.append(f"{self._candidates} candidate(s), none emitted")
        else:
            parts.append("no entry")
        return " · ".join(parts) if parts else "idle"

    def finish(self) -> None:
        self._trace.record(self.strategy_id, "summary", self.summary_text())


_trace: ThoughtTrace | None = None


def get_thought_trace() -> ThoughtTrace:
    global _trace
    if _trace is None:
        _trace = ThoughtTrace()
    return _trace
