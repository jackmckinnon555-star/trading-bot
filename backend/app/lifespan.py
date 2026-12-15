"""Application lifespan — wires the FULL component graph in dependency order.

Per pivot plan §P.A: every component the rest of the app reads from
`app.state` is instantiated here. Reverse-order shutdown is critical.

Component graph (dependency-first):

    Database ─┬─▶ WriteQueue
              ├─▶ TradesRepo, SlippageRepo, EngineStateRepo,
              │   AuditLogRepo, FactorIcRepo
              └─▶ AuditLogger ─▶ (uses audit_repo)
    Broadcaster (independent)
    AlpacaClient ─▶ MarketData ─▶ SignalEngine
    YFinance/Finnhub/Anthropic/Flexis ─▶ MarketData
    PaperExecutor (alpaca + repos + broadcaster)
    Reconciler (alpaca + trades_repo + broadcaster)
    KillSwitch (alpaca + engine_state_repo + broadcaster)
    RiskSizer (config-only)
    RegimeHistory (db + broadcaster)
    AdaptiveLearner (engine_state_repo + factor_ic_repo)  → restore() on boot
    OptimizerRunner (engine_state_repo + broadcaster)     → restore() on boot
    IntradayMarginMonitor (in-memory)
    DailyLossBreaker (callbacks → wired AFTER engine)
    BotEngine (everything above)

When `settings.alpaca_key` is empty, every Alpaca-dependent component is
SKIPPED with a WARN log. The app still boots so the dashboard + REST work
in dev mode without broker credentials.
"""
from __future__ import annotations

import asyncio
import os
import time
from contextlib import asynccontextmanager, suppress
from datetime import UTC, datetime, timedelta
from typing import Any

import structlog
from fastapi import FastAPI

from app import paths
from app.db.bootstrap import bootstrap_database
from app.db.repos.audit_log_repo import AuditLogRepo
from app.db.repos.engine_state_repo import EngineStateRepo
from app.db.repos.factor_ic_repo import FactorIcRepo
from app.db.repos.risk_breaches_repo import RiskBreachesRepo
from app.db.repos.slippage_repo import SlippageRepo
from app.db.repos.tenant_repo import TenantRepo
from app.db.repos.trades_repo import TradesRepo
from app.db.session import Database
from app.db.write_queue import WriteQueue
from app.modules import secrets
from app.modules.adaptive.learner import AdaptiveLearner
from app.modules.audit.audit_logger import AuditLogger
from app.modules.executor.live_trading_lock import LiveTradingLock
from app.modules.market_data.anthropic_client import AnthropicClient
from app.modules.market_data.finnhub_client import FinnhubClient
from app.modules.market_data.flexis_client import FlexisClient
from app.modules.market_data.yfinance_client import YFinanceClient
from app.modules.optimizer.runner import OptimizerRunner
from app.modules.regime.history import RegimeHistory
from app.modules.risk.intraday_margin_monitor import IntradayMarginMonitor
from app.modules.risk.live_ceilings import LiveCeilingConfig
from app.ws.broadcaster import Broadcaster

# Default tenant for single-operator desktop installs. SaaS mode uses
# per-request tenant resolution and ignores this constant.
DEFAULT_TENANT_ID = "default"


def _effective_credentials(settings) -> dict[str, str]:
    """Resolve broker / LLM / news credentials with this priority:

      1. OS keychain (most secure; set via Settings UI)
      2. Process env / .env (dev fallback, still useful)

    Returns a dict with the canonical keyring names. Missing entries
    appear with empty strings.
    """
    out: dict[str, str] = {}
    for name in secrets.CRED_NAMES:
        kr_value = secrets.get(DEFAULT_TENANT_ID, name)
        if kr_value:
            out[name] = kr_value
            continue
        env_attr = name.lower()
        if name == "alpaca_data_plan":
            out[name] = getattr(settings, "alpaca_data_plan", "BASIC")
        else:
            # P.91 — `alpaca_live_key`/`alpaca_live_secret` fall through here
            # (config.py fields of the same name). The retired `alpaca_paper`
            # flag is deliberately NOT resolved anymore: the venue is derived
            # from MODE (see api.settings.resolve_trading_credentials).
            out[name] = getattr(settings, env_attr, "") or ""
    return out


log = structlog.get_logger("lifespan")


# ───────────────────── P.91 — the ONE LiveTradingLock ─────────────────────
#
# Constructed once per process (lifespan) and shared by reference with the
# executor, `POST /api/mode/live`, `GET /api/mode`, `/api/live-trading/*`
# and `/api/live-readiness`. soft_restart re-injects the SAME instance into
# the rebuilt executor and only invalidates its cache.

LIVE_ACCOUNT_PROBE_TTL_S = 20.0
LIVE_PROFILE_MAX_AGE_S = 24 * 3600.0
# P.105 D — gate 1 is re-evaluated on every LIVE submit, so a sustained DB
# fault would otherwise write one audit row per order attempt.
LIVE_TOGGLE_ERROR_AUDIT_INTERVAL_S = 600.0


def _account_usable_from_fields(
    *, status: Any, trading_blocked: Any, account_blocked: Any, equity: Any
) -> tuple[bool, str]:
    """Shared usability rule for gate 6 (live client OR verified profile)."""
    st = str(status or "").upper()
    if bool(trading_blocked) or bool(account_blocked):
        return False, "account BLOCKED by the broker"
    if st and st != "ACTIVE":
        return False, f"account status {st} (not ACTIVE)"
    try:
        eq = float(equity or 0.0)
    except Exception:
        eq = 0.0
    if eq <= 0.0:
        return False, "account equity not positive"
    return True, f"ACTIVE · equity ${eq:,.0f}"


def build_live_lock(app, engine_state_repo) -> LiveTradingLock:
    """Wire the seven-gate evaluator to REAL sources:

      gate 1 — env `LIVE_TRADING_ENABLED=1` / settings flag OR the persisted
               in-app toggle `engine_state.live_trading_enabled`
      gate 2 — a LIVE-slot key is saved AND `engine_state.live_key_verified`
               (stamped by the credential test against the real-money host)
               still matches that key's last-4
      gate 6 — the live account is usable: from `app.state.alpaca` when the
               running client's venue is "live" (≤20 s probe cache), else the
               verified profile from gate 2 when it is ≤24 h old
    Gates 3/4/5 are the flag files (paths.user_data_dir()).
    """

    def _env_override() -> bool:
        """P.105 review (critic) — the OUT-OF-APP enable signal.

        `settings.live_trading_enabled` is a pydantic field, so it is filled
        by `LIVE_TRADING_ENABLED` in the environment OR in a `.env` file,
        and pydantic accepts `true`/`yes`/`on` — none of which is the literal
        "1" the lock's own `os.getenv` check looks for. This used to be OR'd
        into `_live_enabled` below, so the gate credited it to the in-app
        toggle and the panel offered a Turn-off button that could not turn
        it off. Reported separately now, so the gate says which source.
        """
        settings = getattr(app.state, "settings", None)
        return bool(getattr(settings, "live_trading_enabled", False))

    def _clear_toggle_unreadable() -> None:
        # P.105 review — the flag is a CURRENT-state claim ("real-money
        # orders are refused"), so it must clear the moment the read works
        # again. Latched, one transient `database is locked` pinned a red
        # alert on the Go LIVE panel next to a green gate row for the rest
        # of the process's life — the panel contradicting itself.
        if getattr(app.state, "live_toggle_unreadable", None) is not None:
            app.state.live_toggle_unreadable = None
            log.info("live_lock.toggle_readable_again")

    async def _live_enabled() -> bool:
        # P.96 review — a storage error here used to be swallowed into
        # `return False`, so gate 1's P.95 fail-closed branch was DEAD in
        # production and an unreadable toggle rendered as the misleading
        # detail "not enabled" (telling the operator to flip a toggle that
        # may already be on). Let the exception PROPAGATE: the lock's
        # evaluation catches it into `toggle_err` and fails the gate with
        # the honest "the in-app LIVE toggle could not be read (...)".
        # Fail-closed either way — only the reason changes.
        v = await engine_state_repo.get("live_trading_enabled")
        # Reached only on a SUCCESSFUL read — so this is the honest place to
        # retract a previous "could not be read".
        _clear_toggle_unreadable()
        if isinstance(v, dict):
            return bool(v.get("enabled"))
        return v is True or str(v).strip().lower() in {"1", "true", "yes"}

    async def _key_verified() -> dict[str, Any] | None:
        settings = getattr(app.state, "settings", None)
        try:
            creds = _effective_credentials(settings)
        except Exception:
            return None
        live_key = (creds.get("alpaca_live_key") or "").strip()
        live_secret = (creds.get("alpaca_live_secret") or "").strip()
        if not live_key or not live_secret:
            return None
        try:
            v = await engine_state_repo.get("live_key_verified")
        except Exception:
            return None
        if not isinstance(v, dict):
            return None
        if str(v.get("key_last4") or "") != live_key[-4:]:
            return None
        # P.107 — the stamp matching the SAVED key is not enough. Replacing
        # the LIVE key while already in LIVE does not rebuild the engine, so
        # the running client keeps trading the OLD account while this gate
        # verifies the NEW key and gate 6 probes the old one. When a
        # live-venue client IS attached, the stamp must also describe the
        # account that client is actually on, or the gate has verified
        # something the engine is not using.
        alp = getattr(app.state, "alpaca", None)
        if alp is not None and getattr(app.state, "trading_venue", None) == "live":
            stamped_last4 = str(
                (v.get("profile") or {}).get("account_last4") or ""
            ).strip()
            running_last4 = ""
            try:
                _a = await asyncio.wait_for(alp.get_account(), timeout=10.0)
                running_last4 = str(
                    getattr(_a, "account_number", "") or ""
                ).strip()[-4:]
            except Exception as e:  # noqa: BLE001 — unreadable: do not
                # invent a mismatch, but do not paper over one either. The
                # account gate (6) independently fails on an unreadable
                # account, so the connect path is still refused.
                log.warning(
                    "live_lock.key_verified_account_probe_failed",
                    err=f"{type(e).__name__}",
                )
                return v
            if stamped_last4 and running_last4 and stamped_last4 != running_last4:
                log.error(
                    "live_lock.verified_key_is_not_the_running_account",
                    stamped_account_last4=stamped_last4,
                    running_account_last4=running_last4,
                    note=(
                        "the LIVE key was replaced without a restart - the "
                        "engine is still on the previous account"
                    ),
                )
                return None
        return v

    _acct_cache: dict[str, Any] = {"ts": 0.0, "val": None}

    async def _account_check() -> tuple[bool, str]:
        now = time.monotonic()
        cached = _acct_cache["val"]
        if cached is not None and (now - _acct_cache["ts"]) < LIVE_ACCOUNT_PROBE_TTL_S:
            return cached
        result: tuple[bool, str]
        alp = getattr(app.state, "alpaca", None)
        venue = getattr(app.state, "trading_venue", None)
        if alp is not None and venue == "live":
            try:
                acct = await asyncio.wait_for(alp.get_account(), timeout=10.0)
                result = _account_usable_from_fields(
                    status=getattr(acct, "status", None),
                    trading_blocked=getattr(acct, "trading_blocked", False),
                    account_blocked=getattr(acct, "account_blocked", False),
                    equity=getattr(acct, "equity", 0.0),
                )
            except Exception as e:  # noqa: BLE001
                result = (False, f"live account read failed ({type(e).__name__})")
        else:
            # Not connected to a live client (PAPER/DEMO, or LIVE dashboard-
            # only) → the verified profile from the credential test, if fresh.
            try:
                v = await engine_state_repo.get("live_key_verified")
            except Exception:
                v = None
            prof = v.get("profile") if isinstance(v, dict) else None
            fresh = False
            if isinstance(v, dict) and v.get("at"):
                try:
                    at = datetime.fromisoformat(str(v["at"]))
                    if at.tzinfo is None:
                        at = at.replace(tzinfo=UTC)
                    fresh = (datetime.now(UTC) - at).total_seconds() <= LIVE_PROFILE_MAX_AGE_S
                except Exception:
                    fresh = False
            if isinstance(prof, dict) and fresh:
                result = _account_usable_from_fields(
                    status=prof.get("status"),
                    trading_blocked=prof.get("trading_blocked"),
                    account_blocked=prof.get("account_blocked"),
                    equity=prof.get("equity"),
                )
            else:
                result = (
                    False,
                    "no recent live-account probe — press 'Test connection' on "
                    "the LIVE key (Settings → Credentials)",
                )
        _acct_cache["ts"] = now
        _acct_cache["val"] = result
        return result

    def _drop_account_cache() -> None:
        _acct_cache["ts"] = 0.0
        _acct_cache["val"] = None

    def _engine_killed() -> bool:
        """P.100 P0.5 — gate 7's probe. Reads `app.state` LATE so a
        `soft_restart` rebuild (which replaces the KillSwitch object) is
        followed automatically; the lock itself is built once and shared."""
        # P.100 review C02 — while a soft_restart is rebuilding the stack
        # the switch is torn down (None) or freshly built and not yet
        # re-killed. Reading "not killed" there let a real-money entry out
        # of the window. Gate 7 is ORDER-time only, so failing closed for the
        # few seconds of a rebuild costs nothing but an order.
        if getattr(app.state, "soft_restart_in_progress", False):
            return True
        ks = getattr(app.state, "kill_switch", None)
        return bool(getattr(ks, "killed", False))

    # P.105 D — an unreadable `engine_state.live_trading_enabled` fails gate 1
    # CLOSED (correct, and unchanged). But it is the ONE way LIVE can turn off
    # without the operator doing anything, and it looked identical to "never
    # enabled" everywhere except the gate's own detail string. Record it.
    # P.105 review — `None`, not 0.0. `time.monotonic()` counts from SYSTEM
    # boot, so a 0.0 sentinel means "audited at boot": the FIRST occurrence
    # was silently dropped whenever the machine had been up less than the
    # interval — which is exactly the auto-start-at-login case, and exactly
    # when a cold-boot `database is locked` is most likely.
    _toggle_err_audit: dict[str, float | None] = {"at": None}

    async def _on_toggle_error(err: str) -> None:
        app.state.live_toggle_unreadable = {
            "err": err,
            "at": datetime.now(UTC).isoformat(),
        }
        # Gate 1 is evaluated on every LIVE submit; audit at most once per
        # 10 minutes so a sustained DB fault cannot flood the chain.
        now = time.monotonic()
        last = _toggle_err_audit["at"]
        if last is not None and (now - last) < LIVE_TOGGLE_ERROR_AUDIT_INTERVAL_S:
            return
        _toggle_err_audit["at"] = now
        al = getattr(app.state, "audit_logger", None)
        if al is None:
            return
        with suppress(Exception):
            await al.record(
                action="LIVE_TRADING_TOGGLE_UNREADABLE",
                user="system",
                payload={
                    "err": err,
                    "note": (
                        "gate 1 is failing CLOSED because the persisted LIVE "
                        "toggle could not be read — this is not the operator "
                        "turning it off, and the stored setting is intact"
                    ),
                },
            )

    return LiveTradingLock(
        live_enabled=_live_enabled,
        env_override=_env_override,
        key_verified=_key_verified,
        account_check=_account_check,
        engine_killed=_engine_killed,
        on_invalidate=_drop_account_cache,
        on_toggle_error=_on_toggle_error,
    )


# P.62 — modes that run the daily-cache backfill loop. LIVE included so the
# daily-timeframe strategies have warm history if/when LIVE-promoted (they read
# the cache, never the websocket, so the WS-subscription cap is unaffected).
DAILY_CACHE_MODES = ("DEMO", "PAPER", "LIVE")


def _auto_kill_clear_decision(mode: str, kill_paused: Any) -> tuple[bool, str]:
    """P.60.A — decide whether a stuck `engine_state.kill_paused` should be
    auto-cleared on boot, and the audit label to use.

    - DEMO clears only its OWN stuck kill (virtual money): a DEMO-stamped
      row, or DEMO's rider on another mode's row (LIVE's included), which is
      popped with that mode's kill untouched. It never clears a kill
      stamped for another mode. An unstamped legacy row, which every mode
      honours, is still cleared as before.
    - PAPER clears ONLY an auto-TRIGGERED kill (drawdown throttle / daily-loss
      breaker, detected via `engaged_by` or the reason prefix) and NEVER an
      operator/manual kill — a deliberate operator kill survives a restart.
    - LIVE is never auto-cleared (real money; operator clears explicitly).

    Returns ``(clear_kill, label)``.
    """
    m = (mode or "PAPER").upper()
    label = (
        "DEMO_STUCK_KILL_CLEARED_ON_BOOT"
        if m == "DEMO"
        else "STUCK_AUTO_KILL_CLEARED_ON_BOOT"
    )
    d = kill_paused if isinstance(kill_paused, dict) else {}
    if not d.get("killed"):
        return (False, label)
    _stamp = str(d.get("mode") or "").upper()
    # P.101 review 18 — a DEMO boot never clears another mode's kill: the
    # sweep keeps that mode's drawdown tier (review 17), and clearing its kill
    # while keeping a DRAWDOWN_KILL tier left that mode, once switched back,
    # at the kill tier with its sleeves at 0 but no kill, which a later
    # step-down then resumed from without the kill ever re-engaging.
    if m == "DEMO" and _stamp and _stamp != "DEMO":
        # P.101 review 19 — except DEMO's OWN kill riding on that row: it is
        # cleared by popping the rider (`_boot_kill_row_after_clear`), the
        # row's own kill untouched. P.101 review 20 — a LIVE-stamped row
        # included: this now runs before the S04 return below, which kept
        # DEMO's rider on a LIVE row, so DEMO started killed on every launch.
        _riders = d.get("other_modes") or {}
        return (
            bool(isinstance(_riders, dict) and "DEMO" in _riders),
            label,
        )
    # P.100 review S04 — a kill stamped LIVE is lifted only from LIVE. A boot
    # in DEMO or PAPER must not sweep it away (the next switch to LIVE would
    # otherwise find the engine un-killed).
    if _stamp == "LIVE" and m != "LIVE":
        return (False, label)
    if m == "DEMO":
        return (True, label)
    if m != "PAPER":
        return (False, label)  # LIVE (or any other mode) never auto-clears
    # P.101 review 19 — a PAPER boot never lifts another mode's kill.
    if _stamp and _stamp != "PAPER":
        return (False, label)
    reason = str(d.get("reason") or "")
    engaged_by = str(d.get("engaged_by") or "").lower()
    is_manual = engaged_by == "operator"
    is_auto = (
        engaged_by in ("throttle", "breaker", "reconciler")
        or reason.startswith("drawdown_kill")
        or reason.startswith("DAILY_LOSS")
    )
    return (is_auto and not is_manual, label)


def _breaker_pair_mismatch(mode: str, broker: Any, breaker: Any) -> str | None:
    """P.101 review 20 (CRIT19-1) — a note when the running mode, the
    connected broker and the daily-loss breaker are not one account (a mode
    switch sets settings.mode seconds before soft_restart replaces the broker
    and the breaker). None when they agree or cannot be told apart."""
    from app.modules.market_data.broker_protocol import broker_mode_of

    if not mode or breaker is None:
        return None
    bm = getattr(breaker, "mode", None)
    if isinstance(bm, str) and bm and bm.upper() != mode:
        return (
            f"mode_mismatch: the running mode is {mode} but the daily-loss "
            f"breaker is the {bm.upper()} one"
        )
    am = broker_mode_of(broker)
    if am is not None and am != mode:
        return (
            f"mode_mismatch: the running mode is {mode} but the connected "
            f"broker is the {am} account"
        )
    return None


def _boot_kill_row_after_clear(
    row: Any, mode: str, label: str, *, now_iso: str
) -> dict[str, Any]:
    """P.101 review 19 — the `kill_paused` row a boot sweep writes when it
    clears THIS mode's kill (the THR-R18-2 rule for the boot path).

    - The row is stamped with ANOTHER mode: only this mode's rider is popped;
      the other mode's kill is untouched.
    - The row is this mode's own (or unstamped legacy): another mode's kill
      riding on it is promoted to the stamp (the newest one), instead of an
      unkilled row that erased it.
    - Otherwise: the unkilled row the sweep always wrote.
    """
    m = str(mode or "").upper()
    d = row if isinstance(row, dict) else {}
    stamp = str(d.get("mode") or "").upper()
    riders = {
        str(k).upper(): v
        for k, v in dict(d.get("other_modes") or {}).items()
        if isinstance(v, dict)
    }
    if stamp and stamp != m:
        riders.pop(m, None)
        kept = {k: v for k, v in d.items() if k != "other_modes"}
        if riders:
            kept["other_modes"] = riders
        return kept
    riders.pop(m, None)
    live = {k: v for k, v in riders.items() if v.get("killed")}
    if live:
        top, entry = sorted(
            live.items(), key=lambda kv: str(kv[1].get("ts") or "")
        )[-1]
        rest = {k: v for k, v in riders.items() if k != top}
        promoted: dict[str, Any] = {
            "killed": True,
            "reason": entry.get("reason"),
            "ts": entry.get("ts"),
            "mode": top,
        }
        if rest:
            promoted["other_modes"] = rest
        return promoted
    return {
        "killed": False,
        "reason": label,
        "ts": now_iso,
        "prior_reason": d.get("reason"),
    }


