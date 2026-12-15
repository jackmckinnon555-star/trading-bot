"""Outbound WebSocket frame envelope.

Wire format: {"topic": str, "ts": ISO-8601 UTC, "seq": int, "payload": dict}
"""
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel


class WsFrame(BaseModel):
    topic: str
    ts: str
    seq: int
    payload: dict[str, Any]


def utcnow_iso() -> str:
    """P.28.C1 — Z-suffix UTC ISO timestamp (deprecation-safe replacement
    for datetime.utcnow().isoformat() + 'Z')."""
    return datetime.now(UTC).replace(tzinfo=None).isoformat() + "Z"
