"""P.101 D2 — this system's own open positions, priced from the broker.

The broker reports ONE aggregate position per symbol per account. On the
shared paper key that position can include other installs' shares, so every
figure here is THIS book's share of it: own quantity (from our OPEN trade
rows) times the broker's current price, and unrealized P/L from OUR entry
prices against that price.

P.101 review A4 — unrealized P/L used to be the broker's figure pro-rated by
quantity (the breaker's method). The broker prices its aggregate position off
the whole account's average entry, so when other installs bought the same
name at a different price our share was wrong, and for an opposite-side book
it flipped sign. The breaker keeps its own method; this read-only view uses
our entries.

An own row with no matching broker position, or whose broker position came
back without a P&L (`pl_known=False`: its price is the average entry, a
placeholder), is listed with `price=None` — it is never valued at zero (a
zero would read as a -100% loss) or at the placeholder.

Read-only: one `list_open` read and one `list_positions` read, both already
made elsewhere on every cycle.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass(slots=True)
class OwnPosition:
    symbol: str
    side: str                       # "LONG" | "SHORT"
    own_qty: float                  # signed: negative when short
    avg_entry: float | None         # qty-weighted across our open rows
    price: float | None             # broker current price; None = not held at broker, or no broker price
    market_value: float | None      # own_qty × price (signed)
    unrealized_pl: float | None     # our entries vs the broker price; None if unknown
    broker_qty: float | None        # the whole account's position (may include others)
    strategies: list[str] = field(default_factory=list)
    trade_ids: list[int] = field(default_factory=list)

    @property
    def priced(self) -> bool:
        return self.price is not None


@dataclass(slots=True)
class OwnPositionsView:
    positions: list[OwnPosition]
    broker_read_ok: bool
    error: str | None = None

    @property
    def priced(self) -> list[OwnPosition]:
        return [p for p in self.positions if p.priced]

    @property
    def unpriced(self) -> list[OwnPosition]:
        return [p for p in self.positions if not p.priced]

    def gross_exposure(self) -> float:
        return sum(abs(p.market_value or 0.0) for p in self.priced)

    def to_dict(self) -> dict[str, Any]:
        return {
            "positions": [{**asdict(p), "priced": p.priced} for p in self.positions],
            "broker_read_ok": self.broker_read_ok,
            "error": self.error,
            "gross_exposure": round(self.gross_exposure(), 2),
            "n_priced": len(self.priced),
            "n_unpriced": len(self.unpriced),
        }


def _strategy_of(row: Any) -> str | None:
    for tag in getattr(row, "signal_tags", None) or []:
        if isinstance(tag, str) and tag.startswith("strat:"):
            return tag.split(":", 1)[1]
    return None


async def own_positions_view(*, trades_repo: Any, broker: Any, mode: str) -> OwnPositionsView:
    """Never raises. `mode` scopes the book (`trades.source == mode`)."""
    try:
        rows = await trades_repo.list_open(source=(mode or "").upper() or None)
    except Exception as e:  # noqa: BLE001
        return OwnPositionsView([], broker_read_ok=False, error=f"trades_read_failed: {type(e).__name__}")

    by_sym: dict[str, dict[str, Any]] = {}
    for r in rows:
        sym = str(getattr(r, "symbol", "") or "").upper()
        if not sym:
            continue
        qty = abs(float(getattr(r, "qty", 0) or 0))
        if qty <= 0:
            continue
        sign = -1.0 if str(getattr(r, "side", "BUY")).upper() == "SELL" else 1.0
        entry = getattr(r, "entry_price", None)
        slot = by_sym.setdefault(sym, {"qty": 0.0, "cost": 0.0, "cost_qty": 0.0, "strats": [], "ids": [],
                                       "legs": [], "entry_missing": False})
        slot["qty"] += sign * qty
        if entry is not None:
            slot["cost"] += float(entry) * qty
            slot["cost_qty"] += qty
            slot["legs"].append((sign, qty, float(entry)))
        else:
            slot["entry_missing"] = True
        sid = _strategy_of(r)
        if sid and sid not in slot["strats"]:
            slot["strats"].append(sid)
        if getattr(r, "id", None) is not None:
            slot["ids"].append(int(r.id))

    positions: list[Any] = []
    broker_ok = True
    error = None
    if by_sym:
        try:
            positions = list(await broker.list_positions() or []) if broker is not None else []
            if broker is None:
                broker_ok, error = False, "no_broker"
        except Exception as e:  # noqa: BLE001
            broker_ok, error = False, f"broker_read_failed: {type(e).__name__}"
            positions = []

    broker_by_sym = {str(getattr(p, "symbol", "")).upper(): p for p in positions}

    out: list[OwnPosition] = []
    for sym, v in sorted(by_sym.items()):
        bp = broker_by_sym.get(sym)
        price = None
        # P.101 review 20 — a broker row with no P&L carries the average
        # entry as its price: a placeholder, not a price. Listed unpriced.
        if bp is not None and getattr(bp, "pl_known", True) is not False:
            try:
                price = float(getattr(bp, "current_price", None))
            except (TypeError, ValueError):
                price = None
            if price is not None and price <= 0:
                price = None
        own_qty = v["qty"]
        upl = None
        if price is not None and v["legs"] and not v["entry_missing"]:
            upl = round(sum(sign * q * (price - e) for sign, q, e in v["legs"]), 2)
        out.append(
            OwnPosition(
                symbol=sym,
                side="SHORT" if own_qty < 0 else "LONG",
                own_qty=own_qty,
                avg_entry=(v["cost"] / v["cost_qty"]) if v["cost_qty"] > 0 else None,
                price=price,
                market_value=(own_qty * price) if price is not None else None,
                unrealized_pl=upl,
                broker_qty=(float(getattr(bp, "qty", 0) or 0) if bp is not None else None),
                strategies=v["strats"],
                trade_ids=v["ids"],
            )
        )
    return OwnPositionsView(out, broker_read_ok=broker_ok, error=error)
