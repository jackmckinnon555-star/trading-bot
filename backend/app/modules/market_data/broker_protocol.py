"""Multi-broker protocol stub (P.28.D3).

Defines `BrokerProtocol` — the minimal interface any broker
implementation must satisfy so that future routing layers can plug in
Tradier, Schwab, IBKR, etc. without refactoring the orchestrator or
executor.

This module ships ONLY the protocol + two `NotImplementedError` stubs
(`TradierBroker`, `SchwabBroker`). Real implementations are P.29+.

Existing brokers (`AlpacaClient`, `DemoBroker`) already satisfy the
shape — they're not retroactively annotated with `BrokerProtocol`
because Python's structural typing makes that unnecessary.
"""
from __future__ import annotations

from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class BrokerProtocol(Protocol):
    """The minimal surface the orchestrator + executor expect from a
    broker. AlpacaClient + DemoBroker already conform to this without
    explicit annotation (structural subtyping)."""

    async def submit_bracket(
        self,
        *,
        symbol: str,
        qty: int,
        side: str,
        entry_price: float,
        stop_price: float,
        target_price: float,
    ) -> Any: ...

    async def cancel_all_orders(self) -> int: ...

    async def close_all_positions(self) -> int: ...

    async def list_positions(self) -> list[Any]: ...

    async def get_account(self) -> Any: ...

    async def health(self) -> dict[str, Any]: ...


class TradierBroker:
    """Tradier broker implementation. P.28.D3 ships the protocol stub
    only; real implementation is P.29+."""

    def __init__(
        self,
        *,
        api_key: str = "",
        account_id: str = "",
        sandbox: bool = True,
    ) -> None:
        self.api_key = api_key
        self.account_id = account_id
        self.sandbox = sandbox

    async def submit_bracket(self, **kwargs: Any) -> Any:
        raise NotImplementedError(
            "TradierBroker pending — see P.29 plan §P.28.68 for actual "
            "implementation. Use AlpacaClient or DemoBroker for now."
        )

    async def cancel_all_orders(self) -> int:
        raise NotImplementedError("TradierBroker pending — P.29")

    async def close_all_positions(self) -> int:
        raise NotImplementedError("TradierBroker pending — P.29")

    async def list_positions(self) -> list[Any]:
        raise NotImplementedError("TradierBroker pending — P.29")

    async def get_account(self) -> Any:
        raise NotImplementedError("TradierBroker pending — P.29")

    async def health(self) -> dict[str, Any]:
        return {
            "status": "STUB",
            "broker": "tradier",
            "implemented": False,
            "see": "P.29 plan §P.28.68",
        }


class SchwabBroker:
    """Schwab broker implementation. P.28.D3 ships the protocol stub
    only; real implementation is P.29+."""

    def __init__(
        self,
        *,
        api_key: str = "",
        account_id: str = "",
    ) -> None:
        self.api_key = api_key
        self.account_id = account_id

    async def submit_bracket(self, **kwargs: Any) -> Any:
        raise NotImplementedError(
            "SchwabBroker pending — see P.29 plan §P.28.68 for actual "
            "implementation. Use AlpacaClient or DemoBroker for now."
        )

    async def cancel_all_orders(self) -> int:
        raise NotImplementedError("SchwabBroker pending — P.29")

    async def close_all_positions(self) -> int:
        raise NotImplementedError("SchwabBroker pending — P.29")

    async def list_positions(self) -> list[Any]:
        raise NotImplementedError("SchwabBroker pending — P.29")

    async def get_account(self) -> Any:
        raise NotImplementedError("SchwabBroker pending — P.29")

    async def health(self) -> dict[str, Any]:
        return {
            "status": "STUB",
            "broker": "schwab",
            "implemented": False,
            "see": "P.29 plan §P.28.68",
        }


def broker_mode_of(broker: Any) -> str | None:
    """P.101 review 20 — which mode's account a broker client is: 'DEMO'
    for the virtual DemoBroker, 'LIVE' / 'PAPER' for an Alpaca client by its
    venue, None when unknown (no broker, or a test double: no evidence of a
    mismatch).

    A mode switch sets settings.mode a few seconds BEFORE soft_restart tears
    the old broker down, so a loop that pairs the running mode with
    app.state.alpaca can briefly pair two different accounts. The loops and
    the P&L baseline use this to refuse to act on such a pair."""
    if broker is None:
        return None
    try:
        from app.modules.market_data.demo_broker import DemoBroker

        if isinstance(broker, DemoBroker):
            return "DEMO"
    except Exception:  # noqa: BLE001
        pass
    try:
        v = getattr(broker, "venue", None)
    except Exception:  # noqa: BLE001
        return None
    if isinstance(v, str) and v.lower() in ("live", "paper"):
        return v.upper()
    return None
