"""P.101 review 19 — build the BASELINE validation subsystem in one place.

Lifespan built the baseline runner inline at boot, and soft_restart only
re-pointed an EXISTING runner. A boot that had no runner (a dashboard-only
LIVE boot with no key yet, or a warmup that raised) therefore left the
validation books frozen for the whole process after the operator saved a key
and the engine was rebuilt, and the conviction gate that scores strategies on
those books had nothing new to read. Lifespan and soft_restart now share this
builder, so a rebuild can create the subsystem the boot could not.
"""
from __future__ import annotations

from typing import Any

import structlog

log = structlog.get_logger("baseline.bootstrap")


def effective_baseline_config(
    cfg: dict[str, Any] | None, settings: Any
) -> tuple[bool, float, float]:
    """(enabled, starting_equity, drawdown_pause_pct) — the operator's saved
    `engine_state.baseline_config` over the settings defaults."""
    cfg = cfg if isinstance(cfg, dict) else {}
    enabled = bool(cfg.get("enabled", getattr(settings, "baseline_enabled", False)))
    starting = float(
        cfg.get(
            "starting_equity",
            getattr(settings, "baseline_starting_equity_per_strategy", 10_000.0),
        )
    )
    pause = float(
        cfg.get(
            "drawdown_pause_pct",
            getattr(settings, "baseline_book_drawdown_pause_pct", 0.25),
        )
    )
    return enabled, starting, pause


async def build_baseline_subsystem(
    *,
    state: Any,
    settings: Any,
    db: Any,
    orchestrator: Any,
    market_data: Any,
    anthropic: Any,
    finnhub: Any,
    audit_logger: Any,
    engine_state_repo: Any,
    starting_equity: float,
    drawdown_pause_pct: float,
) -> tuple[Any, Any, Any, Any]:
    """Build, warm and return (runner, book_manager, broker, trade_repo).

    Raises on failure (the caller decides what a failed build means). The
    strategies are FRESH instances filtered to what the primary orchestrator
    registered (P.97 A4 — the engines must not share strategy objects).
    """
    from app.db.repos.baseline_book_repo import BaselineBookRepo
    from app.db.repos.baseline_trade_repo import BaselineTradeRepo
    from app.modules.baseline.book_manager import BookManager
    from app.modules.baseline.runner import BaselineRunner
    from app.modules.market_data.baseline_broker import BaselineBroker
    from app.modules.strategies.registry import build_baseline_strategies

    book_repo = BaselineBookRepo(db)
    trade_repo = BaselineTradeRepo(db)
    # P.73 — the REAL market-data facade, so the shadow book marks open
    # virtual orders to actual market prices (a random walk before that made
    # every virtual P&L noise).
    broker = BaselineBroker(slippage_bps=5.0, market_data=market_data)
    book_manager = BookManager(
        book_repo=book_repo,
        trade_repo=trade_repo,
        broker=broker,
        starting_equity_per_strategy=starting_equity,
        tenant_id="default",
    )
    # P.97 A4 — the baseline gets its OWN strategy instances, stamped
    # engine_scope="baseline" so persisted state keys are namespaced per
    # engine. HELLO_WORLD + visual-only heartbeats stay excluded (P.61).
    strategies = build_baseline_strategies(
        settings, list(orchestrator.slots.keys())
    )
    # P.98 C — a restored virtual order may keep a registered MULTI_DAY hold
    # (up to 35 d) while the operator's toggle is on. P.98 review2 [K1] —
    # this governs LEGACY exports only (rows written before orders recorded
    # their own ceiling).
    try:
        from app.modules.risk.config import MAX_HOLD_CAP_MULTI_DAY_SECONDS

        if bool(getattr(settings, "honor_registered_holds_multi_day", True)):
            broker.restore_hold_cap_seconds = int(MAX_HOLD_CAP_MULTI_DAY_SECONDS)
    except Exception as e:  # noqa: BLE001
        log.warning("baseline.restore_cap_err", err=str(e))

    runner = BaselineRunner(
        broker=broker,
        book_manager=book_manager,
        book_repo=book_repo,
        trade_repo=trade_repo,
        strategies=strategies,
        market_data=market_data,
        anthropic=anthropic,
        finnhub=finnhub,
        audit_logger=audit_logger,
        engine_state_repo=engine_state_repo,
        tenant_id="default",
        drawdown_pause_pct=drawdown_pause_pct,
        # P.86 — baseline ENTRIES only during RTH outside DEMO (mirrors the
        # primary orchestrator's rth_only posture); exits/mark-to-market keep
        # processing off-hours.
        rth_only=((getattr(settings, "mode", None) or "PAPER").upper() != "DEMO"),
        # P.98 C — the SAME hold ceiling as the primary engine.
        honor_registered_holds_multi_day=bool(
            getattr(settings, "honor_registered_holds_multi_day", True)
        ),
    )
    await runner.warmup()
    # P.98 C — re-apply the operator's persisted risk flags onto the live
    # objects (idempotent; the authoritative restore runs from settings).
    try:
        from app.api.settings import apply_risk_flags

        _flags = await engine_state_repo.get("risk_flags")
        if _flags:
            state.baseline_runner = runner
            state.baseline_broker = broker
            apply_risk_flags(state, _flags)
    except Exception as e:  # noqa: BLE001
        log.warning("baseline.risk_flags_replay_err", err=str(e))
    return runner, book_manager, broker, trade_repo
