"""Prometheus exposition endpoint."""
from __future__ import annotations

from fastapi import APIRouter, Response

from app.observability.metrics import render_text

router = APIRouter(tags=["metrics"])


@router.get("/api/metrics")
async def metrics() -> Response:
    return Response(
        content=render_text(),
        media_type="text/plain; version=0.0.4; charset=utf-8",
    )
