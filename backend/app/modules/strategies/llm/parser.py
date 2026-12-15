"""Strict pydantic parser for LLM thesis JSON responses.

Per pivot plan §P.C session 2. Reject malformed responses; record audit
row at the call site (the parser is pure — it only validates).

Schema:

    {
      "direction": "BUY" | "SELL" | "PASS",
      "confidence": float in [0.0, 1.0],
      "entry":  float | null,
      "stop":   float | null,
      "target": float | null,
      "thesis":      string (<=300 chars),
      "risk_factors": [string]
    }

Validation rules:
  - direction must be BUY / SELL / PASS (case-insensitive accepted; we
    normalize to upper-case).
  - When direction == "PASS": entry / stop / target may all be null;
    risk_factors may be empty.
  - When direction != "PASS": entry, stop, target REQUIRED + finite +
    > 0. risk_factors MUST have 1..3 items.
  - For BUY: stop < entry < target.
  - For SELL: target < entry < stop.
  - thesis stripped of leading/trailing whitespace; max 300 chars.
  - The model may emit a markdown fence around JSON; we strip ```json
    fences before parsing.
  - Multiple JSON objects → REJECTED (operator must see one thesis per call).
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError, field_validator, model_validator

Direction = Literal["BUY", "SELL", "PASS"]


# ─────────────────────── canonical Thesis model ───────────────────────


class Thesis(BaseModel):
    direction: Direction
    confidence: float = Field(ge=0.0, le=1.0)
    entry: float | None = None
    stop: float | None = None
    target: float | None = None
    thesis: str = Field(max_length=300)
    risk_factors: list[str] = Field(default_factory=list)

    @field_validator("direction", mode="before")
    @classmethod
    def _norm_direction(cls, v: Any) -> str:
        if not isinstance(v, str):
            raise ValueError("direction must be a string")
        upper = v.strip().upper()
        if upper not in {"BUY", "SELL", "PASS"}:
            raise ValueError(f"direction must be BUY/SELL/PASS, got {v!r}")
        return upper

    @field_validator("thesis", mode="before")
    @classmethod
    def _strip_thesis(cls, v: Any) -> str:
        if not isinstance(v, str):
            raise ValueError("thesis must be a string")
        return v.strip()

    @field_validator("risk_factors")
    @classmethod
    def _strip_risk_factors(cls, v: list[str]) -> list[str]:
        if not isinstance(v, list):
            raise ValueError("risk_factors must be a list")
        return [str(x).strip() for x in v if str(x).strip()]

    @model_validator(mode="after")
    def _check_consistency(self) -> Thesis:
        d = self.direction
        if d == "PASS":
            # PASS allows nulls; no further checks.
            return self

        # Direction != PASS — full bracket required.
        if self.entry is None or self.stop is None or self.target is None:
            raise ValueError(
                "entry, stop, target are required when direction != PASS"
            )
        if not (self.entry > 0 and self.stop > 0 and self.target > 0):
            raise ValueError("entry/stop/target must be positive")
        if not self.risk_factors:
            raise ValueError("risk_factors required when direction != PASS")
        if len(self.risk_factors) > 3:
            raise ValueError("risk_factors must have 1..3 items")

        if d == "BUY":
            if not (self.stop < self.entry < self.target):
                raise ValueError(
                    f"BUY requires stop < entry < target "
                    f"(got stop={self.stop}, entry={self.entry}, target={self.target})"
                )
        elif d == "SELL" and not (self.target < self.entry < self.stop):
            raise ValueError(
                f"SELL requires target < entry < stop "
                f"(got stop={self.stop}, entry={self.entry}, target={self.target})"
            )

        return self


# ─────────────────────── parse result ───────────────────────


@dataclass(slots=True)
class ParseResult:
    """`thesis` is set on success, `error` on failure. Never both, never
    neither — one and exactly one is non-None.
    """
    thesis: Thesis | None
    error: str | None
    raw_response: str

    @property
    def ok(self) -> bool:
        return self.thesis is not None


# ─────────────────────── parse() ───────────────────────


_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.DOTALL)
# Match the first { ... } object via balanced-brace scan rather than regex
# (regex doesn't handle nesting reliably).


def _strip_fences(text: str) -> str:
    """If response is wrapped in ```json...``` fences, return the inner
    content. Otherwise return as-is."""
    m = _FENCE_RE.search(text)
    if m:
        return m.group(1).strip()
    return text.strip()


def _extract_one_json_object(text: str) -> str | None:
    """Find the FIRST top-level JSON object in the text via balanced-brace
    scan. Returns None when no `{...}` block is found.

    We intentionally scan + slice instead of using `json.loads` directly
    so we can detect "multiple JSON objects emitted" — a malformed shape
    we want to REJECT (the prompt forbids it).
    """
    start = text.find("{")
    if start < 0:
        return None
    depth = 0
    in_str = False
    escape = False
    for i in range(start, len(text)):
        ch = text[i]
        if in_str:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start : i + 1]
    return None


def parse_thesis_response(raw: str | None) -> ParseResult:
    """Parse the LLM's text response into a typed `Thesis` or an error.

    Pure function — no I/O. Caller (`LlmEventStrategy`) records the
    rejection in the audit log when `ok is False`.
    """
    if raw is None:
        return ParseResult(thesis=None, error="empty_response", raw_response="")
    text = raw.strip()
    if not text:
        return ParseResult(thesis=None, error="empty_response", raw_response=raw)

    text = _strip_fences(text)
    obj_text = _extract_one_json_object(text)
    if obj_text is None:
        return ParseResult(
            thesis=None, error="no_json_object_found", raw_response=raw
        )

    # Reject when there's a second JSON object after the first.
    rest = text[text.find(obj_text) + len(obj_text) :].strip()
    if rest:
        # Tolerate trailing whitespace / commas / closing fence remnants;
        # reject when actual content follows.
        leftover = rest.lstrip(", \n\r\t")
        if leftover and leftover.startswith("{"):
            return ParseResult(
                thesis=None,
                error="multiple_json_objects",
                raw_response=raw,
            )

    try:
        payload = json.loads(obj_text)
    except json.JSONDecodeError as e:
        return ParseResult(
            thesis=None,
            error=f"json_decode: {e.msg}",
            raw_response=raw,
        )

    try:
        thesis = Thesis(**payload)
    except ValidationError as e:
        # Pydantic emits structured errors; flatten to a single string for
        # the audit log.
        msgs = "; ".join(
            f"{'.'.join(str(p) for p in err['loc'])}: {err['msg']}"
            for err in e.errors()
        )
        return ParseResult(
            thesis=None, error=f"validation: {msgs}", raw_response=raw
        )
    except (TypeError, ValueError) as e:
        return ParseResult(
            thesis=None, error=f"validation: {e}", raw_response=raw
        )

    return ParseResult(thesis=thesis, error=None, raw_response=raw)