def _watermark_delay(
    last_run_iso: object,
    *,
    interval_s: float,
    first_boot_delay_s: float,
    now: datetime | None = None,
) -> float:
    """P.90 C7 — how long a periodic loop should sleep at boot.

    First-ever run keeps the designed boot delay (warmup reasons).
    Thereafter the delay is the REMAINDER of the interval since the
    persisted last run — an overdue loop fires after a short settle
    (120s floor) instead of waiting the full boot delay again on every
    keep-alive relaunch.
    """
    if not last_run_iso:
        return float(first_boot_delay_s)
    try:
        last = datetime.fromisoformat(str(last_run_iso))
        if last.tzinfo is None:
            last = last.replace(tzinfo=UTC)
        elapsed = ((now or datetime.now(UTC)) - last).total_seconds()
        return max(120.0, float(interval_s) - elapsed)
    except Exception:
        return float(first_boot_delay_s)


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = app.state.settings
    log.info(
        "startup.begin",
        debug=settings.debug,
        mode=settings.mode,
        live_enabled=settings.live_trading_enabled,
    )

    # ── 0. Bootstrap schema (idempotent: create_all on fresh, alembic on
    #      existing). Required for the packaged-app first run; harmless in
    #      dev where the operator already ran `alembic upgrade head`.
    try:
        bootstrap_result = await bootstrap_database(settings.database_url)
        log.info("startup.db_bootstrap", **bootstrap_result)
    except Exception as e:
        log.warning("startup.db_bootstrap_err", err=str(e))

    # ── 1. Database + WriteQueue ─────────────────────────────────────────
    db = await Database.connect(settings.database_url)
    await db.run_pragmas()
    write_queue = WriteQueue(db)
    await write_queue.start()
    app.state.db = db
    app.state.write_queue = write_queue
    log.info("startup.db_ready")

    # ── 2. Repos ─────────────────────────────────────────────────────────
    trades_repo = TradesRepo(db)
    slippage_repo = SlippageRepo(db)
    engine_state_repo = EngineStateRepo(db)
    audit_repo = AuditLogRepo(db)
    factor_ic_repo = FactorIcRepo(db)
    tenant_repo = TenantRepo(db)
    risk_breaches_repo = RiskBreachesRepo(db)
    # P.27.A — time-machine snapshot repo + writer + reader.
    from app.db.repos.snapshot_repo import SnapshotRepo
    from app.modules.learning.time_machine import (
        SnapshotWriter,
        TimeMachine,
    )
    snapshot_repo = SnapshotRepo(db)
    app.state.trades_repo = trades_repo
    app.state.slippage_repo = slippage_repo
    app.state.engine_state_repo = engine_state_repo
    app.state.audit_repo = audit_repo
    app.state.snapshot_repo = snapshot_repo
    app.state.factor_ic_repo = factor_ic_repo
    app.state.tenant_repo = tenant_repo
    app.state.risk_breaches_repo = risk_breaches_repo
    # P.92 Part B — the app's persistent memory of its own failures.
    from app.db.repos.incident_repo import IncidentRepo

    incident_repo = IncidentRepo(db)
    app.state.incident_repo = incident_repo
    # P.41.A.2 — agent_sessions persistence for the tool-use loop
    from app.db.repos.agent_session_repo import AgentSessionRepo
    app.state.agent_session_repo = AgentSessionRepo(db)
    # P.41.A.3 — agent_inbox for auto-captured 5xx/404 fix candidates
    from app.db.repos.agent_inbox_repo import AgentInboxRepo
    app.state.agent_inbox_repo = AgentInboxRepo(db)

    # P.F.4 — per-tenant orchestrator registry. Single-operator mode runs
    # one entry under 'default'; SaaS mode adds rows lazily as new
    # tenants make their first authenticated request. The legacy
    # `app.state.orchestrator` stays in place for the default tenant so
    # existing handlers work unchanged.
    app.state.tenant_orchestrators: dict[str, Any] = {}

    # Idempotently ensure the 'default' tenant row exists.
    try:
        await tenant_repo.upsert_default()
    except Exception as e:
        log.warning("startup.default_tenant_upsert_err", err=str(e))

    log.info("startup.repos_ready")

    # T1.0.3 — restore persisted mode across restarts. Env var still wins
    # at first boot, but once set via /api/mode/{x}, the choice persists
    # so demo doesn't silently revert to paper on app reopen.
    try:
        persisted_mode = await engine_state_repo.get("mode")
        if persisted_mode in {"DEMO", "PAPER", "LIVE"}:
            current = (settings.mode or "PAPER").upper()
            if current != persisted_mode:
                log.info(
                    "startup.mode_restored_from_engine_state",
                    persisted=persisted_mode,
                    env_setting=current,
                )
                settings.mode = persisted_mode
    except Exception:
        log.debug("startup.mode_restore_skipped", exc_info=True)

    # P.98 C (review) — restore the operator's persisted risk postures onto
    # SETTINGS before any engine is built. Every consumer is constructed from
    # settings (registry.build_orchestrator's sizing_flags, the baseline
    # runner + broker, every soft_restart rebuild), so this is the one place
    # a restart can honor the choice. It used to be replayed only inside the
    # optional baseline-subsystem block and only after orchestrator.start():
    # with the validation book off (the default) a hold-cap toggle the
    # operator had turned OFF silently came back ON on every relaunch.
    try:
        from app.modules.risk.config import risk_flags_onto_settings

        _persisted_risk_flags = await engine_state_repo.get("risk_flags")
        if risk_flags_onto_settings(settings, _persisted_risk_flags):
            log.info("startup.risk_flags_restored", flags=_persisted_risk_flags)
    except Exception:
        log.warning("startup.risk_flags_restore_err", exc_info=True)

    # ── 3. Broadcaster ───────────────────────────────────────────────────
    broadcaster = Broadcaster()
    app.state.broadcaster = broadcaster
    log.info("startup.broadcaster_ready")

    # ── 4. Audit logger (durable JSONL + DB rows; user-data-dir scoped) ──
    audit_logger = AuditLogger(audit_dir=paths.audit_dir(), audit_repo=audit_repo)
    await audit_logger.restore()
    app.state.audit_logger = audit_logger
    log.info("startup.audit_ready", last_hash=audit_logger._last_hash[:12])


    # P.27.A — wire the time-machine writer + reader. Writer needs the
    # adaptive_learner (for factor IC) which gets attached later in
    # lifespan; for now we wire with `adaptive_learner=None` and
    # patch later.
    snapshot_writer = SnapshotWriter(
        snapshot_repo=snapshot_repo,
        engine_state_repo=engine_state_repo,
        adaptive_learner=None,
    )
    time_machine = TimeMachine(
        snapshot_repo=snapshot_repo, audit_repo=audit_repo
    )
    app.state.snapshot_writer = snapshot_writer
    app.state.time_machine = time_machine

    # P.27.B — Tier 5 backtest validator + cache, plus Tier 2 param
    # tuner + walk-forward CV revert checker. The validator + cache
    # depend only on trades_repo + engine_state_repo + audit_logger
    # which are already wired here, so we can build them early.
    from app.modules.strategies.backtest_cache import BacktestCache
    from app.modules.strategies.backtest_validator import BacktestValidator
    from app.modules.strategies.param_tuner import ParamTuner
    from app.modules.strategies.walk_forward_cv import WalkForwardCv

    backtest_cache = BacktestCache(engine_state_repo=engine_state_repo)
    backtest_validator = BacktestValidator(
        trades_repo=trades_repo, cache=backtest_cache
    )
    param_tuner = ParamTuner(
        trades_repo=trades_repo,
        engine_state_repo=engine_state_repo,
        audit_logger=audit_logger,
        validator=backtest_validator,
        # P.55 — relaxed params are not auto-tuned outside LIVE.
        mode=(settings.mode or "LIVE"),
    )
    walk_forward_cv = WalkForwardCv(
        validator=backtest_validator,
        engine_state_repo=engine_state_repo,
        audit_logger=audit_logger,
        mode=(settings.mode or "LIVE"),
    )
    app.state.backtest_cache = backtest_cache
    app.state.backtest_validator = backtest_validator
    app.state.param_tuner = param_tuner
    app.state.walk_forward_cv = walk_forward_cv

    # P.27.C — drawdown throttle. Depends on equity_curve_repo + a
    # `sleeve_setter` (which we wire after sleeve_allocator exists)
    # + an optional kill_switch reference (also later). Build the
    # throttle now with placeholder None refs and patch them in once
    # those deps are constructed below.
    from app.db.repos.equity_curve_repo import EquityCurveRepo
    from app.modules.risk.drawdown_throttle import DrawdownThrottle

    equity_curve_repo = EquityCurveRepo(db)
    drawdown_throttle = DrawdownThrottle(
        equity_repo=equity_curve_repo,
        engine_state_repo=engine_state_repo,
        audit_logger=audit_logger,
        # P.46.G — mode-aware: in DEMO the level-3 DRAWDOWN_KILL
        # tier throttles sleeves to 0 + audits but does NOT engage
        # the persistent kill switch (which was locking the operator
        # out across boots).
        mode=(settings.mode or "PAPER"),
        # P.103 (S1) — skip while soft_restart or a mode switch rebuilds the
        # engine (read from app.state each run, so it follows every rebuild).
        rebuild_in_progress=lambda: bool(
            getattr(app.state, "soft_restart_in_progress", False)
            or getattr(app.state, "mode_switch_in_progress", 0)
        ),
        # P.69 — starting-equity anchor must match the series the throttle
        # measures DD against. The throttle now computes DD on the REAL
        # account_equity series (P.56, ~$92.6k in PAPER), so the anchor (used
        # by the min-peak guard + the absolute-loss audit math) must be the
        # real account baseline, NOT the $10k baseline-book figure — that
        # mismatch is what produced the bogus 88.65% drawdown on a flat
        # account. DEMO keeps its virtual-account starting equity.
        starting_equity=float(
            (
                getattr(settings, "demo_starting_equity", 50_000.0)
                if (settings.mode or "PAPER").upper() == "DEMO"
                else getattr(settings, "account_equity_baseline_default", 100_000.0)
            )
            or 100_000.0
        ),
        # orchestrator + kill_switch + sleeve_setter patched in later.
    )
    app.state.equity_curve_repo = equity_curve_repo
    app.state.drawdown_throttle = drawdown_throttle
    # P.77.0 — plain-English broker-health note for /api/health/summary
    # (set by the PAPER boot probe when the account is unusable; None = OK).
    app.state.broker_note = None

    # ── 5. Effective credentials: keyring overrides env (per T1.B). ──────
    # P.91 — one-shot migration of the retired `alpaca_paper` flag BEFORE
    # the credentials are read (a `false` flag + paper-slot key → the key
    # moves into the LIVE slot; see secrets.migrate_retired_credentials).
    credential_migration: dict = {}
    try:
        credential_migration = secrets.migrate_retired_credentials(
            DEFAULT_TENANT_ID
        )
    except Exception as e:  # noqa: BLE001 — never block boot
        log.warning("startup.credential_migration_err", err=str(e))
    app.state.credential_migration_note = (
        credential_migration.get("note")
        if credential_migration.get("migrated")
        else None
    )
    creds = _effective_credentials(settings)
    app.state.credentials_redacted = {
        k: ("…" + v[-4:] if v else "")
        for k, v in creds.items()
        if k not in {"alpaca_data_plan"}
    }
    keychain_ok, keychain_backend = secrets.keychain_available()
    app.state.keychain_status = {"ok": keychain_ok, "backend": keychain_backend}
    # P.55 — a public bind without the dashboard password means the
    # whole API is reachable unauthenticated. Loud warning, not a
    # block (LAN-only binds behind a firewall are a legitimate choice).
    if (settings.host or "127.0.0.1") not in ("127.0.0.1", "localhost") and not (
        getattr(settings, "dashboard_password", "") or ""
    ):
        log.warning(
            "startup.public_bind_without_password",
            host=settings.host,
            hint=(
                "HOST is not loopback and TRA_DASHBOARD_PASSWORD is unset — "
                "the dashboard + API are unauthenticated. Set a password "
                "before exposing this to a network."
            ),
        )
    log.info(
        "startup.credentials_resolved",
        keychain_ok=keychain_ok,
        keychain_backend=keychain_backend,
        alpaca_present=bool(creds.get("alpaca_key")),
        anthropic_present=bool(creds.get("anthropic_key")),
        finnhub_present=bool(creds.get("finnhub_key")),
    )

    # P.19.3 — auto-default to DEMO when there are no real credentials AND
    # the operator hasn't pinned a mode. The previous behavior was to default
    # to PAPER, which then failed silently because PaperExecutor needs
    # Alpaca credentials. The dashboard would render an empty trade log and
    # the operator had no path to "do something" without env-var setup.
    # Now: fresh boot with no setup → bot is autonomously trading in DEMO
    # within seconds. Operator can flip to PAPER any time via the mode
    # switcher in the header (or /api/mode/paper).
    has_alpaca = bool(creds.get("alpaca_key") and creds.get("alpaca_secret"))
    persisted_mode = None
    with suppress(Exception):
        persisted_mode = await engine_state_repo.get("mode")
    env_mode = os.environ.get("MODE", "").strip().upper()
    if (
        not has_alpaca
        and not env_mode
        and persisted_mode not in {"DEMO", "PAPER", "LIVE"}
        and (settings.mode or "").upper() != "DEMO"
    ):
        log.info(
            "startup.auto_demo_mode",
            reason="no_alpaca_creds_and_no_explicit_mode",
        )
        settings.mode = "DEMO"
        # P.101 review 20 (LOOPS19-6) — the param tuner, the walk-forward CV
        # and the drawdown throttle were built above with the mode from
        # before this step; they now run for the mode this process runs. The
        # wiring check reported the two learners on the wrong mode for the
        # whole run on every keyless boot, and the throttle read the PAPER
        # equity series (none: DEMO rows only), so it never evaluated.
        for _learner in (param_tuner, walk_forward_cv):
            with suppress(Exception):
                _learner.mode = "DEMO"
        with suppress(Exception):
            from app.modules.risk.drawdown_throttle import levels_for_mode

            drawdown_throttle.mode = "DEMO"
            drawdown_throttle.levels = tuple(levels_for_mode("DEMO"))
            drawdown_throttle.starting_equity = float(
                getattr(settings, "demo_starting_equity", 50_000.0) or 100_000.0
            )

    # ── 5a. P.46.D — DEMO orphan-trades sweep on boot ────────────────────
    # The primary `trades` table can accumulate OPEN rows whose virtual
    # fills never closed — strategies crash, the orchestrator pauses,
    # the app shuts down mid-position. In PAPER/LIVE the Reconciler
    # handles this by comparing to the actual broker. In DEMO there is
    # no real broker, so stuck OPEN virtual trades just pile up and
    # confuse the OPEN POSITIONS panel + orchestrator's list_open()
    # view forever. Mirror of the BaselineRunner orphan sweep
    # (P.45.Z): mark `demo-*` order-IDed OPEN trades older than 1h as
    # CANCELED with reason `ORPHANED_AT_RESTART_DEMO`.
    try:
        if (settings.mode or "PAPER").upper() == "DEMO":
            n_orphaned = await trades_repo.mark_orphaned_demo_open_as_canceled(
                older_than_seconds=3600
            )
            if n_orphaned > 0:
                log.warning(
                    "startup.demo_orphan_trades_cleaned",
                    count=n_orphaned,
                )
                try:
                    await audit_logger.record(
                        action="DEMO_ORPHAN_TRADES_CLEANED_ON_BOOT",
                        user="system",
                        payload={
                            "count": n_orphaned,
                            "reason": "ORPHANED_AT_RESTART_DEMO",
                            "older_than_seconds": 3600,
                        },
                    )
                except Exception:
                    log.exception("startup.demo_orphan_trades_audit_err")
    except Exception:
        log.exception("startup.demo_orphan_trades_sweep_err")

    # ── 5c. P.46.G — DEMO stuck kill_paused + drawdown_throttle_state sweep ─
    # The DrawdownThrottle level-3 (DRAWDOWN_KILL) tier persists its
    # state to `engine_state.drawdown_throttle_state` and the kill switch
    # state to `engine_state.kill_paused`. Pre-P.46.G, `compute_drawdown`
    # could produce impossible >100% DD values (peak=$102, current=-$36
    # → 135.6%), and the persisted state caused the kill to re-engage on
    # every boot. P.46.G adds a DEMO bypass to the throttle so the kill
    # switch will NOT be engaged in DEMO going forward, BUT operators
    # whose `kill_paused` state is already stuck from a pre-fix boot
    # need a sweep to clear it. Mirror of the P.45.AA kill-flag sweep
    # and P.46.D orphan-trades sweep.
    try:
        _mode_now = (settings.mode or "PAPER").upper()
        # P.60.A — extend the stuck-kill boot sweep to PAPER. DEMO clears
        # its own stuck kill (virtual money) and an unstamped legacy row;
        # another mode's kill on the shared row is kept (P.101 reviews
        # 19/20, _auto_kill_clear_decision). PAPER clears ONLY an
        # auto-TRIGGERED kill (drawdown throttle / daily-loss breaker) and
        # NEVER an operator/manual kill — so a deliberate operator kill
        # survives a restart. LIVE is never swept (real money; the
        # operator clears explicitly via Start / the kill-flag UI). The
        # operator hit this: a 24.8% give-back-from-peak fired the
        # (mis-calibrated, now-fixed) PAPER throttle and the kill persisted
        # across every boot. The PAPER_LEVELS recalibration stops the
        # false fire; this sweep clears any flag already stuck.
        if _mode_now in ("DEMO", "PAPER"):
            stuck_killed = await engine_state_repo.get("kill_paused")
            stuck_throttle = await engine_state_repo.get("drawdown_throttle_state")
            killed_dict = stuck_killed if isinstance(stuck_killed, dict) else {}
            clear_kill, label = _auto_kill_clear_decision(_mode_now, killed_dict)
            # P.90 B1 — the PAPER auto-clear is RETIRED. Its original
            # cause (the mis-calibrated throttle firing false kills) was
            # fixed in p41.6.7, and combined with the 2h keep-alive it
            # turned every PAPER kill into a ≤2h pause. One-shot
            # migration: the FIRST boot after upgrade may still clear a
            # stuck auto-kill left by the old era; the marker then makes
            # every later PAPER kill persist until the operator clears it
            # (Start button / kill-flag UI). DEMO keeps auto-clearing
            # (virtual money).
            if _mode_now == "PAPER":
                _retired = await engine_state_repo.get(
                    "paper_autokill_retired"
                )
                if _retired:
                    clear_kill = False
                else:
                    await engine_state_repo.set(
                        "paper_autokill_retired",
                        {"ts": datetime.now(UTC).isoformat()},
                    )
            cleared: list[str] = []
            payload: dict[str, Any] = {}
            if clear_kill:
                payload["kill_paused_prior"] = killed_dict
                # Use `set` with a value that flips killed → False
                # rather than delete (some downstream code reads
                # `kill_paused` and expects a dict shape).
                # P.101 review 19 — only THIS mode's kill: another mode's
                # kill on the same row (its stamp or a rider) is kept.
                await engine_state_repo.set(
                    "kill_paused",
                    _boot_kill_row_after_clear(
                        killed_dict,
                        _mode_now,
                        label,
                        now_iso=datetime.now(UTC).isoformat(),
                    ),
                )
                cleared.append("kill_paused")
            throttle_active = (
                isinstance(stuck_throttle, dict)
                and stuck_throttle.get("active_level") in {
                    "DRAWDOWN_KILL",
                    "DRAWDOWN_THROTTLE_25PCT",
                    "DRAWDOWN_THROTTLE_50PCT",
                }
            )
            # DEMO resets the throttle whenever it's active; PAPER only when
            # it also cleared the auto-kill (don't disturb a manual-kill book).
            # P.101 review 17 — only this mode's stored tier (or an unstamped
            # legacy one): a DEMO launch erased a LIVE or PAPER tier stored
            # on the same key, and after switching back that mode traded at
            # full size until its throttle re-engaged.
            _tier_stamp = (
                str(stuck_throttle.get("mode") or "").upper()
                if isinstance(stuck_throttle, dict) else ""
            )
            if _tier_stamp and _tier_stamp != _mode_now:
                throttle_active = False
            if throttle_active and (_mode_now == "DEMO" or clear_kill):
                payload["drawdown_throttle_state_prior"] = stuck_throttle
                await engine_state_repo.set(
                    "drawdown_throttle_state",
                    {
                        "active_level": None,
                        "engaged_at": None,
                        "pre_throttle_sleeves": {},
                        "consecutive_recovery_evals": 0,
                        "current_dd_pct": 0.0,
                        "peak_combined_pnl": 0.0,
                        "_reset_reason": label,
                    },
                )
                cleared.append("drawdown_throttle_state")
            if cleared:
                log.warning(
                    "startup.stuck_kill_cleared",
                    mode=_mode_now,
                    cleared=cleared,
                )
                try:
                    await audit_logger.record(
                        action=label,
                        user="system",
                        payload={
                            "cleared_keys": cleared,
                            "mode": _mode_now,
                            **payload,
                        },
                    )
                except Exception:
                    log.exception("startup.stuck_kill_audit_err")
    except Exception:
        log.exception("startup.stuck_kill_sweep_err")

    # ── 5b. P.45.AA — DEMO kill-flag sweep on boot ───────────────────────
    # The live-trading kill flag (`data/live_trading_kill.flag`) is a
    # real-money safety device written by `DailyLossBreaker` when daily
    # P&L breaches the -7% or -10% tiers. In DEMO mode it has no
    # semantics — virtual money, no real risk — and only confuses the
    # operator (they see a 7-day lockdown in the UI with no way to
    # explain it). Pre-p41.5.8 the breaker wrote the flag in every
    # mode; combined with the p41.5.7-era 100x over-leverage baseline
    # sizing bug, operators ended up with stale lockdown flags they
    # could not clear. Sweep the flag on DEMO boot and audit the
    # cleanup so the operator sees what happened.
    #
    # Placed AFTER the auto-DEMO assignment above so a fresh boot with
    # no creds (which routes to DEMO) clears the flag too.
    try:
        # P.91 — the flag files live under `paths.user_data_dir()` now;
        # resolve through the module helpers (which honor the test-time
        # module-attribute overrides) rather than a CWD-relative constant.
        from app.modules.executor import live_trading_lock as _ltl
        _mode_at_boot = (settings.mode or "PAPER").upper()
        # P.91 — a pre-P.91 build wrote the kill flag CWD-relative; copy an
        # active legacy flag forward ONCE so a real-money lockout is never
        # silently lost by the path move (PAPER/LIVE only — DEMO clears).
        if _mode_at_boot != "DEMO":
            try:
                if _ltl.migrate_legacy_kill_flag():
                    await audit_logger.record(
                        action="LEGACY_KILL_FLAG_MIGRATED",
                        user="system",
                        payload={
                            "dst": str(_ltl.kill_flag_file()),
                            "mode": _mode_at_boot,
                        },
                    )
            except Exception as e:  # noqa: BLE001
                log.warning("startup.legacy_kill_flag_migrate_err", err=str(e))
        _kill_flag_path = _ltl.kill_flag_file()
        _kf_meta = (
            _ltl.LiveTradingLock.read_kill_flag_meta()
            if _mode_at_boot == "DEMO" else None
        )
        if _kf_meta is not None and str(_kf_meta.get("mode") or "").upper() == "LIVE":
            # P.91 review B2-23 — a flag the LIVE breaker wrote is a
            # real-money 24h/7d lockout. A DEMO relaunch must NOT erase it
            # (the operator could otherwise clear a LIVE lockout by
            # bouncing through DEMO). Leave it; it has no effect on DEMO
            # trading, and it will still bind the moment they return to LIVE.
            log.warning(
                "startup.demo_kill_flag_preserved_live",
                path=str(_kill_flag_path),
                meta={k: v for k, v in _kf_meta.items() if k != "raw"},
            )
            try:
                await audit_logger.record(
                    action="DEMO_KILL_FLAG_PRESERVED_LIVE",
                    user="system",
                    payload={
                        "path": str(_kill_flag_path),
                        "until": _kf_meta.get("until"),
                        "tier": _kf_meta.get("tier"),
                        "written_mode": "LIVE",
                        "mode": _mode_at_boot,
                        "note": "LIVE-written kill flag left in place by the DEMO boot sweep",
                    },
                )
            except Exception as e:
                log.warning("startup.demo_kill_flag_preserve_audit_err", err=str(e))
        elif _kf_meta is not None:
            meta = _kf_meta
            log.warning(
                "startup.demo_kill_flag_clearing",
                path=str(_kill_flag_path),
                meta={k: v for k, v in meta.items() if k != "raw"},
            )
            _ltl.LiveTradingLock.clear_kill_flag()
            try:
                await audit_logger.record(
                    action="DEMO_KILL_FLAG_CLEARED_ON_BOOT",
                    user="system",
                    payload={
                        "path": str(_kill_flag_path),
                        "until": meta.get("until"),
                        "tier": meta.get("tier"),
                        "reason": meta.get("reason"),
                        "loss_pct": meta.get("loss_pct"),
                        "written_at": meta.get("written_at")
                        or meta.get("written_at_mtime"),
                        "mode": _mode_at_boot,
                    },
                )
            except Exception as e:
                log.warning("startup.demo_kill_flag_audit_err", err=str(e))
    except Exception as e:
        log.warning("startup.demo_kill_flag_sweep_err", err=str(e))

    # ── P.95 — clear an EXPIRED kill flag in any mode ────────────────────
    # An expired flag already passes gate 5 ("expired - ok to clear"), so
    # this changes no gate outcome. It clears a stale artifact that would
    # otherwise sit in the Go LIVE panel indefinitely, training the
    # operator to read a warning row as normal. An ACTIVE flag is NEVER
    # auto-cleared in any mode - that is the whole point of the flag.
    try:
        import app.modules.executor.live_trading_lock as _ltl2

        _meta = _ltl2.LiveTradingLock.read_kill_flag_meta()
        if isinstance(_meta, dict) and _meta.get("expired") is True:
            log.info(
                "startup.expired_kill_flag_cleared",
                until=_meta.get("until"),
                tier=_meta.get("tier"),
            )
            _ltl2.LiveTradingLock.clear_kill_flag()
            with suppress(Exception):
                await audit_logger.record(
                    action="EXPIRED_KILL_FLAG_CLEARED_ON_BOOT",
                    user="system",
                    payload={
                        "until": _meta.get("until"),
                        "tier": _meta.get("tier"),
                        "reason": _meta.get("reason"),
                        "loss_pct": _meta.get("loss_pct"),
                        "note": (
                            "the flag had already lapsed, so gate 5 was "
                            "passing; cleared so the panel stops showing a "
                            "stale warning row"
                        ),
                    },
                )
    except Exception as e:  # noqa: BLE001
        log.warning("startup.expired_kill_flag_sweep_err", err=str(e))

    # ── 5.5b. P.105 C — is this process reading REDIRECTED state?
    # The installed app never sets TRA_DATA_DIR or DATABASE_URL, so either
    # one on a frozen build means someone pointed it at a different database
    # / data folder. The P.99 isolation guard returns early for frozen
    # builds, so the app accepts the redirect silently and then renders the
    # resulting virgin gates as the truth — which reads exactly like "the
    # LIVE toggle I set has reverted". Never refuse the boot (cloud and
    # headless deploys set these legitimately); just never present
    # redirected state as normal.
    app.state.state_redirect_note = None
    try:
        _redirect_note = paths.state_redirect_note()
        if _redirect_note:
            app.state.state_redirect_note = _redirect_note
            log.warning(
                "startup.state_redirected",
                env=paths.redirected_state_env(),
                note=_redirect_note,
            )
            if audit_logger is not None:
                with suppress(Exception):
                    await audit_logger.record(
                        action="STATE_REDIRECTED",
                        user="system",
                        payload={
                            "env": paths.redirected_state_env(),
                            "note": _redirect_note,
                        },
                    )
    except Exception as e:  # noqa: BLE001 — a diagnostic must never block boot
        log.warning("startup.state_redirect_check_err", err=str(e))

    # ── 5.6. P.91 — the ONE LiveTradingLock (before the broker block so it
    # can be injected into the executor). Shared by reference everywhere.
    app.state.live_lock = build_live_lock(app, engine_state_repo)
    log.info("startup.live_lock_ready")

    # ── 5.7. P.91 — LIVE limits + intraday margin monitor, ALSO before the
    # broker block so the executor + orchestrator hold the SAME instances
    # (`PUT /api/risk/live-limits` mutates `app.state.live_ceiling_config`
    # in place; the executor sees the edit on its next submit). Persisted
    # operator config in engine_state["live_limits"]; settings seed the
    # defaults (max_concurrent_positions_live + pdt_rule_active — both had
    # zero readers on the submit path before this).
    _limits_defaults = LiveCeilingConfig.defaults_from_settings(settings)
    _limits_raw = None
    with suppress(Exception):
        _limits_raw = await engine_state_repo.get("live_limits")
    app.state.live_ceiling_config = LiveCeilingConfig.from_dict(
        _limits_raw if isinstance(_limits_raw, dict) else None,
        defaults=_limits_defaults,
    )
    intraday_margin = IntradayMarginMonitor(
        intraday_max_ratio=4.0,
        pdt_rule_active=app.state.live_ceiling_config.pdt_rule_active,
    )
    app.state.intraday_margin = intraday_margin
    log.info(
        "startup.live_limits_ready",
        limits=app.state.live_ceiling_config.to_dict(),
        persisted=bool(_limits_raw),
    )

    # ── 5.8. P.91 review C11 — LiveRampAllocator ALSO before the broker
    # block. It used to be built only inside the broker block, so a
    # dashboard-only boot (LIVE mode with no live key yet — the exact
    # "connect only" day-1 state) left `app.state.live_ramp` unset; the
    # Live Readiness surface + `guarded_enable` (ramp start on enable) +
    # the ramp endpoints all read it. Restored from engine_state so a
    # restart preserves week-2/3 progression; configured week_caps win.
    from app.modules.strategies.live_ramp import LiveRampAllocator

    def _build_live_ramp(ramp_raw):
        ramp = LiveRampAllocator.restore(ramp_raw)
        try:
            week_caps = list(
                getattr(settings, "live_ramp_week_caps", None) or ramp.week_caps
            )
            if week_caps:
                ramp.week_caps = tuple(float(x) for x in week_caps)
        except Exception:
            pass
        return ramp

    _ramp_raw = None
    with suppress(Exception):
        _ramp_raw = await engine_state_repo.get("live_ramp_state")
    app.state.live_ramp = _build_live_ramp(_ramp_raw)
    log.info(
        "startup.live_ramp_ready",
        strategies=len(app.state.live_ramp.states),
        week_caps=list(app.state.live_ramp.week_caps),
    )

    # ── 6. External data clients (degrade gracefully if keys missing) ────
    yfinance = YFinanceClient()
    finnhub = FinnhubClient(api_key=creds.get("finnhub_key") or None)
    anthropic = AnthropicClient(api_key=creds.get("anthropic_key") or None)
    flexis = FlexisClient(api_key=creds.get("flexis_key") or None)
    app.state.yfinance = yfinance
    app.state.anthropic = anthropic
    app.state.finnhub = finnhub
    app.state.flexis = flexis

    # P.27.A — wire AnthropicClient's per-feature cost recorder. Every
    # `synthesize(..., feature=...)` call now lands in the daily-spend
    # bucket scoped to that feature, which the LlmCostGovernor reads.
    from datetime import date as _date_t

    from app.modules.strategies.llm_cost_governor import (
        record_daily_spend as _record_daily_spend,
    )

    # P.101 — concurrent LLM calls (a support-agent diagnosis while a why-pnl
    # paragraph lands) did an UNLOCKED read-modify-write of this record, so
    # one call's spend could overwrite the other's.
    _spend_lock = asyncio.Lock()

    async def _record_anthropic_cost(
        feature: str, usd: float, today: _date_t
    ) -> None:
        async with _spend_lock:
            await _record_daily_spend(
                engine_state_repo, feature=feature, usd=usd, today=today
            )

    anthropic.set_cost_recorder(_record_anthropic_cost)
    # P.31 F8 — expose the recorder closure on app.state so the
    # /api/settings/credentials POST handler can re-attach it after
    # hot-swapping AnthropicClient when the key changes.
    app.state._anthropic_cost_recorder = _record_anthropic_cost

    # P.C.S1 — EDGAR client + event router. Both are optional; the
    # router degrades cleanly when neither source is wired.
    edgar = None
    event_router = None
    edgar_ua = (getattr(settings, "edgar_user_agent", "") or "").strip()
    if edgar_ua and "@" in edgar_ua:
        try:
            from app.modules.market_data.edgar_client import EdgarClient
            from app.paths import user_data_dir

            edgar = EdgarClient(
                user_agent=edgar_ua,
                cik_cache_path=user_data_dir() / "research" / "cik_ticker.json",
            )
            log.info("startup.edgar_ready", user_agent=edgar_ua)
        except Exception as e:
            log.warning("startup.edgar_skipped", err=str(e))
            edgar = None
    else:
        log.info(
            "startup.edgar_skipped",
            reason="EDGAR_USER_AGENT not set (must include contact email)",
        )

    # P.53 — default the news watchlist to the scan universe so a
    # Finnhub key alone is enough to start news polling (the empty-list
    # default used to silently disable it).
    watchlist = list(
        getattr(settings, "event_router_news_watchlist", []) or []
    )
    if not watchlist:
        from app.modules.strategies.momentum_demo import _DEMO_UNIVERSE

        watchlist = list(_DEMO_UNIVERSE)
    finnhub_enabled = bool(creds.get("finnhub_key")) and bool(watchlist)
    if edgar is not None or finnhub_enabled:
        from app.modules.market_data.event_router import EventRouter

        event_router = EventRouter(
            edgar=edgar,
            finnhub=finnhub if finnhub_enabled else None,
            watchlist=watchlist,
        )
        log.info(
            "startup.event_router_ready",
            edgar_wired=edgar is not None,
            finnhub_news_wired=event_router.finnhub is not None,
            watchlist_size=len(watchlist),
        )

    app.state.edgar = edgar
    app.state.event_router = event_router

    log.info(
        "startup.external_clients_ready",
        finnhub_enabled=bool(creds.get("finnhub_key")),
        anthropic_enabled=bool(creds.get("anthropic_key")),
        flexis_enabled=bool(creds.get("flexis_key")),
        edgar_enabled=edgar is not None,
        event_router_enabled=event_router is not None,
    )

    # ── 6. Alpaca + MarketData (broker-dependent — gated on credentials) ─
    # P.14 F13 — DEMO + LIVE is a configuration error; refuse to boot
    # rather than silently letting virtual fills coexist with real-money
    # ramp settings.
    if (
        (settings.mode or "").upper() == "DEMO"
        and getattr(settings, "live_trading_enabled", False)
    ):
        raise RuntimeError(
            "Configuration conflict: MODE=DEMO and LIVE_TRADING_ENABLED=1 "
            "are mutually exclusive. Set MODE=PAPER or "
            "LIVE_TRADING_ENABLED=0 (recommended for first 90 days)."
        )

    alpaca = None
    market_data = None
    paper_executor = None
    reconciler = None
    kill_switch = None
    signal_engine = None
    sizer = None
    orchestrator = None
    sleeve_allocator = None

    # P.13.1 T1.0 — DEMO mode: substitute DemoBroker for AlpacaClient so
    # the orchestrator runs unchanged on virtual fills. PAPER / LIVE
    # require Alpaca creds.
    is_demo = (settings.mode or "").upper() == "DEMO"

    # P.91 — the trading credential + VENUE are resolved together from
    # MODE (PAPER → paper slot or the built-in paper key, paper=True;
    # LIVE → the LIVE slot only, paper=False). The retired `alpaca_paper`
    # flag is never read. In DEMO the user's PAPER-slot key doubles as
    # the data-feed key (data_only client below), so keep it visible.
    alpaca_data_plan = creds.get("alpaca_data_plan", "BASIC") or "BASIC"
    trading_venue: str | None = None
    if is_demo:
        alpaca_key = creds.get("alpaca_key", "")
        alpaca_secret = creds.get("alpaca_secret", "")
        alpaca_paper = True
        credential_origin = "user" if (alpaca_key and alpaca_secret) else None
    else:
        from app.api.settings import resolve_trading_credentials

        _tc = resolve_trading_credentials(settings, settings.mode or "PAPER")
        alpaca_key, alpaca_secret = _tc.key, _tc.secret
        alpaca_paper = _tc.paper
        credential_origin = _tc.origin
        trading_venue = _tc.venue
        if _tc.origin == "builtin":
            # P.54 — keyless PAPER boots on the built-in shared paper key
            # (the runtime DEMO→PAPER switch worked; the next-morning boot
            # did not, until this fallback). The bundled key is a PAPER key
            # on the free data plan → force IEX. LIVE never falls back.
            alpaca_data_plan = "BASIC"
            log.info("startup.paper_builtin_credentials")
        elif not _tc.present and (settings.mode or "").upper() == "LIVE":
            app.state.broker_note = (
                "LIVE mode, but no LIVE-account key is saved — the app is "
                "dashboard-only. Add your live key under Settings → "
                "Credentials → LIVE account (the paper slot and the "
                "built-in key are paper-only)."
            )
            log.warning("startup.live_no_live_slot_key")

    can_boot_broker = is_demo or (alpaca_key and alpaca_secret)

    if can_boot_broker:
        try:
            from app.modules.executor.kill_switch import KillSwitch
            from app.modules.executor.paper import PaperExecutor
            from app.modules.executor.reconciler import Reconciler
            from app.modules.market_data.aggregator import MarketData
            from app.modules.market_data.alpaca_client import (
                AlpacaClient,
                BrokerAccountUnusable,
            )
            from app.modules.market_data.demo_broker import DemoBroker
            from app.modules.signals.aggregator import SignalEngine
            # P.53 — individual strategy imports moved into
            # app/modules/strategies/registry.py (single source of
            # truth shared with soft_restart).
            from app.modules.strategies.sleeve_allocator import SleeveAllocator

            if is_demo:
                # P.49 — DEMO real-time DATA feed. Build a DATA-ONLY
                # AlpacaClient (no TradingClient, can never place orders)
                # so DEMO shows live IEX prices out of the box. Precedence:
                #   user's own Alpaca key (best — their own quota) →
                #   bundled paper DATA key (builtin_data_credentials) →
                #   None (DemoBroker falls back to yfinance, then synthetic).
                # The built-in key lives on a SEPARATE channel (never in
                # `creds`), so it does NOT make `has_alpaca` true and does
                # NOT flip the app out of auto-DEMO.
                alpaca_data_client = None
                data_origin = None
                _dk, _ds = (
                    (alpaca_key, alpaca_secret)
                    if (alpaca_key and alpaca_secret)
                    else (None, None)
                )
                if _dk:
                    data_origin = "user"
                else:
                    from app.defaults import builtin_data_credentials

                    _bk, _bs = builtin_data_credentials()
                    if _bk and _bs:
                        _dk, _ds, data_origin = _bk, _bs, "builtin"
                if _dk and _ds:
                    try:
                        alpaca_data_client = AlpacaClient(
                            api_key=_dk,
                            secret_key=_ds,
                            paper=True,
                            data_feed="iex",
                            data_only=True,
                        )
                        log.info(
                            "startup.demo_alpaca_data_wired", origin=data_origin
                        )
                    except Exception as e:
                        log.warning(
                            "startup.demo_alpaca_data_skipped", err=str(e)
                        )
                        alpaca_data_client = None
                        data_origin = None

                # DemoBroker implements the AlpacaClient interface so
                # MarketData / PaperExecutor / Reconciler don't change.
                # P.44/P.49 — prefer the real-time Alpaca DATA feed for
                # prices; yfinance (~15-min delayed) is the fallback;
                # synthetic walk is the last resort. The real strategies
                # make the trades they'd make live, filled virtually.
                alpaca = DemoBroker(
                    starting_equity=settings.demo_starting_equity,
                    poll_seconds=settings.demo_poll_seconds,
                    slippage_bps=settings.demo_slippage_bps,
                    replay_loop=settings.demo_replay_loop,
                    yfinance=yfinance,
                    alpaca_data=alpaca_data_client,
                    real_refresh_interval_s=float(
                        getattr(settings, "demo_alpaca_refresh_seconds", 60)
                    ),
                )
                log.info(
                    "startup.demo_broker_built",
                    starting_equity=settings.demo_starting_equity,
                    real_data=True,
                    data_origin=data_origin or "yfinance",
                )
            else:
                alpaca = AlpacaClient(
                    api_key=alpaca_key,
                    secret_key=alpaca_secret,
                    paper=alpaca_paper,
                    data_feed=(
                        "sip"
                        if alpaca_data_plan in {"ALGO_TRADER_PLUS", "ELITE"}
                        else "iex"
                    ),
                )
                # P.77.0 — one-shot boot probe. If the broker account exists
                # but has NO usable money fields (BrokerAccountUnusable), say
                # so ONCE, loudly, and surface it on /api/health/summary as
                # `broker_note` — instead of the silent per-call TypeError
                # flood that stalled all sizing in July 2026. Any other
                # exception (DNS blip at boot) keeps the existing resilience:
                # log + continue; the P.77.0 last-known-equity fallbacks keep
                # sizing + the breaker alive until the broker recovers.
                try:
                    _probe_acct = await asyncio.wait_for(
                        alpaca.get_account(), timeout=10.0
                    )
                    log.info(
                        "startup.broker_account_probe_ok",
                        equity=_probe_acct.equity,
                    )
                except BrokerAccountUnusable as e:
                    log.error(
                        "startup.paper_builtin_account_unusable", err=str(e)
                    )
                    app.state.broker_note = (
                        "Broker account unavailable — the trading account "
                        "returned no usable balance. Sizing uses the last "
                        "known equity until it recovers."
                    )
                except Exception as e:
                    log.warning(
                        "startup.broker_account_probe_failed", err=str(e)
                    )
            market_data = MarketData(
                alpaca=alpaca,
                yfinance=yfinance,
                finnhub=finnhub,
                anthropic=anthropic,
                flexis=flexis,
            )
            paper_executor = PaperExecutor(
                alpaca=alpaca,
                trades=trades_repo,
                slippage=slippage_repo,
                broadcaster=broadcaster,
                # P.26 shadow-DEMO — pass runtime mode so DEMO trades
                # get tagged `source='DEMO'`.
                mode=settings.mode,
                # P.91 — every LIVE submit consults the ONE seven-gate lock.
                live_lock=app.state.live_lock,
                # P.91 — the SHARED operator-editable LIVE limits + margin
                # monitor (§5.7). Before this the executor self-built
                # defaults and app.state's config/monitor were inert.
                live_ceilings=app.state.live_ceiling_config,
                intraday_margin=app.state.intraday_margin,
                # P.91 — executor-side LIVE safety audits (account blocked /
                # venue mismatch / PDT headroom).
                audit_logger=audit_logger,
                # P.91 Batch 7 review — DB-backed LIVE daily counters so a
                # restart mid-session cannot reset max_trades_per_day /
                # the daily $-risk cap to zero.
                engine_state_repo=engine_state_repo,
            )
            # In DEMO mode there's no real broker to reconcile against;
            # virtual fills are recorded directly via the on_fill callback.
            if is_demo:
                reconciler = None
            else:
                reconciler = Reconciler(
                    alpaca=alpaca,
                    trades=trades_repo,
                    broadcaster=broadcaster,
                    interval_seconds=settings.reconciler_period_seconds,
                    # P.91 Batch 4 review R6 — an ADOPTED own fill must be
                    # tagged with the book it belongs to, or a LIVE position
                    # recovered here is written as PAPER and never counts
                    # toward the LIVE concurrent cap or PDT headroom.
                    mode=settings.mode,
                    # P.91 Batch 5 - the built-in paper key is SHARED, so
                    # other installs' fills legitimately belong in the
                    # trade log as external activity. The operator's OWN
                    # key means the pre-existing history is their own
                    # manual trading -- ingest only what happens from the
                    # moment this install first saw the account.
                    own_account=(credential_origin != "builtin"),
                    # P.80 — fill-sync / never-filled / external-fill actions
                    # now land in the audit log → LIVE DECISIONS.
                    audit_logger=audit_logger,
                    # P.82 — recovered entry fills record realized slippage
                    # (the dead shared-account stream left slippage_log empty).
                    slippage_repo=slippage_repo,
                    # P.90 review — persist liquidation order ids so the B3
                    # own-order filter still recognizes this install's OWN
                    # close fills after a restart (the AlpacaClient set is
                    # memory-only).
                    engine_state_repo=engine_state_repo,
                )
            kill_switch = KillSwitch(
                alpaca=alpaca,
                engine_state_repo=engine_state_repo,
                broadcaster=broadcaster,
                # P.90 A4 — own-book scoping: a kill flattens only THIS
                # install's positions on the shared paper account.
                trades_repo=trades_repo,
                # P.91 Batch 5 §F — lets the cancel pass recognize OUR
                # bracket child legs (broker-generated UUID coids) so it
                # can stop cancelling the operator's manual orders
                # without breaking its own flatten.
                executor=paper_executor,
                # P.100 P0.3 — scope the OPEN-book read to the running
                # mode, so a LIVE kill can never submit a real-money close
                # for a row another mode left open.
                mode=(settings.mode or "PAPER"),
                # P.100 verification V11 — the switch audits its own
                # incomplete flatten, whoever engaged it.
                audit_logger=audit_logger,
            )
            signal_engine = SignalEngine(market_data=market_data)
            # P.12.1 T1.A — SmartSizer is the active sizer. Vol-target +
            # drawdown haircut + correlation kill + cost-vs-edge gate.
            # Set settings.smart_sizer_enabled=False for an emergency
            # rollback to the legacy fixed-fractional RiskSizer.
            # P.53 — sizer selection lives in the shared registry so
            # soft_restart builds the identical sizer (it used to
            # hardcode RiskSizer).
            from app.modules.strategies.registry import build_sizer

            sizer = build_sizer(settings)
            sleeve_allocator = SleeveAllocator()

            # P.G — LiveRampAllocator. P.91 review C11 — built ONCE in
            # §5.8 (before the broker block) so it exists on dashboard-only
            # boots too; the broker block just reuses that instance (the
            # orchestrator + executor must hold the SAME object the ramp
            # endpoints mutate).
            live_ramp = getattr(app.state, "live_ramp", None)
            if live_ramp is None:  # defensive — §5.8 always sets it
                live_ramp = _build_live_ramp(None)
                app.state.live_ramp = live_ramp

            # P.41.E E9 — emit-rate watchdog. Wired before orchestrator
            # so we can pass it in. disable_callback closes over the
            # orchestrator instance via a lambda below; audit_callback
            # routes through audit_logger.
            from app.modules.strategies.emit_watchdog import EmitWatchdog

            _emit_watchdog_holder: dict[str, Any] = {"orchestrator": None}

            def _watchdog_disable(strategy_id: str, reason: str) -> None:
                orch = _emit_watchdog_holder.get("orchestrator")
                if orch is not None:
                    with suppress(Exception):
                        orch.disable(strategy_id, reason=reason)

            async def _watchdog_audit(action: str, user: str, payload: dict) -> None:
                if audit_logger is not None:
                    with suppress(Exception):
                        await audit_logger.record(
                            action=action, user=user, payload=payload
                        )

            emit_watchdog = EmitWatchdog(
                window_seconds=float(
                    os.environ.get("TRA_EMIT_WATCHDOG_WINDOW_S", "60")
                ),
                default_cap=int(
                    os.environ.get("TRA_EMIT_WATCHDOG_CAP", "100")
                ),
                cool_off_seconds=float(
                    os.environ.get(
                        "TRA_EMIT_WATCHDOG_COOL_OFF_S", str(24 * 3600)
                    )
                ),
                disable_callback=_watchdog_disable,
                audit_callback=_watchdog_audit,
            )
            app.state.emit_watchdog = emit_watchdog
            # P.79 R10 — expose the holder so soft_restart can re-point the
            # disable_callback at the REBUILT orchestrator. Without this the
            # boot-local holder kept the dead orchestrator after a mode switch,
            # so a persistent auto-disable acted on the torn-down engine + wrote
            # a false containment audit row.
            app.state.emit_watchdog_holder = _emit_watchdog_holder

            # P.B.7 — orchestrator is the new top-level engine. BotEngine
            # is no longer instantiated here; MomentumStrategy carries the
            # equivalent logic.
            # P.53 — canonical construction via the shared registry so
            # soft_restart builds the identical orchestrator (V2 drift:
            # it used to hardcode rth_only=True + omit event_router/
            # emit_watchdog/engine_state_repo).
            from app.modules.strategies.registry import build_orchestrator

            # P.61 — conviction gate (DEMO/PAPER overlay): only PROVEN
            # strategies place primary capital. Hydrate the proven set from
            # engine_state so a restart never cold-starts to zero trading.
            from app.modules.strategies.conviction_gate import ConvictionGate

            # P.73 — real-price cutover for the validation shadow book. Before
            # this build the book scored against a random walk, so the
            # conviction gate graduated strategies to real capital off noise.
            # On the FIRST boot after the fix: stamp the cutover time, stand
            # every strategy DOWN to OBSERVING ($0), and build the gate with an
            # EMPTY seed so nothing is proven until it re-earns conviction on
            # real-price records. (Operator-chosen: "fix fully, accept
            # stand-down".) After the cutover exists, the seed is always empty
            # and the proven set is restored purely from what has re-proven.
            _cutover = None
            with suppress(Exception):
                _cutover = await engine_state_repo.get(
                    "baseline_real_prices_since"
                )
            if not _cutover:
                _cutover = datetime.now(UTC).isoformat()
                # ORDER MATTERS (P.73 review — crash safety): clear the
                # proven set FIRST, then stamp the cutover LAST. The cutover
                # stamp is the commit point that gates this whole block, and
                # EngineStateRepo.set commits per call, so if the process dies
                # (or a set() raises) between the two writes, we want the
                # cutover to remain UNSTAMPED so the block re-runs to
                # completion next boot. Stamping first would leave the old
                # noise-proven set alive + the block skipped next boot →
                # hydrate() would resurrect it and trade real capital.
                _cleared = False
                with suppress(Exception):
                    await engine_state_repo.set("conviction_proven_ids", [])
                    _cleared = True
                if _cleared:
                    with suppress(Exception):
                        await engine_state_repo.set(
                            "baseline_real_prices_since", _cutover
                        )
                    if audit_logger is not None:
                        with suppress(Exception):
                            await audit_logger.record(
                                action="BASELINE_REALPRICE_CUTOVER",
                                user="system",
                                payload={
                                    "since": _cutover,
                                    "note": (
                                        "validation book now marks to real "
                                        "prices; proven set stood down to "
                                        "re-prove on real data"
                                    ),
                                },
                            )
            # Post-cutover (always true from p46.0 on): empty seed.
            conviction_gate = ConvictionGate(
                mode=(settings.mode or "PAPER"), proven=set()
            )
            with suppress(Exception):
                conviction_gate.hydrate(
                    await engine_state_repo.get("conviction_proven_ids")
                )
            app.state.conviction_gate = conviction_gate
            # Parse the cutover ISO → naive-UTC datetime for the evaluator.
            baseline_cutover_dt = None
            with suppress(Exception):
                _c = datetime.fromisoformat(str(_cutover))
                baseline_cutover_dt = (
                    _c.replace(tzinfo=None) if _c.tzinfo else _c
                )
            app.state.baseline_real_prices_since = baseline_cutover_dt

            # P.98 B2 (review) — the executor's close-slippage fallback
            # reference (the last ring close) reads this; it was never wired,
            # so that documented fallback was dead in production.
            paper_executor.market_data = market_data
            orchestrator = build_orchestrator(
                settings=settings,
                market_data=market_data,
                sizer=sizer,
                executor=paper_executor,
                kill_switch=kill_switch,
                broadcaster=broadcaster,
                audit_logger=audit_logger,
                anthropic=anthropic,
                finnhub=finnhub,
                edgar=edgar,
                event_router=event_router,
                db=db,
                regime_history=None,  # set below after regime_history is built
                engine_state_repo=engine_state_repo,
                emit_watchdog=emit_watchdog,
                conviction_gate=conviction_gate,
                # P.77.0 — last-known-equity fallback for the sizing cache
                # (DEMO/PAPER only; the factory nulls it in LIVE).
                equity_curve_repo=equity_curve_repo,
                # P.91 — shared LIVE limits (allow_shorts → the SELL veto).
                live_ceiling_config=app.state.live_ceiling_config,
            )
            # P.91 — attach the LiveRampAllocator so LIVE sizing reads the
            # per-strategy week cap (0 = not started → no live orders).
            # Mirrors the adaptive_learner post-build attach; soft_restart
            # re-attaches to the rebuilt orchestrator.
            orchestrator.live_ramp = live_ramp
            # Close the watchdog → orchestrator back-reference so the
            # disable callback can target the right instance.
            _emit_watchdog_holder["orchestrator"] = orchestrator
            # P.53 — strategy suite + PromotionGate loop live in the
            # shared registry (single source of truth with soft_restart;
            # see registry.py for the full P.11.13/P.21.F2/P.31-F1/P.53
            # gate-semantics history).
            from app.modules.strategies.registry import (
                register_all_strategies,
            )

            # P.91 Batch 4 — in LIVE the PromotionGate is fed REAL inputs
            # (PAPER-sourced trades + genuine backtests) instead of the
            # historical hardcoded nulls. Computed here (async) and handed
            # to the sync registry. Any failure → None (the registry falls
            # back to nulls, whose LIVE verdict is a refusal — fail CLOSED).
            _promo_inputs = None
            if (settings.mode or "").upper() == "LIVE":
                try:
                    from app.modules.strategies.promotion_inputs import (
                        build_all_promotion_inputs,
                    )
                    from app.modules.strategies.registry import _build_suite
                    from app.paths import user_data_dir as _udd

                    _promo_inputs = await build_all_promotion_inputs(
                        db,
                        strategy_ids=[s.id for s in _build_suite(settings)],
                        mode="LIVE",
                        backtest_results_dir=_udd() / "backtest",
                        risk_breaches_repo=getattr(
                            app.state, "risk_breaches_repo", None
                        ),
                    )
                    log.info(
                        "startup.live_promotion_inputs_built",
                        strategies=len(_promo_inputs or {}),
                    )
                except Exception:
                    log.exception("startup.live_promotion_inputs_err")
                    _promo_inputs = None

            registration = register_all_strategies(
                orchestrator,
                settings=settings,
                # P.91 — `allow_shorts` drives the LIVE requires_shorting
                # disable (PAIRS) at registration.
                live_ceiling_config=app.state.live_ceiling_config,
                promotion_inputs=_promo_inputs,
            )
            promotion_gate = registration.promotion_gate
            app.state.promotion_gate = promotion_gate
            # P.55 — /api/thoughts + /api/strategies read this to show
            # WHY a strategy isn't running (capability-skipped or
            # promotion-disabled) instead of silently omitting it.
            app.state.registration_report = registration
            log.info(
                "startup.alpaca_components_built",
                paper=alpaca_paper,
                venue=trading_venue,
                credential_origin=credential_origin,
                strategies=registration.registered,
                enabled=registration.enabled,
            )
            # P.76 — start every scored strategy UNLOCKED (holding paper
            # capital), letting the conviction evaluator LOCK the ones that
            # prove poor. One-time PER strategy (persisted seeded-ids set), so a
            # restart never re-unlocks a strategy the demote loop has locked.
            # Runs AFTER register_all_strategies so orchestrator.slots is
            # populated. PAPER/DEMO only — is_proven() no-ops in LIVE, so this
            # never loosens a real-money control.
            with suppress(Exception):
                from app.modules.strategies.conviction_gate import (
                    apply_start_unlocked_seed,
                )

                await apply_start_unlocked_seed(
                    conviction_gate,
                    list(orchestrator.slots.keys()),
                    engine_state_repo,
                    audit_logger,
                    enabled=bool(
                        getattr(settings, "conviction_start_unlocked", True)
                    ),
                )
        except RuntimeError as e:
            log.warning("startup.alpaca_skipped", reason=str(e))
            alpaca = market_data = paper_executor = reconciler = None
            kill_switch = signal_engine = sizer = orchestrator = sleeve_allocator = None
        except Exception as e:
            log.exception("startup.alpaca_build_err", err=str(e))
            alpaca = market_data = paper_executor = reconciler = None
            kill_switch = signal_engine = sizer = orchestrator = sleeve_allocator = None
    else:
        log.warning(
            "startup.alpaca_skipped",
            reason="ALPACA_KEY/ALPACA_SECRET unset — running in dashboard-only mode",
        )

    # P.91 Batch 5 — replay the operator's persisted report-email recipients
    # onto settings (same shape as the `mode` replay). Without this, the two
    # addresses hardcoded in config are the ONLY place reports can ever go.
    try:
        from app.api.settings import apply_persisted_email_recipients

        _recips = await apply_persisted_email_recipients(
            settings, engine_state_repo
        )
        log.info("startup.email_recipients_applied", count=len(_recips))
    except Exception:
        log.exception("startup.email_recipients_replay_failed")

    app.state.alpaca = alpaca
    # P.91 Batch 5 — the drawdown anchor was built from the CONFIG default
    # ($100k) before the broker existed. Now that it does, re-point it at
    # THIS MODE's resolved baseline so a real (e.g. $10k) LIVE account's
    # kill/throttle audit rows report loss against the right number, and
    # the legacy/DEMO min-peak guard uses a reachable anchor. Best-effort:
    # a failed resolution leaves the boot value untouched.
    try:
        from app.modules.analytics.account_equity import apply_drawdown_anchor

        await apply_drawdown_anchor(
            drawdown_throttle,
            engine_state_repo=engine_state_repo,
            settings=settings,
            alpaca=alpaca,
            credential_origin=credential_origin,
        )
    except Exception:
        log.exception("startup.drawdown_anchor_failed")
    app.state.market_data = market_data
    app.state.signal_engine = signal_engine
    app.state.sizer = sizer
    app.state.executor = paper_executor
    app.state.reconciler = reconciler
    app.state.kill_switch = kill_switch
    # `engine` keeps its name for back-compat — points at the orchestrator
    # when broker is wired, otherwise None. The legacy BotEngine class is
    # no longer instantiated; MomentumStrategy plugin replaces it.
    app.state.engine = orchestrator
    app.state.orchestrator = orchestrator
    # P.51 — the in-memory thought trace behind the dashboard's
    # BOT THINKING surface (strategies write via StrategyBase helpers;
    # /api/thoughts reads it).
    from app.modules.strategies.thought_trace import get_thought_trace

    app.state.thought_trace = get_thought_trace()
    # P.F.4 — register the default-tenant orchestrator. Per-tenant
    # additions happen lazily on first authenticated tenant request
    # (P.F.6+ work; out of scope this session).
    if orchestrator is not None:
        app.state.tenant_orchestrators["default"] = orchestrator
    app.state.sleeve_allocator = sleeve_allocator

    # P.97 review [26] — restore persisted operator sleeve locks so they
    # survive a FULL process restart (the 2h keep-alive relaunch), not
    # just an in-memory soft_restart transfer. Re-apply each lock to the
    # allocator AND write it through to the slot the sizer reads (clamped
    # to the design sleeve, matching the /sleeve/lock endpoint).
    if sleeve_allocator is not None and orchestrator is not None:
        with suppress(Exception):
            # P.97 post-ship audit — delegate to the SAME async rewire the
            # soft_restart branches use (persisted pins + the weekly
            # reallocation's persisted cuts, clamped to design, lock wins).
            from types import SimpleNamespace as _NS

            from app.api.settings import _rewire_sleeve_locks as _rsl

            await _rsl(
                # P.101 review 12 — with the audit logger, so a saved lock
                # held at 0 on a relaunch is audited (it never was).
                _NS(
                    _prior_sleeve_locks=None,
                    engine_state_repo=engine_state_repo,
                    audit_logger=audit_logger,
                    # P.101 review 15 — the rewire re-applies this mode's
                    # active drawdown tier.
                    settings=settings,
                ),
                sleeve_allocator,
                orchestrator,
            )
            _n_locks = len(getattr(sleeve_allocator, "_operator_locks", {}) or {})
            if _n_locks:
                log.info("startup.sleeve_locks_restored", n=_n_locks)

    # P.27.C — patch the drawdown throttle with the now-built
    # orchestrator + kill_switch + a sleeve_setter closure. The
    # throttle was built earlier with None refs; this finishes its
    # wiring before the periodic loop starts.
    drawdown_throttle.orchestrator = orchestrator
    drawdown_throttle.kill_switch = kill_switch
    # P.60 readiness fix — the throttle READS current sleeves from
    # `orchestrator.slots[sid].sleeve_pct` (drawdown_throttle.py:800) but was
    # wired to write via a non-existent `SleeveAllocator.set_sleeve`, so the
    # `hasattr` guard silently no-op'd every tier-1/tier-2 sleeve reduction (the
    # fallback just wrote `drawdown_throttled_sleeves` to engine_state, which
    # nothing reads). Write back to the SAME slot it reads from — the exact
    # mechanism LifecycleManager uses — so de-risking actually applies.
    if orchestrator is not None:
        # P.97 post-ship audit — ONE shared clamped setter for boot AND
        # soft_restart (the [25] clamp used to live only here and vanished
        # on the first runtime rebuild). Reads app.state fresh per call;
        # falls back to the boot orchestrator until app.state carries one.
        from app.modules.risk.sleeve_write import make_throttle_sleeve_setter

        drawdown_throttle.sleeve_setter = make_throttle_sleeve_setter(
            lambda: app.state, fallback_orchestrator=orchestrator
        )

    # ── 7. Regime history (DB-only; works without broker) ────────────────
    # P.98 review2 [K2] — detector OFF (an env-only flag, so always a fresh
    # boot): restore NOTHING, else a persisted open row is re-stamped as
    # ctx.regime_observed / ctx.regime every tick with no reading to replace
    # it. OFF reproduces the pre-P.98 state (no label). With the detector ON
    # the newest open row is only the transition anchor until it is measured.
    regime_history = RegimeHistory(db=db, broadcaster=broadcaster)
    await regime_history.restore(
        detector_enabled=bool(getattr(settings, "regime_detector_enabled", True))
    )
    app.state.regime_history = regime_history
    if orchestrator is not None:
        # Plug regime context into the orchestrator post-construction.
        orchestrator.regime_history = regime_history
    log.info("startup.regime_history_ready", current=regime_history.current)

    # ── 8. Adaptive learner ──────────────────────────────────────────────
    adaptive = AdaptiveLearner(
        engine_state_repo=engine_state_repo,
        factor_ic_repo=factor_ic_repo,
    )
    await adaptive.restore()
    app.state.adaptive = adaptive
    # P.27.A — also expose under `adaptive_learner` for the
    # `/api/learning/state` endpoint + snapshot writer.
    app.state.adaptive_learner = adaptive
    snapshot_writer.adaptive_learner = adaptive
    # P.70.A — wire the learning loop into the orchestrator: closed trades now
    # accumulate per-context realized outcomes (fanout_close → on_trade_close →
    # persist) and the DORMANT-until-100-trades, clamped sizing multiplier folds
    # into risk_mult. Previously decorative — on_trade_close had zero callers, so
    # adaptive_weights.n_trades stayed 0 forever.
    if orchestrator is not None:
        orchestrator.adaptive_learner = adaptive
    log.info(
        "startup.adaptive_ready",
        n_trades=adaptive.weights.n_trades,
        n_factors=len(adaptive.ic.factors),
    )

    # P.90 C7 — periodic learner persist. The only persist used to be the
    # graceful-shutdown hook, so a taskkill / crash (and the keep-alive's
    # relaunch of a hung process) lost every accumulation since the last
    # clean exit. 15-min checkpoints bound the loss window.
    async def _adaptive_persist_loop() -> None:
        while True:
            try:
                await asyncio.sleep(15 * 60)
            except asyncio.CancelledError:
                return
            try:
                await adaptive.persist()
            except Exception as e:
                log.warning("adaptive_persist_loop.err", err=str(e))

    with suppress(Exception):
        app.state._adaptive_persist_task = asyncio.create_task(
            _adaptive_persist_loop(), name="adaptive_persist"
        )

    # ── 9. Optimizer runner ──────────────────────────────────────────────
    optimizer_runner = OptimizerRunner(
        engine_state_repo=engine_state_repo,
        broadcaster=broadcaster,
    )
    await optimizer_runner.restore()
    app.state.optimizer_runner = optimizer_runner
    log.info(
        "startup.optimizer_ready",
        consecutive_rejections=optimizer_runner.consecutive_rejections,
    )

    # ── 10. Intraday margin monitor + LiveCeilingConfig ──────────────────
    # P.91 — BOTH now live in §5.7 (constructed BEFORE the broker block and
    # injected into the executor + orchestrator by reference). Nothing to
    # do here; the preflight dry-run endpoint reads the same instances.

    # ── 11. Daily loss breaker — needs callbacks into orchestrator ───────
    # ── 11.5. AlertSink (T1.C) — Slack/email fan-out for critical events ──
    # Constructed before the breaker so it can be passed in as the
    # breaker's `notifier` callback. Always instantiated; no-ops cleanly
    # when no Slack webhook is configured (still emits structured logs).
    from app.modules.notifier.alerts import AlertSink

    # P.90 B9 — CRITICAL alerts leave the machine: email (the P.58 SMTP
    # channel, when configured) + a tray toast. Both best-effort.
    async def _alert_email(subject: str, html_body: str) -> bool:
        try:
            from app.modules.notifier.email_sender import (
                load_email_config,
                send_report_email,
            )

            # P.91 — CRITICAL alerts go to the keychain-stored
            # `email_alerts_to` when set (the Settings UI has stored it
            # there since P.75; it was inert), else the report recipients.
            _sink = getattr(app.state, "alert_sink", None)
            _override = getattr(_sink, "email_alerts_to", None) if _sink else None
            ecfg = load_email_config(settings, recipients_override=_override)
            if not ecfg.enabled:
                return False
            ok, _err = await send_report_email(
                ecfg, subject=subject, html_body=html_body,
                attachment_path=None,
            )
            return bool(ok)
        except Exception:
            return False

    def _alert_tray(title: str, message: str) -> None:
        try:
            from app.tray import notify as _tray_notify

            _tray_notify(title, message)
        except Exception:
            pass

    # P.91 — keychain-first: the Settings UI stores the Slack webhook +
    # alert e-mail in the OS keychain (`slack_alerts_webhook` /
    # `email_alerts_to`) but the sink only ever read the env-only settings
    # fields — so operator-entered channels were inert. `creds` (the
    # `_effective_credentials` dict) already resolves keychain → env.
    alert_sink = AlertSink(
        slack_webhook_url=(
            creds.get("slack_alerts_webhook")
            or getattr(settings, "slack_alerts_webhook", "")
            or None
        ),
        email_alerts_to=(
            creds.get("email_alerts_to")
            or getattr(settings, "email_alerts_to", "")
            or None
        ),
        email_func=_alert_email,
        tray_notify=_alert_tray,
        # P.100 — ntfy push (the operator's chosen phone channel). Same
        # keychain-first resolution; the topic is a secret and is never
        # logged, so only whether one is CONFIGURED is reported.
        ntfy_topic=(creds.get("ntfy_topic") or None),
        ntfy_server=(creds.get("ntfy_server") or None),
        ntfy_token=(creds.get("ntfy_token") or None),
    )
    app.state.alert_sink = alert_sink
    log.info(
        "startup.alert_sink_ready",
        slack_configured=bool(alert_sink.slack_webhook_url),
        ntfy_configured=bool(alert_sink.ntfy_topic),
    )

    # P.90 B9 — hook the audit log (the single choke point every critical
    # event already passes through) into the alert fan-out. The classifier
    # is the SAME set that turns the health badge red (B2), so "badge red"
    # and "operator alerted" can never drift apart.
    # P.92 Part B — CHAINED, never replaced: the incident ledger ingests
    # best-effort (an ingest bug must never mute an alert or break the
    # durable audit write that already happened), then the alert fan-out
    # ALWAYS runs. The builder lives in ops.incident_ingest so that
    # guarantee is pinned by a unit test against the REAL code.
    from app.modules.ops.incident_ingest import make_critical_audit_fanout

    audit_logger.alert_hook = make_critical_audit_fanout(
        state=app.state, incident_repo=incident_repo, alert_sink=alert_sink
    )

    daily_loss_breaker = None
    if orchestrator is not None and kill_switch is not None:
        # P.43.A2 — shared factory; same wiring as the soft_restart
        # broker-rewire path. T1.C — every breaker tier fans out to
        # Slack/log via the AlertSink adapter.
        from app.modules.risk.daily_loss_breaker import (
            build_daily_loss_breaker,
        )

        daily_loss_breaker = build_daily_loss_breaker(
            kill_switch=kill_switch,
            orchestrator=orchestrator,
            broadcaster=broadcaster,
            alert_sink=alert_sink,
            mode=(settings.mode or "PAPER"),
            audit_logger=audit_logger,
            risk_breaches_repo=risk_breaches_repo,
        )
        log.info("startup.breaker_ready")
    app.state.daily_loss_breaker = daily_loss_breaker

    # P.91 — the EFFECTIVE venue + credential origin for /api/health and
    # the readiness surface (None in DEMO / dashboard-only boots).
    app.state.trading_venue = trading_venue if can_boot_broker and not is_demo else None
    app.state.credential_origin = credential_origin if can_boot_broker else None

    # P.91 — audit the one-shot credential-slot migration (never the key).
    if credential_migration.get("migrated"):
        with suppress(Exception):
            await audit_logger.record(
                action="CREDENTIAL_SLOT_MIGRATED",
                user="system",
                payload={
                    "moved_to_live_slot": bool(
                        credential_migration.get("moved_to_live_slot")
                    ),
                    "flag_removed": bool(credential_migration.get("flag_removed")),
                },
            )

    # ── 12. Audit the startup itself (hash-chained record) ───────────────
    try:
        await audit_logger.record(
            action="ENGINE_START",
            user="system",
            payload={
                "alpaca_paper": alpaca_paper,
                # P.91 — effective venue ("paper" | "live" | None) + slot origin.
                "venue": app.state.trading_venue,
                "credential_origin": app.state.credential_origin,
                "alpaca_keys_present": bool(alpaca_key),
                "live_trading_enabled": settings.live_trading_enabled,
                "components": [
                    k
                    for k in [
                        "db", "broadcaster", "alpaca", "market_data",
                        "executor", "reconciler", "kill_switch",
                        "regime_history", "adaptive", "optimizer_runner",
                        "audit_logger", "intraday_margin", "daily_loss_breaker",
                        "engine",
                    ]
                    if getattr(app.state, k, None) is not None
                ],
            },
        )
    except Exception as e:
        log.warning("startup.audit_record_err", err=str(e))

    # ── 13. Start market_data + reconciler + orchestrator ───────────────
    # (Replaces the previous BotEngine.start() call which used to drive
    # this. With the orchestrator, lifespan owns the start sequence.)
    if market_data is not None:
        try:
            # P.53 — all modes boot the full scan universe (PAPER/LIVE
            # used to start with just ["AAPL"], starving every
            # bar-driven strategy); DEMO **and PAPER** union the 41
            # small-cap names so SMALL_CAP_RUNNER has data from t=0.
            from app.modules.strategies.registry import (
                boot_symbols,
                poll_only_symbols,
            )

            # P.55 — in PAPER the small-caps are REST-polled, never
            # WS-subscribed (free-plan ~30-symbol cap). Must be marked
            # BEFORE start() so the WS forward excludes them.
            with suppress(Exception):
                market_data.mark_poll_only(poll_only_symbols(settings))
            await market_data.start(symbols=boot_symbols(settings))
        except Exception as e:
            log.exception("startup.market_data_start_err", err=str(e))
    if reconciler is not None:
        try:
            await reconciler.start()
        except Exception as e:
            log.exception("startup.reconciler_start_err", err=str(e))
    if orchestrator is not None:
        # ── P.90 B1 — restore operator state across restarts ─────────────
        # kill/pause/strategy-toggles were memory-only, so the 2h
        # keep-alive relaunch silently resumed a killed or paused bot and
        # re-armed deliberately-disabled strategies. The persisted keys
        # (`kill_paused`, post-sweep; `operator_paused`;
        # `strategy_enabled_overrides`) are now read back at boot.
        # ── P.95 — did the last run end cleanly? ──────────────────────
        # The entire alert path is in-process, so a crash / OOM /
        # Windows-update reboot notified nobody — and the ~2h keep-alive
        # Task Scheduler job then relaunches the app with the arm flag
        # still valid for today, the toggle still on and the quiz still in
        # date, so real-money trading RESUMES unattended with no
        # indication a crash ever happened. This cannot detect a crash any
        # better than "the flag was never set to True", and that is
        # exactly right: an unset flag IS an unclean shutdown.
        try:
            prev = await engine_state_repo.get("clean_shutdown")
            clean = bool(prev.get("clean")) if isinstance(prev, dict) else False
            # P.95 review (MED) — "an unset flag IS an unclean shutdown" is
            # right for a reboot and WRONG for a never-booted install. On a
            # first-ever launch (fresh install, or after `--reset` wipes
            # the DB) there was no previous run at all, yet the operator's
            # introduction to the P.95 alert channel was a CRITICAL claim
            # that a crash they never had may have resumed real-money
            # trading unattended — plus a permanently-open phantom
            # incident in the ledger and a red health badge from second
            # zero. `prev is None` (key absent) distinguishes the two;
            # a flag that EXISTS and says False is a genuine crash.
            first_ever = prev is None
            # P.97 — the installer stops a running instance before upgrade
            # (graceful-shutdown POST first; taskkill fallback) and leaves a
            # one-shot marker file. When the taskkill path wins, the clean
            # flag is never persisted, so every upgrade read as a crash and
            # fired the CRITICAL alert + incident on the operator's first
            # post-install boot (observed live on the p49.4 install). The
            # marker is consumed on EVERY boot — clean ones included — so it
            # can never linger and mask a later, real crash.
            installer_stop = False
            try:
                from app.paths import consume_installer_shutdown_marker

                installer_stop = consume_installer_shutdown_marker()
            except Exception:
                log.exception("startup.installer_marker_probe_err")
            # P.99 INC-4 — did Windows end the previous run's session (an
            # orderly shutdown, restart, sign-out or update restart)? The
            # marker (app/win_session.py) is consumed on EVERY boot and only
            # honoured when its pid is the previous run's pid, recorded below.
            prev_pid = prev.get("pid") if isinstance(prev, dict) else None
            os_session_end = None
            try:
                from app.paths import consume_os_session_end_marker

                os_session_end = consume_os_session_end_marker(prev_pid)
            except Exception:
                log.exception("startup.os_session_marker_probe_err")
            if first_ever:
                log.info("startup.first_boot_no_shutdown_record")
            if not clean and not first_ever:
                # P.97/P.99 — the decision is the pure classifier in
                # app/modules/ops/restart_probe.py: installer marker → INFO,
                # Windows session-end marker → WARN, neither → CRITICAL with a
                # cause label (the PC restarted since the app was last alive,
                # or the app died while the PC stayed on). All 8 CRITICAL
                # restarts on the operator's machine before this were
                # misleading: 4 orderly Windows shutdowns, 3 power losses or
                # host crashes, 1 older installer run.
                from app.modules.ops import restart_probe as _rp
                from app.win_session import describe_flags as _describe_flags

                last_alive_unix = None
                strategy_tick_unix = None
                with suppress(Exception):
                    last_alive_unix, strategy_tick_unix = (
                        _rp.last_alive_from_heartbeats(
                            await engine_state_repo.get("lifespan_task_heartbeats")
                        )
                    )
                with suppress(Exception):
                    _prev_tick = _rp.strategy_tick_from_state(
                        await engine_state_repo.get("strategy_last_tick")
                    )
                    if _prev_tick is not None:
                        strategy_tick_unix = max(strategy_tick_unix or 0.0, _prev_tick)
                        if last_alive_unix is None or _prev_tick > last_alive_unix:
                            last_alive_unix = _prev_tick
                # P.104 — if the previous run's pid is STILL a live copy of
                # this app, nothing crashed: this boot is a duplicate launch
                # racing a healthy instance. Checked before the crash
                # verdict, and fails to False so it can only downgrade a
                # false CRITICAL, never mask a real one.
                _prev_alive = False
                with suppress(Exception):
                    _prev_alive = _rp.previous_process_alive(prev_pid)
                verdict = _rp.classify_previous_shutdown(
                    clean=clean,
                    first_ever=first_ever,
                    installer_stop=installer_stop,
                    os_session_end=os_session_end is not None,
                    last_alive_unix=last_alive_unix,
                    boot_time_unix=_rp.system_boot_time_unix(),
                    previous_alive=_prev_alive,
                )
                last_tick = (
                    prev.get("last_tick_at") if isinstance(prev, dict) else None
                )
                own_open = None
                with suppress(Exception):
                    _mode = str(
                        getattr(getattr(app.state, "settings", None), "mode", "")
                        or ""
                    ).upper()
                    own_open = len(
                        await trades_repo.list_open(source=_mode or None)
                    )
                if verdict is not None:
                    payload = {
                        "cause": verdict.cause,
                        "previous_last_tick_at": (
                            _rp.iso_or_none(strategy_tick_unix) or last_tick
                        ),
                        "previous_last_alive_at": _rp.iso_or_none(last_alive_unix),
                        "outage_s": (
                            int(datetime.now(UTC).timestamp() - last_alive_unix)
                            if last_alive_unix is not None
                            else None
                        ),
                        "own_open_positions_at_boot": own_open,
                        "note": verdict.note,
                    }
                    if os_session_end is not None:
                        payload["session_end_at"] = os_session_end.get("at")
                        payload["session_end_kind"] = _describe_flags(
                            int(os_session_end.get("lparam_flags") or 0)
                        )
                    (log.info if verdict.severity == "INFO" else log.warning)(
                        "startup.previous_run_ended",
                        action=verdict.action,
                        cause=verdict.cause,
                        last_alive_at=payload["previous_last_alive_at"],
                        outage_s=payload["outage_s"],
                    )
                    if audit_logger is not None:
                        with suppress(Exception):
                            await audit_logger.record(
                                action=verdict.action,
                                user="system",
                                payload=payload,
                            )
            # P.99 INC-4 — this run has not torn down yet. The event lives at
            # module level, so a second lifespan in one process (the test
            # suite) would otherwise start with it already set.
            with suppress(Exception):
                from app.shutdown import teardown_done as _teardown_done

                _teardown_done.clear()
            await engine_state_repo.set(
                "clean_shutdown",
                {
                    "clean": False,
                    "pid": os.getpid(),
                    "started_at": datetime.now(UTC).isoformat(),
                },
            )
        except Exception:
            log.exception("startup.clean_shutdown_probe_err")

        try:
            from app.api.settings import kill_row_applies_to_mode as _row_applies

            kp = await engine_state_repo.get("kill_paused")
            if _row_applies(kp, settings.mode) and kill_switch is not None:
                from app.api.settings import kill_row_reason_for_mode as _row_reason

                try:
                    kill_switch.restore_killed_state(
                        True, reason=_row_reason(kp, settings.mode)
                    )
                except TypeError:
                    kill_switch.restore_killed_state(True)
                await orchestrator.pause()
                # P.101 review 20 — this mode's kill: its stamp or its rider
                # (the stamp's reason and time were another mode's).
                _kst = str(kp.get("mode") or "").upper()
                _km = str(settings.mode or "").upper()
                _kts = kp.get("ts")
                if _kst and _kst != _km:
                    _kom = kp.get("other_modes")
                    _kts = (
                        (_kom.get(_km) or {}).get("ts")
                        if isinstance(_kom, dict) else None
                    )
                log.warning(
                    "startup.kill_state_restored",
                    reason=_row_reason(kp, settings.mode),
                    engaged_at=_kts,
                )
        except Exception:
            log.exception("startup.kill_state_restore_err")
            # P.100 review C05 — in LIVE an unreadable kill row fails CLOSED:
            # the operator clears it with Start once the database is healthy.
            if (settings.mode or "").upper() == "LIVE" and kill_switch is not None:
                with suppress(Exception):
                    kill_switch.restore_killed_state(True)
                    await orchestrator.pause()
                log.error("startup.kill_state_fail_closed_on_read_error")
        try:
            op = await engine_state_repo.get("operator_paused")
            if isinstance(op, dict) and op.get("paused"):
                await orchestrator.pause()
                log.warning("startup.operator_pause_restored")
        except Exception:
            log.exception("startup.pause_restore_err")
        # P.91 Batch 4 — override replay is MODE-SPLIT. LIVE reads ONLY the
        # `_live` key (a fresh LIVE never inherits PAPER/DEMO enables —
        # "connect only" day 1) and re-runs the paper-consistency gate with
        # REAL inputs before honouring an enable; DEMO/PAPER keep the flat
        # key. Both honour review C6: a structural disable is sticky
        # (`orchestrator.enable` returns False) and is logged, never
        # silently "restored".
        try:
            if (settings.mode or "").upper() == "LIVE":
                from app.modules.strategies.live_enable import (
                    make_live_disable_sink,
                    replay_live_overrides,
                )

                # P.91 Batch 4 review R1 — from here on, ANY automated LIVE
                # stand-down (Tier-3 lifecycle, LLM cost governor,
                # emit-storm watchdog, approved self-refine) PERSISTS as
                # `enabled: False`, so the next boot / ~2h keep-alive
                # relaunch cannot replay it back on. Attached AFTER
                # registration so the registry's boot disables (bookkeeping)
                # never reach it.
                orchestrator.on_disable = make_live_disable_sink(app.state)
                _replayed = await replay_live_overrides(app.state)
                if _replayed:
                    log.info("startup.live_override_replay", outcomes=_replayed)
            else:
                ov = await engine_state_repo.get("strategy_enabled_overrides")
                if isinstance(ov, dict):
                    for _sid, _en in ov.items():
                        slot = orchestrator.slots.get(str(_sid))
                        if slot is None or bool(slot.enabled) == bool(_en):
                            continue
                        if _en:
                            _ok = orchestrator.enable(str(_sid))
                            if not _ok:
                                log.warning(
                                    "startup.strategy_override_enable_refused",
                                    strategy_id=str(_sid),
                                    reason=orchestrator.disabled_reason_for(str(_sid)),
                                )
                                continue
                        else:
                            orchestrator.disable(
                                str(_sid), reason="restored_operator_override"
                            )
                        log.info(
                            "startup.strategy_override_restored",
                            strategy_id=str(_sid),
                            enabled=bool(_en),
                        )
        except Exception:
            log.exception("startup.strategy_override_restore_err")
        # ── P.90 B4 — wire the close fan-out ─────────────────────────────
        # orchestrator.fanout_close had ZERO callers, so the PAIRS
        # consecutive-loser kill, the P.70 adaptive learner, and
        # slot.open_trade_ids upkeep never ran on real closes. Every
        # close site (stream exit fill, paper.close, reconciler
        # recoveries) now fans out. Reads the orchestrator fresh from
        # app.state so soft_restart keeps the callback live.
        async def _fanout_trade_close(trade_row) -> None:
            orch = getattr(app.state, "orchestrator", None)
            if orch is not None:
                await orch.fanout_close(trade_row)
            # P.99 INC-5 — a close can clear a TRADE_CLOSE_FAILED or a
            # re-adoption incident; resolve it now rather than at the next
            # 10-minute ops pass. Best-effort and bounded, so a slow ledger
            # never holds up the close path.
            try:
                from app.modules.ops.incident_ingest import (
                    sweep_self_healed as _sweep_on_close,
                )

                await asyncio.wait_for(_sweep_on_close(app.state), timeout=5.0)
            except Exception as e:  # noqa: BLE001
                log.warning("incident.sweep_on_close_err", err=str(e))

        if paper_executor is not None:
            paper_executor.on_close = _fanout_trade_close
        if reconciler is not None:
            reconciler.on_close = _fanout_trade_close

            # P.100 verification V04 — a REST-recovered entry fill trues up
            # the LIVE daily risk counter (reads the executor fresh so a
            # soft_restart rebuild is followed).
            async def _entry_fill_true_up(oid, px, filled_qty, terminal) -> None:
                ex = getattr(app.state, "executor", None) or paper_executor
                fn = getattr(ex, "_true_up_live_risk", None)
                if fn is None:
                    return
                await fn(
                    oid, float(px), int(filled_qty), int(filled_qty),
                    cumulative=True, terminal=bool(terminal),
                )

            reconciler.on_entry_fill = _entry_fill_true_up

            # P.101 review 6 — the reconciler leaves a row alone while a
            # close of it is running (reads the executor fresh, so a
            # soft_restart rebuild is followed).
            def _close_in_flight(tid) -> bool:
                ex = getattr(app.state, "executor", None) or paper_executor
                fn = getattr(ex, "close_in_flight", None)
                return bool(fn(tid)) if fn is not None else False

            reconciler.close_in_flight = _close_in_flight

        # ── P.90 B3 — rehydrate the executor's order→trade map ───────────
        # The in-memory index dies with the process; pre-restart exits
        # then fell to the reconciler's estimated-price fallback. One
        # nested list_orders call re-links every OPEN row's parent +
        # bracket child-leg ids so stream fills close trades in real time
        # again. PAPER/LIVE only (DEMO's synthetic fills reuse parent
        # ids the executor recreates on submit).
        if (
            paper_executor is not None
            and (settings.mode or "").upper() in ("PAPER", "LIVE")
        ):
            try:
                await paper_executor.rehydrate_order_index()
            except Exception:
                log.exception("startup.order_index_rehydrate_err")
        try:
            # Wire fills → orchestrator fan-out → strategy.on_fill.
            if alpaca is not None:
                async def _fanout_fill(fill):
                    # First record slippage / persist via executor.
                    try:
                        await paper_executor.handle_fill(fill, signal_price=None)
                    except Exception as ex:
                        log.warning("startup.fill_persist_err", err=str(ex))
                    # Then notify the owning strategy.
                    try:
                        await orchestrator.fanout_fill(fill)
                    except Exception as ex:
                        log.warning("startup.fill_fanout_err", err=str(ex))
                alpaca.on_fill(_fanout_fill)
            await orchestrator.start()
        except Exception as e:
            log.exception("startup.orchestrator_start_err", err=str(e))

    # P.45.B2 / P.53 — cointegration scan for PAIRS_STAT_ARB. The
    # strategy emits only from pairs discovered by a scan, and nothing
    # else triggers one — so it would sit silent all day. Here we
    # spawn a one-shot background task that, shortly after boot,
    # fetches keyless yfinance DAILY bars for the strategy's universe
    # and runs `strategy.scan(...)`, populating its tracked pairs.
    # P.53 extends this from DEMO-only to PAPER too (same keyless
    # yfinance data; without it PAIRS is silent in PAPER as well).
    # P.91 Batch 5 extends it to LIVE: the hook `run_pairs_scan_once` is
    # only assigned inside this gate, so a LIVE-booted process had no
    # hook at all and a later LIVE->PAPER runtime switch left PAIRS
    # silent until relaunch.
    # Fully best-effort: any failure (yfinance down, 0 cointegrated
    # pairs) just leaves the strategy quiet — never blocks startup.
    # P.97 post-ship audit — the hook + weekly loop no longer require a boot
    # orchestrator: `_run_pairs_scan_once` reads the orchestrator from
    # app.state fresh and returns cleanly when absent, so a dashboard-only
    # LIVE boot followed by a key save + soft_restart can still rescan.
    if (settings.mode or "").upper() in ("DEMO", "PAPER", "LIVE"):
        # P.54 — the scan reads the CURRENT orchestrator from app.state
        # (not a boot-time capture) so soft_restart can re-run it for
        # the freshly-registered PAIRS_STAT_ARB instance via the
        # `app.state.run_pairs_scan_once` hook below. Before this, the
        # boot one-shot held the OLD slot and PAIRS sat silent after
        # any runtime mode switch until full relaunch.
        async def _run_pairs_scan_once(*, from_rebuild: bool = False) -> bool:
            # P.101 review 19 — returns True when the scan RAN (or there is
            # nothing to scan yet), False when it failed; the loop retries
            # a failure in 15 minutes instead of 7 days, and the heartbeat
            # carries the reason.
            _err: str | None = None
            try:
                orch = getattr(app.state, "orchestrator", None)
                slot = (
                    orch.slots.get("PAIRS_STAT_ARB")
                    if orch is not None
                    else None
                )
                strat = getattr(slot, "strategy", None)
                if strat is None or yfinance is None:
                    log.warning(
                        "demo.pairs_scan_skipped",
                        reason=(
                            "no_orchestrator_or_pairs_slot_yet"
                            if strat is None
                            else "no_yfinance"
                        ),
                    )
                    # No engine / no PAIRS slot is idle, not a failure.
                    if strat is not None:
                        _err = "no yfinance client - pairs scan cannot run"
                    return _err is None
                entries = strat.universe.select(
                    min_adv=0.0, max_adv=None
                )
                syms = [e.symbol for e in entries]
                if not syms:
                    log.warning("demo.pairs_scan_no_universe")
                    _err = "pairs universe is empty"
                    return False
                yf_daily = await yfinance.daily(syms, lookback_days=420)
                closes_by_symbol = {
                    sym: [row["close"] for row in rows]
                    for sym, rows in yf_daily.items()
                    if rows
                }
                if len(closes_by_symbol) < 4:
                    log.warning(
                        "demo.pairs_scan_thin_data",
                        symbols=len(closes_by_symbol),
                    )
                    _err = (
                        f"thin daily data: {len(closes_by_symbol)} of "
                        f"{len(syms)} symbols"
                    )
                    return False
                kept = strat.scan(closes_by_symbol=closes_by_symbol)
                # P.97 A4 — the baseline engine has its OWN PAIRS instance
                # now (separate Kalman/tracked state); feed it the same
                # scan so the validation book keeps scoring the strategy.
                kept_b = None
                with suppress(Exception):
                    _br = getattr(app.state, "baseline_runner", None)
                    for _s in getattr(_br, "strategies", []) or []:
                        if getattr(_s, "id", None) == "PAIRS_STAT_ARB":
                            kept_b = _s.scan(
                                closes_by_symbol=closes_by_symbol
                            )
                            break
                log.info(
                    "demo.pairs_scan_complete",
                    pairs_tracked=len(kept),
                    baseline_pairs_tracked=(
                        len(kept_b) if kept_b is not None else None
                    ),
                    symbols=len(closes_by_symbol),
                )
                return True
            except Exception as e:
                log.exception("demo.pairs_scan_err")
                _err = f"{type(e).__name__}: {e}"[:200]
                return False
            finally:
                # While a scan is failing the loop retries every 15 min,
                # so the row's cadence says so. P.101 review 20
                # (CLM19-PAIRS-1) — a rescan started by a rebuild (mode
                # switch, Restart, key save) is a one-shot: nothing retries
                # it before the loop's next scan (up to 7 days). Its row said
                # 'every 15 min' and read dead after an hour.
                if _err is not None and from_rebuild:
                    _err = (
                        f"{_err} - this rescan (after a restart or mode "
                        f"switch) is not retried: PAIRS tracks no pairs until "
                        f"the weekly pairs scan or the next Restart"
                    )[:400]
                with suppress(Exception):
                    await heartbeat_repo.bump(
                        "demo_pairs_scan",
                        expected_interval_s=(
                            8 * 86_400
                            if (_err is None or from_rebuild) else 1_800
                        ),
                        last_error=_err,
                    )

        app.state.run_pairs_scan_once = _run_pairs_scan_once

        async def _demo_pairs_scan() -> None:
            # P.46.B.1 — heartbeat so /api/health/tasks reflects this task
            # being alive (or dead); bumped inside _run_pairs_scan_once
            # after each scan finishes.
            # P.97 A1 — the module docstring always promised a WEEKLY
            # cointegration re-scan ("the weekly scan handles BETWEEN-pair
            # regime shifts"), but only a boot-time one-shot ever ran — a
            # long-lived process kept a stale pair set forever. Now loops:
            # boot scan after 20s, then re-scan every 7 days.
            await asyncio.sleep(20)  # let the app finish booting
            while True:
                _ok = await _run_pairs_scan_once()
                # P.101 review 19 — a failed or thin scan retries in 15 min
                # (it waited 7 days, PAIRS tracking nothing meanwhile).
                await asyncio.sleep(7 * 86_400 if _ok else 900)

        app.state._demo_pairs_scan_task = asyncio.create_task(
            _demo_pairs_scan(), name="demo.pairs_scan"
        )

    # P.53 — daily-bar cache refresh. MarketData.prior_close /
    # daily_bars_cached (SMALL_CAP_RUNNER's gap math) read from the
    # per-symbol daily cache that ONLY `backfill_daily_cache` fills —
    # without this loop the strategy logs "prior_close unavailable —
    # cannot compute gap" for every symbol forever. Best-effort: a
    # failed cycle just retries in 24h; never blocks startup.
    # P.62 — runs in LIVE too (DAILY_CACHE_MODES) so the daily strategies have
    # warm history if/when they're LIVE-promoted; the loop body is mode-agnostic
    # (backfill-only symbols, never WS-subscribed, so the WS cap is unaffected).
    if (settings.mode or "").upper() in DAILY_CACHE_MODES:

        async def _daily_cache_refresh() -> None:
            # P.60.E — the daily cache must hold DEEP history (~1 year) for
            # the six multi-day rank-and-hold strategies (CROSS_ASSET needs
            # 253 trading bars, RSI2 needs 201, …). `daily_cache_symbols`
            # unions their ETF/index/cross-asset universes onto boot_symbols
            # for the backfill ONLY (these are never websocket-subscribed).
            # lookback_days is CALENDAR days → 420 ≈ 290 trading bars, the
            # margin above CROSS_ASSET's 253-bar lookback (matches the
            # established yfinance.daily(lookback_days=420) precedent above).
            from app.modules.strategies.registry import (
                daily_cache_symbols as _daily_cache_syms,
            )

            # P.60 readiness fix — prime the daily cache ASAP. Previously this
            # slept 15s first, so the 5 daily-cache strategies (RSI2, DONCHIAN,
            # ETF/CROSS_ASSET/LOW_VOL rotation) sat blocked on "history
            # unavailable" for the operator's whole first ~15-30s with no signal.
            # A brief settle lets market_data.start() finish; the loop then
            # backfills immediately and retries every 5 min until the first warm.
            await asyncio.sleep(2)
            warmed = False
            # P.101 review 19 — `warmed` belongs to ONE MarketData instance
            # (soft_restart builds a new one with an empty cache), and a run
            # is judged by what IT refreshed: the backfill's count included
            # entries left from earlier runs, so a day on which every fetch
            # failed still counted as a full cache, logged success and waited
            # 24 h. The failure audit fired only on the wait_for timeout.
            warmed_md_id: int | None = None
            degraded_audited = False
            while True:
                # P.60.E — once the cache is warm, a daily cadence is right
                # (daily bars change once a day). But until the FIRST backfill
                # succeeds, retry every 5 min so a transient fetch failure can't
                # leave the six daily-cache strategies starved for a whole day.
                next_delay = 86_400
                cycle_err: str | None = None
                try:
                    # CRITICAL: read market_data FRESH from app.state
                    # each cycle so the loop keeps working after
                    # soft_restart swaps the instance.
                    md = getattr(app.state, "market_data", None)
                    if warmed_md_id is not None and id(md) != warmed_md_id:
                        warmed = False
                    if md is not None and hasattr(md, "backfill_daily_cache"):
                        # P.60.E — timeout so a hung fetch (75 symbols × ~1yr)
                        # can never wedge the loop forever.
                        cached = await asyncio.wait_for(
                            md.backfill_daily_cache(
                                _daily_cache_syms(settings), lookback_days=420
                            ),
                            timeout=300,
                        )
                        stats = getattr(md, "last_backfill", None)
                        if isinstance(stats, dict):
                            dead = set(getattr(md, "daily_unavailable", set()) or ())
                            missed = [
                                s for s in (stats.get("not_refreshed") or [])
                                if s not in dead
                            ]
                            if missed:
                                cycle_err = (
                                    f"{len(missed)} symbols not refreshed this "
                                    f"run (e.g. {', '.join(missed[:5])})"
                                )
                        elif cached <= 0:
                            cycle_err = "no daily bars cached"
                        if cycle_err is None:
                            warmed = True
                            warmed_md_id = id(md)
                        log.info(
                            "daily_cache_refresh.cycle",
                            symbols_cached=cached,
                            refreshed=(
                                stats.get("refreshed")
                                if isinstance(stats, dict) else None
                            ),
                        )
                except Exception as e:
                    log.exception("daily_cache_refresh.err")
                    cycle_err = f"{type(e).__name__}: {e}"[:200]
                finally:
                    with suppress(Exception):
                        await heartbeat_repo.bump(
                            "daily_cache_refresh",
                            expected_interval_s=86_400,
                            last_error=cycle_err,
                        )
                if cycle_err is not None:
                    # P.60 — surface a backfill outage in the AUDIT trail (not
                    # just structlog) so the operator can distinguish "data
                    # pipeline down → daily strategies starved" from "strategy
                    # logic quiet". Once per degraded episode.
                    if not degraded_audited:
                        degraded_audited = True
                        _alog = getattr(app.state, "audit_logger", None)
                        if _alog is not None:
                            with suppress(Exception):
                                await _alog.record(
                                    action="DAILY_CACHE_BACKFILL_FAILED",
                                    user="system",
                                    payload={
                                        "warmed_before": warmed,
                                        "error": cycle_err,
                                    },
                                )
                    # retry sooner while degraded (5 min before the first
                    # warm cycle, 15 min after)
                    next_delay = 300 if not warmed else 900
                else:
                    degraded_audited = False
                if not warmed:
                    next_delay = 300  # 5-min retry until the first warm cycle
                try:
                    await asyncio.sleep(next_delay)
                except asyncio.CancelledError:
                    return

        app.state._daily_cache_task = asyncio.create_task(
            _daily_cache_refresh(), name="md.daily_cache_refresh"
        )

    # P.55 — REST polling for the poll-only (small-cap) symbols in
    # PAPER **and LIVE**. The websocket carries only the 18-name core;
    # this loop pulls the 41 small-caps' 5-min bars in ONE batched REST
    # call per minute (well inside the ~200 req/min free-tier quota) so
    # SMALL_CAP_RUNNER gets intraday bars on a real AlpacaClient.
    # P.91 Batch 5 — LIVE joins the split (see `poll_only_symbols`):
    # without it a real LIVE client was handed ~58 WS subscriptions,
    # past the ~30 free-plan cap.
    # Best-effort: a failed cycle just retries next minute.
    # P.91 Batch 5 review — the loop is now created UNCONDITIONALLY and gates
    # on the CURRENT mode inside the body. Creating it only when the BOOT mode
    # was PAPER/LIVE meant a DEMO boot followed by a runtime switch left the
    # 41 poll-only symbols with no poller at all (soft_restart re-applies
    # `mark_poll_only`, so they are excluded from the websocket too) — no
    # intraday bars for the rest of the process. Same shape as the
    # market_data lookup below: read state fresh, decide per cycle.
    if True:

        async def _smallcap_rest_poll() -> None:
            await asyncio.sleep(30)  # let backfill finish first
            fails = 0
            while True:
                cycle_err: str | None = None
                try:
                    # Read FRESH from app.state so the loop survives
                    # soft_restart swapping the MarketData instance.
                    _m = (
                        getattr(getattr(app.state, "settings", None), "mode", "")
                        or ""
                    ).upper()
                    md = getattr(app.state, "market_data", None)
                    if (
                        _m in ("PAPER", "LIVE")
                        and md is not None
                        and hasattr(md, "poll_overflow_bars")
                    ):
                        # P.101 review 19 — during RTH, websocket-fed symbols
                        # whose stream bars stopped are fetched in the same
                        # batched REST call (the stream can deliver nothing
                        # while the feed reads healthy; P.102). Review 20 —
                        # chosen by ring freshness (a refilled ring is not
                        # refetched for 10 minutes); the health check reads
                        # the stream's own bars, so the refill cannot hide a
                        # dead stream (MarketData.ws_bar_ages stream_only).
                        extra: list[str] = []
                        with suppress(Exception):
                            _brk = getattr(md, "alpaca", None)
                            if type(_brk).__name__ == "AlpacaClient" and bool(
                                _brk._in_rth()
                            ):
                                from app.api.health import _today_open_utc

                                _now = datetime.now(UTC)
                                extra = md.stale_ws_symbols(
                                    max_age_s=600,
                                    now=_now,
                                    since=_today_open_utc(_now),
                                )
                        try:
                            await md.poll_overflow_bars(extra=extra)
                        except TypeError:  # a double predating `extra`
                            await md.poll_overflow_bars()
                        _pe = getattr(md, "last_poll_error", None)
                        if isinstance(_pe, str) and _pe:
                            fails += 1
                            cycle_err = f"batched REST poll failed: {_pe}"
                        else:
                            fails = 0
                except Exception as e:
                    log.exception("smallcap_rest_poll.err")
                    fails += 1
                    cycle_err = f"{type(e).__name__}: {e}"[:200]
                finally:
                    with suppress(Exception):
                        await heartbeat_repo.bump(
                            "smallcap_rest_poll",
                            # 60 s cadence; the row now says so.
                            expected_interval_s=120,
                            last_error=(
                                f"{cycle_err} ({fails} in a row)"
                                if cycle_err else None
                            ),
                        )
                try:
                    await asyncio.sleep(60)
                except asyncio.CancelledError:
                    return

        app.state._smallcap_poll_task = asyncio.create_task(
            _smallcap_rest_poll(), name="md.smallcap_rest_poll"
        )

    # P.C.S1 — start the event router after the orchestrator so strategies
    # exist before events arrive. Best-effort: a router-start failure does
    # not block the rest of the platform.
    if event_router is not None:
        try:
            await event_router.start()
            log.info("startup.event_router_started")
        except Exception as e:
            log.exception("startup.event_router_start_err", err=str(e))

    # P.16 — nightly track-record snapshot job. Writes per-strategy
    # rows to `strategy_track_record` so PromotionGate, EdgeDecayMonitor
    # and the UI panels have data to read. Without this they always
    # render `—`.
    from app.modules.strategies.track_record_writer import TrackRecordWriter

    backtest_results_dir = None
    try:
        from app import paths as _app_paths
        backtest_results_dir = _app_paths.user_data_dir() / "backtest"
    except Exception:
        backtest_results_dir = None

    track_record_writer = TrackRecordWriter(
        db,
        tenant_id="default",
        backtest_results_dir=backtest_results_dir,
    )
    app.state.track_record_writer = track_record_writer

    # P.17 — LLM cost governor. Reads `engine_state.llm_spend_daily`
    # (LlmEventStrategy persists per tick) and auto-disables the strategy
    # when 30-day cumulative > $250 cap.
    from app.modules.strategies.llm_cost_governor import (
        GovernorPolicy,
        LlmCostGovernor,
    )

    llm_cost_governor = LlmCostGovernor(GovernorPolicy())
    app.state.llm_cost_governor = llm_cost_governor

    # P.27.D — Tier 4 self-refine analyzer with conversational memory
    # + per-strategy round-robin dispatcher. Wired here because it
    # needs both the LlmCostGovernor and the Tier 5 validator + the
    # PendingReviewRepo that the existing T1.D pending_review wiring
    # provides.
    from app.db.repos.pending_review_repo import PendingReviewRepo
    from app.modules.strategies.llm.refine_history import RefineHistory
    from app.modules.strategies.refine_dispatcher import RefineDispatcher
    from app.modules.strategies.self_refine_analyzer import (
        SelfRefineAnalyzer,
    )

    pending_review_repo = PendingReviewRepo(db)
    refine_history = RefineHistory(engine_state_repo=engine_state_repo)
    refine_dispatcher = RefineDispatcher(
        engine_state_repo=engine_state_repo, orchestrator=orchestrator
    )
    self_refine_analyzer = SelfRefineAnalyzer(
        anthropic=anthropic,
        trades_repo=trades_repo,
        pending_review_repo=pending_review_repo,
        engine_state_repo=engine_state_repo,
        audit_logger=audit_logger,
        cost_governor=llm_cost_governor,
        track_record_repo=getattr(app.state, "track_record_repo", None),
        validator=backtest_validator,
        history=refine_history,
    )
    app.state.pending_review_repo = pending_review_repo
    app.state.refine_history = refine_history
    app.state.refine_dispatcher = refine_dispatcher
    app.state.self_refine_analyzer = self_refine_analyzer

    # P.28.A6 — heartbeat repo for periodic-task health observability.
    # Each lifespan loop bumps its heartbeat at the end of every cycle
    # so /api/health/tasks can report `alive` per task.
    from app.db.repos.heartbeat_repo import HeartbeatRepo

    heartbeat_repo = HeartbeatRepo(engine_state_repo=engine_state_repo)
    app.state.heartbeat_repo = heartbeat_repo
    # P.101 review 19 — task names of the loops the wiring check expects to
    # stay running (filled as they are created below).
    app.state.lifespan_loops_started = set()
    # P.101 review 19 (C-01) — the reconciler (the REST fill/close sync)
    # never had a heartbeat: it was started above, before this repo
    # existed, and nothing assigned one later. The event router's sources
    # beat their own rows too.
    if reconciler is not None:
        reconciler.heartbeat_repo = heartbeat_repo
        if getattr(reconciler, "_task", None) is not None:
            heartbeat_repo.note_spawned("reconciler")
    if event_router is not None:
        event_router.heartbeat_repo = heartbeat_repo

    # ── P.46.A — operator health probes (clock + internet + DB size) ─────
    # Background loops that keep `app.state.clock_skew_s`,
    # `app.state.internet_ok` and `app.state.db_size_mb` fresh so
    # `/api/health/summary` can render a single green/amber/red status
    # badge without doing the probe inline on every request.
    app.state.clock_skew_s = None
    app.state.clock_skew_last_check = None
    app.state.internet_ok = None
    app.state.internet_last_check = None
    app.state.db_size_mb = None

    async def _clock_skew_loop() -> None:
        """Measure the local clock against a server clock every 10 minutes.

        P.101 review 19 — the probe was a HEAD to https://time.cloudflare.com/,
        an NTP/NTS host that does not serve HTTPS: every probe timed out,
        silently, so the skew was never measured and both clock-skew badge
        rules could never fire, behind a healthy heartbeat. It now reads
        Cloudflare's trace endpoint (a precise `ts=`) with the Date header of
        a second host as the fallback, and says on its heartbeat when no
        probe answered."""
        import httpx
        import email.utils

        async def _probe(client) -> datetime | None:
            try:
                r = await client.get("https://www.cloudflare.com/cdn-cgi/trace")
                for line in (r.text or "").splitlines():
                    if line.startswith("ts="):
                        return datetime.fromtimestamp(
                            float(line[3:].strip()), tz=UTC
                        )
                hdr = r.headers.get("Date")
                if hdr:
                    return email.utils.parsedate_to_datetime(hdr)
            except Exception:  # noqa: BLE001 — try the next host
                pass
            try:
                r = await client.head("https://www.google.com/generate_204")
                hdr = r.headers.get("Date")
                if hdr:
                    return email.utils.parsedate_to_datetime(hdr)
            except Exception:  # noqa: BLE001
                pass
            return None

        while True:
            probe_err: str | None = None
            try:
                async with httpx.AsyncClient(timeout=5.0) as client:
                    server_dt = await _probe(client)
                if server_dt is None:
                    probe_err = "no time server answered - clock skew unknown"
                else:
                    if server_dt.tzinfo is None:
                        server_dt = server_dt.replace(tzinfo=UTC)
                    local_dt = datetime.now(UTC)
                    app.state.clock_skew_s = int(
                        (local_dt - server_dt).total_seconds()
                    )
                    app.state.clock_skew_last_check = local_dt.isoformat()
            except Exception as e:  # noqa: BLE001
                probe_err = f"{type(e).__name__}: {e}"[:200]
            try:
                await heartbeat_repo.bump(
                    "clock_skew_loop",
                    expected_interval_s=600,
                    last_error=probe_err,
                )
            except Exception:
                pass
            try:
                await asyncio.sleep(600)
            except asyncio.CancelledError:
                return

    async def _internet_check_loop() -> None:
        """Probe internet reachability every 30s.

        P.46.H — original probe was TCP 1.1.1.1:53 (Cloudflare DNS),
        which many home/corporate firewalls block outbound (they want
        you to use the ISP's DNS only). Result: false-positive
        "internet offline" on the SystemStatusBadge for operators
        whose yfinance / market data was flowing fine.

        Try multiple endpoints on HTTPS port 443 (almost universally
        allowed) and the original 1.1.1.1:53. Mark OK if ANY succeeds.
        Also: if `app.state.alpaca` reports `data_source == "live"`,
        that is itself proof of internet — treat as OK regardless.
        """
        # (host, port) candidates — first hit wins.
        targets = [
            ("1.1.1.1", 443),    # Cloudflare HTTPS
            ("8.8.8.8", 443),    # Google HTTPS
            ("1.1.1.1", 53),     # Cloudflare DNS (original)
        ]
        while True:
            ok = False
            # Fast path: the broker is feeding real bars → internet is up.
            # P.101 review 19 — a real AlpacaClient's `data_source` reads
            # "live" off-hours, before the first bar and for 10 minutes after
            # the last one (it is RTH-gated for the feed watchdog), which
            # wired internet_ok True through a full outage. For that client
            # the fast path now needs a real bar under 2 minutes old; the
            # DemoBroker's label is still refresh-driven, so it keeps it.
            try:
                broker = getattr(app.state, "alpaca", None)
                if broker is not None and hasattr(broker, "_last_real_bar_ts"):
                    _ts = getattr(broker, "_last_real_bar_ts", None)
                    if isinstance(_ts, datetime):
                        if _ts.tzinfo is None:
                            _ts = _ts.replace(tzinfo=UTC)
                        ok = (datetime.now(UTC) - _ts).total_seconds() < 120
                elif (
                    broker is not None
                    and getattr(broker, "data_source", None) == "live"
                ):
                    ok = True
            except Exception:
                pass
            # Otherwise try direct probes.
            if not ok:
                for host, port in targets:
                    try:
                        conn = asyncio.open_connection(host, port)
                        reader, writer = await asyncio.wait_for(conn, timeout=2.0)
                        writer.close()
                        try:
                            await writer.wait_closed()
                        except Exception:
                            pass
                        ok = True
                        break
                    except Exception:
                        continue
            app.state.internet_ok = ok
            app.state.internet_last_check = datetime.now(UTC).isoformat()
            try:
                await heartbeat_repo.bump(
                    "internet_check_loop", expected_interval_s=30
                )
            except Exception:
                pass
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                return

    async def _keep_awake_loop() -> None:
        """P.104 — hold the machine awake while the engine trades.

        The host sleeps after 15 minutes idle even on AC, which cost 185.9 h
        of frozen process in 32 days and twice ran through the market open.
        A suspend is invisible to every other guard (no crash, no log line,
        no missed heartbeat — the whole process stops existing in time), so
        the only real fix is not to let it happen during a session.

        Held ONLY while the engine is live and inside RTH; released outside,
        so the machine sleeps normally the rest of the day. That is the
        operator's stated intent: the PC being off is normal operation.

        Cadence is 60 s — comfortably inside the 900 s idle timer — and the
        heartbeat carries `last_error` when the lock is wanted but not in
        force, so a silently-failing wake lock cannot read green.
        """
        from app import power
        from app.modules.regime.loop import is_rth as _regime_is_rth

        while True:
            want = False
            err: str | None = None
            try:
                orch = getattr(app.state, "orchestrator", None)
                ks = getattr(app.state, "kill_switch", None)
                engine_up = orch is not None and not bool(
                    getattr(ks, "killed", False)
                )
                want = power.should_keep_awake(
                    engine_up=engine_up, in_rth=_regime_is_rth()
                )
            except Exception as e:  # noqa: BLE001 — never break the loop
                err = f"rth_probe_failed: {type(e).__name__}"
            if err is None:
                applied = power.set_keep_awake(want)
                if applied is False:
                    err = "SetThreadExecutionState refused the wake lock"
                elif applied is None and want:
                    # Documented no-op off Windows — not an error.
                    err = None
            app.state.keep_awake_held = power.is_held()
            app.state.keep_awake_wanted = want
            try:
                await heartbeat_repo.bump(
                    "keep_awake_loop", expected_interval_s=60, last_error=err
                )
            except Exception:
                pass
            try:
                await asyncio.sleep(60)
            except asyncio.CancelledError:
                # Never leave the machine pinned awake by a stopped app.
                with suppress(Exception):
                    power.release()
                return

    async def _external_heartbeat_loop() -> None:
        """P.104 — the dead-man's switch: the only alert path that survives
        this app or this machine dying.

        Every other channel (ntfy, Slack, email, tray) dispatches on our own
        event loop, so the process that would raise the alarm is the one
        that stopped. Measured consequence over 32 days on this machine: 6
        Windows dirty shutdowns — 6 of them inside a trading session — and
        185.9 h of S3 sleep, and not one of them notified the operator. The
        app cannot page you about its own death; only something off the box
        can.

        So while we are alive we GET a healthchecks.io-style ping URL on a
        timer. When the pings stop — crash, sleep, power cut, network gone —
        THEIR server pages the operator after the grace period.

        Default-off: no URL stored, no loop work, no heartbeat error. The
        URL is re-read every cycle so saving it takes effect without a
        restart.
        """
        import httpx

        from app.modules import secrets as _secrets

        while True:
            url = ""
            err: str | None = None
            with suppress(Exception):
                url = (
                    _secrets.get(DEFAULT_TENANT_ID, "external_heartbeat_url")
                    or ""
                ).strip()
            if url:
                try:
                    async with httpx.AsyncClient(timeout=10.0) as client:
                        resp = await client.get(url)
                    if resp.status_code >= 400:
                        err = f"ping returned HTTP {resp.status_code}"
                except Exception as e:  # noqa: BLE001 — never break the loop
                    err = f"ping failed: {type(e).__name__}"
                app.state.external_heartbeat_ok = err is None
                app.state.external_heartbeat_last = datetime.now(UTC).isoformat()
            else:
                # Not configured is not a failure — it is the default.
                app.state.external_heartbeat_ok = None
            try:
                await heartbeat_repo.bump(
                    "external_heartbeat_loop",
                    expected_interval_s=60,
                    last_error=err,
                )
            except Exception:
                pass
            try:
                await asyncio.sleep(60)
            except asyncio.CancelledError:
                return

    async def _db_size_loop() -> None:
        """Compute SQLite DB file size every 5 minutes + weekly VACUUM.

        VACUUM uses a fresh aiosqlite connection with isolation_level
        explicitly nulled (SQLite forbids VACUUM inside a transaction).
        It runs at most once per ISO week (week-of-year).
        """
        import os as _os
        last_vacuum_iso: str | None = None
        db_url = settings.database_url or ""
        # Best-effort: extract the file path from a sqlite+aiosqlite URL.
        db_path: str | None = None
        if db_url.startswith("sqlite") and ":///" in db_url:
            db_path = db_url.split(":///", 1)[1]
        # P.101 review 19 — the last maintenance failure, kept on the
        # heartbeat until a VACUUM succeeds.
        vacuum_err: str | None = None
        while True:
            try:
                if db_path and _os.path.exists(db_path):
                    size_b = _os.path.getsize(db_path)
                    app.state.db_size_mb = round(size_b / (1024 * 1024), 2)
                    # Weekly VACUUM (Sundays at hour 03 UTC).
                    now = datetime.now(UTC)
                    ymw = now.strftime("%Y-%W")
                    if (
                        now.weekday() == 6
                        and now.hour == 3
                        and last_vacuum_iso != ymw
                    ):
                        try:
                            import aiosqlite
                            # P.101 review 19 — autocommit at CONNECT time.
                            # Setting `conn.isolation_level` afterwards runs
                            # on the event-loop thread against a connection
                            # owned by aiosqlite's worker thread, and raised
                            # ProgrammingError on every attempt: the weekly
                            # VACUUM had never run.
                            async with aiosqlite.connect(
                                db_path, isolation_level=None
                            ) as conn:
                                await conn.execute("VACUUM")
                            last_vacuum_iso = ymw
                            vacuum_err = None
                            log.info(
                                "db.vacuum_complete",
                                size_mb=app.state.db_size_mb,
                            )
                        except Exception as e:
                            log.exception("db.vacuum_err")
                            vacuum_err = (
                                f"weekly VACUUM failed: {type(e).__name__}"
                            )
            except Exception:
                log.exception("db_size_loop.err")
            try:
                await heartbeat_repo.bump(
                    "db_size_loop",
                    expected_interval_s=300,
                    last_error=vacuum_err,
                )
            except Exception:
                pass
            try:
                await asyncio.sleep(300)
            except asyncio.CancelledError:
                return

    # P.50.B2 — /api/health/summary used to scan 500 audit rows + run a
    # unified-trades query on EVERY 5s badge poll (~144k row-scans/day).
    # This 60s loop pre-computes those values into app.state; the
    # handler reads the cache once `audit_cache_ready` flips True.
    app.state.audit_cache_ready = False
    app.state.audit_errors_1h_cached = 0
    app.state.audit_warnings_1h_cached = 0
    app.state.audit_critical_1h_cached = 0
    app.state.last_trade_entry_ts_cached = None

    # P.101 review 19 (C-02) — a dead heartbeat reached nothing: not the
    # health badge, the incident ledger or any alert. The safety loops are
    # checked here every minute; a dead one is audited LOOP_HEARTBEAT_DEAD
    # (critical: ledger + alert fan-out), its recovery LOOP_HEARTBEAT_RECOVERED
    # (per loop), and the health summary reads `safety_loops_state`.
    app.state.safety_loops_state = {
        "dead": [], "erroring": [], "ts": None, "armed_at": None,
    }
    _dead_safety: set[str] = set()

    async def _check_safety_heartbeats() -> None:
        # P.101 review 20 (LOOPS19-1) — not before the process has
        # registered its loops (heartbeat_repo.mark_registry_complete, after
        # the loops are created). Its first pass ran with nothing
        # registered: every stale row from the last process read dead with no
        # spawn grace, and a DEMO or keyless relaunch after ~10 min off
        # audited LOOP_HEARTBEAT_DEAD for every safety loop (reconciler
        # included), paged the alert channel and held the badge red for an
        # hour.
        if not heartbeat_repo.registry_complete:
            return
        now_u = datetime.now(UTC).timestamp()
        dead: list[str] = []
        erroring: list[dict[str, Any]] = []
        rows = await heartbeat_repo.list_all()
        by_name = {r.name: r for r in rows}
        for r in rows:
            if not r.safety or r.spawned is False:
                continue
            # A loop started less than one tolerance ago has not had the
            # chance to beat yet (its row may be a stale one from the last
            # process). P.101 review 20 — the grace is the repo's
            # (`in_grace`), the same one /api/health/tasks reports.
            if not r.alive and not r.in_grace:
                dead.append(r.name)
            elif r.alive and r.last_error:
                erroring.append({"name": r.name, "error": r.last_error})
        for name in sorted(set(dead) - _dead_safety):
            r = by_name[name]
            with suppress(Exception):
                await audit_logger.record(
                    action="LOOP_HEARTBEAT_DEAD",
                    user="system",
                    payload={
                        "key": name,
                        "loop": name,
                        "age_s": int(now_u - r.last_heartbeat_unix)
                        if r.last_heartbeat_unix else None,
                        "expected_interval_s": r.expected_interval_s,
                        "last_error": r.last_error,
                        "note": (
                            "a real-money safety loop stopped beating - the "
                            "control it runs is not being enforced"
                        ),
                    },
                )
        # P.101 review 20 — a loop that left the dead set recovered only
        # if it beats again: one stopped on purpose (a switch to DEMO stops
        # the reconciler) was audited RECOVERED, which closed its incident
        # although it never beat. Dropped without an audit (the incident
        # sweep closes it once the loop beats in a later run); a loop
        # restarted and still in its start-up grace stays dead until it
        # beats.
        _still: set[str] = set()
        for name in sorted(_dead_safety - set(dead)):
            _r = by_name.get(name)
            if _r is not None and _r.alive:
                with suppress(Exception):
                    await audit_logger.record(
                        action="LOOP_HEARTBEAT_RECOVERED",
                        user="system",
                        payload={"key": name, "loop": name},
                    )
            elif _r is not None and _r.spawned is not False:
                _still.add(name)
        _dead_safety.clear()
        _dead_safety.update(dead)
        _dead_safety.update(_still)
        app.state.safety_loops_state = {
            "dead": dead,
            "erroring": erroring,
            "ts": datetime.now(UTC).isoformat(),
            "armed_at": (app.state.safety_loops_state or {}).get("armed_at"),
        }

    # P.101 review 20 — one watchdog pass on demand (the audit-cache loop
    # runs it every 60 s).
    app.state.check_safety_heartbeats = _check_safety_heartbeats

    async def _audit_cache_loop() -> None:
        from datetime import timedelta as _td

        from app.api.health import (
            _classify_audit_action,
            is_critical_audit_action,
        )

        while True:
            # P.101 review 19 — per-step outcome for the heartbeat. A failed
            # count read used to keep the frozen cache "ready" (the badge
            # stopped counting criticals) behind a green heartbeat, and one
            # try block let an audit or trades read failure also disable the
            # feed-health edge and the strategy-tick record.
            cycle_errs: list[str] = []
            try:
                errors = warnings = critical = 0
                cutoff = datetime.now(UTC) - _td(hours=1)
                rows = await audit_repo.recent(limit=500)
                for r in rows:
                    ts = getattr(r, "ts", None)
                    if ts is None:
                        continue
                    if ts.tzinfo is None:
                        ts = ts.replace(tzinfo=UTC)
                    if ts < cutoff:
                        continue
                    action = getattr(r, "action", "")
                    cls = _classify_audit_action(action)
                    if cls == "error":
                        errors += 1
                    elif cls == "warning":
                        warnings += 1
                    # P.90 B2 — critical set is separate from the
                    # error/warning taxonomy; any hit turns the badge red.
                    if is_critical_audit_action(action):
                        critical += 1
                app.state.audit_errors_1h_cached = errors
                app.state.audit_warnings_1h_cached = warnings
                app.state.audit_critical_1h_cached = critical
                app.state.audit_cache_ready = True
            except Exception as e:
                log.exception("audit_cache_loop.err")
                # A stale cache must not be served as current: the summary
                # falls back to its inline scan until a count read succeeds.
                app.state.audit_cache_ready = False
                cycle_errs.append(f"audit counts: {type(e).__name__}")
            try:
                latest = await trades_repo.list_recent_unified(
                    include_baseline=True, limit=1
                )
                ts_val = None
                if latest:
                    t = latest[0]
                    ts_val = (
                        t.get("entry_time") if isinstance(t, dict)
                        else getattr(t, "entry_time", None)
                    )
                    if isinstance(ts_val, str):
                        try:
                            ts_val = datetime.fromisoformat(ts_val)
                        except Exception:
                            ts_val = None
                app.state.last_trade_entry_ts_cached = ts_val
            except Exception as e:
                log.exception("audit_cache_loop.last_trade_err")
                cycle_errs.append(f"last trade: {type(e).__name__}")
            try:
                # P.63.C — data-feed health gauges + degraded-edge audit.
                # Runs here (60s cadence, off the hot tick path) so a
                # silently-frozen feed surfaces as a DATA_FEED_DEGRADED row +
                # a metric, and recovery as DATA_FEED_RECOVERED.
                from app.api.health import compute_feed_health, feed_audit_payload
                from app.observability.metrics import metrics as _metrics

                _now = datetime.now(UTC)
                degraded, bar_age_s, _ds, _dp = compute_feed_health(
                    app.state, _now
                )
                if bar_age_s is not None:
                    _metrics.gauge(
                        "data_feed_bar_age_s",
                        "age of the most recent real market-data bar (s)",
                    ).set(float(bar_age_s))
                _metrics.gauge(
                    "data_feed_degraded",
                    "1 when the market-data feed is degraded/stale, else 0",
                ).set(1.0 if degraded else 0.0)
                _prev = getattr(app.state, "_prev_feed_degraded", False)
                # P.101 review 19/20 — the websocket-fed core symbols' own
                # freshness, whether the stream itself stopped and how many
                # core symbols the REST rescue is refilling ride on the
                # DATA_FEED rows (any REST fetch refreshes the broker stamp).
                _feed_payload = feed_audit_payload(
                    app.state, _now, bar_age_s=bar_age_s, data_source=_ds
                )
                if degraded and not _prev:
                    with suppress(Exception):
                        await audit_logger.record(
                            action="DATA_FEED_DEGRADED",
                            user="system",
                            payload=_feed_payload,
                        )
                elif _prev and not degraded:
                    with suppress(Exception):
                        await audit_logger.record(
                            action="DATA_FEED_RECOVERED",
                            user="system",
                            payload=_feed_payload,
                        )
                app.state._prev_feed_degraded = degraded
            except Exception as e:
                log.exception("audit_cache_loop.feed_err")
                cycle_errs.append(f"feed health: {type(e).__name__}")
            try:
                # P.99 INC-4 — record when the strategy loop last completed a
                # trading tick, so if this run ends without a clean shutdown
                # the next boot can say when trading stopped. Written only
                # when the value moves, at most once a minute.
                _lt = getattr(
                    getattr(app.state, "orchestrator", None), "last_tick_at", None
                )
                if isinstance(_lt, datetime) and _lt != getattr(
                    app.state, "_persisted_strategy_tick", None
                ):
                    _aware = _lt if _lt.tzinfo is not None else _lt.replace(tzinfo=UTC)
                    try:
                        await engine_state_repo.set(
                            "strategy_last_tick",
                            {"unix": _aware.timestamp(), "at": _aware.isoformat()},
                        )
                        app.state._persisted_strategy_tick = _lt
                    except Exception as e:  # noqa: BLE001
                        log.warning(
                            "audit_cache_loop.strategy_tick_persist_err", err=str(e)
                        )
                        cycle_errs.append("strategy tick record")
            except Exception as e:
                log.exception("audit_cache_loop.tick_err")
                cycle_errs.append(f"strategy tick: {type(e).__name__}")
            try:
                await _check_safety_heartbeats()
            except Exception as e:
                log.exception("audit_cache_loop.safety_err")
                cycle_errs.append(f"safety loops: {type(e).__name__}")
            with suppress(Exception):
                await heartbeat_repo.bump(
                    "audit_cache_loop",
                    expected_interval_s=60,
                    last_error="; ".join(cycle_errs) or None,
                )
            try:
                await asyncio.sleep(60)
            except asyncio.CancelledError:
                return

    try:
        app.state.clock_skew_task = asyncio.create_task(
            _clock_skew_loop(), name="clock_skew_loop"
        )
        app.state.internet_check_task = asyncio.create_task(
            _internet_check_loop(), name="internet_check_loop"
        )
        # P.104 — keep the host awake while the engine trades.
        app.state.keep_awake_task = asyncio.create_task(
            _keep_awake_loop(), name="keep_awake_loop"
        )
        # P.104 — external dead-man's switch (no URL stored = no-op).
        app.state.external_heartbeat_task = asyncio.create_task(
            _external_heartbeat_loop(), name="external_heartbeat_loop"
        )
        app.state.db_size_task = asyncio.create_task(
            _db_size_loop(), name="db_size_loop"
        )
        app.state.audit_cache_task = asyncio.create_task(
            _audit_cache_loop(), name="audit_cache_loop"
        )
        log.info("startup.health_probes_ready")
    except Exception:
        log.exception("startup.health_probes_err")

    # P.41.H — BASELINE subsystem. Parallel background runner that
    # owns one virtual book per registered strategy. Coexists with
    # whatever primary mode (DEMO/PAPER/LIVE) is active — baseline
    # books never touch real capital, trades are tagged source="BASELINE".
    baseline_runner = None
    baseline_book_manager = None
    baseline_broker = None
    baseline_trade_repo = None  # P.71 — exposed on app.state for the P/L header
    # P.41.H.D — engine_state.baseline_config overrides the env/setting
    # so the operator's Settings drawer toggle persists across restarts.
    _baseline_cfg: dict[str, Any] = (
        await engine_state_repo.get("baseline_config")
    ) or {}
    # P.41.I — auto-enable baseline on first run ONLY. We respect
    # any explicit operator preference saved in engine_state (so toggling
    # OFF in Settings sticks across restarts). When `is_first_run()` is
    # true AND no operator preference exists yet, default `enabled=True`
    # so a fresh install opens to a running baseline subsystem.
    try:
        from app import paths as _app_paths

        _first_run = _app_paths.is_first_run()
    except Exception:
        _first_run = False
    if _first_run and "enabled" not in _baseline_cfg:
        _baseline_cfg["enabled"] = True
        _baseline_cfg["auto_enabled_on_first_run"] = True
        try:
            await engine_state_repo.set("baseline_config", _baseline_cfg)
        except Exception as _e:
            log.warning("startup.baseline_first_run_persist_err", err=str(_e))
        else:
            log.info("startup.baseline_auto_enabled_on_first_run")
    _baseline_enabled_effective: bool = bool(
        _baseline_cfg.get("enabled", settings.baseline_enabled)
    )
    _baseline_starting_equity_effective: float = float(
        _baseline_cfg.get(
            "starting_equity",
            settings.baseline_starting_equity_per_strategy,
        )
    )
    _baseline_drawdown_pause_pct_effective: float = float(
        _baseline_cfg.get(
            "drawdown_pause_pct",
            settings.baseline_book_drawdown_pause_pct,
        )
    )
    if _baseline_enabled_effective and orchestrator is not None:
        try:
            # P.101 review 19 — the construction lives in
            # app.modules.baseline.bootstrap, shared with soft_restart (which
            # now builds the subsystem when a boot could not: a
            # dashboard-only boot, or a warmup that raised). Separate
            # strategy instances (P.97 A4), real-price marking (P.73), the
            # hold ceiling (P.98 C) and the risk-flag replay all live there.
            from app.db.repos.baseline_trade_repo import BaselineTradeRepo
            from app.modules.baseline.bootstrap import build_baseline_subsystem

            # Exposed on app.state even if the build below fails (the P/L
            # header reads the validation book's closed trades from it).
            baseline_trade_repo = BaselineTradeRepo(db)
            (
                baseline_runner,
                baseline_book_manager,
                baseline_broker,
                baseline_trade_repo,
            ) = await build_baseline_subsystem(
                state=app.state,
                settings=settings,
                db=db,
                orchestrator=orchestrator,
                market_data=market_data,
                anthropic=anthropic,
                finnhub=finnhub,
                audit_logger=audit_logger,
                engine_state_repo=engine_state_repo,
                starting_equity=_baseline_starting_equity_effective,
                drawdown_pause_pct=_baseline_drawdown_pause_pct_effective,
            )
            log.info(
                "startup.baseline_subsystem_ready",
                strategies=[s.id for s in baseline_runner.strategies],
                starting_equity=settings.baseline_starting_equity_per_strategy,
            )
        except Exception as e:
            log.warning(
                "startup.baseline_subsystem_err", err=str(e), exc_info=True,
            )
            baseline_runner = None
            baseline_book_manager = None
            baseline_broker = None
    app.state.baseline_runner = baseline_runner
    app.state.baseline_book_manager = baseline_book_manager
    app.state.baseline_broker = baseline_broker
    # P.71 — the /api/analytics/account endpoint reads the BASELINE validation
    # book's realized P&L from this repo to surface it in the header (kept
    # separate from the real account; None-safe when baseline is disabled).
    app.state.baseline_trade_repo = baseline_trade_repo

    # P.28.C4 — freeze windows repo for operator-declared param freezes.
    from app.db.repos.freeze_windows_repo import FreezeWindowsRepo

    freeze_windows_repo = FreezeWindowsRepo(db)
    app.state.freeze_windows_repo = freeze_windows_repo
    # Late-bind into ParamTuner so its run_once() consults freezes.
    if "param_tuner" in dir() and param_tuner is not None:
        param_tuner.freeze_windows_repo = freeze_windows_repo

    # P.28.B2 — counterfactual fork repo + runner.
    from app.db.repos.counterfactual_fork_repo import CounterfactualForkRepo
    from app.modules.learning.counterfactual_fork import (
        CounterfactualForkRunner,
    )

    counterfactual_fork_repo = CounterfactualForkRepo(db)
    counterfactual_fork_runner = CounterfactualForkRunner(
        repo=counterfactual_fork_repo,
        trades_repo=trades_repo,
        audit_logger=audit_logger,
        broadcaster=broadcaster,
    )
    app.state.counterfactual_fork_repo = counterfactual_fork_repo
    app.state.counterfactual_fork_runner = counterfactual_fork_runner

    # P.28.B3 — Bayesian-bucket learner. Runs in shadow alongside the
    # legacy EWMA path until the 30-day comparison clears + operator
    # flips `LEARNING_USE_BAYESIAN_BUCKETS=1`.
    from app.modules.adaptive.bayesian_buckets import BayesianBucketLearner

    bayesian_bucket_learner = BayesianBucketLearner(
        engine_state_repo=engine_state_repo
    )
    try:
        await bayesian_bucket_learner.restore()
    except Exception:
        log.exception("startup.bayesian_buckets_restore_err")
    app.state.bayesian_bucket_learner = bayesian_bucket_learner

    # P.28.A1 — LifecycleManager wired into a weekly periodic task.
    # The module existed since P.27.C but had no scheduler.
    #
    # P.95 — CORRECTING THIS COMMENT. It used to claim that wiring the
    # scheduler made the Tier-3 surfaces fire. Two of them do (correlation
    # sleeve cuts and DECAY_FLAG halving need only trades_repo + slots),
    # but **Tier-3 edge-decay AUTO-DISABLE has never run in production**,
    # and wiring the repo alone would not change that. There are THREE
    # dead links, all verified:
    #   1. `app.state.track_record_repo` is never assigned anywhere in the
    #      tree, so `track_record_repo` below is always None;
    #   2. even given a repo, `_build_decay_inputs` reads
    #      `realized_sharpe_30` / `realized_sharpe_100` / `n_trades_30d`,
    #      which do not exist on StrategyTrackRecordModel and which
    #      nothing in `app/` writes — every getattr returns None and
    #      EdgeDecayMonitor short-circuits to `insufficient_realized_data`;
    #   3. AUTO_DISABLE additionally requires `days_in_decay >= 60`,
    #      derived from `engine_state["decay_first_flag_<sid>"]`, which is
    #      READ by lifecycle_manager and WRITTEN NOWHERE — so the tier is
    #      unreachable by construction.
    # And even fully built it returns `no_backtest_baseline` whenever
    # `backtest_sharpe` is None or <= 0, which is every strategy on this
    # book today.
    #
    # `ops/wiring_check.py` declares this as an ACKNOWLEDGED gap, which is
    # the honest state. Building it is a standalone change that should
    # ship SHADOW-FIRST (compute and audit the disable it WOULD make,
    # behind a default-off flag) — switching on a never-validated
    # automatic disable at a ship gate is its own risk.
    from app.modules.strategies.lifecycle_manager import LifecycleManager

    track_record_repo = getattr(app.state, "track_record_repo", None)
    lifecycle_manager: LifecycleManager | None = None
    if orchestrator is not None:
        async def _sleeve_setter(sid: str, new_sleeve: float) -> None:
            slot = orchestrator.slots.get(sid)
            if slot is not None:
                # p41.9.4 — sleeve lives on slot.strategy (StrategySlot has no
                # sleeve_pct field). LifecycleManager Tier-3 sleeve cuts were
                # silently raising AttributeError on the old slot.sleeve_pct.
                slot.strategy.sleeve_pct = float(new_sleeve)

        lifecycle_manager = LifecycleManager(
            orchestrator=orchestrator,
            trades_repo=trades_repo,
            track_record_repo=track_record_repo,
            engine_state_repo=engine_state_repo,
            audit_logger=audit_logger,
            sleeve_setter=_sleeve_setter,
        )
        app.state.lifecycle_manager = lifecycle_manager

    async def _run_llm_governor() -> None:
        # P.101 review M2 — read, prune and write under the SAME lock the cost
        # recorder holds; an LLM call recorded between this read and write
        # was otherwise lost, understating the 30-day spend the cap reads.
        async with _spend_lock:
            try:
                spend = await engine_state_repo.get("llm_spend_daily")
            except Exception:
                spend = None
            if not isinstance(spend, dict):
                return
            # P.31 F12 — prune entries older than 90 days. Long-running
            # installs accumulate years of date keys, ballooning the dict
            # and slowing every governor decision. The cost-governor
            # window is 30 days; 90 days of headroom is generous.
            try:
                cutoff = (
                    datetime.now(UTC).date() - timedelta(days=90)
                ).isoformat()
                pruned = {
                    k: v
                    for k, v in spend.items()
                    if isinstance(k, str) and k >= cutoff
                }
                if len(pruned) != len(spend):
                    await engine_state_repo.set("llm_spend_daily", pruned)
                spend = pruned
            except Exception:
                log.warning("llm_governor.spend_prune_err", exc_info=True)
        decision = llm_cost_governor.decide(daily_spend=spend)
        # P.101 — the strategy's own sub-cap was never enforced here (only the
        # global $250). The tighter of the two verdicts wins.
        _feature_decision = llm_cost_governor.decide(
            daily_spend=spend, feature="llm_event_strategy"
        )
        _rank = {"OK": 0, "WARN": 1, "DISABLE": 2}
        if _rank.get(_feature_decision.action, 0) > _rank.get(decision.action, 0):
            decision = _feature_decision
        await llm_cost_governor.enforce(
            decision,
            orchestrator=getattr(app.state, "orchestrator", None),
            audit_logger=getattr(app.state, "audit_logger", None),
            alert_sink=getattr(app.state, "alert_sink", None),
        )

    # P.53 — expose a one-shot hook so soft_restart can re-enforce the
    # LLM budget on its freshly-rebuilt orchestrator (the closure reads
    # app.state.orchestrator dynamically, so it targets the new one).
    app.state.run_llm_governor_once = _run_llm_governor

    track_record_task: asyncio.Task | None = None

    async def _track_record_loop() -> None:
        # P.101 review 19 — each run's failures ride on the heartbeat.
        async def _run_both() -> str | None:
            errs: list[str] = []
            try:
                await track_record_writer.run()
            except Exception as e:
                log.exception("track_record.run_err")
                errs.append(f"track record: {type(e).__name__}")
            try:
                await _run_llm_governor()
            except Exception as e:
                log.exception("llm_cost_governor.run_err")
                errs.append(f"llm governor: {type(e).__name__}")
            return "; ".join(errs) or None

        # Initial run so the UI has data immediately on first boot.
        _err = await _run_both()
        # P.41.E F3 — bump heartbeat so /api/health/tasks reflects reality.
        with suppress(Exception):
            await heartbeat_repo.bump(
                "track_record_loop",
                expected_interval_s=24 * 3600,
                last_error=_err,
            )
        while True:
            try:
                await asyncio.sleep(24 * 3600)
            except asyncio.CancelledError:
                return
            _err = await _run_both()
            with suppress(Exception):
                await heartbeat_repo.bump(
                    "track_record_loop",
                    expected_interval_s=24 * 3600,
                    last_error=_err,
                )

    try:
        track_record_task = asyncio.create_task(
            _track_record_loop(), name="track_record_writer"
        )
        log.info("startup.track_record_writer_started")
    except Exception as e:
        log.warning("startup.track_record_writer_err", err=str(e))

    # P.27.A — periodic snapshot loop. Captures full bot state every
    # 30 minutes so the time-machine has dense enough data for
    # operator queries. Skips out of RTH to keep storage flat — but
    # always captures one EOD snapshot at first opportunity.
    snapshot_task: asyncio.Task | None = None
    _SNAPSHOT_INTERVAL_S = 30 * 60  # 30 minutes

    async def _snapshot_loop() -> None:
        # P.101 review 19 — `capture` catches every build / write error and
        # returns None, so the loop's own except never fired and it read
        # healthy while no snapshot was written.
        async def _capture() -> str | None:
            try:
                row_id = await snapshot_writer.capture(source="periodic")
            except Exception as e:
                log.exception("snapshot.capture_err")
                return f"{type(e).__name__}: {e}"[:200]
            return None if row_id is not None else "no snapshot written"

        # Capture once on startup so a fresh boot has a baseline.
        _err = await _capture()
        # P.41.E F3 — heartbeat so /api/health/tasks reflects reality.
        with suppress(Exception):
            await heartbeat_repo.bump(
                "snapshot_loop",
                expected_interval_s=_SNAPSHOT_INTERVAL_S,
                last_error=_err,
            )
        while True:
            try:
                await asyncio.sleep(_SNAPSHOT_INTERVAL_S)
            except asyncio.CancelledError:
                return
            _err = await _capture()
            with suppress(Exception):
                await heartbeat_repo.bump(
                    "snapshot_loop",
                    expected_interval_s=_SNAPSHOT_INTERVAL_S,
                    last_error=_err,
                )

    try:
        snapshot_task = asyncio.create_task(
            _snapshot_loop(), name="time_machine_snapshot"
        )
        log.info("startup.snapshot_loop_started")
    except Exception as e:
        log.warning("startup.snapshot_loop_err", err=str(e))

    # P.27.B — Tier 2 daily param-tuner loop + Tier 5 weekly
    # walk-forward CV revert checker. Both run in their own asyncio
    # tasks; both gate via Tier 5 internally + audit-row everything.
    param_tuner_task: asyncio.Task | None = None
    walk_forward_task: asyncio.Task | None = None
    _PARAM_TUNER_INTERVAL_S = 24 * 3600       # daily
    _WALK_FORWARD_INTERVAL_S = 7 * 24 * 3600  # weekly
    _BOOT_DELAY_PARAM_TUNER_S = 6 * 3600      # 6h boot delay (let
                                              # AdaptiveLearner restore
                                              # + first trades close)
    _BOOT_DELAY_WALK_FORWARD_S = 24 * 3600    # 24h boot delay

    # ── P.90 C7 — persisted loop watermarks ─────────────────────────────
    # The fixed boot delays (6h/24h) reset on EVERY process start, and
    # the 2h keep-alive relaunch means the long-delay loops (param
    # tuner, walk-forward, self-refine, lifecycle) may have NEVER run on
    # a restart-heavy box. A persisted last-run watermark turns the boot
    # delay into the REMAINDER of the interval since the last real run —
    # an overdue loop fires after a short settle instead of waiting the
    # full designed delay again.
    async def _loop_boot_sleep(
        name: str, *, interval_s: float, first_boot_delay_s: float
    ) -> None:
        last_iso = None
        with suppress(Exception):
            last_iso = await engine_state_repo.get(f"loop_last_run_{name}")
        delay = _watermark_delay(
            last_iso,
            interval_s=interval_s,
            first_boot_delay_s=first_boot_delay_s,
        )
        await asyncio.sleep(delay)

    async def _mark_loop_run(name: str) -> None:
        with suppress(Exception):
            await engine_state_repo.set(
                f"loop_last_run_{name}", datetime.now(UTC).isoformat()
            )

    async def _param_tuner_loop() -> None:
        try:
            await _loop_boot_sleep(
                "param_tuner",
                interval_s=_PARAM_TUNER_INTERVAL_S,
                first_boot_delay_s=_BOOT_DELAY_PARAM_TUNER_S,
            )
        except asyncio.CancelledError:
            return
        while True:
            _err: str | None = None
            try:
                _summary = await param_tuner.run_once()
                # P.101 review 19 — a failed trades read returned a normal
                # summary, the watermark was written, and the failed day
                # counted as done (next attempt 24 h later).
                if "list_recent_failed" in (
                    getattr(_summary, "skipped", None) or []
                ):
                    _err = "trades read failed - nothing was tuned"
                else:
                    await _mark_loop_run("param_tuner")
            except Exception as e:
                log.exception("param_tuner.run_err")
                _err = f"{type(e).__name__}: {e}"[:200]
            # P.41.E F3 — heartbeat so /api/health/tasks reflects reality.
            with suppress(Exception):
                await heartbeat_repo.bump(
                    "param_tuner_loop",
                    expected_interval_s=_PARAM_TUNER_INTERVAL_S,
                    last_error=_err,
                )
            try:
                await asyncio.sleep(_PARAM_TUNER_INTERVAL_S)
            except asyncio.CancelledError:
                return

    async def _walk_forward_loop() -> None:
        # P.46.B.1 — heartbeat BEFORE the first run_once so a crash on the
        # initial iteration still shows the task as "registered" rather
        # than missing from /api/health/tasks entirely.
        with suppress(Exception):
            # P.101 review 20 (CLM19-LOOP-3) — keep the last run's failure: a
            # relaunch cleared it before the loop had run once.
            await heartbeat_repo.bump(
                "walk_forward_loop",
                expected_interval_s=_WALK_FORWARD_INTERVAL_S,
                keep_error=True,
            )
        try:
            await _loop_boot_sleep(
                "walk_forward",
                interval_s=_WALK_FORWARD_INTERVAL_S,
                first_boot_delay_s=_BOOT_DELAY_WALK_FORWARD_S,
            )
        except asyncio.CancelledError:
            return
        while True:
            _err: str | None = None
            try:
                _summary = await walk_forward_cv.run_once()
                _cv_errs = list(getattr(_summary, "errors", None) or [])
                if _cv_errs:
                    # P.101 review 19 — some overrides could not be
                    # re-validated; the pass is not recorded as done.
                    _err = (
                        f"{len(_cv_errs)} validations failed: "
                        + ", ".join(_cv_errs[:3])
                    )[:300]
                else:
                    await _mark_loop_run("walk_forward")
            except Exception as e:
                log.exception("walk_forward_cv.run_err")
                _err = f"{type(e).__name__}: {e}"[:200]
            # P.41.E F3 — heartbeat so /api/health/tasks reflects reality.
            with suppress(Exception):
                await heartbeat_repo.bump(
                    "walk_forward_loop",
                    expected_interval_s=_WALK_FORWARD_INTERVAL_S,
                    last_error=_err,
                )
            try:
                await asyncio.sleep(_WALK_FORWARD_INTERVAL_S)
            except asyncio.CancelledError:
                return

    try:
        param_tuner_task = asyncio.create_task(
            _param_tuner_loop(), name="param_tuner"
        )
        log.info("startup.param_tuner_loop_started")
    except Exception as e:
        log.warning("startup.param_tuner_loop_err", err=str(e))

    try:
        walk_forward_task = asyncio.create_task(
            _walk_forward_loop(), name="walk_forward_cv"
        )
        log.info("startup.walk_forward_loop_started")
    except Exception as e:
        log.warning("startup.walk_forward_loop_err", err=str(e))

    # P.27.C — drawdown throttle loop. 5-minute cadence during RTH;
    # we keep it 5-minute always for v1 and let the throttle's
    # internal idempotency keep audit-row noise low (it's a no-op
    # when nothing changed).
    drawdown_task: asyncio.Task | None = None
    # P.103 round 22 (tests#0) — a test may shorten these (never lengthen:
    # loop_seconds_override clamps them to the defaults below).
    from app.modules.risk.drawdown_throttle import loop_seconds_override

    _DRAWDOWN_INTERVAL_S = loop_seconds_override(
        os.environ.get("TRA_DRAWDOWN_INTERVAL_S"), default=5 * 60
    )  # 5 minutes
    _BOOT_DELAY_DRAWDOWN_S = loop_seconds_override(
        os.environ.get("TRA_DRAWDOWN_BOOT_DELAY_S"), default=5 * 60
    )  # 5min boot delay so equity
                                       # snapshots have a baseline

    async def _drawdown_throttle_loop() -> None:
        try:
            await asyncio.sleep(_BOOT_DELAY_DRAWDOWN_S)
        except asyncio.CancelledError:
            return
        from app.modules.risk.drawdown_throttle import rebuild_skip_step

        while True:
            _err: str | None = None
            _next_sleep = _DRAWDOWN_INTERVAL_S
            try:
                _decision = await drawdown_throttle.run_once()
                # P.101 review 19 — the throttle returned NO_DATA every
                # cycle when its equity read failed or found nothing, and it
                # evaluated a stale series without complaint, while this loop
                # read ALIVE and error-free: the drawdown tiers (in LIVE the
                # kill-switch tier) could never fire, unnoticed.
                _eq_err = getattr(drawdown_throttle, "last_equity_error", None)
                _newest = getattr(drawdown_throttle, "last_newest_row_ts", None)
                if getattr(_decision, "kind", None) == "SKIPPED_REBUILD":
                    # P.103 (S1) — an engine rebuild is in progress: check
                    # again in seconds, not a full interval, so a tier (in
                    # LIVE the kill tier) is decided soon after it ends;
                    # a rebuild still running after 15 min is reported.
                    _next_sleep, _err = rebuild_skip_step(
                        drawdown_throttle,
                        interval_s=_DRAWDOWN_INTERVAL_S,
                        now=time.monotonic(),
                    )
                elif _eq_err:
                    _err = f"equity read failed: {_eq_err}"
                elif getattr(_decision, "kind", None) == "NO_DATA":
                    _err = (
                        "no equity rows for this mode - the drawdown throttle "
                        "cannot evaluate"
                    )
                elif isinstance(_newest, datetime):
                    _age = (datetime.now(UTC) - _newest).total_seconds()
                    _limit = max(3600, 3 * int(_EQUITY_WRITER_INTERVAL_S))
                    if _age > _limit:
                        _err = (
                            f"newest equity row is {int(_age)}s old - the "
                            f"throttle is evaluating a stale series"
                        )
            except Exception as e:
                log.exception("drawdown_throttle.run_err")
                _err = f"{type(e).__name__}: {e}"[:200]
            # P.41.E F3 — heartbeat so /api/health/tasks reflects reality.
            with suppress(Exception):
                await heartbeat_repo.bump(
                    "drawdown_throttle_loop",
                    expected_interval_s=max(1, int(_DRAWDOWN_INTERVAL_S)),
                    last_error=_err,
                )
            try:
                await asyncio.sleep(_next_sleep)
            except asyncio.CancelledError:
                return

    try:
        drawdown_task = asyncio.create_task(
            _drawdown_throttle_loop(), name="drawdown_throttle"
        )
        app.state.lifespan_loops_started.add("drawdown_throttle")
        log.info("startup.drawdown_throttle_loop_started")
    except Exception as e:
        log.warning("startup.drawdown_throttle_loop_err", err=str(e))

    # P.98 F — regime detector loop, MEASURE-ONLY. Until now
    # RegimeDetector.classify() / RegimeHistory.note() had zero callers,
    # so ctx.regime was always None and every regime gate was inert.
    # This task only PRODUCES readings into regime_history (300 s in
    # RTH / 1800 s off-hours, heartbeat "regime_loop"); enforcement
    # stays behind settings.regime_enforce_gates in the orchestrator.
    regime_task: asyncio.Task | None = None
    try:
        from app.modules.regime.loop import regime_loop as _regime_loop

        regime_task = asyncio.create_task(
            _regime_loop(app), name="regime_loop"
        )
        log.info("startup.regime_loop_started")
    except Exception as e:
        log.warning("startup.regime_loop_err", err=str(e))

    # P.27.D — Tier 4 self-refine analyzer loop. Per-strategy
    # round-robin: every 6h, dispatcher picks one strategy to focus
    # on, analyzer runs against the conversational history. Skipped
    # when Anthropic key missing (analyzer's `synthesize` returns None
    # cleanly).
    self_refine_task: asyncio.Task | None = None
    _SELF_REFINE_INTERVAL_S = 6 * 3600       # every 6 hours
    _BOOT_DELAY_SELF_REFINE_S = 6 * 3600     # 6h boot delay

    from app.modules.strategies.self_refine_analyzer import (
        NO_REFINE_RETRY,
        run_refine_cycle,
    )

    async def _self_refine_loop() -> None:
        try:
            await _loop_boot_sleep(
                "self_refine",
                interval_s=_SELF_REFINE_INTERVAL_S,
                first_boot_delay_s=_BOOT_DELAY_SELF_REFINE_S,
            )
        except asyncio.CancelledError:
            return
        _retry = NO_REFINE_RETRY
        while True:
            _sleep_s = _SELF_REFINE_INTERVAL_S
            _err: str | None = None
            # P.101 review 19 — the loop now runs whether or not a key was
            # saved at boot; without one it idles (no rotation, no spend)
            # and picks the key up once the operator saves it.
            _an = getattr(app.state, "anthropic", None)
            if _an is None or not getattr(_an, "available", False):
                with suppress(Exception):
                    await heartbeat_repo.bump(
                        "self_refine_loop",
                        expected_interval_s=_SELF_REFINE_INTERVAL_S,
                    )
                try:
                    await asyncio.sleep(_SELF_REFINE_INTERVAL_S)
                except asyncio.CancelledError:
                    return
                continue
            try:
                _summary, _retry = await run_refine_cycle(
                    refine_dispatcher, self_refine_analyzer, retry=_retry
                )
                if _retry is not NO_REFINE_RETRY:
                    # The budget could not be read (not a reached cap): try
                    # the same focus again in 10 minutes rather than losing
                    # the 6h cycle or skipping a strategy in the rotation.
                    _sleep_s = min(_SELF_REFINE_INTERVAL_S, 600)
                    _err = "LLM budget unreadable - retrying in 10 minutes"
                else:
                    await _mark_loop_run("self_refine")
            except Exception as e:
                log.exception("self_refine.run_err")
                _err = f"{type(e).__name__}: {e}"[:200]
            # P.41.E F3 — heartbeat so /api/health/tasks reflects reality.
            with suppress(Exception):
                await heartbeat_repo.bump(
                    "self_refine_loop",
                    expected_interval_s=_SELF_REFINE_INTERVAL_S,
                    last_error=_err,
                )
            try:
                await asyncio.sleep(_sleep_s)
            except asyncio.CancelledError:
                return

    try:
        # P.101 review 19 — created UNCONDITIONALLY. Only spawning it when a
        # key existed at boot meant a key saved later in Settings (which
        # hot-swaps the client and rebuilds the engine without a relaunch)
        # never started Tier-4 self-refine, and nothing said so. The body
        # idles while no key is available.
        self_refine_task = asyncio.create_task(
            _self_refine_loop(), name="self_refine_analyzer"
        )
        log.info(
            "startup.self_refine_loop_started",
            anthropic_at_boot=bool(
                anthropic is not None and getattr(anthropic, "available", False)
            ),
        )
    except Exception as e:
        log.warning("startup.self_refine_loop_err", err=str(e))

    # P.28.A1 — Lifecycle manager weekly loop. Until P.28.A1 ships,
    # `LifecycleManager.run_once()` was dead code: Tier-3 correlation
    # cuts + decay-driven auto-disable + sleeve halving never fired
    # in production. Boot delay is 24h (configurable via env) so the
    # initial run lands after the first day's track-record snapshot.
    lifecycle_task: asyncio.Task | None = None
    _LIFECYCLE_BOOT_DELAY_S = int(
        os.environ.get("TRA_LIFECYCLE_LOOP_DELAY_S", str(24 * 3600))
    )
    _LIFECYCLE_INTERVAL_S = int(
        os.environ.get("TRA_LIFECYCLE_LOOP_INTERVAL_S", str(7 * 24 * 3600))
    )

    async def _lifecycle_loop() -> None:
        try:
            await _loop_boot_sleep(
                "lifecycle",
                interval_s=_LIFECYCLE_INTERVAL_S,
                first_boot_delay_s=_LIFECYCLE_BOOT_DELAY_S,
            )
        except asyncio.CancelledError:
            return
        while True:
            # P.91 Batch 7 review — resolve the manager FRESH from app.state
            # each cycle. This closed over the BOOT-time local, so after a
            # soft_restart (mode switch / credential rebuild) it kept running
            # the dead boot manager — and on a dashboard-only boot that local
            # is None forever, so the Tier-3 auto-disable / correlation
            # sleeve-cuts / decay halving never ran at all. Same class as the
            # P.72.R breaker-loop fix.
            _lm = getattr(app.state, "lifecycle_manager", None) or lifecycle_manager
            _err: str | None = None
            if _lm is not None:
                try:
                    await _lm.run_once()
                    await _mark_loop_run("lifecycle")
                except Exception as e:
                    log.exception("lifecycle_manager.run_err")
                    _err = f"{type(e).__name__}: {e}"[:200]
            elif getattr(app.state, "orchestrator", None) is not None:
                # P.101 review 19 — an engine with no lifecycle manager is a
                # wiring gap, not an idle loop.
                _err = "not_wired: the engine has no lifecycle manager"
            with suppress(Exception):
                await heartbeat_repo.bump(
                    "lifecycle_loop",
                    expected_interval_s=_LIFECYCLE_INTERVAL_S,
                    last_error=_err,
                )
            try:
                await asyncio.sleep(_LIFECYCLE_INTERVAL_S)
            except asyncio.CancelledError:
                return

    try:
        # P.91 Batch 7 review — create the task UNCONDITIONALLY. Gating it on
        # the boot-time manager meant a LIVE boot with no live key yet (the
        # documented day-1 connect-only state) never started the loop, so
        # constructing a manager later in soft_restart had nothing to run it.
        # The loop body self-skips while no manager exists.
        if True:
            lifecycle_task = asyncio.create_task(
                _lifecycle_loop(), name="lifecycle_manager"
            )
            # P.92 — the wiring self-check's task-alive expectation is
            # gated on this marker so unit tests (no loop started) skip
            # instead of false-gapping.
            app.state.lifecycle_loop_started = True
            log.info(
                "startup.lifecycle_loop_started",
                manager_at_boot=lifecycle_manager is not None,
            )
        else:
            log.info(
                "startup.lifecycle_loop_skipped",
                reason="orchestrator not wired (DEMO without strategies)",
            )
    except Exception as e:
        log.warning("startup.lifecycle_loop_err", err=str(e))

    # P.61 — conviction evaluator loop. Re-derives PROVEN/OBSERVING from the
    # realized record (primary trades ∪ baseline shadow books) every ~6h and
    # reconciles the gate's proven set, so unproven strategies graduate when
    # they earn an edge and demote when it decays. Short boot delay lets
    # baseline produce trades first.
    conviction_task: asyncio.Task | None = None
    _CONVICTION_BOOT_DELAY_S = int(
        os.environ.get("TRA_CONVICTION_LOOP_DELAY_S", str(10 * 60))
    )
    _CONVICTION_INTERVAL_S = int(
        os.environ.get("TRA_CONVICTION_LOOP_INTERVAL_S", str(6 * 3600))
    )

    # P.101 review 19 — soft_restart sets this after building a fresh gate
    # so a newly built engine is evaluated within minutes, not up to 6 h.
    app.state.conviction_wake = asyncio.Event()

    async def _conviction_loop() -> None:
        try:
            await asyncio.sleep(_CONVICTION_BOOT_DELAY_S)
        except asyncio.CancelledError:
            return
        from datetime import UTC, datetime

        from app.db.repos.baseline_trade_repo import BaselineTradeRepo
        from app.db.repos.conviction_snapshot_repo import ConvictionSnapshotRepo
        from app.modules.strategies.base import is_scored_strategy
        from app.modules.strategies.conviction_gate import ConvictionEvaluator

        while True:
            _err: str | None = None
            try:
                gate = getattr(app.state, "conviction_gate", None)
                orch = getattr(app.state, "orchestrator", None)
                if gate is None and orch is not None:
                    # P.101 review 19 — an engine without a gate is a wiring
                    # gap (no engine at all is an idle loop).
                    _err = "not_wired: the engine has no conviction gate"
                if gate is not None and orch is not None:
                    scored = [
                        sid for sid in orch.slots.keys()
                        if is_scored_strategy(sid)
                    ]
                    evaluator = ConvictionEvaluator(
                        gate=gate,
                        db=db,
                        baseline_repo=BaselineTradeRepo(db),
                        engine_state_repo=engine_state_repo,
                        audit_logger=audit_logger,
                        strategy_repo=getattr(app.state, "strategy_repo", None),
                        # P.73 — exclude pre-cutover synthetic-price baseline
                        # rows so strategies re-prove only on real-price data.
                        baseline_since=getattr(
                            app.state, "baseline_real_prices_since", None
                        ),
                    )
                    # P.90 B6/C12 — the FULL known roster (registered slots +
                    # capability-blocked ids) so the evaluator can prune
                    # RETIRED ids from conviction_proven_ids without touching
                    # a merely-blocked strategy's state.
                    known = set(orch.slots.keys())
                    _report = getattr(app.state, "registration_report", None)
                    known |= set(getattr(_report, "skipped", None) or {})
                    res = await evaluator.run_once(scored, known_ids=known)
                    # P.63.A — persist this eval's per-strategy snapshot as a
                    # time series so the operator can chart how each strategy's
                    # realized stats trended + see when it graduated/demoted.
                    snaps = getattr(gate, "snapshot", None) or {}
                    rows = [
                        {
                            "strategy_id": sid,
                            "n": (snaps.get(sid) or {}).get("n"),
                            "expectancy": (snaps.get(sid) or {}).get("expectancy"),
                            "sharpe": (snaps.get(sid) or {}).get("sharpe"),
                            "source": (snaps.get(sid) or {}).get("source"),
                            "status": status,
                            "proven": status == "PROVEN",
                        }
                        for sid, status in res.items()
                    ]
                    with suppress(Exception):
                        await ConvictionSnapshotRepo(db).insert_batch(rows)
                    # P.63.C — record the eval wall-clock so /api/health can
                    # surface conviction_last_eval_ago_s (detects a stale loop).
                    app.state.last_conviction_eval_ts = datetime.now(UTC).replace(
                        tzinfo=None
                    )
                    # P.63.D — per-strategy micro-throttle: de-risk a single
                    # strategy in a rolling drawdown via a dedicated lever (never
                    # a kill, never touches sleeve_pct). State (the throttled set)
                    # lives on app.state so it survives cycles.
                    pst = getattr(app.state, "per_strategy_throttle", None)
                    if pst is None:
                        from app.modules.risk.per_strategy_throttle import (
                            PerStrategyThrottle,
                        )

                        pst = PerStrategyThrottle(
                            mode=getattr(settings, "mode", "PAPER"),
                            audit_logger=audit_logger,
                        )
                        app.state.per_strategy_throttle = pst
                    try:
                        await pst.evaluate(
                            getattr(gate, "last_pnls", {}) or {}, orch.slots
                        )
                    except Exception:
                        # P.46.B.2 policy — log, don't silently swallow.
                        log.warning("conviction_loop.micro_throttle_err",
                                    exc_info=True)
                    # P.63.D — refresh the per-symbol realized-slippage cache
                    # (cost context for same-symbol conflict resolution).
                    try:
                        from datetime import timedelta as _td

                        from app.db.repos.trades_repo import TradesRepo

                        orch._symbol_slippage_p50 = (
                            await TradesRepo(db).slippage_p50_by_symbol(
                                since=datetime.now(UTC).replace(tzinfo=None)
                                - _td(days=60)
                            )
                        )
                    except Exception:
                        log.warning("conviction_loop.slippage_cache_err",
                                    exc_info=True)
                    log.info(
                        "conviction_loop.cycle",
                        proven=sorted(gate.proven),
                        evaluated=len(res),
                        skipped=max(0, len(scored) - len(res)),
                    )
            except Exception as e:
                log.exception("conviction_loop.run_err")
                _err = f"{type(e).__name__}: {e}"[:200]
            with suppress(Exception):
                await heartbeat_repo.bump(
                    "conviction_loop",
                    expected_interval_s=_CONVICTION_INTERVAL_S,
                    last_error=_err,
                )
            try:
                _wake = getattr(app.state, "conviction_wake", None)
                if _wake is None:
                    await asyncio.sleep(_CONVICTION_INTERVAL_S)
                else:
                    with suppress(TimeoutError):
                        await asyncio.wait_for(
                            _wake.wait(), timeout=_CONVICTION_INTERVAL_S
                        )
                    _wake.clear()
            except asyncio.CancelledError:
                return

    # P.101 review 19 — created UNCONDITIONALLY (the body already reads the
    # gate and orchestrator fresh and skips while either is None). Gating it
    # on a boot-time gate meant a dashboard-only boot followed by a key save
    # never evaluated the gate soft_restart built: no per-strategy
    # micro-throttle, and sleeve reallocation starved of evidence for the
    # whole process.
    with suppress(Exception):
        conviction_task = asyncio.create_task(
            _conviction_loop(), name="conviction_loop"
        )
        app.state.lifespan_loops_started.add("conviction_loop")
        log.info(
            "startup.conviction_loop_started",
            gate_at_boot=getattr(app.state, "conviction_gate", None) is not None,
        )
    # P.101 review 19 — the real-price cutover stamp, read even when this
    # boot built no broker (dashboard-only): soft_restart's fresh gate must
    # know the cutover happened, or it resurrects the stale default seed.
    if getattr(app.state, "baseline_real_prices_since", None) is None:
        with suppress(Exception):
            _c_raw = await engine_state_repo.get("baseline_real_prices_since")
            if _c_raw:
                _c = datetime.fromisoformat(str(_c_raw))
                app.state.baseline_real_prices_since = (
                    _c.replace(tzinfo=None) if _c.tzinfo else _c
                )

    # ── P.101 H — pre-session checklist push ────────────────────────────
    # Once per trading day from TRA_SESSION_BRIEF_AT (08:30 ET default) until
    # the close; TRA_SESSION_BRIEF_ENABLED=0 turns it off. Reads app.state
    # fresh each minute (survives soft_restart). The decision + watermark live
    # in ops/session_brief.py; this loop only paces it.
    session_brief_task: asyncio.Task | None = None
    _SESSION_BRIEF_POLL_S = 60

    async def _session_brief_loop() -> None:
        from app.modules.ops.session_brief import run_session_brief_once

        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            return
        while True:
            _err: str | None = None
            try:
                outcome = await run_session_brief_once(app.state)
                if outcome in ("sent", "send_failed", "send_unconfirmed", "no_channel"):
                    log.info("session_brief.outcome", outcome=outcome)
                if outcome in ("watermark_unreadable", "send_failed"):
                    _err = f"session brief: {outcome}"
            except asyncio.CancelledError:
                return
            except Exception as e:  # noqa: BLE001
                log.warning("session_brief.loop_err", err=str(e))
                _err = f"{type(e).__name__}: {e}"[:200]
            # P.101 review 19 — bumped after the except, with the error: a
            # run that raised skipped the bump, so a live-but-failing loop
            # read dead instead of alive with an error.
            with suppress(Exception):
                await heartbeat_repo.bump(
                    "session_brief",
                    expected_interval_s=_SESSION_BRIEF_POLL_S * 3,
                    last_error=_err,
                )
            try:
                await asyncio.sleep(_SESSION_BRIEF_POLL_S)
            except asyncio.CancelledError:
                return

    with suppress(Exception):
        session_brief_task = asyncio.create_task(
            _session_brief_loop(), name="session_brief"
        )
        log.info("startup.session_brief_loop_started")

    # ── P.97 B2 — scheduled sleeve reallocation ─────────────────────────
    # `SleeveAllocator.recompute()` had ZERO callers since the pivot plan
    # — capital allocation stayed flat at the design sleeves (the P.84
    # choice, explicitly reversed by the operator on Sep 1 2026). Weekly
    # cadence; reads app.state FRESH each cycle (the P.72.R rule) so it
    # follows the rebuilt orchestrator/allocator across a soft_restart.
    # Structural conservatism lives in run_sleeve_reallocation: applied
    # sleeves are min(design, allocation) — the loop can only CUT.
    sleeve_realloc_task: asyncio.Task | None = None
    _SLEEVE_REALLOC_INTERVAL_S = int(
        os.environ.get("TRA_SLEEVE_REALLOC_INTERVAL_S", str(7 * 86_400))
    )
    # Retry cadence while there is no evidence yet (the conviction loop's
    # first eval lands ~10 min after boot; this loop first fires at ~30).
    _SLEEVE_REALLOC_RETRY_S = int(
        os.environ.get("TRA_SLEEVE_REALLOC_RETRY_S", str(6 * 3600))
    )
    _BOOT_DELAY_SLEEVE_REALLOC_S = int(
        os.environ.get("TRA_SLEEVE_REALLOC_BOOT_DELAY_S", str(30 * 60))
    )

    async def _sleeve_realloc_loop() -> None:
        # Heartbeat BEFORE the boot sleep (P.46.B.1) so the task shows as
        # registered in /api/health/tasks from boot, not after a week.
        with suppress(Exception):
            # P.101 review 20 (CLM19-LOOP-3) — keep the last run's failure.
            await heartbeat_repo.bump(
                "sleeve_realloc",
                expected_interval_s=_SLEEVE_REALLOC_INTERVAL_S + 86_400,
                keep_error=True,
            )
        try:
            await _loop_boot_sleep(
                "sleeve_realloc",
                interval_s=_SLEEVE_REALLOC_INTERVAL_S,
                first_boot_delay_s=_BOOT_DELAY_SLEEVE_REALLOC_S,
            )
        except asyncio.CancelledError:
            return
        from app.modules.strategies.sleeve_realloc import (
            run_sleeve_reallocation,
        )

        while True:
            sleep_s = _SLEEVE_REALLOC_INTERVAL_S
            try:
                res = await run_sleeve_reallocation(app.state)
                if res.get("status") == "ok":
                    await _mark_loop_run("sleeve_realloc")
                else:
                    # No evidence / not wired yet — retry sooner without
                    # stamping the watermark (fail-safe: nothing changed).
                    sleep_s = _SLEEVE_REALLOC_RETRY_S
                    log.info(
                        "sleeve_realloc.skipped",
                        reason=res.get("reason"),
                    )
            except Exception as e:
                # Fail-safe by construction: run_sleeve_reallocation plans
                # all writes before mutating, so an error leaves every
                # sleeve untouched.
                log.exception("sleeve_realloc.run_err")
                sleep_s = _SLEEVE_REALLOC_RETRY_S
                _realloc_err = f"{type(e).__name__}: {e}"[:200]
            else:
                _realloc_err = None
            with suppress(Exception):
                await heartbeat_repo.bump(
                    "sleeve_realloc",
                    expected_interval_s=_SLEEVE_REALLOC_INTERVAL_S + 86_400,
                    last_error=_realloc_err,
                )
            try:
                await asyncio.sleep(sleep_s)
            except asyncio.CancelledError:
                return

    with suppress(Exception):
        # P.97 post-ship audit — create the loop UNCONDITIONALLY. It reads
        # app.state fresh each pass and returns `not_wired` (6h retry) while
        # no allocator exists, so a dashboard-only boot (LIVE with no key
        # yet) followed by a soft_restart that builds the engine no longer
        # runs the whole process with auto-reallocation silently off.
        sleeve_realloc_task = asyncio.create_task(
            _sleeve_realloc_loop(), name="sleeve_realloc"
        )
        log.info(
            "startup.sleeve_realloc_loop_started",
            allocator_at_boot=getattr(app.state, "sleeve_allocator", None)
            is not None,
        )

    # P.28.A2 — Equity writer loop. Without this, the
    # `equity_curve_snapshots` table stays empty and DrawdownThrottle
    # silently no-ops (graceful NO_DATA path). Cadence: every 30 min.
    equity_writer_task: asyncio.Task | None = None
    _EQUITY_WRITER_INTERVAL_S = int(
        os.environ.get("TRA_EQUITY_WRITER_INTERVAL_S", str(30 * 60))
    )

    # P.56 — 30s → 8s so the first account-equity snapshot lands
    # within ~10s of boot (the dashboard's account curve + P&L should
    # not be blank for half an hour after launch).
    _EQUITY_WRITER_BOOT_DELAY_S = int(
        os.environ.get("TRA_EQUITY_WRITER_BOOT_DELAY_S", "8")
    )
    # P.101 review 20 (LOOPS19-9) — soft_restart sets this once a rebuild has
    # finished, so the new engine's account equity is recorded at once (the
    # drawdown throttle read an empty or days-old series for the new mode
    # for up to 30 min after a switch into LIVE: a red badge).
    app.state.equity_writer_wake = asyncio.Event()

    class _EquityRowSkipped(Exception):
        """P.101 review 19 — internal: this cycle's reads were incomplete,
        so no row is written."""

    async def _equity_writer_loop() -> None:
        # Boot delay so other components warm up first.
        try:
            await asyncio.sleep(_EQUITY_WRITER_BOOT_DELAY_S)
        except asyncio.CancelledError:
            return
        # P.101 review 20 — True for a cycle woken by a finished rebuild.
        _after_rebuild = False
        while True:
            # P.101 review 19 — this cycle's read / write failures, for the
            # heartbeat (every sub-read fell back quietly and the loop read
            # healthy while its snapshots were missing or zero-filled).
            cycle_errs: list[str] = []
            skipped_restart = bool(
                getattr(app.state, "soft_restart_in_progress", False)
            )
            try:
                # P.91 release review (CRITICAL) — resolve the broker + the
                # executor FRESH from app.state each cycle. This loop used to
                # close over the boot-built objects while reading `mode`
                # fresh, so after a runtime mode switch it stamped rows
                # `mode=LIVE` with equity read from the PAPER client — the
                # exact cross-account fabrication migration 0023's stamp
                # exists to prevent, and it poisons the now mode-scoped
                # drawdown series and equity curve. (Same rewire the P.72.R
                # breaker-loop fix applied for the same reason.)
                # P.101 review 19 — and NO fallback to the boot objects:
                # soft_restart nulls app.state.alpaca / executor for the
                # length of the rebuild, and falling back to the boot client
                # there stamped the NEW mode on the OLD account's equity (a
                # PAPER boot switching to LIVE wrote a LIVE row carrying the
                # PAPER equity). The cycle is skipped while a rebuild runs.
                _alp = getattr(app.state, "alpaca", None)
                _px = getattr(app.state, "executor", None)
                # P.101 review 20 (CRIT19-1) — the mode read TOGETHER with
                # this cycle's broker, used for the realized scope and the
                # row's stamp. It was re-read after the awaits below, so a
                # switch landing mid-cycle stamped the new mode on the old
                # account's equity; and a broker of another mode (the
                # seconds between settings.mode flipping and soft_restart
                # replacing the broker) is not this mode's account at all.
                from app.modules.market_data.broker_protocol import (
                    broker_mode_of as _broker_mode_of,
                )

                _writer_mode = str(
                    getattr(getattr(app.state, "settings", None), "mode", "")
                    or ""
                ).upper()
                _amode = _broker_mode_of(_alp)
                _mismatch = bool(
                    _writer_mode and _amode is not None and _amode != _writer_mode
                )
                if not skipped_restart and _mismatch:
                    cycle_errs.append(
                        f"mode_mismatch: the running mode is {_writer_mode} but "
                        f"the connected broker is the {_amode} account - no "
                        "equity recorded"
                    )
                _trades = (
                    getattr(_px, "trades", None)
                    if _px is not None
                    else None
                ) or trades_repo
                _wired = (
                    _alp is not None
                    and _px is not None
                    and getattr(_px, "trades", None) is not None
                )
                # P.101 review 20 — also after a rebuild that left no engine
                # (a failed rebuild nulls the orchestrator): it read clean.
                if (
                    not skipped_restart
                    and not _wired
                    and (
                        getattr(app.state, "orchestrator", None) is not None
                        or _after_rebuild
                    )
                ):
                    cycle_errs.append(
                        "not_wired: the engine has no broker or executor - no "
                        "equity recorded"
                    )
                if not skipped_restart and _wired and not _mismatch:
                    # P.50.B1 — realized_pnl_today() previously did NOT
                    # exist on the repo; the nested fallbacks here
                    # silently swallowed the AttributeError, so the
                    # equity curve recorded realized=0.0 forever (the
                    # P.46.H "same combined_pnl for hours" mystery).
                    # The repo method is real now; failures are LOUD.
                    realized: float | None = None
                    # P.75 — scope to the current mode's fills (same rationale as
                    # the breaker loop): the snapshot's realized must not blend a
                    # prior-mode's virtual DEMO P&L after a same-day switch.
                    # (P.101 review 20 — _writer_mode is this cycle's snapshot.)
                    try:
                        realized = float(
                            await _trades.realized_pnl_today(
                                source=_writer_mode or None
                            )
                        )
                    except Exception as e:
                        log.warning(
                            "equity_writer.realized_pnl_err", err=str(e)
                        )
                        cycle_errs.append(
                            f"realized P&L read failed: {type(e).__name__}"
                        )
                    unrealized = 0.0
                    open_n = 0
                    positions_ok = True
                    try:
                        positions = await _alp.list_positions() if _alp else []
                        _unknown: list[str] = []
                        for p in positions or []:
                            if not getattr(p, "pl_known", True):
                                _unknown.append(str(getattr(p, "symbol", "?")))
                                continue
                            unrealized += float(
                                getattr(p, "unrealized_pl", 0) or 0
                            )
                        open_n = len(positions or [])
                        if _unknown:
                            cycle_errs.append(
                                "no broker P&L for "
                                + ", ".join(_unknown[:5])
                                + " (left out of unrealized)"
                            )
                    except Exception as e:
                        positions_ok = False
                        cycle_errs.append(
                            f"positions read failed: {type(e).__name__}"
                        )
                    # P.56 — record the ABSOLUTE broker account equity
                    # (both AlpacaClient + DemoBroker implement
                    # get_account). This is the source of truth for the
                    # dashboard's account-total P&L + the real equity
                    # curve; the prior realized/unrealized deltas alone
                    # never surfaced the actual account value.
                    account_equity = None
                    try:
                        if _alp is not None:
                            _acct = await _alp.get_account()
                            account_equity = float(
                                getattr(_acct, "equity", None) or 0.0
                            ) or None
                    except Exception as e:
                        log.warning(
                            "equity_writer.account_equity_err", err=str(e)
                        )
                        cycle_errs.append(
                            f"account equity read failed: {type(e).__name__}"
                        )
                    if account_equity is None and not any(
                        c.startswith("account equity") for c in cycle_errs
                    ):
                        cycle_errs.append("the broker reported no account equity")
                    # P.101 C10 — the SPY/QQQ columns were never written, so
                    # the report's SPY move, CAPM beta and the why-P&L
                    # benchmark move were silently empty. Fresh ring close,
                    # else a recent daily close, else None (never invented).
                    spy_close = qqq_close = None
                    try:
                        from app.modules.analytics.benchmark_closes import (
                            benchmark_closes,
                        )

                        spy_close, qqq_close = benchmark_closes(
                            getattr(app.state, "market_data", None),
                            now=datetime.now(UTC),
                        )
                    except Exception as e:
                        log.warning("equity_writer.benchmark_err", err=str(e))
                    # P.101 review 19 — a failed realized or positions read
                    # used to be written as 0.0 / 0 open positions, as fact.
                    # The row is skipped instead (the gap is on the heartbeat).
                    if realized is None or not positions_ok:
                        log.warning(
                            "equity_writer.row_skipped_incomplete_reads",
                            errors=cycle_errs,
                        )
                        raise _EquityRowSkipped()
                    # P.101 review 20 (LOOPS19-9) — the engine changed while
                    # this cycle read it: a rebuild started, another broker is
                    # connected, or the mode changed (a LIVE switch the
                    # post-rebuild probe reverted). The reads were the old
                    # engine's account: the row would carry its equity under
                    # another mode's stamp (and poison that mode's drawdown
                    # series). The wake makes such overlaps likely, so the row
                    # is skipped; the next rebuild wakes the writer again.
                    _now_mode = str(
                        getattr(getattr(app.state, "settings", None), "mode", "")
                        or ""
                    ).upper()
                    if (
                        getattr(app.state, "soft_restart_in_progress", False)
                        or getattr(app.state, "alpaca", None) is not _alp
                        or _now_mode != _writer_mode
                    ):
                        log.warning(
                            "equity_writer.row_skipped_engine_changed",
                            read_mode=_writer_mode,
                            now_mode=_now_mode,
                        )
                        raise _EquityRowSkipped()
                    await equity_curve_repo.write(
                        realized_pnl=realized,
                        unrealized_pnl=unrealized,
                        open_positions=open_n,
                        account_equity=account_equity,
                        spy_close=spy_close,
                        qqq_close=qqq_close,
                        # P.91 Batch 5 review — stamp WHICH account this
                        # measured. P.101 review 20 — the mode read with this
                        # cycle's broker (not re-read after the awaits).
                        mode=_writer_mode or None,
                    )
                    # P.31 F7 — broadcast EQUITY frame so the
                    # dashboard's equity chart refreshes within
                    # ~100ms of write instead of waiting for the
                    # next 4s polling tick.
                    if broadcaster is not None:
                        with suppress(Exception):
                            await broadcaster.publish(
                                topic="EQUITY",
                                payload={
                                    "ts": datetime.now(UTC).isoformat(),
                                    "realized_pnl": realized,
                                    "unrealized_pnl": unrealized,
                                    "combined_pnl": realized + unrealized,
                                    "open_positions": open_n,
                                    "account_equity": account_equity,
                                },
                            )
            except _EquityRowSkipped:
                pass
            except Exception as e:
                log.exception("equity_writer.run_err")
                cycle_errs.append(f"{type(e).__name__}: {e}"[:200])
            with suppress(Exception):
                if skipped_restart:
                    await heartbeat_repo.bump(
                        "equity_writer_loop",
                        expected_interval_s=_EQUITY_WRITER_INTERVAL_S,
                        keep_error=True,
                    )
                else:
                    await heartbeat_repo.bump(
                        "equity_writer_loop",
                        expected_interval_s=_EQUITY_WRITER_INTERVAL_S,
                        last_error=("; ".join(cycle_errs)[:400] or None),
                    )
            try:
                _wake = getattr(app.state, "equity_writer_wake", None)
                if _wake is None:
                    await asyncio.sleep(_EQUITY_WRITER_INTERVAL_S)
                    _after_rebuild = False
                else:
                    with suppress(TimeoutError):
                        await asyncio.wait_for(
                            _wake.wait(), timeout=_EQUITY_WRITER_INTERVAL_S
                        )
                    _after_rebuild = _wake.is_set()
                    _wake.clear()
            except asyncio.CancelledError:
                return

    try:
        equity_writer_task = asyncio.create_task(
            _equity_writer_loop(), name="equity_writer"
        )
        log.info("startup.equity_writer_loop_started")
    except Exception as e:
        log.warning("startup.equity_writer_loop_err", err=str(e))

    # P.41.E F1 — DailyLossBreaker periodic evaluator.
    #
    # Pre-P.41.E, `DailyLossBreaker.evaluate()` had ZERO callers; the
    # 5-tier auto-shutdown documented in OPERATIONS.md was fiction.
    # This loop reads today's realized + unrealized P&L from the same
    # path equity_writer_loop uses, computes loss vs starting-equity,
    # and calls the breaker. Idempotent: breaker has its own
    # `last_tier_fired` guard.
    #
    # Cadence: 60s during RTH, 300s outside (cheap evaluation; mostly
    # a SELECT on equity_curve_snapshots + arithmetic).
    breaker_task: asyncio.Task | None = None
    _BREAKER_INTERVAL_RTH_S = int(
        os.environ.get("TRA_BREAKER_INTERVAL_RTH_S", "60")
    )
    _BREAKER_INTERVAL_OFF_HOURS_S = int(
        os.environ.get("TRA_BREAKER_INTERVAL_OFF_HOURS_S", "300")
    )
    # P.90 B1 — was 300s. On a restart-heavy box (2h keep-alive) a 5-min
    # boot delay meant recurring unprotected windows: the bot could open
    # positions for 5 minutes before the daily-loss breaker's first
    # evaluation. The breaker reads the broker directly (it never needed
    # the equity writer), so evaluate almost immediately.
    _BREAKER_BOOT_DELAY_S = int(
        os.environ.get("TRA_BREAKER_BOOT_DELAY_S", "5")
    )

    def _is_rth_now() -> bool:
        try:
            from datetime import datetime as _dt
            try:
                from zoneinfo import ZoneInfo
                et = _dt.now(ZoneInfo("America/New_York"))
            except Exception:
                # Fallback: best-effort UTC-4 (DST-naïve)
                et = _dt.now(UTC) - timedelta(hours=4)
            if et.weekday() >= 5:  # Sat/Sun
                return False
            t = et.time()
            from datetime import time as _time
            return _time(9, 30) <= t <= _time(16, 0)
        except Exception:
            return False

    async def _starting_equity_today(live_mode: str, live_alpaca: Any) -> float:
        """Read today's starting equity from engine_state, falling back to
        the broker's current account.equity if not yet set today.

        P.101 review 20 (CRIT19-1) — ``live_mode`` / ``live_alpaca`` are the
        calling cycle's snapshot (checked by _breaker_pair_mismatch to be
        one account). Re-reading them here after an await let a mode switch
        save the OLD account's equity as the NEW mode's starting equity for
        the whole ET day.

        Persists `engine_state.starting_equity` = {"date": "YYYY-MM-DD",
        "value": float} so subsequent calls within the same calendar
        day reuse the baseline.

        P.90 C1 — keyed by the ET trading date, not UTC. The UTC key
        rolled at ~20:00 ET, so the "daily" denominator snapped the
        previous EVENING and the entire overnight gap was charged to
        "today's loss" before the market even opened (part of the
        operator's "down $X before the open" confusion). The value is
        the account equity at the first evaluation of the ET day —
        i.e. effectively the session-open baseline.
        """
        from zoneinfo import ZoneInfo as _ZI

        today_iso = datetime.now(_ZI("America/New_York")).date().isoformat()
        # P.72.R review — key the cache by MODE as well as date. A same-day
        # DEMO→PAPER/LIVE switch otherwise left the real-money breaker
        # evaluating loss_pct against the DEMO broker's virtual baseline
        # for the rest of the day. A legacy cache row (no "mode" field)
        # simply re-probes once and is rewritten with the mode.
        live_mode = str(live_mode or "").upper()
        try:
            cur = await engine_state_repo.get("starting_equity")
        except Exception:
            cur = None
        if (
            isinstance(cur, dict)
            and cur.get("date") == today_iso
            and str(cur.get("mode") or "").upper() == live_mode
        ):
            try:
                cached = float(cur.get("value") or 0.0)
                # P.50.E2 — a zero baseline is unusable; fall through to
                # re-probe the broker instead of trusting it.
                if cached > 0:
                    return cached
            except Exception:
                pass
        # Refresh from broker. P.72.R — read the broker fresh from app.state:
        # a dashboard-only boot has alpaca=None (closure), but a later
        # soft_restart to PAPER/LIVE builds a real broker into state.alpaca;
        # the closure would stay None and starve the breaker of a starting
        # equity (starting=0 → breaker never evaluates).
        equity = 0.0
        try:
            # P.101 review 19 — no fallback to the boot client (while a
            # soft_restart rebuilds, app.state.alpaca is None and the boot
            # client may be the OTHER account). P.101 review 20 — the
            # caller's snapshot of the broker, not a fresh re-read.
            if live_alpaca is not None:
                acct = await live_alpaca.get_account()
                equity = float(getattr(acct, "equity", 0) or 0)
        except Exception:
            equity = 0.0
        # P.77.0 — DEMO/PAPER: when the broker probe fails, fall back to the
        # most recent persisted account-equity snapshot (the P.74 pattern) so
        # a persistent broker error can't starve the breaker of a starting
        # baseline all day (the July-2026 None-equity stall skipped 109
        # breaker cycles). LIVE keeps strict fail-safe behavior: no fallback,
        # the cycle skips as before.
        if equity <= 0 and live_mode != "LIVE":
            with suppress(Exception):
                # P.91 Batch 5 review — scope the fallback to THIS mode's
                # account. Unscoped, a DEMO->PAPER switch could seed the
                # breaker's starting equity from a DEMO row (and after
                # migration 0023 a PAPER row could not stand in for LIVE).
                try:
                    latest = await equity_curve_repo.latest_account_equity(
                        mode=live_mode or None
                    )
                except TypeError:  # repo double predating the kwarg
                    latest = await equity_curve_repo.latest_account_equity()
                if latest is not None and float(latest[0]) > 0:
                    equity = float(latest[0])
                    log.warning(
                        "breaker_loop.starting_equity_fallback_last_known",
                        equity=equity,
                        as_of=str(latest[1]),
                    )
        # P.50.E2 — only persist a USABLE baseline. Caching 0.0 with
        # today's date meant one failed broker probe at boot disabled
        # the breaker for the whole day (every later call returned the
        # cached 0.0 and `starting > 0` never passed). Leave the cache
        # unset on failure so the next cycle retries the broker.
        if equity > 0:
            with suppress(Exception):
                await engine_state_repo.set(
                    "starting_equity",
                    {"date": today_iso, "mode": live_mode, "value": equity},
                )
        return equity

    # P.50.E2 — rate-limit breaker skip warnings (the loop runs every
    # cycle; a persistent repo/broker failure must stay visible without
    # flooding the log).
    _breaker_warn_last: dict[str, float] = {}

    def _breaker_warn_rl(key: str, **kw: object) -> None:
        import time as _t

        now_m = _t.monotonic()
        if now_m - _breaker_warn_last.get(key, -1e9) >= 600.0:
            _breaker_warn_last[key] = now_m
            log.warning(key, **kw)

    async def _breaker_loop() -> None:
        # Boot delay so equity_writer has a chance to populate.
        try:
            await asyncio.sleep(_BREAKER_BOOT_DELAY_S)
        except asyncio.CancelledError:
            return
        while True:
            # P.101 review 19 — why this cycle did NOT evaluate (None once
            # evaluate() ran). The loop bumped a healthy, error-free
            # heartbeat on every skipped cycle, so a daily-loss breaker that
            # evaluated nothing read ALIVE; the only trace was a warning
            # rate-limited to one per 10 minutes.
            cycle_note: str | None = None
            evaluated = False
            try:
                # P.72 — read the breaker FRESH from app.state each cycle.
                # soft_restart (runtime mode switch / credential rebuild)
                # REPLACES state.daily_loss_breaker by identity (settings.py
                # ~967/1218); unlike the drawdown/per-strategy throttles +
                # conviction gate (rewired in place), the breaker is a new
                # object, so the old closure-captured local pointed at a
                # torn-down breaker wired to the OLD orchestrator/kill_switch
                # while the NEW breaker was evaluated by nobody. Reading
                # app.state here keeps the loop on the live breaker.
                live_breaker = getattr(app.state, "daily_loss_breaker", None)
                # P.101 review 20 (CRIT19-1) — ONE snapshot of (mode, broker,
                # breaker) for the whole cycle. A mode switch sets
                # settings.mode seconds before soft_restart replaces the
                # broker and the breaker: re-reading them after awaits saved
                # the old account's equity as the new mode's starting equity
                # for the day (PAPER->LIVE: the live loss limits too loose by
                # the ratio of the two accounts), and judged the old LIVE
                # breaker by PAPER P&L (LIVE->PAPER: a false real-money
                # flatten and a 7-day lockout).
                _snap_mode = str(
                    getattr(getattr(app.state, "settings", None), "mode", "")
                    or ""
                ).upper()
                _snap_alp = getattr(app.state, "alpaca", None)
                _restarting = bool(
                    getattr(app.state, "soft_restart_in_progress", False)
                )
                if (
                    live_breaker is None
                    and getattr(app.state, "orchestrator", None) is not None
                    and not _restarting
                ):
                    cycle_note = (
                        "breaker_not_wired: the engine has no daily-loss breaker"
                    )
                _mismatch = _breaker_pair_mismatch(
                    _snap_mode, _snap_alp, live_breaker
                )
                if _mismatch is not None:
                    # never evaluate, or seed a starting equity, across two
                    # accounts; a rebuild in progress writes no note (the
                    # rebuilt breaker is evaluated within one cycle).
                    live_breaker = None
                    if not _restarting:
                        cycle_note = (
                            f"{_mismatch} - the loss ladder was not evaluated"
                        )
                if live_breaker is not None:
                    starting = await _starting_equity_today(_snap_mode, _snap_alp)
                    # P.50.B1 — same phantom-method fix as the equity
                    # writer: the breaker evaluated with realized=0.0
                    # forever (blind to realized stop-out losses). The
                    # repo method is real now.
                    # P.50.E2 — a realized-P&L read failure must NOT
                    # degrade to 0.0 (fail-open: a -8% realized day
                    # would read as flat and the breaker would stay at
                    # OK). Skip this evaluation cycle instead; the
                    # heartbeat still bumps so the loop reads alive.
                    realized: float | None = None
                    unrealized = 0.0
                    # P.90 review — sum of session-start marks for own
                    # positions that CLOSED today; subtracted from the
                    # realized numerator so a multi-day closer charges
                    # only TODAY's move (prior days already charged
                    # their deltas).
                    realized_close_adjust = 0.0
                    # P.79 R9 — track whether the unrealized (open-positions)
                    # read actually succeeded. The realized read already
                    # fail-CLOSES (skips the cycle on error), but the unrealized
                    # read swallowed to 0.0 — so a broker outage with a large
                    # OPEN loss + no closed trades read as flat and the breaker
                    # under-fired. Only set False when the read was ATTEMPTED
                    # and RAISED (no broker → 0.0 is legitimately correct).
                    unrealized_ok = True
                    # P.75 — scope realized P&L to the CURRENT mode's fills so a
                    # same-day DEMO→PAPER switch can't bleed the morning's virtual
                    # DEMO P&L into the real-money loss ratio (the P.72.R companion
                    # already mode-keyed the starting-equity denominator via
                    # _starting_equity_today; this fixes the numerator).
                    # P.101 review 20 — this cycle's snapshot, not a re-read.
                    _breaker_mode = _snap_mode
                    try:
                        realized = float(
                            await trades_repo.realized_pnl_today(
                                source=_breaker_mode or None
                            )
                        )
                    except Exception as e:
                        _breaker_warn_rl(
                            "breaker_loop.realized_pnl_err_skipping_cycle",
                            err=str(e),
                        )
                        cycle_note = (
                            f"realized_read_failed: {type(e).__name__} - "
                            f"the loss ladder was not evaluated"
                        )
                    try:
                        # P.72.R — read the broker fresh from app.state (a
                        # soft_restart replaces it; the closure would be stale).
                        # P.101 review 19 — no boot-client fallback.
                        # P.101 review 20 — this cycle's snapshot.
                        live_alpaca = _snap_alp
                        if live_alpaca is not None:
                            positions = await live_alpaca.list_positions()
                            # P.90 A4 — scope the unrealized numerator to
                            # THIS install's own book. The shared paper
                            # account carries other installs' positions,
                            # and on June 24 a foreign −$9.2k open loss
                            # (this bot held ZERO positions) tripped
                            # KILL_24H + KILL_7D and wrote a 7-day
                            # lockout. Only positions with an OPEN row in
                            # our trades table count toward OUR daily
                            # loss; an empty own book contributes 0. A
                            # failed own-book read SKIPS the cycle (P.79
                            # R9 posture — never evaluate blind to our own
                            # open losses).
                            from app.modules.risk.daily_loss_breaker import (
                                own_book_unrealized,
                                session_marks_for_mode,
                                session_unrealized_delta,
                            )

                            # P.90 review — pass {symbol: own_qty} (not a
                            # bare symbol set) so own_book_unrealized can
                            # PRO-RATE a shared symbol's aggregate
                            # unrealized_pl by our qty. Alpaca returns one
                            # aggregate position per symbol per account:
                            # membership alone charged the FOREIGN qty's
                            # P/L in full whenever another install held
                            # the same name (the June-24 class, recurring
                            # for the overlap case).
                            # P.100 review C25 — scope the own book to the
                            # RUNNING mode, like the realized read above and
                            # like the kill switch (P0.3). Unscoped, the two
                            # PAPER rows deliberately left open (SPY 1, IWM
                            # 27) charged a LIVE account's own IWM/SPY P/L
                            # against the LIVE loss ladder — the June-24
                            # foreign-position false kill, across modes.
                            try:
                                _open_rows = await trades_repo.list_open(
                                    source=_breaker_mode or None
                                )
                            except TypeError:
                                _open_rows = await trades_repo.list_open()
                            own_symbols: dict[str, float] = {}
                            for _t in _open_rows:
                                own_symbols[_t.symbol] = own_symbols.get(
                                    _t.symbol, 0.0
                                ) + abs(float(getattr(_t, "qty", 0) or 0))
                            # P.101 review 19 — strict: an OWN position the
                            # broker returned without a P&L skips the cycle
                            # (a foreign one no longer fails the whole read).
                            own_upl = own_book_unrealized(
                                positions, own_symbols, strict=True
                            )
                            # P.90 C1 — charge the DAILY unrealized DELTA,
                            # not each position's lifetime open P/L. A
                            # multi-day position at −$3k used to count in
                            # full against every day's −5/−7/−10% budget
                            # until it closed — the "daily" ladder was
                            # really a cumulative limit. Snapshot each own
                            # position's unrealized at the first eval of
                            # the ET session; today's contribution is
                            # (now − session_start). Positions opened
                            # today have no snapshot → full value counts.
                            from zoneinfo import ZoneInfo as _ZIB

                            _sess_day = (
                                datetime.now(_ZIB("America/New_York"))
                                .date()
                                .isoformat()
                            )
                            snap = None
                            with suppress(Exception):
                                snap = await engine_state_repo.get(
                                    "breaker_session_unrealized"
                                )
                            # P.100 review C25 + verification V09/V24 — marks
                            # are per MODE as well as per day, kept side by
                            # side: a mid-day PAPER->LIVE switch must not
                            # charge LIVE P/L against PAPER marks, and a
                            # LIVE->PAPER->LIVE round trip must not re-seed
                            # LIVE's marks at today's already-losing value.
                            _rec, marks = session_marks_for_mode(
                                snap,
                                day=_sess_day,
                                mode=_breaker_mode or "",
                                current=own_upl,
                            )
                            if _rec is not None:
                                with suppress(Exception):
                                    await engine_state_repo.set(
                                        "breaker_session_unrealized", _rec
                                    )
                            unrealized += session_unrealized_delta(
                                own_upl, marks
                            )
                            # P.90 review — close-day double-charge: when a
                            # multi-day position CLOSES, realized_pnl_today
                            # returns its full LIFETIME pnl, but the prior
                            # sessions already charged that position's
                            # unrealized against their own daily budgets
                            # (open day full value, later days deltas). The
                            # close day's honest contribution is
                            # (lifetime pnl − session-start mark). Subtract
                            # the mark of every own symbol that closed
                            # today; skip symbols still in own_upl (a
                            # re-opened position consumes its mark via the
                            # delta path — subtracting twice would
                            # under-charge). A missed adjustment (e.g. the
                            # UTC-vs-ET day-boundary edge in
                            # list_closed_on) over-charges = fail-safe.
                            with suppress(Exception):
                                from datetime import date as _bdate

                                _closed_rows = await trades_repo.list_closed_on(
                                    _bdate.fromisoformat(_sess_day)
                                )
                                for _cr in _closed_rows:
                                    _csym = str(getattr(_cr, "symbol", ""))
                                    _csrc = str(
                                        getattr(_cr, "source", "") or ""
                                    ).upper()
                                    if (
                                        _csym in marks
                                        and _csym not in own_upl
                                        and (
                                            not _breaker_mode
                                            or _csrc == _breaker_mode
                                        )
                                    ):
                                        realized_close_adjust += float(
                                            marks.get(_csym, 0.0) or 0.0
                                        )
                                        # one mark per symbol, once
                                        marks = {
                                            k: v
                                            for k, v in marks.items()
                                            if k != _csym
                                        }
                    except Exception as e:
                        # P.79 R9 — the positions read failed; do NOT evaluate
                        # with unrealized=0.0 (would hide an open loss).
                        unrealized_ok = False
                        _breaker_warn_rl(
                            "breaker_loop.unrealized_read_err_skipping_cycle",
                            err=str(e),
                        )
                        cycle_note = (
                            f"unrealized_read_failed: {str(e) or type(e).__name__}"
                            f" - the loss ladder was not evaluated"
                        )[:300]
                    if starting <= 0:
                        _breaker_warn_rl(
                            "breaker_loop.no_starting_equity_skipping_cycle"
                        )
                        cycle_note = (
                            "no_starting_equity: the account could not be read "
                            "- the loss ladder was not evaluated"
                        )
                    if starting > 0 and realized is not None and unrealized_ok:
                        evaluated = True
                        # P.72 — evaluate the LIVE breaker read at the top of
                        # this cycle, not the stale closure-captured boot
                        # instance (soft_restart replaces it by identity).
                        outcome = await live_breaker.evaluate(
                            starting_equity=starting,
                            # P.90 review — close-day double-charge fix:
                            # subtract the session-start marks of own
                            # positions that closed today (their prior
                            # sessions already charged those amounts).
                            realized_pnl_today=realized
                            - realized_close_adjust,
                            unrealized_pnl_today=unrealized,
                        )
                        # Persist tier so /api/health/breaker can read it
                        with suppress(Exception):
                            await engine_state_repo.set(
                                "breaker_tier",
                                {
                                    "tier": outcome.tier.name,
                                    "loss_pct": outcome.loss_pct,
                                    "ts": datetime.now(UTC).isoformat(),
                                },
                            )
                        # WS broadcast on tier change for instant UI
                        if (
                            broadcaster is not None
                            and outcome.actions_taken
                        ):
                            with suppress(Exception):
                                await broadcaster.publish(
                                    topic="BREAKER",
                                    payload={
                                        "ts": datetime.now(UTC).isoformat(),
                                        "tier": outcome.tier.name,
                                        "loss_pct": outcome.loss_pct,
                                        "actions": outcome.actions_taken,
                                    },
                                )
            except Exception as e:
                log.exception("daily_loss_breaker.run_err")
                cycle_note = f"error: {type(e).__name__}: {e}"[:300]
            # P.101 review 19 — register the interval ACTUALLY slept (it
            # always registered the 60 s RTH cadence, so the off-hours 300 s
            # sleep read the breaker dead every night), plus a body budget:
            # one bounded broker read under a 504 storm takes ~90 s, which
            # outran the 120 s tolerance in RTH.
            interval = (
                _BREAKER_INTERVAL_RTH_S
                if _is_rth_now()
                else _BREAKER_INTERVAL_OFF_HOURS_S
            )
            with suppress(Exception):
                await heartbeat_repo.bump(
                    "breaker_loop",
                    expected_interval_s=int(interval) + 120,
                    last_error=None if evaluated else cycle_note,
                )
            try:
                await asyncio.sleep(interval)
            except asyncio.CancelledError:
                return

    try:
        # P.72.R — ALWAYS start the breaker loop, even when the breaker is
        # None at boot (dashboard-only / keyless boot). The loop reads
        # app.state.daily_loss_breaker fresh each cycle and skips while it's
        # None, so when a later soft_restart to PAPER/LIVE builds a real
        # breaker into app.state, this loop picks it up automatically. The
        # old boot-time gate meant a dashboard→LIVE switch left the daily-loss
        # circuit breaker evaluated by NOBODY for the whole live session.
        breaker_task = asyncio.create_task(
            _breaker_loop(), name="daily_loss_breaker"
        )
        app.state.lifespan_loops_started.add("daily_loss_breaker")
        if daily_loss_breaker is not None:
            log.info("startup.breaker_loop_started")
        else:
            log.info(
                "startup.breaker_loop_started",
                note="breaker None at boot — loop idles until soft_restart wires one",
            )
    except Exception as e:
        log.warning("startup.breaker_loop_err", err=str(e))

    # P.28.B5 — Snapshot pruning loop. Uses the existing
    # `snapshot_repo.prune_older_than(days)` (no new module). 365-day
    # retention by default; thinning to one-per-day after 90d is
    # deferred to P.29 (storage at 24 MB/year is fine for now).
    snapshot_prune_task: asyncio.Task | None = None
    _SNAPSHOT_PRUNE_INTERVAL_S = int(
        os.environ.get("TRA_SNAPSHOT_PRUNE_INTERVAL_S", str(24 * 3600))
    )
    _SNAPSHOT_RETENTION_DAYS = int(
        os.environ.get("TRA_SNAPSHOT_RETENTION_DAYS", "365")
    )

    _SNAPSHOT_PRUNE_BOOT_DELAY_S = int(
        os.environ.get("TRA_SNAPSHOT_PRUNE_BOOT_DELAY_S", "60")
    )

    async def _snapshot_prune_loop() -> None:
        # Boot delay so the snapshot writer has a chance to populate.
        try:
            await asyncio.sleep(_SNAPSHOT_PRUNE_BOOT_DELAY_S)
        except asyncio.CancelledError:
            return
        while True:
            try:
                pruned = await snapshot_repo.prune_older_than(
                    days=_SNAPSHOT_RETENTION_DAYS
                )
                if pruned and audit_logger is not None:
                    with suppress(Exception):
                        await audit_logger.record(
                            action="SNAPSHOT_THINNING_RAN",
                            user="system",
                            payload={
                                "pruned": int(pruned),
                                "retention_days": _SNAPSHOT_RETENTION_DAYS,
                            },
                        )
                _prune_err = None
            except Exception as e:
                log.exception("snapshot_prune.run_err")
                _prune_err = f"{type(e).__name__}: {e}"[:200]
            with suppress(Exception):
                await heartbeat_repo.bump(
                    "snapshot_prune_loop",
                    expected_interval_s=_SNAPSHOT_PRUNE_INTERVAL_S,
                    last_error=_prune_err,
                )
            try:
                await asyncio.sleep(_SNAPSHOT_PRUNE_INTERVAL_S)
            except asyncio.CancelledError:
                return

    try:
        snapshot_prune_task = asyncio.create_task(
            _snapshot_prune_loop(), name="snapshot_prune"
        )
        log.info("startup.snapshot_prune_loop_started")
    except Exception as e:
        log.warning("startup.snapshot_prune_loop_err", err=str(e))

    # P.100 review C06 — enforce the typed-override expiry while the process
    # runs, not only at the next boot. Always created (a soft_restart can
    # switch into LIVE later); it reads app.state fresh every cycle and is a
    # no-op outside LIVE.
    override_expiry_task: asyncio.Task | None = None
    _OVERRIDE_EXPIRY_INTERVAL_S = int(
        os.environ.get("TRA_OVERRIDE_EXPIRY_INTERVAL_S", "300")
    )

    async def _override_expiry_loop() -> None:
        from app.modules.strategies.live_enable import enforce_live_override_expiry

        # P.101 review 19 — beat at start (the loop slept its full interval
        # before the first beat, so it read dead for ~5 min after most
        # restarts) and on the soft-restart skip path (a skipped cycle
        # doubled the gap).
        with suppress(Exception):
            await heartbeat_repo.bump(
                "override_expiry_loop",
                expected_interval_s=_OVERRIDE_EXPIRY_INTERVAL_S,
                keep_error=True,
            )
        while True:
            try:
                await asyncio.sleep(_OVERRIDE_EXPIRY_INTERVAL_S)
            except asyncio.CancelledError:
                return
            if getattr(app.state, "soft_restart_in_progress", False):
                with suppress(Exception):
                    await heartbeat_repo.bump(
                        "override_expiry_loop",
                        expected_interval_s=_OVERRIDE_EXPIRY_INTERVAL_S,
                        keep_error=True,
                    )
                continue
            _err: str | None = None
            try:
                await enforce_live_override_expiry(app.state)
                # P.101 review 19 — an unreadable overrides record skipped
                # enforcement behind a green heartbeat.
                _err = getattr(app.state, "override_expiry_last_error", None)
            except Exception as e:
                log.exception("override_expiry.run_err")
                _err = f"{type(e).__name__}: {e}"[:200]
            with suppress(Exception):
                await heartbeat_repo.bump(
                    "override_expiry_loop",
                    expected_interval_s=_OVERRIDE_EXPIRY_INTERVAL_S,
                    last_error=_err,
                )

    try:
        override_expiry_task = asyncio.create_task(
            _override_expiry_loop(), name="override_expiry"
        )
        app.state.lifespan_loops_started.add("override_expiry")
        log.info("startup.override_expiry_loop_started")
    except Exception as e:
        log.warning("startup.override_expiry_loop_err", err=str(e))

    # P.29 / §P.28.B2 — Counterfactual fork collapse loop. Every
    # hour, looks for forks whose 7-day TTL has elapsed and computes
    # a verdict comparing canonical vs counterfactual P&L.
    counterfactual_collapse_task: asyncio.Task | None = None
    _COUNTERFACTUAL_COLLAPSE_INTERVAL_S = int(
        os.environ.get("TRA_COUNTERFACTUAL_COLLAPSE_INTERVAL_S", str(3600))
    )
    _COUNTERFACTUAL_COLLAPSE_BOOT_DELAY_S = int(
        os.environ.get("TRA_COUNTERFACTUAL_COLLAPSE_BOOT_DELAY_S", "120")
    )

    async def _counterfactual_collapse_loop() -> None:
        try:
            await asyncio.sleep(_COUNTERFACTUAL_COLLAPSE_BOOT_DELAY_S)
        except asyncio.CancelledError:
            return
        while True:
            _err: str | None = None
            try:
                await counterfactual_fork_runner.collapse_due()
                # P.101 review 19 — per-fork failures (one bad fork used to
                # block every later one) ride on the heartbeat.
                _fork_errs = list(
                    getattr(counterfactual_fork_runner, "last_errors", None) or []
                )
                if _fork_errs:
                    _err = "; ".join(_fork_errs[:3])[:300]
            except Exception as e:
                log.exception("counterfactual_collapse.run_err")
                _err = f"{type(e).__name__}: {e}"[:200]
            with suppress(Exception):
                await heartbeat_repo.bump(
                    "counterfactual_collapse_loop",
                    expected_interval_s=_COUNTERFACTUAL_COLLAPSE_INTERVAL_S,
                    last_error=_err,
                )
            try:
                await asyncio.sleep(_COUNTERFACTUAL_COLLAPSE_INTERVAL_S)
            except asyncio.CancelledError:
                return

    try:
        counterfactual_collapse_task = asyncio.create_task(
            _counterfactual_collapse_loop(), name="counterfactual_collapse"
        )
        log.info("startup.counterfactual_collapse_loop_started")
    except Exception as e:
        log.warning("startup.counterfactual_collapse_loop_err", err=str(e))

    # P.41.H — BASELINE tick loop. Runs the baseline runner on its
    # own cadence (default 5s) independent of the primary orchestrator's
    # tick. Only spawned when baseline_runner was constructed above.
    baseline_task: asyncio.Task | None = None
    _BASELINE_TICK_INTERVAL_S = max(
        1.0, float(getattr(settings, "baseline_tick_period_seconds", 5.0))
    )

    async def _baseline_tick_loop() -> None:
        # First tick delay so subsystems warm up cleanly.
        await asyncio.sleep(2.0)
        # P.41.J — consecutive-failure counter so a silently-broken
        # tick loop surfaces in `/api/health/tasks` rather than the
        # operator seeing a frozen tick_count. log.exception() catches
        # the trace; the WARN line below makes it more grep-able and
        # gets escalated when 3+ in a row fail.
        consec_failures = 0
        while True:
            _err: str | None = None
            try:
                # P.101 review 19 — read the runner FRESH each tick: the loop
                # is always started now, and soft_restart can build a runner
                # the boot never had (a dashboard-only boot, then a key).
                _br = getattr(app.state, "baseline_runner", None)
                if _br is not None:
                    await _br.tick()
                consec_failures = 0
            except Exception as e:
                consec_failures += 1
                log.exception("baseline.tick_err")
                _err = f"{type(e).__name__}: {e} ({consec_failures} in a row)"[:200]
                if consec_failures >= 3:
                    log.warning(
                        "baseline.tick_loop_stuck",
                        consec_failures=consec_failures,
                        last_err=str(e),
                    )
            with suppress(Exception):
                await heartbeat_repo.bump(
                    "baseline_tick_loop",
                    expected_interval_s=int(_BASELINE_TICK_INTERVAL_S * 3) + 1,
                    last_error=_err,
                )
            try:
                await asyncio.sleep(_BASELINE_TICK_INTERVAL_S)
            except asyncio.CancelledError:
                return

    # P.101 review 19 — started UNCONDITIONALLY (it idles while no runner
    # exists). Only starting it with a boot-time runner left the validation
    # books frozen after a dashboard-only boot that soft_restart later made
    # a real engine, and the persisted row of an earlier run read dead
    # forever on a boot that did not start it.
    try:
        baseline_task = asyncio.create_task(
            _baseline_tick_loop(), name="baseline_tick_loop"
        )
        log.info(
            "startup.baseline_tick_loop_started",
            interval_s=_BASELINE_TICK_INTERVAL_S,
            runner_at_boot=baseline_runner is not None,
        )
    except Exception as e:
        log.warning("startup.baseline_tick_loop_err", err=str(e))

    # P.41.H — BASELINE weekly report cron. Fires every minute checking
    # whether we've crossed the configured weekday+hour+minute boundary
    # for the current ISO week. Idempotent: BaselineReportRepo.upsert
    # collapses re-runs to the same row.
    baseline_report_task: asyncio.Task | None = None
    _BASELINE_REPORT_WEEKDAY = int(
        getattr(settings, "baseline_report_cron_weekday", 6)
    )
    _BASELINE_REPORT_HOUR = int(
        getattr(settings, "baseline_report_cron_hour", 17)
    )
    _BASELINE_REPORT_MINUTE = int(
        getattr(settings, "baseline_report_cron_minute", 0)
    )

    async def _baseline_weekly_report_cron() -> None:
        from app.modules.baseline.weekly_report import generate_weekly_report
        from app.paths import user_data_dir
        from zoneinfo import ZoneInfo

        et = ZoneInfo("America/New_York")
        last_fired_iso_week: str | None = None
        await asyncio.sleep(30.0)  # boot delay
        while True:
            try:
                now_et = datetime.now(et)
                # Trigger when weekday + hour + minute >= configured boundary
                # AND we haven't already fired for this ISO week.
                _, iso_week, _ = now_et.isocalendar()
                week_label = f"{now_et.year:04d}-W{iso_week:02d}"
                fire = (
                    now_et.weekday() == _BASELINE_REPORT_WEEKDAY
                    and (
                        now_et.hour > _BASELINE_REPORT_HOUR
                        or (
                            now_et.hour == _BASELINE_REPORT_HOUR
                            and now_et.minute >= _BASELINE_REPORT_MINUTE
                        )
                    )
                    and last_fired_iso_week != week_label
                )
                if fire and baseline_runner is not None:
                    artifacts_root = user_data_dir() / "baseline_reports"
                    envelope = await generate_weekly_report(
                        book_repo=baseline_runner.book_repo,
                        trade_repo=baseline_runner.trade_repo,
                        report_repo=__import__(
                            "app.db.repos.baseline_report_repo",
                            fromlist=["BaselineReportRepo"],
                        ).BaselineReportRepo(db),
                        anthropic=anthropic,
                        capital_tiers=list(settings.baseline_capital_tiers),
                        sleeve_equity=float(
                            settings.baseline_starting_equity_per_strategy
                        ),
                        artifacts_root=artifacts_root,
                        audit_logger=audit_logger,
                        budget_check=__import__(
                            "app.modules.strategies.llm_cost_governor",
                            fromlist=["budget_check_for"],
                        ).budget_check_for(engine_state_repo, feature="baseline_report"),
                    )
                    last_fired_iso_week = envelope.iso_week
                    log.info(
                        "baseline.weekly_report_fired",
                        iso_week=envelope.iso_week,
                        artifact_path=envelope.artifact_path,
                    )
            except Exception:
                log.exception("baseline.weekly_report_cron_err")
            with suppress(Exception):
                await heartbeat_repo.bump(
                    "baseline_weekly_report",
                    expected_interval_s=180,
                )
            try:
                await asyncio.sleep(60.0)
            except asyncio.CancelledError:
                return

    # P.48 — the old weekly/monthly/annual in-memory crons (above) are
    # SUPERSEDED by the unified `_report_scheduler_loop` below, which
    # owns all SIX cadences (daily/weekly/monthly/quarterly/seasonal/
    # annual), persists per-cadence state to engine_state, catches up
    # missed periods on boot, and writes HTML files to the operator's
    # Desktop. The weekly/monthly/annual cron coroutines are left
    # defined but intentionally NOT spawned (no-ops) so this diff stays
    # surgical; `baseline_report_task` remains None for shutdown safety.
    _ = _baseline_weekly_report_cron  # silence "unused" — superseded

    # P.41.I — BASELINE monthly + annual report crons. Same shape as the
    # weekly cron: poll every 60s, fire once per period when the configured
    # day/hour/minute boundary is crossed. `last_fired_label` prevents
    # duplicate fires within the same period.
    baseline_monthly_report_task: asyncio.Task | None = None
    baseline_annual_report_task: asyncio.Task | None = None

    async def _baseline_period_report_cron(
        period_kind: str,
        *,
        boot_delay_s: float,
        should_fire,  # (now_et: datetime, last_label: str | None) -> tuple[bool, str]
        loop_name: str,
    ) -> None:
        """Generic per-period report cron driver.

        `should_fire(now_et, last_label)` returns `(fire, current_label)`
        where `fire` is True only when the boundary has been crossed AND
        `current_label != last_label`.
        """
        from app.db.repos.baseline_report_repo import BaselineReportRepo
        from app.modules.baseline.weekly_report import generate_baseline_report
        from app.paths import user_data_dir
        from zoneinfo import ZoneInfo

        et = ZoneInfo("America/New_York")
        last_fired_label: str | None = None
        # P.46.B.1 — register the heartbeat BEFORE the boot delay so a
        # crash during the first iteration still appears in
        # /api/health/tasks (rather than being missing entirely).
        with suppress(Exception):
            await heartbeat_repo.bump(
                loop_name, expected_interval_s=180
            )
        await asyncio.sleep(boot_delay_s)
        while True:
            try:
                now_et = datetime.now(et)
                fire, current_label = should_fire(now_et, last_fired_label)
                if fire and baseline_runner is not None:
                    artifacts_root = user_data_dir() / "baseline_reports"
                    envelope = await generate_baseline_report(
                        period_kind=period_kind,
                        book_repo=baseline_runner.book_repo,
                        trade_repo=baseline_runner.trade_repo,
                        report_repo=BaselineReportRepo(db),
                        anthropic=anthropic,
                        capital_tiers=list(settings.baseline_capital_tiers),
                        sleeve_equity=float(
                            settings.baseline_starting_equity_per_strategy
                        ),
                        artifacts_root=artifacts_root,
                        audit_logger=audit_logger,
                        budget_check=__import__(
                            "app.modules.strategies.llm_cost_governor",
                            fromlist=["budget_check_for"],
                        ).budget_check_for(engine_state_repo, feature="baseline_report"),
                    )
                    last_fired_label = envelope.period_label
                    log.info(
                        f"baseline.{period_kind.lower()}_report_fired",
                        period_label=envelope.period_label,
                        artifact_path=envelope.artifact_path,
                    )
            except Exception:
                log.exception(f"baseline.{period_kind.lower()}_report_cron_err")
            with suppress(Exception):
                await heartbeat_repo.bump(
                    loop_name,
                    expected_interval_s=180,
                )
            try:
                await asyncio.sleep(60.0)
            except asyncio.CancelledError:
                return

    def _monthly_should_fire(now_et, last_label):
        """Fire on day-of-month 1 at >= 17:00 ET (configurable defaults)."""
        current_label = f"{now_et.year:04d}-{now_et.month:02d}"
        fire = (
            now_et.day == 1
            and (
                now_et.hour > 17
                or (now_et.hour == 17 and now_et.minute >= 0)
            )
            and last_label != current_label
        )
        return fire, current_label

    def _annual_should_fire(now_et, last_label):
        """Fire on Jan 1 at >= 17:00 ET."""
        current_label = f"{now_et.year:04d}"
        fire = (
            now_et.month == 1
            and now_et.day == 1
            and (
                now_et.hour > 17
                or (now_et.hour == 17 and now_et.minute >= 0)
            )
            and last_label != current_label
        )
        return fire, current_label

    # P.48 — superseded by the unified scheduler (below); not spawned.
    _ = (_baseline_period_report_cron, _monthly_should_fire, _annual_should_fire)

    # ── P.48 — Unified report scheduler (all 6 cadences → HTML files) ──
    # One deterministic loop replaces the three fragile in-memory crons.
    # On boot + every 60s it asks `due_reports(now_et, last_sent)` which
    # cadences have a freshly-COMPLETED period not yet written, generates
    # each, renders a self-contained HTML file into the operator's
    # Desktop ("TRA Trading Reports/"), and persists the per-cadence
    # label to engine_state so it survives restarts (catch-up on boot).
    report_scheduler_task: asyncio.Task | None = None

    async def _report_scheduler_loop() -> None:
        # P.83 — the tick body lives in the testable
        # `reports.scheduler_runner.run_report_tick`; this loop is a thin
        # driver. The old inline body was gated ENTIRELY on
        # `baseline_runner is not None` (so the daily digest died with
        # baseline off) and bumped the heartbeat healthy even when every
        # cadence failed. The tick now gates baseline cadences
        # INDIVIDUALLY and returns errors the heartbeat surfaces.
        from app.db.repos.conviction_snapshot_repo import (
            ConvictionSnapshotRepo,
        )
        from app.db.repos.strategy_repo import StrategyRepo
        from app.modules.reports.scheduler_runner import (
            ReportTickDeps,
            run_report_tick,
        )

        deps = ReportTickDeps(
            db=db,
            trades_repo=trades_repo,
            engine_state_repo=engine_state_repo,
            settings=settings,
            audit_logger=audit_logger,
            anthropic=anthropic,
            broadcaster=broadcaster,
            baseline_runner=baseline_runner,
            heartbeat_repo=heartbeat_repo,
            equity_repo=equity_curve_repo,
            # P.83 review fix — app.state.strategy_repo is never assigned
            # anywhere, so the getattr fallback silently killed the
            # realized-vs-backtest section in production. Construct it.
            strategy_repo=StrategyRepo(db),
            conviction_repo=ConvictionSnapshotRepo(db),
            # P.94 review fix - the "what broke this period" sections read
            # these two ledgers. They were passed via getattr() against a
            # slots=True dataclass that had no such fields, so both sections
            # were dead in the shipped app.
            incident_repo=incident_repo,
            risk_breaches_repo=risk_breaches_repo,
        )
        wake: asyncio.Event = app.state.report_scheduler_wake

        # P.101 review 19 — keep a prior process's error (the boot beat
        # wiped it before anyone could see it).
        with suppress(Exception):
            await heartbeat_repo.bump(
                "report_scheduler", expected_interval_s=180, keep_error=True
            )
        await asyncio.sleep(20.0)  # boot delay — let baseline warm up

        # P.101 review 19 — errors are STICKY per cadence (until that cadence
        # next writes cleanly, or 24 h): the next tick with nothing due sent
        # last_error=None and cleared a failure after about a minute.
        sticky: dict[str, tuple[str, float]] = {}
        _STICKY_TTL_S = 24 * 3600
        while True:
            try:
                # Re-read the (possibly soft_restart-replaced) runner each
                # tick so a runtime mode switch is picked up.
                deps.baseline_runner = getattr(
                    app.state, "baseline_runner", baseline_runner
                )
                # P.101 review 19 — and the Anthropic client (a key saved in
                # Settings hot-swaps app.state.anthropic; the tick kept the
                # boot-time client until a relaunch).
                deps.anthropic = getattr(app.state, "anthropic", None) or anthropic
                result = await run_report_tick(deps)
                _now_m = time.monotonic()
                for _c, _lbl, _p in result.written:
                    sticky.pop(_c, None)
                for _c, _lbl, _e in result.errors:
                    sticky[_c] = (f"{_c} {_lbl}: {_e}", _now_m)
                if result.skipped_baseline:
                    # P.101 review 19 (G4-6) — with baseline off, the
                    # weekly/monthly/... cadences (the real-account periodic
                    # reports included) are not generated.
                    sticky["baseline"] = (
                        "baseline is off: weekly/monthly/quarterly/seasonal/"
                        "annual reports are not being generated",
                        _now_m,
                    )
                else:
                    sticky.pop("baseline", None)
            except Exception:
                sticky["loop"] = ("scheduler_loop_err", time.monotonic())
                log.exception("reports.scheduler_loop_err")
            else:
                sticky.pop("loop", None)
            _cut = time.monotonic() - _STICKY_TTL_S
            for _k in [k for k, (_m, t) in sticky.items() if t < _cut]:
                sticky.pop(_k, None)
            err_summary = "; ".join(m for m, _t in sticky.values())[:400] or None
            with suppress(Exception):
                await heartbeat_repo.bump(
                    "report_scheduler",
                    expected_interval_s=180,
                    last_error=err_summary,
                )
            try:
                # P.83 — a wake event (set by /api/reports/regenerate)
                # short-circuits the 60s wait so regeneration is instant.
                with suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(wake.wait(), timeout=60.0)
                wake.clear()
            except asyncio.CancelledError:
                return

    # P.83 — the task is ALWAYS created (the daily digest needs only
    # trades_repo; baseline cadences skip individually inside the tick).
    try:
        app.state.report_scheduler_wake = asyncio.Event()
        report_scheduler_task = asyncio.create_task(
            _report_scheduler_loop(), name="report_scheduler"
        )
        log.info("startup.report_scheduler_started")
    except Exception as e:
        log.warning("startup.report_scheduler_err", err=str(e))

    # P.41.E E12 — periodic local backup loop. data/trading.db is the
    # single source of truth (trades, audit chain, engine_state,
    # snapshots). A corrupt file = 5-year audit-retention disaster.
    # Pre-P.41.E recovery was "hope you ran scripts/backup_db.py
    # recently." Now: daily automatic backup with 14-day retention.
    backup_task: asyncio.Task | None = None
    _BACKUP_INTERVAL_S = int(
        os.environ.get("TRA_BACKUP_INTERVAL_S", str(24 * 3600))
    )
    _BACKUP_BOOT_DELAY_S = int(
        os.environ.get("TRA_BACKUP_BOOT_DELAY_S", str(15 * 60))
    )
    _BACKUP_MIN_INTERVAL_HOURS = float(
        os.environ.get("TRA_BACKUP_MIN_INTERVAL_HOURS", "23")
    )

    # P.95 — one audit per contiguous failure episode, not per cycle.
    _backup_failing: dict[str, bool] = {"on": False}

    async def _backup_loop() -> None:
        # P.101 review 19 — beat once at start (keeping any prior error): a
        # row older than 48 h (a weekend off) read dead for the whole 15-min
        # boot delay although the loop was running normally.
        with suppress(Exception):
            await heartbeat_repo.bump(
                "backup_loop",
                expected_interval_s=_BACKUP_INTERVAL_S,
                keep_error=True,
            )
        # Boot delay so the DB has settled (WAL checkpoint reasonable).
        try:
            await asyncio.sleep(_BACKUP_BOOT_DELAY_S)
        except asyncio.CancelledError:
            return
        # Late import — avoids spec-time circular issues + keeps cold
        # start fast when E12 is disabled via env.
        try:
            from scripts.backup_db import run_backup
        except Exception:
            try:
                # Fallback for editable / non-package install.
                import sys as _sys
                from pathlib import Path as _Path
                _sys.path.insert(
                    0,
                    str(_Path(__file__).resolve().parents[1] / "scripts"),
                )
                from backup_db import run_backup  # type: ignore
            except Exception:
                log.warning("backup_loop.import_failed")
                # P.101 review 19 — the loop ends here; say so on its row.
                with suppress(Exception):
                    await heartbeat_repo.record_error(
                        "backup_loop",
                        "backup module could not be imported - no backups",
                    )
                return
        while True:
            _backup_ok = True
            try:
                result = await asyncio.to_thread(
                    run_backup,
                    min_interval_hours=_BACKUP_MIN_INTERVAL_HOURS,
                )
                if result.success and result.dest_path and audit_logger is not None:
                    with suppress(Exception):
                        await audit_logger.record(
                            action="LOCAL_BACKUP_WRITTEN",
                            user="system",
                            payload={
                                "dest": result.dest_path,
                                "bytes": int(result.bytes_written),
                                "pruned": int(result.pruned_count),
                                # P.90 B7 — "vacuum" = complete snapshot
                                # (incl. WAL); "copy" = fallback path.
                                "method": getattr(result, "method", "copy"),
                            },
                        )
                elif (
                    result.success
                    and result.skipped_reason
                    and result.skipped_reason.startswith("last_backup_")
                ):
                    log.debug(
                        "backup_loop.skipped",
                        reason=result.skipped_reason,
                    )
                elif not result.success:
                    log.warning(
                        "backup_loop.failed",
                        reason=result.skipped_reason or "unknown",
                    )
                    # P.95 — a failing backup used to be log-only, behind a
                    # heartbeat bumped unconditionally: /api/health/tasks
                    # read "alive" while every backup failed. The app could
                    # go months with no usable snapshot behind three green
                    # indicators, and one disk failure would take the DB,
                    # every backup and the hash-chained audit trail
                    # together. CRITICAL, once per contiguous episode.
                    _backup_ok = False
                    if not _backup_failing["on"]:
                        _backup_failing["on"] = True
                        with suppress(Exception):
                            await audit_logger.record(
                                action="LOCAL_BACKUP_FAILED",
                                user="system",
                                payload={
                                    "reason": result.skipped_reason or "unknown",
                                },
                            )
            except Exception:
                log.exception("backup_loop.run_err")
                _backup_ok = False
            if _backup_ok and _backup_failing["on"]:
                _backup_failing["on"] = False
                with suppress(Exception):
                    await audit_logger.record(
                        action="LOCAL_BACKUP_WRITTEN",
                        user="system",
                        payload={"note": "backups recovered"},
                    )
            # Bump ONLY on a healthy cycle — otherwise the heartbeat
            # reports a permanently-failing loop as alive.
            if _backup_ok:
                with suppress(Exception):
                    await heartbeat_repo.bump(
                        "backup_loop",
                        expected_interval_s=_BACKUP_INTERVAL_S,
                    )
            else:
                # P.101 review 19 — and say why, without refreshing the beat
                # (the row read alive and error-free for up to 48 h).
                with suppress(Exception):
                    await heartbeat_repo.record_error(
                        "backup_loop", "the last backup cycle failed"
                    )
            try:
                await asyncio.sleep(_BACKUP_INTERVAL_S)
            except asyncio.CancelledError:
                return

    try:
        backup_task = asyncio.create_task(_backup_loop(), name="local_backup")
        log.info("startup.backup_loop_started")
    except Exception as e:
        log.warning("startup.backup_loop_err", err=str(e))

    # P.101 review 19 (g5-9) — record which heartbeat rows THIS process runs.
    # A persisted row for a loop this session did not start (baseline off, a
    # dashboard-only boot, no key) read alive for up to 2x its interval and
    # then dead forever; it now reads 'not running this session'.
    with suppress(Exception):
        _hb_tasks: dict[str, Any] = {
            "demo_pairs_scan": getattr(app.state, "_demo_pairs_scan_task", None),
            "daily_cache_refresh": getattr(app.state, "_daily_cache_task", None),
            "smallcap_rest_poll": getattr(app.state, "_smallcap_poll_task", None),
            "clock_skew_loop": getattr(app.state, "clock_skew_task", None),
            "internet_check_loop": getattr(app.state, "internet_check_task", None),
            "keep_awake_loop": getattr(app.state, "keep_awake_task", None),
            "external_heartbeat_loop": getattr(
                app.state, "external_heartbeat_task", None
            ),
            "db_size_loop": getattr(app.state, "db_size_task", None),
            "audit_cache_loop": getattr(app.state, "audit_cache_task", None),
            "track_record_loop": track_record_task,
            "snapshot_loop": snapshot_task,
            "param_tuner_loop": param_tuner_task,
            "walk_forward_loop": walk_forward_task,
            "drawdown_throttle_loop": drawdown_task,
            "regime_loop": regime_task,
            "self_refine_loop": self_refine_task,
            "lifecycle_loop": lifecycle_task,
            "conviction_loop": conviction_task,
            "session_brief": session_brief_task,
            "sleeve_realloc": sleeve_realloc_task,
            "equity_writer_loop": equity_writer_task,
            "breaker_loop": breaker_task,
            "snapshot_prune_loop": snapshot_prune_task,
            "override_expiry_loop": override_expiry_task,
            "counterfactual_collapse_loop": counterfactual_collapse_task,
            "baseline_tick_loop": baseline_task,
            "report_scheduler": report_scheduler_task,
            "backup_loop": backup_task,
        }
        heartbeat_repo.note_spawned(
            *[n for n, t in _hb_tasks.items() if t is not None]
        )
        if event_router is not None:
            with suppress(Exception):
                for _src, _s in (getattr(event_router, "_sources", {}) or {}).items():
                    if getattr(_s, "enabled", False):
                        heartbeat_repo.note_spawned(f"event_router.{_src}")
    # P.101 review 20 (LOOPS19-1) — from here a row's `spawned` is a verdict:
    # the safety-loop watchdog starts judging the rows (its next pass).
    heartbeat_repo.mark_registry_complete()
    with suppress(Exception):
        app.state.safety_loops_state["armed_at"] = datetime.now(UTC).isoformat()

    # ─────────────────── P.92 — app self-integrity ───────────────────
    # Wiring self-check now (so the first health poll already has a
    # verdict), then a 10-minute ops loop: re-check wiring, draft repair
    # tickets from recurring incidents, and prune the ledger daily. The
    # loop reads app.state FRESH each cycle (the P.72.R rule) and every
    # sub-step is fail-safe — a bug in the checker must never take down
    # the engine it is checking.
    ops_wiring_task: asyncio.Task | None = None
    # P.92 diff review — the boot-time check and the loop creation sit in
    # SEPARATE try blocks: an exception in the boot check must not silently
    # kill the recurring loop for the process lifetime.
    try:
        from app.modules.ops.wiring_check import run_wiring_check

        await run_wiring_check(app.state, source="boot")
    except Exception as e:
        log.warning("startup.wiring_check_err", err=str(e))
    try:
        # P.99 INC-5 — close out incidents whose condition cleared while the
        # app was down (a failed close that went through later, say).
        from app.modules.ops.incident_ingest import sweep_self_healed

        await sweep_self_healed(app.state)
        app.state.open_incidents = await incident_repo.open_count()
        if app.state.open_incidents:
            log.warning(
                "startup.open_incidents", n=app.state.open_incidents
            )
    except Exception as e:
        log.warning("startup.incident_count_err", err=str(e))
    try:
        from app.modules.ops.wiring_check import run_wiring_check
        from app.modules.ops.repair_tickets import generate_repair_tickets

        _OPS_LOOP_INTERVAL_S = int(
            os.environ.get("TRA_OPS_LOOP_INTERVAL_S", str(600))
        )

        async def _ops_loop() -> None:
            last_prune_day = None
            # Heartbeat immediately so /api/health/tasks shows the loop
            # ALIVE from boot rather than absent for the first interval.
            with suppress(Exception):
                await heartbeat_repo.bump(
                    "ops_loop", expected_interval_s=_OPS_LOOP_INTERVAL_S
                )
            while True:
                try:
                    await asyncio.sleep(_OPS_LOOP_INTERVAL_S)
                except asyncio.CancelledError:
                    return
                try:
                    await run_wiring_check(app.state, source="loop")
                except Exception:
                    log.exception("ops.wiring_err")
                try:
                    await generate_repair_tickets(app.state)
                except Exception:
                    log.exception("ops.tickets_err")
                try:
                    _repo = getattr(app.state, "incident_repo", None)
                    if _repo is not None:
                        # P.99 INC-5 — incidents whose condition cleared.
                        from app.modules.ops.incident_ingest import (
                            sweep_self_healed as _sweep_self_healed,
                        )

                        await _sweep_self_healed(app.state)
                        app.state.open_incidents = await _repo.open_count()
                        _today = datetime.now(UTC).date()
                        if last_prune_day != _today:
                            last_prune_day = _today
                            await _repo.prune()
                except Exception:
                    log.exception("ops.incidents_err")
                with suppress(Exception):
                    await heartbeat_repo.bump(
                        "ops_loop", expected_interval_s=_OPS_LOOP_INTERVAL_S
                    )

        ops_wiring_task = asyncio.create_task(_ops_loop(), name="ops_loop")
        heartbeat_repo.note_spawned("ops_loop")
        log.info("startup.ops_loop_started")
    except Exception as e:
        log.warning("startup.ops_loop_err", err=str(e))

    # P.41.I — mark onboarded once startup completes, so subsequent
    # boots see `is_first_run() == False` and respect the operator's
    # saved baseline preference rather than re-auto-enabling.
    if _first_run:
        try:
            from app import paths as _app_paths_post

            _app_paths_post.mark_onboarded()
            log.info("startup.marked_onboarded")
        except Exception as _e:
            log.warning("startup.mark_onboarded_err", err=str(_e))

    log.info("startup.complete")
    try:
        yield
    finally:
        log.info("shutdown.begin")
        # Reverse order — daily snapshot first (no broker dependency).
        if track_record_task is not None:
            track_record_task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await track_record_task
        if snapshot_task is not None:
            snapshot_task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await snapshot_task
        if param_tuner_task is not None:
            param_tuner_task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await param_tuner_task
        if walk_forward_task is not None:
            walk_forward_task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await walk_forward_task
        if drawdown_task is not None:
            drawdown_task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await drawdown_task
        if regime_task is not None:
            regime_task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await regime_task
        if self_refine_task is not None:
            self_refine_task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await self_refine_task
        # P.28.A1 / A2 / B5 — three new periodic loops. Cancel before
        # broker shutdown so we don't leave their tasks holding
        # references to stopping subsystems.
        if lifecycle_task is not None:
            lifecycle_task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await lifecycle_task
        # P.92 — the ops (wiring/incidents/tickets) loop.
        if ops_wiring_task is not None:
            ops_wiring_task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await ops_wiring_task
        # P.61 — conviction evaluator loop.
        if conviction_task is not None:
            conviction_task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await conviction_task
        # P.101 H — session brief loop.
        if session_brief_task is not None:
            session_brief_task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await session_brief_task
        # P.97 B2 — sleeve reallocation loop.
        if sleeve_realloc_task is not None:
            sleeve_realloc_task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await sleeve_realloc_task
        if equity_writer_task is not None:
            equity_writer_task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await equity_writer_task
        if breaker_task is not None:
            breaker_task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await breaker_task
        if snapshot_prune_task is not None:
            snapshot_prune_task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await snapshot_prune_task
        if override_expiry_task is not None:
            override_expiry_task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await override_expiry_task
        if counterfactual_collapse_task is not None:
            counterfactual_collapse_task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await counterfactual_collapse_task
        if backup_task is not None:
            backup_task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await backup_task
        # P.41.H — baseline tick loop. Cancel before broker stop.
        if baseline_task is not None:
            baseline_task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await baseline_task
        if baseline_report_task is not None:
            baseline_report_task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await baseline_report_task
        # P.41.I — monthly + annual baseline report crons
        if baseline_monthly_report_task is not None:
            baseline_monthly_report_task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await baseline_monthly_report_task
        if baseline_annual_report_task is not None:
            baseline_annual_report_task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await baseline_annual_report_task
        # P.48 — unified report scheduler (all 6 cadences → files).
        if report_scheduler_task is not None:
            report_scheduler_task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await report_scheduler_task
        # P.46.A — operator health probes (+ P.50.B2 audit cache).
        # P.53 — daily-bar cache refresh loop.
        # P.55 — small-cap REST overflow poll loop.
        for _name in (
            "clock_skew_task",
            "internet_check_task",
            # P.104 — cancelling this releases the wake lock, so a stopped
            # app never pins the machine awake.
            "keep_awake_task",
            "external_heartbeat_task",
            "db_size_task",
            "audit_cache_task",
            "_daily_cache_task",
            "_smallcap_poll_task",
            # P.68.A2 — the pairs cointegration one-shots (boot + each
            # soft_restart re-scan) were never cancelled, so they leaked.
            "_demo_pairs_scan_task",
            "_pairs_rescan_task",
            # P.90 C7 — the 15-min learner checkpoint loop.
            "_adaptive_persist_task",
        ):
            _t = getattr(app.state, _name, None)
            if _t is not None:
                _t.cancel()
                with suppress(asyncio.CancelledError, Exception):
                    await _t
        # Reverse order — event router stops first (it has no in-flight
        # trade dependencies), then orchestrator (most active task tree).
        if event_router is not None:
            try:
                await event_router.stop()
            except Exception as e:
                log.warning("shutdown.event_router_err", err=str(e))
        if edgar is not None:
            try:
                await edgar.aclose()
            except Exception as e:
                log.warning("shutdown.edgar_err", err=str(e))
        # P.101 review 10 — a soft_restart (mode or credential switch)
        # replaces these on app.state and stops the boot objects itself, so
        # stopping only the boot objects left the running ones alive through
        # shutdown: the rebuilt reconciler's last save of its own close ids
        # never ran. Stop the boot object, then the running one if different.
        for _name, _boot in (
            ("orchestrator", orchestrator),
            ("reconciler", reconciler),
            ("market_data", market_data),
        ):
            _running = getattr(app.state, _name, None)
            # P.101 review 11 — the running (rebuilt) object first: its
            # reconciler saves close ids by rewriting the whole list, so a
            # boot flush that interleaved with that write lost an id.
            # P.101 review 12 — then every generation a soft_restart tore
            # down (newest first), then the boot object, each once.
            _retired = list(getattr(app.state, f"_retired_{_name}", None) or [])
            _stopped: list = []
            for _obj in (_running, *reversed(_retired), _boot):
                if _obj is None or any(_obj is _s for _s in _stopped):
                    continue
                _stopped.append(_obj)
                try:
                    await _obj.stop()
                except Exception as e:
                    log.warning(f"shutdown.{_name}_err", err=str(e))
        # P.101 review 11 — the shared Finnhub client is closed once, here.
        # MarketData.stop() closed it, so after any soft_restart the rebuilt
        # engine, event router and baseline runner were left on a closed
        # client (every call failed quietly) until the next launch.
        # P.101 review 12 — the client this lifespan built, and whatever is
        # on app.state if that was replaced, each once.
        _fhs: list = []
        for _fh in (getattr(app.state, "finnhub", None), finnhub):
            if _fh is None or not hasattr(_fh, "aclose"):
                continue
            if any(_fh is _x for _x in _fhs):
                continue
            _fhs.append(_fh)
            try:
                await _fh.aclose()
            except Exception as e:
                log.warning("shutdown.finnhub_err", err=str(e))
        # Persist adaptive state on the way out so we don't lose IC observations.
        try:
            await adaptive.persist()
        except Exception as e:
            log.warning("shutdown.adaptive_persist_err", err=str(e))
        try:
            await audit_logger.record(action="ENGINE_STOP", user="system", payload={})
        except Exception as e:
            log.warning("shutdown.audit_err", err=str(e))
        # P.95 — mark the shutdown CLEAN. The next boot reads this: an
        # unset/False flag means the last run died without getting here,
        # which the keep-alive task would otherwise paper over by silently
        # relaunching into real-money trading. Carries the last tick so the
        # operator knows how much exit management was missed.
        #
        # P.107 — COMPARE-AND-SET on the pid. uvicorn closes its listening
        # socket at the START of shutdown, so cli.py's port guard lets a new
        # instance bind and finish its ~14 s startup while this teardown is
        # still draining. Writing unconditionally then overwrote the NEWER
        # instance's {clean: False, pid: <new>} row with {clean: True} —
        # and `classify_previous_shutdown` returns None for a clean row, so
        # the entire restart-probe chain (the only thing that tells the
        # operator the bot died unattended) was silently disarmed. Only the
        # process that owns the record may close it; the pid is carried so
        # the next boot can tell whose shutdown it was.
        try:
            _orch = getattr(app.state, "orchestrator", None)
            _lt = getattr(_orch, "last_tick_at", None)
            _me = os.getpid()
            _owner = None
            try:
                _prev = await engine_state_repo.get("clean_shutdown")
                if isinstance(_prev, dict):
                    _owner = _prev.get("pid")
            except Exception as e:  # noqa: BLE001 — fail toward stamping
                log.warning("shutdown.clean_flag_read_err", err=str(e))
            if _owner is not None and int(_owner) != _me:
                log.warning(
                    "shutdown.clean_flag_not_ours",
                    record_pid=_owner,
                    our_pid=_me,
                    note=(
                        "a newer instance owns the shutdown record - leaving "
                        "it alone so its crash marker survives"
                    ),
                )
            else:
                await engine_state_repo.set(
                    "clean_shutdown",
                    {
                        "clean": True,
                        "pid": _me,
                        "at": datetime.now(UTC).isoformat(),
                        "last_tick_at": _lt.isoformat() if _lt else None,
                    },
                )
        except Exception as e:  # noqa: BLE001
            log.warning("shutdown.clean_flag_err", err=str(e))
        # P.99 INC-4 — tell app/win_session.py, which may be waiting inside
        # Windows' end-of-session message (bounded), that the clean flag is
        # persisted.
        try:
            from app.shutdown import teardown_done

            teardown_done.set()
        except Exception:  # noqa: BLE001
            pass
        # Flush any alert sends still in flight (P.95 moved them to
        # background tasks so a hung SMTP cannot stall the trading tick).
        try:
            _sink = getattr(app.state, "alert_sink", None)
            if _sink is not None and hasattr(_sink, "drain"):
                await _sink.drain(timeout=5.0)
        except Exception as e:  # noqa: BLE001
            log.warning("shutdown.alert_drain_err", err=str(e))
        await broadcaster.shutdown()
        log.info("shutdown.broadcaster_done")
        await write_queue.stop()
        await db.close()
        log.info("shutdown.complete")
