"""P.40 — Ring buffer of support-agent conversation history.

Mirrors `app/modules/strategies/llm/refine_history.py` 1:1, scoped
to the support agent. Each turn (DIAGNOSE, PROPOSE_PATCH, etc.)
appends a `SupportEntry`; the next call to Claude sees the last K
entries via `render_for_prompt(k=...)` so multi-turn coherence is
preserved.

Storage: `engine_state.support_agent_history` — list of dicts,
capped at `max_entries` (default 16) AND `max_bytes` (default
256 KB). FIFO eviction.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import structlog

log = structlog.get_logger("support_agent.history")


_STATE_KEY = "support_agent_history"
_DEFAULT_MAX_ENTRIES = 16
_DEFAULT_MAX_BYTES = 256 * 1024  # 256 KB


@dataclass(slots=True)
class SupportEntry:
    """One turn's record. Fields:

      ts                — ISO timestamp (UTC)
      mode              — DIAGNOSE | PATCH | FEATURE
      question_summary  — one-line operator question/request
      response_summary  — one-line agent answer
      n_files_read      — count
      review_id         — pending_review row id (None for DIAGNOSE)
      governor_action   — OK | WARN | DISABLE
      outcome           — operator decision + applied/reverted state
                          {"decision": "APPROVED|REJECTED|EXPIRED",
                           "tests_passed": bool,
                           "applied": bool}
    """

    ts: str
    mode: str
    question_summary: str
    response_summary: str = ""
    n_files_read: int = 0
    review_id: int | None = None
    governor_action: str = "OK"
    outcome: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ts": self.ts,
            "mode": self.mode,
            "question_summary": self.question_summary,
            "response_summary": self.response_summary,
            "n_files_read": self.n_files_read,
            "review_id": self.review_id,
            "governor_action": self.governor_action,
            "outcome": dict(self.outcome),
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> SupportEntry:
        return cls(
            ts=str(d.get("ts", "")),
            mode=str(d.get("mode", "DIAGNOSE")),
            question_summary=str(d.get("question_summary", "")),
            response_summary=str(d.get("response_summary", "")),
            n_files_read=int(d.get("n_files_read", 0)),
            review_id=d.get("review_id"),
            governor_action=str(d.get("governor_action", "OK")),
            outcome=dict(d.get("outcome") or {}),
        )


class SupportHistory:
    def __init__(
        self,
        *,
        engine_state_repo,
        max_entries: int = _DEFAULT_MAX_ENTRIES,
        max_bytes: int = _DEFAULT_MAX_BYTES,
    ) -> None:
        self.engine_state_repo = engine_state_repo
        self.max_entries = max_entries
        self.max_bytes = max_bytes

    # ─────────── reads ───────────

    async def all(self) -> list[SupportEntry]:
        if self.engine_state_repo is None:
            return []
        try:
            payload = await self.engine_state_repo.get(_STATE_KEY)
        except Exception:
            payload = None
        if not isinstance(payload, list):
            return []
        return [
            SupportEntry.from_dict(d) for d in payload if isinstance(d, dict)
        ]

    async def last_k(self, k: int = 8) -> list[SupportEntry]:
        rows = await self.all()
        rows.reverse()
        return rows[: max(0, k)]

    # ─────────── writes ───────────

    async def append(self, entry: SupportEntry) -> None:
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

        def _bytes(rows_in: list[dict[str, Any]]) -> int:
            try:
                return len(
                    json.dumps(rows_in, separators=(",", ":")).encode("utf-8")
                )
            except Exception:
                return 0

        while len(rows) > 1 and _bytes(rows) > self.max_bytes:
            rows.pop(0)

        if len(rows) > self.max_entries:
            rows = rows[-self.max_entries :]

        try:
            await self.engine_state_repo.set(_STATE_KEY, rows)
        except Exception as e:
            log.warning("support_history.persist_err", err=str(e))

    async def record_outcome(
        self,
        *,
        review_id: int,
        decision: str,
        tests_passed: bool | None = None,
        applied: bool | None = None,
    ) -> bool:
        """Backfill operator decision + tests/apply state onto the entry
        whose `review_id` matches. Idempotent.
        """
        if self.engine_state_repo is None:
            return False
        try:
            existing = await self.engine_state_repo.get(_STATE_KEY)
        except Exception:
            existing = None
        if not isinstance(existing, list):
            return False
        rows = [dict(d) if isinstance(d, dict) else {} for d in existing]
        touched = False
        for row in rows:
            if row.get("review_id") == review_id:
                outcome = dict(row.get("outcome") or {})
                outcome["decision"] = decision
                if tests_passed is not None:
                    outcome["tests_passed"] = bool(tests_passed)
                if applied is not None:
                    outcome["applied"] = bool(applied)
                outcome["recorded_at"] = datetime.now(UTC).isoformat()
                row["outcome"] = outcome
                touched = True
        if not touched:
            return False
        try:
            await self.engine_state_repo.set(_STATE_KEY, rows)
        except Exception as e:
            log.warning("support_history.outcome_persist_err", err=str(e))
            return False
        return True

    # ─────────── prompt-shaping ───────────

    async def render_for_prompt(self, *, k: int = 8) -> str:
        entries = await self.last_k(k=k)
        if not entries:
            return ""
        compact = [
            {
                "ts": e.ts,
                "mode": e.mode,
                "question_summary": e.question_summary,
                "response_summary": e.response_summary,
                "outcome": e.outcome,
            }
            for e in entries
        ]
        return (
            "<HISTORY>\n"
            "Last 8 support-agent turns + operator outcomes. Build on "
            "prior work; reference past proposals; don't repeat rejected "
            "diffs.\n\n"
            + json.dumps(compact, indent=2, default=str)
            + "\n</HISTORY>\n"
        )
