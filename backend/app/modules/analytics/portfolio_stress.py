"""P.101 F — portfolio risk and stress, for this system's own book.

For the positions this install holds (never the whole shared account):

  * each name's beta to SPY on date-aligned daily returns, with a 95% HAC
    interval and the day count; fewer than 60 overlapping days → no beta;
  * a market-shock estimate: Σ own market value × beta × shock, with the
    interval-implied range. Positions without a beta are listed as NOT
    covered rather than assumed to move with the market;
  * that estimate as a % of equity and the daily-loss breaker tier it would
    reach — informational: the breaker measures the real day, not this;
  * a replay of SPY's worst ≥20% fall inside the cached history, using each
    held name's actual return over the same window — or `not_in_history`;
  * pairwise correlation between held names (≥60 shared days);
  * concentration against the per-position and exposure caps for the mode;
  * a sector label: the sector ETF whose returns correlate most with the
    name (with ρ and n), else "unclassified".

Suggested actions are templated statements about the book, labelled
"not an order". Nothing here can place, size or refuse a trade.
"""
from __future__ import annotations

import time
from datetime import UTC, date, datetime
from typing import Any

from app.modules.analytics import indicators as ind
from app.modules.analytics.daily_bars import get_daily_bars
from app.modules.analytics.own_positions import own_positions_view
from app.modules.analytics.stats import beta_with_ci
from app.modules.risk.config import PAPER_MAX_EXPOSURE_RATIO, PAPER_MAX_POSITION_VALUE_PCT
from app.modules.risk.daily_loss_breaker import classify

MIN_BETA_DAYS = 60
MIN_CORR_DAYS = 60
REPLAY_MIN_DECLINE = 0.20
SHOCK_MIN, SHOCK_MAX = -0.50, -0.01
CACHE_TTL_S = 60.0
SECTOR_ETFS = ("XLK", "XLF", "XLE", "XLV", "XLI", "XLY", "XLP", "XLU", "XLB", "XLRE", "XLC")
DISCLAIMER = (
    "Estimates from past co-movement with SPY. Real losses can be larger — "
    "correlations rise in selloffs and gaps skip stops. Nothing here is an order."
)

_cache: dict[tuple[str, float], tuple[float, dict[str, Any]]] = {}


def reset_cache() -> None:
    _cache.clear()


def clamp_shock(shock: float) -> float:
    try:
        s = float(shock)
    except (TypeError, ValueError):
        s = -0.20
    return max(SHOCK_MIN, min(SHOCK_MAX, s))


def worst_decline(bars: list[Any]) -> dict[str, Any] | None:
    """Largest peak-to-trough close decline in `bars` (oldest → newest)."""
    if len(bars) < 2:
        return None
    peak_i = 0
    best = (0.0, 0, 0)
    for i, b in enumerate(bars):
        if float(b.close) > float(bars[peak_i].close):
            peak_i = i
        dd = 1.0 - float(b.close) / float(bars[peak_i].close)
        if dd > best[0]:
            best = (dd, peak_i, i)
    dd, p, t = best
    return {"decline": dd, "peak_i": p, "trough_i": t,
            "peak_date": bars[p].ts.date().isoformat(), "trough_date": bars[t].ts.date().isoformat()}


def _close_on_or_before(bars: list[Any], d: date) -> float | None:
    val = None
    for b in bars:
        if b.ts.date() <= d:
            val = float(b.close)
        else:
            break
    return val


def _mode(state: Any) -> str:
    return str(getattr(getattr(state, "settings", None), "mode", "") or "").upper()


def _equity(state: Any) -> float | None:
    orch = getattr(state, "orchestrator", None)
    try:
        eq = float(getattr(orch, "_cached_equity", 0.0) or 0.0)
    except (TypeError, ValueError):
        eq = 0.0
    return eq if eq > 0 else None


def _caps(state: Any, mode: str) -> dict[str, Any]:
    if mode == "LIVE":
        cfg = getattr(state, "live_ceiling_config", None)
        pct = float(getattr(cfg, "max_position_pct", 0.05) or 0.05)
        return {"max_position_pct": pct, "max_exposure_ratio": None, "source": "LIVE limits"}
    return {"max_position_pct": PAPER_MAX_POSITION_VALUE_PCT, "max_exposure_ratio": PAPER_MAX_EXPOSURE_RATIO,
            "source": "PAPER caps"}


async def build_portfolio_stress(state: Any, *, shock: float = -0.20) -> dict[str, Any]:
    shock = clamp_shock(shock)
    mode = _mode(state)
    key = (mode, round(shock, 4))
    hit = _cache.get(key)
    if hit is not None and (time.monotonic() - hit[0]) < CACHE_TTL_S:
        return hit[1]
    out = await _build(state, mode=mode, shock=shock)
    _cache[key] = (time.monotonic(), out)
    return out


