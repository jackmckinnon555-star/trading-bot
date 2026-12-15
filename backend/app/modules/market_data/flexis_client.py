"""Flexis stub client — sector + risk premium provider placeholder.

The plan calls Flexis out as an optional sector / risk premium provider.
There's no Flexis SDK; this is a thin stub that lets the rest of the system
call `await flexis.sector_dispersion()` and get None when no API key is set
— degrading gracefully to the synthetic dispersion path in the regime
detector (Step 21).
"""
from __future__ import annotations

import structlog

log = structlog.get_logger("md.flexis")


class FlexisClient:
    def __init__(self, api_key: str | None = None) -> None:
        self._api_key = api_key
        self._enabled = bool(api_key)
        if not self._enabled:
            log.info("flexis.disabled_no_key")

    @property
    def enabled(self) -> bool:
        return self._enabled

    async def sector_dispersion(self) -> float | None:
        """Return cross-sector return dispersion. None when disabled."""
        if not self._enabled:
            return None
        # Real implementation would call the Flexis API. For now return None
        # so the regime detector falls back to synthetic dispersion.
        return None

    async def risk_premium(self) -> float | None:
        if not self._enabled:
            return None
        return None
