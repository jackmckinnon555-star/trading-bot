"""P.70.D — paid-intraday-data SCAFFOLD (the enabler, not an edge).

The keyless data stack maxes out at ~9 trading days of 5-minute bars, which is
far too thin to honestly validate the intraday strategies (ORB_BREAKOUT,
SMALL_CAP_RUNNER) on the bar-replay harness. This module defines the
abstraction a PAID intraday vendor would plug into — an ``IntradayBarSource``
protocol plus config-gated stub clients for Polygon and Databento — so the
intraday replay harness (``intraday_bar_replay.py``) can be driven by deep
history once a vendor is funded.

It is INERT by design: with no API key configured a client reports
``enabled = False`` and raises ``IntradaySourceNotConfigured`` if asked to
fetch. **No vendor is contacted, no key is bundled, and nothing here is wired
into live trading.** Choosing + funding a vendor is the operator's decision
(see ``docs/INTRADAY_DATA_VENDORS.md``); this code only makes that plug-in
possible without a later rewrite.
"""
from __future__ import annotations

import os
from datetime import datetime
from typing import Protocol, runtime_checkable

from app.modules.market_data.models import Bar


class IntradaySourceNotConfigured(RuntimeError):
    """Raised when an intraday vendor client is asked to fetch without a key."""


@runtime_checkable
class IntradayBarSource(Protocol):
    """The minimal interface a paid intraday vendor must satisfy to feed the
    intraday replay harness (and, later, ``MarketData``). Returns the platform's
    existing ``Bar`` shape so downstream code is vendor-agnostic."""

    name: str

    @property
    def enabled(self) -> bool:
        """True only when a usable API key is configured. False → inert."""
        ...

    async def intraday_bars(
        self,
        symbol: str,
        *,
        start: datetime,
        end: datetime,
        timeframe: str = "5Min",
    ) -> list[Bar]:
        """Return ``[Bar]`` for ``symbol`` in ``[start, end]``. Raises
        ``IntradaySourceNotConfigured`` when ``enabled`` is False."""
        ...


class _StubIntradayVendor:
    """Shared base for the config-gated vendor stubs. INERT without a key —
    the real HTTP fetch is intentionally NOT implemented (it would require a
    paid subscription the operator hasn't authorized). Subclasses set ``name``
    + the env-var that holds the key."""

    name: str = "stub"
    _key_env: str = ""

    def __init__(self, *, api_key: str | None = None) -> None:
        # Precedence: explicit arg → environment → None (inert).
        self._api_key = api_key or (os.environ.get(self._key_env) if self._key_env else None)

    @property
    def enabled(self) -> bool:
        return bool(self._api_key)

    async def intraday_bars(
        self,
        symbol: str,
        *,
        start: datetime,
        end: datetime,
        timeframe: str = "5Min",
    ) -> list[Bar]:
        if not self.enabled:
            raise IntradaySourceNotConfigured(
                f"{self.name} intraday source has no API key "
                f"(set {self._key_env}); see docs/INTRADAY_DATA_VENDORS.md"
            )
        # A funded vendor implementation lands here. Deliberately unimplemented
        # — fetching paid data is the operator's decision, not the bot's.
        raise NotImplementedError(
            f"{self.name} fetch is a scaffold; wire the paid HTTP client once "
            "a subscription is funded (the operator's decision)"
        )


class PolygonClient(_StubIntradayVendor):
    """Polygon.io aggregates stub. Key env: ``TRA_POLYGON_API_KEY``."""

    name = "polygon"
    _key_env = "TRA_POLYGON_API_KEY"


class DatabentoClient(_StubIntradayVendor):
    """Databento stub. Key env: ``TRA_DATABENTO_API_KEY``."""

    name = "databento"
    _key_env = "TRA_DATABENTO_API_KEY"


_VENDORS: dict[str, type[_StubIntradayVendor]] = {
    "polygon": PolygonClient,
    "databento": DatabentoClient,
}


def build_intraday_source(
    vendor: str | None = None, *, api_key: str | None = None
) -> IntradayBarSource | None:
    """Resolve a configured intraday source, or None when none is set up.

    ``vendor`` (or env ``TRA_INTRADAY_VENDOR``) selects polygon/databento; the
    client is returned even when inert so the caller can surface
    ``enabled = False`` honestly. Returns None for an unknown/empty vendor."""
    name = (vendor or os.environ.get("TRA_INTRADAY_VENDOR") or "").strip().lower()
    cls = _VENDORS.get(name)
    if cls is None:
        return None
    return cls(api_key=api_key)