async def _build(state: Any, *, mode: str, shock: float) -> dict[str, Any]:
    now = datetime.now(UTC)
    trades = getattr(state, "trades_repo", None)
    broker = getattr(state, "alpaca", None)
    base = {"status": "ok", "mode": mode or None, "as_of": now.isoformat(), "shock": shock,
            "disclaimer": DISCLAIMER}
    if trades is None or not mode:
        return {**base, "status": "unavailable", "reason": "The trade book isn't available."}

    view = await own_positions_view(trades_repo=trades, broker=broker, mode=mode)
    equity = _equity(state)
    if not view.positions:
        return {**base, "status": "flat", "reason": "This system holds no open positions.",
                "equity": equity, "positions": []}

    spy = await get_daily_bars(state, "SPY", 400)
    spy_ret = ind.daily_returns_by_date(spy.bars)

    rows: list[dict[str, Any]] = []
    bars_by_sym: dict[str, list[Any]] = {}
    rets_by_sym: dict[str, dict[date, float]] = {}
    for p in view.positions:
        row: dict[str, Any] = {"symbol": p.symbol, "side": p.side, "own_qty": p.own_qty, "price": p.price,
                               "market_value": p.market_value, "unrealized_pl": p.unrealized_pl,
                               "strategies": p.strategies, "beta": None, "beta_ci": None, "beta_n": 0,
                               "beta_reason": None, "shock_loss": None, "shock_loss_range": None,
                               "weight_pct": None, "sector": None}
        if p.price is None:
            row["beta_reason"] = "No broker price for this position — not valued."
            rows.append(row)
            continue
        db = await get_daily_bars(state, p.symbol, 400)
        bars_by_sym[p.symbol] = db.bars
        r = ind.daily_returns_by_date(db.bars)
        rets_by_sym[p.symbol] = r
        _, a, m = ind.aligned(r, spy_ret)
        b = beta_with_ci(a, m, min_n=MIN_BETA_DAYS)
        row["beta_n"] = b["n"]
        if b["beta"] is None:
            row["beta_reason"] = b["reason"] if spy.bars else "No SPY history to measure against."
        else:
            mv = float(p.market_value)
            row["beta"] = round(b["beta"], 3)
            row["beta_ci"] = [round(b["ci_low"], 3), round(b["ci_high"], 3)]
            ends = sorted([mv * b["ci_low"] * shock, mv * b["ci_high"] * shock])
            row["shock_loss"] = round(mv * b["beta"] * shock, 2)
            row["shock_loss_range"] = [round(ends[0], 2), round(ends[1], 2)]
        if equity:
            row["weight_pct"] = round(abs(float(p.market_value)) / equity * 100.0, 2)
        rows.append(row)

    covered = [r for r in rows if r["shock_loss"] is not None]
    uncovered = [r for r in rows if r["shock_loss"] is None]
    # P.101 review S5/A8 — with no position covered the estimate is NOT
    # measured; a sum over nothing used to read "$0.00 (0.00% of equity)".
    est = sum(r["shock_loss"] for r in covered) if covered else None
    lo = sum(r["shock_loss_range"][0] for r in covered) if covered else None
    hi = sum(r["shock_loss_range"][1] for r in covered) if covered else None
    stress: dict[str, Any] = {
        "estimate": round(est, 2) if est is not None else None,
        "range": [round(lo, 2), round(hi, 2)] if covered else None,
        "n_covered": len(covered),
        "n_positions": len(rows),
        "covered_exposure": round(sum(abs(r["market_value"]) for r in covered), 2),
        "uncovered": [{"symbol": r["symbol"], "market_value": r["market_value"], "reason": r["beta_reason"]}
                      for r in uncovered],
        "equity": equity,
        "pct_of_equity": round(est / equity * 100.0, 2) if (equity and est is not None) else None,
        "breaker_tier": classify(est / equity).name if (equity and est is not None) else None,
        "breaker_tier_note": "Informational — the breaker measures the real trading day, not this estimate.",
    }

    # SPY's worst fall in the cached history
    replay: dict[str, Any]
    wd = worst_decline(spy.bars)
    if wd is None or wd["decline"] < REPLAY_MIN_DECLINE:
        replay = {"status": "not_in_history", "n_sessions": len(spy.bars),
                  "worst_spy_decline_pct": round(wd["decline"] * 100.0, 2) if wd else None,
                  "window": [wd["peak_date"], wd["trough_date"]] if wd else None,
                  "note": f"No SPY decline of {int(REPLAY_MIN_DECLINE * 100)}% or more in the "
                          f"{len(spy.bars)} cached sessions."}
    else:
        pd_, td_ = date.fromisoformat(wd["peak_date"]), date.fromisoformat(wd["trough_date"])
        items, total = [], 0.0
        for r in rows:
            sb = bars_by_sym.get(r["symbol"]) or []
            c0, c1 = _close_on_or_before(sb, pd_), _close_on_or_before(sb, td_)
            if r["market_value"] is None or not c0 or not c1 or sb[0].ts.date() > pd_:
                items.append({"symbol": r["symbol"], "return_pct": None, "pnl": None,
                              "reason": "No price history covering that window."})
                continue
            ret = c1 / c0 - 1.0
            pnl = float(r["market_value"]) * ret
            total += pnl
            items.append({"symbol": r["symbol"], "return_pct": round(ret * 100.0, 2), "pnl": round(pnl, 2)})
        n_cov = sum(1 for it in items if it["pnl"] is not None)
        # P.101 review A9 — no held name with history over that window is
        # "not covered", not a $0 replay.
        replay = {"status": "ok" if n_cov else "not_covered", "window": [wd["peak_date"], wd["trough_date"]],
                  "spy_decline_pct": round(wd["decline"] * 100.0, 2), "positions": items,
                  "n_covered": n_cov, "n_positions": len(items),
                  "total_pnl": round(total, 2) if n_cov else None}

    # correlation between held names
    corr: list[dict[str, Any]] = []
    syms = sorted(rets_by_sym)
    for i, a_sym in enumerate(syms):
        for b_sym in syms[i + 1:]:
            _, xa, xb = ind.aligned(rets_by_sym[a_sym], rets_by_sym[b_sym])
            rho = ind.pearson(xa, xb) if len(xa) >= MIN_CORR_DAYS else None
            corr.append({"a": a_sym, "b": b_sym, "rho": None if rho is None else round(rho, 3), "n": len(xa),
                         "reason": None if rho is not None else f"only {len(xa)} shared days (needs {MIN_CORR_DAYS})"})

    # sector: nearest sector ETF by correlation
    etf_rets: dict[str, dict[date, float]] = {}
    if rets_by_sym:
        for etf in SECTOR_ETFS:
            eb = await get_daily_bars(state, etf, 400)
            if eb.bars:
                etf_rets[etf] = ind.daily_returns_by_date(eb.bars)
    for r in rows:
        rr = rets_by_sym.get(r["symbol"])
        if rr is None:
            continue
        if r["symbol"] in SECTOR_ETFS:
            r["sector"] = {"label": r["symbol"], "rho": 1.0, "n": len(rr), "method": "is_sector_etf"}
            continue
        best = None
        for etf, er in etf_rets.items():
            _, xa, xb = ind.aligned(rr, er)
            if len(xa) < MIN_CORR_DAYS:
                continue
            rho = ind.pearson(xa, xb)
            if rho is not None and (best is None or rho > best[1]):
                best = (etf, rho, len(xa))
        r["sector"] = ({"label": best[0], "rho": round(best[1], 3), "n": best[2], "method": "nearest_sector_etf"}
                       if best else {"label": "unclassified", "rho": None, "n": 0, "method": None})

    caps = _caps(state, mode)
    gross = view.gross_exposure()
    concentration = {
        **caps,
        "gross_exposure": round(gross, 2),
        "exposure_ratio": round(gross / equity, 3) if equity else None,
        "over_position_cap": [r["symbol"] for r in rows
                              if r["weight_pct"] is not None and r["weight_pct"] > caps["max_position_pct"] * 100.0],
    }

    actions: list[str] = []
    for sym in concentration["over_position_cap"]:
        w = next(r["weight_pct"] for r in rows if r["symbol"] == sym)
        actions.append(f"{sym} is {w:.1f}% of equity, above the {caps['max_position_pct'] * 100:.0f}% "
                       f"per-position cap ({caps['source']}).")
    if concentration["max_exposure_ratio"] and concentration["exposure_ratio"] \
            and concentration["exposure_ratio"] > concentration["max_exposure_ratio"]:
        actions.append(f"Gross exposure is {concentration['exposure_ratio']:.2f}× equity, above the "
                       f"{concentration['max_exposure_ratio']:.2f}× cap.")
    high_corr = [c for c in corr if c["rho"] is not None and c["rho"] >= 0.8]
    for c in high_corr:
        actions.append(f"{c['a']} and {c['b']} moved together (ρ {c['rho']:.2f} over {c['n']} days) — "
                       "past co-movement this close suggests they may fall together in a selloff.")
    if stress["breaker_tier"] not in (None, "OK"):
        actions.append(f"A {abs(shock) * 100:.0f}% market fall is estimated at {stress['pct_of_equity']:.1f}% of "
                       f"equity — the {stress['breaker_tier']} breaker tier.")
    if uncovered:
        actions.append(f"{len(uncovered)} position(s) have no usable beta and are not in the estimate.")

    return {
        **base,
        "equity": equity,
        "positions": rows,
        "broker_read_ok": view.broker_read_ok,
        "broker_error": view.error,
        "stress": stress,
        "historical_replay": replay,
        "correlation": corr,
        "concentration": concentration,
        "actions": [{"text": t, "label": "not an order"} for t in actions],
        "benchmark": {"symbol": "SPY", "n_sessions": len(spy.bars), "source": spy.source},
    }
