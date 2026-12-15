"""Ring buffer of Tier-4 critique history (P.27.D).

Each Tier-4 call produces a `RefineEntry` summarising the critique +
proposals. The next call sees the last K entries in its system
prompt's HISTORY section, so Claude can build on prior work rather
than thinking from scratch each time.

Entries also carry **realized outcomes** so Claude can self-evaluate:
"my last critique proposed lowering MOMENTUM_V2.max_spread_bps from
8.0 → 7.2; the operator approved; realized cost-drag dropped 9.4 →
7.1 bps over the next 5 trading days." That feedback loop is the
single biggest quality lever for Tier-4 — without history, every
call is operating blind to its own track record.

Storage: `engine_state.refine_history` — a list of dicts, capped at
`max_entries` (default 16). FIFO eviction. Pruning happens on every
write.

Pure-mostly: `RefineHistory` is an async accessor over the engine
state repo. All math (summarization, last-k, outcome backfill) is
deterministic + testable.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import structlog

log = structlog.get_logger("strategies.refine_history")


_STATE_KEY = "refine_history"
_DEFAULT_MAX_ENTRIES = 16
# P.28.B6 — byte cap. Without this, a critique with 10 proposals × long
# outcome_summaries can be 50+ KB. After 16 entries that's 800 KB stuffed
# into a single engine_state JSON value. Cap prevents pathological growth.
_DEFAULT_MAX_BYTES = 256 * 1024  # 256 KB


@dataclass(slots=True)
class RefineEntry:
    """One Tier-4 critique call's record.

    Fields populated at write time:
      ts, summary, n_proposals, kinds, queued_review_ids, governor_action

    Fields populated later when outcomes accrue:
      outcomes — per-proposal "what happened" record
        [{review_id, decision, applied_at, outcome_summary}]
    """

    ts: str
    summary: str
    n_proposals: int
    kinds: list[str] = field(default_factory=list)
    queued_review_ids: list[int] = field(default_factory=list)
    governor_action: str = "OK"
    outcomes: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ts": self.ts,
            "summary": self.summary,
            "n_proposals": self.n_proposals,
            "kinds": list(self.kinds),
            "queued_review_ids": list(self.queued_review_ids),
            "governor_action": self.governor_action,
            "outcomes": list(self.outcomes),
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> RefineEntry:
        return cls(
            ts=str(d.get("ts", "")),
            summary=str(d.get("summary", "")),
            n_proposals=int(d.get("n_proposals", 0)),
            kinds=list(d.get("kinds") or []),
            queued_review_ids=list(d.get("queued_review_ids") or []),
            governor_action=str(d.get("governor_action", "OK")),
            outcomes=list(d.get("outcomes") or []),
        )


class RefineHistory:
    def __init__(
        self,
        *,
        engine_state_repo,
        max_entries: int = _DEFAULT_MAX_ENTRIES,
        max_bytes: int = _DEFAULT_MAX_BYTES,
    ) -> None:
        self.engine_state_repo = engine_state_repo
        self.max_entries = max_entries
        # P.28.B6 — byte cap (drops oldest entries until total < cap).
        self.max_bytes = max_bytes

    # ─────────────────────── reads ───────────────────────

    async def all(self) -> list[RefineEntry]:
        if self.engine_state_repo is None:
            return []
        try:
            payload = await self.engine_state_repo.get(_STATE_KEY)
        except Exception:
            payload = None
        if not isinstance(payload, list):
            return []
        out: list[RefineEntry] = []
        for d in payload:
            if isinstance(d, dict):
                out.append(RefineEntry.from_dict(d))
        return out

    async def last_k(self, k: int = 8) -> list[RefineEntry]:
        """Most-recent-first slice. K defaults to 8 — six trading days
        at the 6h cadence specified in §P.27.4.5 maturity spec."""
        rows = await self.all()
        rows.reverse()
        return rows[: max(0, k)]

    # ─────────────────────── writes ───────────────────────

    async def append(self, entry: RefineEntry) -> None:
        """Append + prune in one round-trip. Caller passes a fully-
        populated entry.

        Pruning is two-phase (P.28.B6):
          1. Byte cap — drop oldest until total serialized size ≤ max_bytes.
             Prevents pathological growth from a single entry with many
             long outcome_summaries (50+ KB × 16 entries = 800 KB).
          2. Count cap — keep only the last `max_entries`.
        """
        if self.engine_state_repo is None:
            return
        try:
            existing = await self.engine_state_repo.get(_STATE_KEY)
        except Exception:
            existing = None
        rows: list[dict[str, Any]] = (
            list(existing) if isinstance(existing, list) else []
        )
        rows.append(entry.to_dict())

        # Phase 1: byte cap. Drop oldest entries (front of list) until
        # serialized size fits. Always keep at least the most-recent
        # entry — if a single entry is itself > max_bytes, accept it
        # (the size budget will be restored on the next call).
        def _bytes(rows_in: list[dict[str, Any]]) -> int:
            try:
                return len(
                    json.dumps(rows_in, separators=(",", ":")).encode("utf-8")
                )
            except Exception:
                return 0

        bytes_dropped = 0
        while len(rows) > 1 and _bytes(rows) > self.max_bytes:
            dropped = rows.pop(0)
            bytes_dropped += 1
            log.info(
                "refine_history.byte_cap_drop",
                ts=dropped.get("ts"),
                summary=(dropped.get("summary") or "")[:60],
            )

        # Phase 2: count cap (existing FIFO behavior).
        if len(rows) > self.max_entries:
            rows = rows[-self.max_entries :]
        try:
            await self.engine_state_repo.set(_STATE_KEY, rows)
        except Exception as e:
            log.warning("refine_history.persist_err", err=str(e))

    async def record_outcome(
        self,
        *,
        review_id: int,
        decision: str,
        outcome_summary: str = "",
    ) -> bool:
        """Backfill the operator's decision (and a short outcome
        summary, if known) onto whichever entry queued this review_id.
        Returns True when a matching entry was found + updated."""
        if self.engine_state_repo is None:
            return False
        try:
            existing = await self.engine_state_repo.get(_STATE_KEY)
        except Exception:
            existing = None
        if not isinstance(existing, list):
            return False
        rows = [
            dict(d) if isinstance(d, dict) else {}
            for d in existing
        ]
        touched = False
        for row in rows:
            ids = row.get("queued_review_ids") or []
            if review_id in ids:
                outcomes = list(row.get("outcomes") or [])
                # Idempotent — replace existing outcome for this review_id.
                outcomes = [
                    o for o in outcomes
                    if not isinstance(o, dict) or o.get("review_id") != review_id
                ]
                outcomes.append(
                    {
                        "review_id": review_id,
                        "decision": decision,
                        "applied_at": datetime.now(UTC).isoformat(),
                        "outcome_summary": outcome_summary,
                    }
                )
                row["outcomes"] = outcomes
                touched = True
        if not touched:
            return False
        try:
            await self.engine_state_repo.set(_STATE_KEY, rows)
        except Exception as e:
            log.warning("refine_history.outcome_persist_err", err=str(e))
            return False
        return True

    # ─────────────────────── prompt-shaping ───────────────────────

    async def render_for_prompt(self, *, k: int = 8) -> str:
        """Serialise the last K entries into a compact JSON block
        suitable for inclusion in Claude's user prompt under a
        `<HISTORY>` heading. Empty string when no history.
        """
        entries = await self.last_k(k=k)
        if not entries:
            return ""
        compact = [
            {
                "ts": e.ts,
                "summary": e.summary,
                "n_proposals": e.n_proposals,
                "kinds": e.kinds,
                "outcomes": [
                    {
                        "review_id": o.get("review_id"),
                        "decision": o.get("decision"),
                        "outcome_summary": o.get("outcome_summary", ""),
                    }
                    for o in (e.outcomes or [])
                    if isinstance(o, dict)
                ],
            }
            for e in entries
        ]
        return (
            "<HISTORY>\n"
            "Last 8 critiques you (Claude) made + the operator's decisions + "
            "any realized outcomes. Build on prior work; reference past "
            "proposals when relevant; don't repeat rejected ones.\n\n"
            + json.dumps(compact, indent=2, default=str)
            + "\n</HISTORY>\n"
        )
