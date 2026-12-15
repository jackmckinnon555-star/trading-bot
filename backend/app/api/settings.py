"""Settings + onboarding API.

Surfaces:
  GET    /api/settings/credentials   — which broker/LLM keys are stored
                                       (returns previews only, never values)
  POST   /api/settings/credentials   — store/update one or more credentials
                                       in the OS keychain
  DELETE /api/settings/credentials/{name} — remove a single credential

  GET    /api/onboarding/status      — first-run state, keychain backend,
                                       what's missing to start trading
  POST   /api/onboarding/complete    — operator confirms onboarding done

  POST   /api/control/restart        — soft-restart broker stack so new
                                       credentials take effect without
                                       requiring an app relaunch

Security: this router NEVER returns plaintext credential values. Only
the last 4 characters are echoed as a preview.
"""
from __future__ import annotations

import asyncio
import contextlib
from dataclasses import dataclass
from datetime import UTC
from typing import Any, Literal

import structlog
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from app import paths
from app.modules import secrets

log = structlog.get_logger("api.settings")

router = APIRouter(tags=["settings"])


DEFAULT_TENANT_ID = "default"


# ─────────────────────────── Settings / Credentials ───────────────────────────


class CredentialStatus(BaseModel):
    name: str
    is_set: bool
    preview: str | None


class CredentialsListOut(BaseModel):
    tenant_id: str
    keychain_ok: bool
    keychain_backend: str
    credentials: list[CredentialStatus]


class CredentialIn(BaseModel):
    # P.91 — must stay in lockstep with secrets.CRED_NAMES (pinned by
    # tests/unit/test_settings_api_credentials.py). `alpaca_paper` is
    # RETIRED (venue derives from mode); the two LIVE-slot names are new.
    name: Literal[
        "alpaca_key",
        "alpaca_secret",
        "alpaca_live_key",
        "alpaca_live_secret",
        "alpaca_data_plan",
        "anthropic_key",
        "finnhub_key",
        "polygon_news_key",
        "flexis_key",
        # P.75 — these two live alert-routing keys were in secrets.CRED_NAMES
        # (+ accepted by DELETE) but omitted here, so POST silently rejected
        # them (P.72 audit xfail). They ARE consumed (lifespan.py wires them
        # into the AlertManager; the slack test endpoint reads the webhook), so
        # the operator must be able to store them. Literal now == CRED_NAMES.
        "slack_alerts_webhook",
        "email_alerts_to",
        "smtp_user",
        "smtp_password",
        # P.100 — ntfy push. Must move with secrets.CRED_NAMES in ONE
        # commit: a name in CRED_NAMES but missing here is silently
        # unstorable (the P.72 audit xfail), which for an ALERT channel
        # means the operator configures it and never gets a push.
        "ntfy_topic",
        "ntfy_server",
        "ntfy_token",
        # P.104 — external dead-man's switch ping URL. Same lockstep rule:
        # a name in CRED_NAMES but missing here is silently unstorable.
        "external_heartbeat_url",
    ]
    value: str = Field(min_length=0, max_length=1024)


class CredentialsBulkIn(BaseModel):
    items: list[CredentialIn]


@router.get("/api/settings/credentials", response_model=CredentialsListOut)
async def list_credentials() -> CredentialsListOut:
    keychain_ok, backend = secrets.keychain_available()
    statuses = secrets.list_status(DEFAULT_TENANT_ID)
    return CredentialsListOut(
        tenant_id=DEFAULT_TENANT_ID,
        keychain_ok=keychain_ok,
        keychain_backend=backend,
        credentials=[
            CredentialStatus(name=s.name, is_set=s.is_set, preview=s.preview)
            for s in statuses
        ],
    )


@router.post("/api/settings/credentials")
async def store_credentials(
    body: CredentialsBulkIn, request: Request
) -> dict[str, Any]:
    keychain_ok, backend = secrets.keychain_available()
    if not keychain_ok:
        raise HTTPException(
            status_code=503,
            detail=(
                f"OS keychain unavailable ({backend}). On Linux, install + "
                "start gnome-keyring or KWallet."
            ),
        )
    written = []
    for item in body.items:
        try:
            secrets.store(DEFAULT_TENANT_ID, item.name, item.value.strip())
            written.append(item.name)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))

    # P.31 F8 — Hot-swap the in-memory AnthropicClient when its key
    # changes. The previous behavior persisted the new key to keychain
    # but the running process still held the old key in
    # `app.state.anthropic` until restart, so the next LLM call 401'd.
    # Now: rebuild the client and re-attach the cost recorder closure
    # that LlmCostGovernor depends on.
    anthropic_swapped = False
    if "anthropic_key" in written:
        try:
            from app.modules.market_data.anthropic_client import AnthropicClient
            new_key = secrets.get(DEFAULT_TENANT_ID, "anthropic_key")
            new_client = AnthropicClient(api_key=new_key or None)
            recorder = getattr(request.app.state, "_anthropic_cost_recorder", None)
            if recorder is not None:
                with contextlib.suppress(Exception):
                    new_client.set_cost_recorder(recorder)
            request.app.state.anthropic = new_client
            md = getattr(request.app.state, "market_data", None)
            if md is not None and hasattr(md, "anthropic"):
                md.anthropic = new_client
            # P.53 — the self-refine analyzer also holds a boot-time
            # client reference; re-point it too.
            sra = getattr(request.app.state, "self_refine_analyzer", None)
            if sra is not None and hasattr(sra, "anthropic"):
                sra.anthropic = new_client
            anthropic_swapped = True
        except Exception:
            # Don't fail the credential save if hot-swap stumbles; the
            # operator can still hit /api/control/restart for full reset.
            pass

    # P.91 — hot-swap the AlertSink channels. The Settings UI stores the
    # Slack webhook + alert e-mail in the keychain; the sink reads them at
    # boot (keychain-first, lifespan) and here on save, so an operator who
    # enters a channel is reachable immediately — no restart required.
    # P.100 — ntfy joins the same hot-swap + unverify chain.
    _alert_names = (
        "slack_alerts_webhook", "email_alerts_to",
        "ntfy_topic", "ntfy_server", "ntfy_token",
    )
    # P.107 — set when the LIVE alert-channel verification was revoked by
    # this save, so the drawer can say so instead of a bare green tick.
    alert_channel_unverified = False
    if any(n in written for n in _alert_names):
        sink = getattr(request.app.state, "alert_sink", None)
        if sink is not None:
            with contextlib.suppress(Exception):
                if "slack_alerts_webhook" in written:
                    v = (secrets.get(DEFAULT_TENANT_ID, "slack_alerts_webhook") or "").strip()
                    sink.slack_webhook_url = v or None
                if "email_alerts_to" in written:
                    v = (secrets.get(DEFAULT_TENANT_ID, "email_alerts_to") or "").strip()
                    sink.email_alerts_to = v or None
                if "ntfy_topic" in written:
                    v = (secrets.get(DEFAULT_TENANT_ID, "ntfy_topic") or "").strip()
                    sink.ntfy_topic = v or None
                if "ntfy_server" in written:
                    from app.modules.notifier.alerts import NTFY_DEFAULT_SERVER

                    v = (secrets.get(DEFAULT_TENANT_ID, "ntfy_server") or "").strip()
                    sink.ntfy_server = v or NTFY_DEFAULT_SERVER
                if "ntfy_token" in written:
                    v = (secrets.get(DEFAULT_TENANT_ID, "ntfy_token") or "").strip()
                    sink.ntfy_token = v or None
            # A changed channel is unverified until it is tested again.
            #
            # P.107 — but only THAT channel. This cleared the stamp for
            # every channel unconditionally, so saving (say) a Slack webhook
            # silently revoked a VERIFIED ntfy channel — and the drawer said
            # "Credential saved." The stamp holds ONE channel, so clear it
            # only when the channel it holds is one of the ones just
            # written.
            es = getattr(request.app.state, "engine_state_repo", None)
            if es is not None:
                _written_channels = set()
                if "slack_alerts_webhook" in written:
                    _written_channels.add("slack")
                if "email_alerts_to" in written:
                    _written_channels.add("email")
                if any(n in written for n in ("ntfy_topic", "ntfy_server", "ntfy_token")):
                    _written_channels.add("ntfy")
                try:
                    _stamp = await es.get("alert_channel_verified")
                    _verified_channel = (
                        str(_stamp.get("channel") or "").lower()
                        if isinstance(_stamp, dict)
                        else None
                    )
                    if _stamp is not None and (
                        # An older stamp with no channel field cannot be
                        # attributed — clear it, as before (fail safe).
                        not _verified_channel
                        or _verified_channel in _written_channels
                    ):
                        await es.set("alert_channel_verified", None)
                        alert_channel_unverified = True
                except Exception:  # noqa: BLE001 — never fail the save
                    log.warning("settings.alert_stamp_scope_failed", exc_info=True)

    # Alpaca/Finnhub key swaps still require orchestrator restart so
    # broker streams reconnect with the new credentials.
    # P.53 — anthropic_key joins the list: the ORCHESTRATOR holds its
    # boot-time anthropic reference and LLM_EVENT's registration
    # capability gate ran without the key, so a hot-swap alone never
    # resurrects the strategy. The auto-restart below re-registers it.
    needs_restart = any(
        n in written for n in (
            "alpaca_key", "alpaca_secret",
            "alpaca_live_key", "alpaca_live_secret",
            "alpaca_data_plan",
            "finnhub_key", "polygon_news_key", "flexis_key",
            "anthropic_key",
        )
    )

    # P.91 — a change to the LIVE-slot key invalidates the persisted
    # "live key verified" stamp (the readiness gate compares key_last4).
    # Best-effort; the credential save never fails on this.
    live_key_changed_while_live = False
    if any(n in written for n in ("alpaca_live_key", "alpaca_live_secret")):
        es = getattr(request.app.state, "engine_state_repo", None)
        if es is not None:
            with contextlib.suppress(Exception):
                await es.set("live_key_verified", None)
        _ll = getattr(request.app.state, "live_lock", None)
        if _ll is not None:
            with contextlib.suppress(Exception):
                _ll.invalidate()
        # P.107 — swapping the LIVE key while ALREADY in LIVE does not
        # rebuild the broker stack, so the engine keeps trading the OLD
        # account. We deliberately do NOT auto-restart here (that would
        # tear down real-money management mid-session without consent) and
        # do NOT refuse the save (an operator rotating a compromised key
        # must be able to). Instead: say so, loudly. Gate 2 independently
        # refuses to pass while the running client is on a different
        # account (see `_key_verified` in lifespan.py).
        # Read defensively: a save must never fail because a state object
        # is not wired (dashboard-only boot, test doubles). An unknown mode
        # simply means we do not claim the engine is on the old account.
        _mode = str(
            getattr(getattr(request.app.state, "settings", None), "mode", "")
            or ""
        ).upper()
        if _mode == "LIVE":
            live_key_changed_while_live = True
            log.warning(
                "settings.live_key_changed_while_live",
                note=(
                    "the engine is still connected to the previous live "
                    "account until RESTART ENGINE"
                ),
            )

    # P.53 — auto-trigger the (now registry-backed) soft_restart when a
    # non-empty anthropic key lands, so LLM_EVENT registers + enables
    # without the operator relaunching the app. Best-effort: a rebuild
    # failure never fails the credential save.
    auto_rebuild: dict[str, Any] | None = None
    if anthropic_swapped and any(
        item.name == "anthropic_key" and (item.value or "").strip()
        for item in body.items
    ):
        try:
            auto_rebuild = await soft_restart(request)
        except Exception as e:
            auto_rebuild = {"ok": False, "rebuilt": False, "error": str(e)}

    # P.46.B.3 — persistent audit row for each credential change.
    # NEVER log the full value — only the key name + redacted last-4
    # so the operator's credential history is visible without leaking
    # the secret material itself.
    audit_logger = getattr(request.app.state, "audit_logger", None)
    if audit_logger is not None and written:
        for item in body.items:
            if item.name not in written:
                continue
            val = (item.value or "").strip()
            # P.100 review C10 — one classification, shared with the
            # credential listing. The ntfy topic IS the credential (its tail
            # narrows a guess), so it gets no preview here either; a value
            # shorter than four characters is never logged in full; and the
            # non-secret choices (data plan, ntfy server) stay verbatim.
            from app.modules import secrets as _secrets_mod

            if not val:
                redacted = "(empty)"
            elif item.name in _secrets_mod.NO_PREVIEW_NAMES:
                redacted = "(set)"
            elif item.name in _secrets_mod.NON_SECRET_NAMES:
                redacted = val
            elif len(val) >= 4:
                redacted = f"…{val[-4:]}"
            else:
                redacted = "(set)"
            with contextlib.suppress(Exception):
                await audit_logger.record(
                    action="CREDENTIAL_CHANGED",
                    user="operator",
                    payload={
                        "key": item.name,
                        "redacted_value": redacted,
                        "anthropic_swapped": (
                            anthropic_swapped
                            if item.name == "anthropic_key"
                            else None
                        ),
                    },
                )

    # P.107 — the auto-rebuild TEARS THE ENGINE DOWN before rebuilding it.
    # When it failed, this returned ok:true with `restart_recommended:
    # false` and a green "engine rebuilt" note — the operator was told the
    # save succeeded while NOTHING was trading. A failed rebuild is now
    # reported as the emergency it is, and it sets `restart_recommended`.
    rebuild_failed = bool(auto_rebuild is not None and not auto_rebuild.get("rebuilt"))
    rebuild_error = None
    if rebuild_failed and isinstance(auto_rebuild, dict):
        rebuild_error = (
            auto_rebuild.get("error")
            or auto_rebuild.get("reason")
            or "unknown"
        )
        log.error(
            "settings.auto_rebuild_failed",
            error=str(rebuild_error)[:300],
            note="engine is torn down until a restart",
        )

    if rebuild_failed:
        note = (
            f"Key saved, but the trading engine did NOT come back up "
            f"({rebuild_error}). Nothing is trading. Press RESTART ENGINE "
            f"now, or relaunch the app."
        )
    elif auto_rebuild and auto_rebuild.get("rebuilt"):
        note = (
            "Anthropic key saved — the engine was rebuilt and the LLM "
            "event strategy is registered and live."
        )
    elif live_key_changed_while_live:
        note = (
            "LIVE key saved — but the engine is STILL CONNECTED to the "
            "previous live account. Press RESTART ENGINE (just above) "
            "before placing any more real-money orders."
        )
    elif needs_restart:
        # P.107 — this said "POST /api/control/restart to rewire the broker
        # stack", an HTTP instruction shown to a non-developer as a green
        # success, while the RESTART ENGINE button sat directly above it.
        note = (
            "Saved. Press RESTART ENGINE (just above) so the app starts "
            "using this key — trading continues on the previous "
            "credentials until you do."
        )
    else:
        note = "Saved."

    return {
        "ok": True,
        "stored": written,
        "anthropic_swapped": anthropic_swapped,
        "restart_recommended": bool(
            (needs_restart and auto_rebuild is None) or rebuild_failed
        ),
        "rebuilt": bool(auto_rebuild and auto_rebuild.get("rebuilt")),
        # P.107 — machine-readable so the UI can render the right control
        # instead of the operator reading an endpoint name.
        "engine_rebuild_failed": rebuild_failed,
        "engine_rebuild_error": rebuild_error,
        "alert_channel_unverified": alert_channel_unverified,
        # P.107 — the engine is still on the PREVIOUS live account.
        "live_key_changed_while_live": live_key_changed_while_live,
        "action": (
            "restart_engine"
            if (needs_restart and auto_rebuild is None) or rebuild_failed
            else None
        ),
        "note": note,
    }


def account_profile(account: Any) -> dict[str, Any]:
    """P.91 — the operator-facing summary of a broker account (never the
    full account number). Tolerant of doubles that lack the new fields."""
    def _g(name: str, default: Any = None) -> Any:
        return getattr(account, name, default)

    acct_no = str(_g("account_number", "") or "")
    mult = _g("multiplier", None)
    try:
        mult_f = float(mult) if mult is not None else None
    except (TypeError, ValueError):
        mult_f = None
    return {
        "account_last4": acct_no[-4:] if acct_no else None,
        "status": _g("status", None),
        "equity": _g("equity", None),
        "pattern_day_trader": bool(_g("pattern_day_trader", False) or False),
        "daytrade_count": _g("daytrade_count", None),
        "multiplier": mult_f,
        "account_type": (
            None if mult_f is None else ("margin" if mult_f > 1.0 else "cash")
        ),
        "shorting_enabled": _g("shorting_enabled", None),
        "options_approved_level": _g("options_approved_level", None),
        "options_trading_level": _g("options_trading_level", None),
        "trading_blocked": bool(_g("trading_blocked", False) or False),
        "account_blocked": bool(_g("account_blocked", False) or False),
    }


async def _probe_alpaca_key(key: str, secret: str, *, paper: bool, timeout_s: float = 10.0):
    """Build a THROWAWAY AlpacaClient for the given venue and read the
    account once. Never stored on app.state; never starts streams."""
    import asyncio

    from app.modules.market_data.alpaca_client import AlpacaClient

    client = AlpacaClient(
        api_key=key, secret_key=secret, paper=paper, data_feed="iex"
    )
    return await asyncio.wait_for(client.get_account(), timeout=timeout_s)


@router.post("/api/settings/credentials/test/{service}")
async def test_credential(service: str, request: Request) -> dict[str, Any]:
    """P.34 — Verify a stored credential with a minimum-cost upstream
    ping. Operator clicks 'Test connection' in the Settings drawer;
    this endpoint confirms whether the key is valid before they trust
    it for live trading or LLM calls.

    Service branches:
      alpaca       — P.91: probe the SAVED paper-slot key against the
                     paper host (never `app.state.alpaca`, which in DEMO
                     is a DemoBroker that always "succeeds")
      alpaca_live  — P.91: probe the SAVED live-slot key against the
                     real-money host; on success persist
                     engine_state.live_key_verified for the LIVE gate
      anthropic    — 1-token messages.create (~$0.0001)
      finnhub      — quote("AAPL")
      polygon_news — GET /v2/reference/news?limit=1
      slack        — POST a test message to the configured webhook

    Both Alpaca branches detect a VENUE MISMATCH: a key that fails on the
    slot's host but authenticates on the OTHER host is reported as such
    with a plain-English fix (a read-only probe; nothing is stored).
    """
    from datetime import datetime

    if service not in {
        "alpaca", "alpaca_live", "anthropic", "finnhub", "polygon_news",
        "slack", "ntfy",
    }:
        raise HTTPException(status_code=400, detail=f"unknown service: {service!r}")

    started = datetime.now(UTC)

    def _elapsed() -> int:
        return int((datetime.now(UTC) - started).total_seconds() * 1000)

    try:
        if service in {"alpaca", "alpaca_live"}:
            from app.lifespan import _effective_credentials  # type: ignore[attr-defined]

            creds = _effective_credentials(request.app.state.settings)
            is_live = service == "alpaca_live"
            key_name = "alpaca_live_key" if is_live else "alpaca_key"
            sec_name = "alpaca_live_secret" if is_live else "alpaca_secret"
            key = (creds.get(key_name) or "").strip()
            secret = (creds.get(sec_name) or "").strip()
            slot_label = "LIVE account" if is_live else "paper account"
            if not (key and secret):
                return {
                    "ok": False,
                    "status": "NOT_CONFIGURED",
                    "detail": (
                        f"No {slot_label} key saved."
                        + (
                            ""
                            if is_live
                            else " PAPER runs on the built-in shared paper "
                            "key until you add your own."
                        )
                    ),
                    "latency_ms": 0,
                    "slot": "live" if is_live else "paper",
                }
            primary_err: Exception | None = None
            try:
                account = await _probe_alpaca_key(key, secret, paper=not is_live)
            except Exception as e:  # noqa: BLE001 — classified below
                primary_err = e
                account = None
            if account is not None:
                profile = account_profile(account)
                if is_live:
                    es = getattr(request.app.state, "engine_state_repo", None)
                    if es is not None:
                        with contextlib.suppress(Exception):
                            await es.set(
                                "live_key_verified",
                                {
                                    "at": datetime.now(UTC).isoformat(),
                                    "key_last4": key[-4:],
                                    "profile": profile,
                                },
                            )
                    # P.91 — gates 2 + 6 read this stamp; drop the cached
                    # report so the readiness panel / next order see it now.
                    _ll = getattr(request.app.state, "live_lock", None)
                    if _ll is not None:
                        with contextlib.suppress(Exception):
                            _ll.invalidate()
                last4 = profile.get("account_last4")
                return {
                    "ok": True,
                    "status": "OK",
                    "detail": (
                        f"{slot_label.capitalize()} verified"
                        + (f" — account …{last4}" if last4 else "")
                        + (
                            f", status {profile.get('status')}"
                            if profile.get("status")
                            else ""
                        )
                    ),
                    "latency_ms": _elapsed(),
                    "slot": "live" if is_live else "paper",
                    "venue": "live" if is_live else "paper",
                    "profile": profile,
                }
            # Primary probe failed → read-only probe of the OTHER venue to
            # tell "wrong slot" apart from "bad key". Never stored.
            other_ok = False
            try:
                await _probe_alpaca_key(key, secret, paper=is_live)
                other_ok = True
            except Exception:  # noqa: BLE001
                other_ok = False
            if other_ok:
                return {
                    "ok": False,
                    "status": "VENUE_MISMATCH",
                    "detail": (
                        "This is a PAPER key — it authenticates on the paper "
                        "host but not the live one. Save it under 'Paper "
                        "account' instead; the LIVE slot needs the key pair "
                        "Alpaca issued for your live account."
                        if is_live
                        else "This is a LIVE key — it authenticates on the "
                        "real-money host, not the paper one. Save it under "
                        "'LIVE account' instead (it will stay gated behind "
                        "every LIVE safety check)."
                    ),
                    "latency_ms": _elapsed(),
                    "slot": "live" if is_live else "paper",
                }
            return {
                "ok": False,
                "status": "ERROR",
                "detail": (
                    f"{type(primary_err).__name__}: {str(primary_err)[:200]}"
                    if primary_err is not None
                    else "probe failed"
                ),
                "latency_ms": _elapsed(),
                "slot": "live" if is_live else "paper",
            }

        if service == "anthropic":
            client = getattr(request.app.state, "anthropic", None)
            # P.72 — the real AnthropicClient exposes `_available` (set from
            # the api_key), NOT `_enabled`; the old getattr always read False
            # so this test reported NOT_CONFIGURED even with a valid key.
            enabled = bool(client and getattr(client, "_available", False))
            if not enabled:
                return {
                    "ok": False,
                    "status": "NOT_CONFIGURED",
                    "detail": "Anthropic key missing.",
                    "latency_ms": 0,
                }
            # P.72 — synthesize's params are `system_prompt`/`user_prompt`,
            # not `system`/`user` (the old kwargs would TypeError even once
            # `enabled` passed).
            await client.synthesize(
                system_prompt="You answer in one word.",
                user_prompt="ok",
                feature="settings_test",
                max_tokens=1,
            )
            return {
                "ok": True,
                "status": "OK",
                "detail": "Test call succeeded (~$0.0001).",
                "latency_ms": _elapsed(),
            }

        if service == "finnhub":
            client = getattr(request.app.state, "finnhub", None)
            enabled = bool(client and getattr(client, "_enabled", False))
            if not enabled:
                return {
                    "ok": False,
                    "status": "NOT_CONFIGURED",
                    "detail": "Finnhub key missing.",
                    "latency_ms": 0,
                }
            quote = await client.quote("AAPL")
            last = float((quote or {}).get("c", 0) or 0)
            if last <= 0:
                return {
                    "ok": False,
                    "status": "EMPTY_RESPONSE",
                    "detail": "Quote returned no last-trade price.",
                    "latency_ms": _elapsed(),
                }
            return {
                "ok": True,
                "status": "OK",
                "detail": f"AAPL last: ${last:.2f}",
                "latency_ms": _elapsed(),
            }

        if service == "polygon_news":
            polygon_key = secrets.get(DEFAULT_TENANT_ID, "polygon_news_key")
            if not polygon_key:
                return {
                    "ok": False,
                    "status": "NOT_CONFIGURED",
                    "detail": "Polygon News key missing.",
                    "latency_ms": 0,
                }
            import httpx
            async with httpx.AsyncClient(timeout=10.0) as http:
                resp = await http.get(
                    "https://api.polygon.io/v2/reference/news",
                    params={"limit": 1, "apiKey": polygon_key},
                )
            if resp.status_code != 200:
                return {
                    "ok": False,
                    "status": f"HTTP_{resp.status_code}",
                    "detail": resp.text[:200],
                    "latency_ms": _elapsed(),
                }
            try:
                payload = resp.json()
            except Exception:
                payload = {}
            count = len(payload.get("results", []) or [])
            return {
                "ok": True,
                "status": "OK",
                "detail": f"Fetched {count} news item(s).",
                "latency_ms": _elapsed(),
            }

        if service == "slack":
            # P.91 — the Settings drawer stores the webhook in the KEYCHAIN;
            # read keychain-first (env/.env second) instead of the bare
            # Settings attribute, which was env-only → always NOT_CONFIGURED.
            from app.lifespan import _effective_credentials  # type: ignore[attr-defined]

            webhook = (
                _effective_credentials(request.app.state.settings).get(
                    "slack_alerts_webhook"
                )
                or getattr(request.app.state.settings, "slack_alerts_webhook", None)
            )
            if not webhook:
                return {
                    "ok": False,
                    "status": "NOT_CONFIGURED",
                    "detail": "Slack webhook URL missing.",
                    "latency_ms": 0,
                }
            import httpx
            async with httpx.AsyncClient(timeout=10.0) as http:
                resp = await http.post(
                    str(webhook),
                    json={"text": "TRA Trading test alert — settings.test"},
                )
            if resp.status_code >= 300:
                return {
                    "ok": False,
                    "status": f"HTTP_{resp.status_code}",
                    "detail": resp.text[:200],
                    "latency_ms": _elapsed(),
                }
            # P.91 — a proven off-machine alert channel is a LIVE-enable
            # prerequisite; stamp it (the readiness gate requires ≤7 days).
            es = getattr(request.app.state, "engine_state_repo", None)
            if es is not None:
                with contextlib.suppress(Exception):
                    await es.set(
                        "alert_channel_verified",
                        {"channel": "slack", "at": datetime.now(UTC).isoformat()},
                    )
            return {
                "ok": True,
                "status": "OK",
                "detail": "Test message posted to channel.",
                "latency_ms": _elapsed(),
            }
        if service == "ntfy":
            # P.100 — send a REAL push. This is the only thing that proves
            # the phone is reachable; nothing else in the app can.
            from app.modules.notifier.alerts import (
                NTFY_DEFAULT_SERVER,
                scrub_topic,
            )

            topic = (secrets.get(DEFAULT_TENANT_ID, "ntfy_topic") or "").strip()
            server = (
                secrets.get(DEFAULT_TENANT_ID, "ntfy_server") or ""
            ).strip() or NTFY_DEFAULT_SERVER
            token = (secrets.get(DEFAULT_TENANT_ID, "ntfy_token") or "").strip()
            if not topic:
                return {
                    "ok": False,
                    "status": "NOT_CONFIGURED",
                    # Never echo the topic, even when it is missing.
                    "detail": (
                        "No ntfy topic saved. Generate one in Settings → "
                        "Alerts, subscribe to it in the ntfy app on your "
                        "phone, then press Test."
                    ),
                    "latency_ms": 0,
                }
            headers = {
                "Title": "TRA Trading test alert",
                "Priority": "4",
                "Tags": "white_check_mark",
            }
            if token:
                headers["Authorization"] = f"Bearer {token}"
            import httpx
            async with httpx.AsyncClient(timeout=10.0) as http:
                resp = await http.post(
                    f"{server.rstrip('/')}/{topic}",
                    content=(
                        "If this reached your phone, the alert channel "
                        "works. Real alerts look like this."
                    ).encode("utf-8"),
                    headers=headers,
                )
            if resp.status_code >= 300:
                return {
                    "ok": False,
                    "status": f"HTTP_{resp.status_code}",
                    "detail": scrub_topic(resp.text[:200], topic),
                    "latency_ms": _elapsed(),
                }
            es = getattr(request.app.state, "engine_state_repo", None)
            if es is not None:
                with contextlib.suppress(Exception):
                    await es.set(
                        "alert_channel_verified",
                        {"channel": "ntfy", "at": datetime.now(UTC).isoformat()},
                    )
            return {
                "ok": True,
                "status": "OK",
                "detail": (
                    "Push sent. It only counts if it actually arrived on "
                    "your phone — check now."
                ),
                "latency_ms": _elapsed(),
            }
    except HTTPException:
        raise
    except Exception as e:
        detail = f"{type(e).__name__}: {str(e)[:200]}"
        if service == "ntfy":
            # P.100 review — a transport error can quote the URL, and the
            # URL contains the topic (the credential itself).
            with contextlib.suppress(Exception):
                from app.modules.notifier.alerts import scrub_topic

                detail = scrub_topic(
                    detail, (secrets.get(DEFAULT_TENANT_ID, "ntfy_topic") or "").strip()
                )
        return {
            "ok": False,
            "status": "ERROR",
            "detail": detail,
            "latency_ms": _elapsed(),
        }

    # unreachable; mypy guard
    return {"ok": False, "status": "UNKNOWN", "detail": "no branch matched", "latency_ms": 0}


@router.delete("/api/settings/credentials/{name}")
async def delete_credential(name: str, request: Request) -> dict[str, Any]:
    """Clear one credential.

    P.91 review B2-06 — this used to call `secrets.store(name, "")` directly
    and skipped EVERY post-change hook the POST path runs (AlertSink
    hot-swap, `alert_channel_verified` / `live_key_verified` reset, lock
    invalidate, CREDENTIAL_CHANGED audit). The UI's per-field "Clear"
    buttons use DELETE, so clearing the Slack webhook left the running sink
    still posting to it and clearing the LIVE key left "verified" stamps
    alive. Delegate to the bulk store with an empty value so both paths
    share ONE side-effect chain."""
    if name not in secrets.CRED_NAMES:
        raise HTTPException(status_code=400, detail=f"unknown credential {name!r}")
    try:
        body = CredentialsBulkIn(items=[CredentialIn(name=name, value="")])  # type: ignore[arg-type]
    except Exception as e:  # pragma: no cover — CRED_NAMES ⊆ Literal (lockstep-tested)
        raise HTTPException(status_code=400, detail=str(e))
    result = await store_credentials(body, request)
    return {
        "ok": True,
        "deleted": name,
        "restart_recommended": bool(result.get("restart_recommended")),
        "note": result.get("note"),
    }


# ─────────────────────────── Baseline subsystem ───────────────────────────


class BaselineSettingsOut(BaseModel):
    enabled: bool
    starting_equity: float
    capital_tiers: list[float]
    drawdown_pause_pct: float


class BaselineSettingsIn(BaseModel):
    enabled: bool | None = None
    starting_equity: float | None = None
    capital_tiers: list[float] | None = None
    drawdown_pause_pct: float | None = None


def _read_baseline_settings_sync(settings, engine_state_cfg: dict[str, Any] | None) -> BaselineSettingsOut:
    cfg = engine_state_cfg or {}
    return BaselineSettingsOut(
        enabled=bool(cfg.get("enabled", settings.baseline_enabled)),
        starting_equity=float(
            cfg.get(
                "starting_equity", settings.baseline_starting_equity_per_strategy
            )
        ),
        capital_tiers=list(
            cfg.get("capital_tiers", settings.baseline_capital_tiers)
        ),
        drawdown_pause_pct=float(
            cfg.get(
                "drawdown_pause_pct", settings.baseline_book_drawdown_pause_pct
            )
        ),
    )


# ─────────────────── P.91 Batch 5 — report email recipients ──────────────────
#
# `settings.email_reports_to` shipped with two hardcoded addresses and had NO
# writer: an operator connecting their own account could not redirect their
# own reports without editing an env var and relaunching. It is now persisted
# in engine_state (`email_reports_to`) and replayed onto `settings` at boot,
# exactly like `mode`.
#
# POST, not PUT — `app/main.py` CORS `allow_methods` is
# ["GET","POST","DELETE","OPTIONS"], so a PUT would be blocked by the
# browser preflight before it ever reached the router.

EMAIL_RECIPIENTS_KEY = "email_reports_to"
_MAX_RECIPIENTS = 10


def parse_email_recipients(raw: str | list[str] | None) -> list[str]:
    """Split + validate a comma-separated recipient list.

    Deliberately permissive on the address grammar (one `@`, a dot in the
    domain, no whitespace) — this is a local desktop app writing to the
    operator's OWN address, not a mailing platform. It rejects the shapes
    that would silently break SMTP delivery, nothing more."""
    if isinstance(raw, list):
        raw = ",".join(str(r) for r in raw)
    out: list[str] = []
    for part in str(raw or "").split(","):
        addr = part.strip()
        if not addr:
            continue
        if any(c.isspace() for c in addr):
            raise ValueError(f"address contains whitespace: {addr!r}")
        if addr.count("@") != 1:
            raise ValueError(f"not an email address: {addr!r}")
        local, _, domain = addr.partition("@")
        if not local or "." not in domain or domain.startswith(".") or domain.endswith("."):
            raise ValueError(f"not an email address: {addr!r}")
        if addr.lower() not in (o.lower() for o in out):
            out.append(addr)
    if len(out) > _MAX_RECIPIENTS:
        raise ValueError(f"at most {_MAX_RECIPIENTS} recipients")
    return out


async def apply_persisted_email_recipients(settings, engine_state_repo) -> list[str]:
    """Boot replay: engine_state -> settings.email_reports_to.

    Best-effort; a bad or missing row leaves the config default in place so
    reports keep going somewhere rather than nowhere."""
    if engine_state_repo is None:
        return parse_email_recipients(getattr(settings, "email_reports_to", ""))
    try:
        raw = await engine_state_repo.get(EMAIL_RECIPIENTS_KEY)
    except Exception as e:  # noqa: BLE001
        log.warning("settings.email_recipients_read_err", err=str(e))
        return parse_email_recipients(getattr(settings, "email_reports_to", ""))
    if raw is None:
        return parse_email_recipients(getattr(settings, "email_reports_to", ""))
    try:
        recips = parse_email_recipients(raw)
    except ValueError as e:
        log.warning("settings.email_recipients_invalid_persisted", err=str(e))
        return parse_email_recipients(getattr(settings, "email_reports_to", ""))
    # An explicitly-emptied list is a real operator choice (stop emailing);
    # it must NOT silently fall back to the shipped defaults.
    with contextlib.suppress(Exception):
        settings.email_reports_to = ",".join(recips)
    return recips


class EmailRecipientsIn(BaseModel):
    recipients: str | list[str] = Field(
        default="",
        description="Comma-separated addresses, or a list. Empty stops report email.",
    )


class EmailRecipientsOut(BaseModel):
    recipients: list[str]
    source: str  # "persisted" | "config_default"
    email_enabled: bool  # SMTP creds present AND at least one recipient
    #: True when this write cleared a previously-verified EMAIL alert
    #: channel (the recipients are also the CRITICAL-alert fallback), so the
    #: operator knows the LIVE-enable alert gate now needs a re-test.
    alert_channel_unverified: bool = False


def _email_enabled(settings, recipients: list[str]) -> bool:
    if not recipients:
        return False
    try:
        from app.modules.notifier.email_sender import load_email_config

        cfg = load_email_config(settings, recipients_override=recipients)
        return bool(cfg.enabled)
    except Exception:  # noqa: BLE001
        return False


@router.get("/api/settings/email-recipients", response_model=EmailRecipientsOut)
async def get_email_recipients(request: Request) -> EmailRecipientsOut:
    settings = request.app.state.settings
    repo = getattr(request.app.state, "engine_state_repo", None)
    stored = None
    if repo is not None:
        with contextlib.suppress(Exception):
            stored = await repo.get(EMAIL_RECIPIENTS_KEY)
    if stored is not None:
        try:
            recips = parse_email_recipients(stored)
            return EmailRecipientsOut(
                recipients=recips,
                source="persisted",
                email_enabled=_email_enabled(settings, recips),
            )
        except ValueError:
            pass
    recips = parse_email_recipients(getattr(settings, "email_reports_to", ""))
    return EmailRecipientsOut(
        recipients=recips,
        source="config_default",
        email_enabled=_email_enabled(settings, recips),
    )


@router.post("/api/settings/email-recipients", response_model=EmailRecipientsOut)
async def set_email_recipients(
    body: EmailRecipientsIn, request: Request,
) -> EmailRecipientsOut:
    settings = request.app.state.settings
    repo = getattr(request.app.state, "engine_state_repo", None)
    if repo is None:
        raise HTTPException(status_code=503, detail="engine_state unavailable")
    try:
        recips = parse_email_recipients(body.recipients)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e

    await repo.set(EMAIL_RECIPIENTS_KEY, ",".join(recips))
    # Apply immediately so the next report write (and the alert sink's
    # fallback) uses the new list without a relaunch.
    with contextlib.suppress(Exception):
        settings.email_reports_to = ",".join(recips)

    # P.91 Batch 5 review — these addresses are ALSO the AlertSink's fallback
    # destination for CRITICAL alerts whenever `email_alerts_to` is unset, so
    # changing them changes where a real-money alert lands. A verification
    # that exercised the OLD address must not keep satisfying the LIVE-enable
    # alert gate. Clear the stamp exactly as the credential path does — the
    # operator re-tests, which takes one click and is the whole point of the
    # gate. Only when the verified channel is EMAIL: a verified Slack webhook
    # is unaffected by a recipient change.
    invalidated = False
    try:
        stamp = await repo.get("alert_channel_verified")
        if isinstance(stamp, dict) and str(
            stamp.get("channel") or ""
        ).lower() == "email":
            await repo.set("alert_channel_verified", None)
            invalidated = True
            log.info(
                "settings.alert_channel_unverified_after_recipient_change",
                note="email recipients changed — re-test to satisfy the LIVE gate",
            )
    except Exception as e:  # noqa: BLE001
        log.warning("settings.alert_stamp_clear_failed", err=str(e))
    with contextlib.suppress(Exception):
        from app.modules.executor.live_readiness import invalidate_cache

        invalidate_cache()

    audit = getattr(request.app.state, "audit_logger", None)
    if audit is not None:
        with contextlib.suppress(Exception):
            await audit.record(
                action="REPORT_EMAIL_RECIPIENTS_CHANGED",
                user="operator",
                payload={
                    "count": len(recips),
                    "recipients": recips,
                    "alert_channel_unverified": invalidated,
                },
            )
    log.info("settings.email_recipients_set", count=len(recips))
    return EmailRecipientsOut(
        recipients=recips,
        source="persisted",
        email_enabled=_email_enabled(settings, recips),
        alert_channel_unverified=invalidated,
    )


@router.get("/api/settings/baseline", response_model=BaselineSettingsOut)
async def get_baseline_settings(request: Request) -> BaselineSettingsOut:
    settings = request.app.state.settings
    state_repo = getattr(request.app.state, "engine_state_repo", None)
    cfg: dict[str, Any] | None = None
    if state_repo is not None:
        cfg = await state_repo.get("baseline_config")
    return _read_baseline_settings_sync(settings, cfg)


@router.post("/api/settings/baseline", response_model=BaselineSettingsOut)
async def update_baseline_settings(
    body: BaselineSettingsIn, request: Request,
) -> BaselineSettingsOut:
    state_repo = getattr(request.app.state, "engine_state_repo", None)
    settings = request.app.state.settings
    if state_repo is None:
        raise HTTPException(status_code=503, detail="engine_state unavailable")

    cfg: dict[str, Any] = (await state_repo.get("baseline_config")) or {}
    if body.enabled is not None:
        cfg["enabled"] = bool(body.enabled)
    if body.starting_equity is not None:
        if body.starting_equity <= 0:
            raise HTTPException(
                status_code=400, detail="starting_equity must be > 0",
            )
        cfg["starting_equity"] = float(body.starting_equity)
    if body.capital_tiers is not None:
        tiers = [float(t) for t in body.capital_tiers]
        if not tiers:
            raise HTTPException(status_code=400, detail="capital_tiers empty")
        if any(t <= 0 for t in tiers):
            raise HTTPException(status_code=400, detail="capital tier <= 0")
        if len(tiers) > 6:
            raise HTTPException(status_code=400, detail="at most 6 tiers")
        cfg["capital_tiers"] = sorted(tiers)
    if body.drawdown_pause_pct is not None:
        if not 0.0 < body.drawdown_pause_pct <= 1.0:
            raise HTTPException(
                status_code=400,
                detail="drawdown_pause_pct must be in (0, 1]",
            )
        cfg["drawdown_pause_pct"] = float(body.drawdown_pause_pct)
    await state_repo.set("baseline_config", cfg)
    return _read_baseline_settings_sync(settings, cfg)


# ────────────────────── Risk flags (P.98 C) ──────────────────────


class RiskFlagsOut(BaseModel):
    """The operator-settable risk postures, as they are IN FORCE right now."""

    honor_registered_holds_multi_day: bool
    hold_cap_multi_day_days: int
    hold_cap_default_days: int
    # True when the value came from the operator's persisted choice rather
    # than the shipped default — so the UI never implies a decision that was
    # never made.
    operator_set: bool


class RiskFlagsIn(BaseModel):
    honor_registered_holds_multi_day: bool | None = None


def _risk_flags_out(settings: Any, stored: dict[str, Any] | None) -> RiskFlagsOut:
    from app.modules.risk.config import (
        MAX_HOLD_CAP_MULTI_DAY_SECONDS,
        MAX_HOLD_CAP_SECONDS,
    )

    stored = stored if isinstance(stored, dict) else {}
    key = "honor_registered_holds_multi_day"
    operator_set = key in stored
    honor = (
        bool(stored[key])
        if operator_set
        else bool(getattr(settings, key, True))
    )
    return RiskFlagsOut(
        honor_registered_holds_multi_day=honor,
        hold_cap_multi_day_days=int(
            (MAX_HOLD_CAP_MULTI_DAY_SECONDS if honor else MAX_HOLD_CAP_SECONDS)
            // 86_400
        ),
        hold_cap_default_days=int(MAX_HOLD_CAP_SECONDS // 86_400),
        operator_set=operator_set,
    )


def apply_risk_flags(state: Any, flags: dict[str, Any] | None) -> None:
    """P.98 C — push the operator's persisted risk postures onto the LIVE
    objects, so a change takes effect without a restart and a restart
    reproduces the change.

    Only NEW positions are affected: a hold already applied to an open row
    was written at submit time and is never rewritten. Both engines are set
    together — if the primary and the validation book capped holds
    differently the two books would diverge again (the divergence P.97
    closed). Best-effort and never raises: an unwired object simply keeps
    its constructed value.
    """
    if not isinstance(flags, dict):
        return
    key = "honor_registered_holds_multi_day"
    if key not in flags:
        return
    honor = bool(flags[key])
    # Settings FIRST: `registry.build_orchestrator` reads this field when
    # it constructs `sizing_flags`, and `/api/health/summary` reports it as
    # the posture in force. Leaving it stale would silently revert the
    # operator's choice on the next soft_restart (mode switch / credential
    # rebuild) and would show the wrong state in the meantime.
    from app.modules.risk.config import risk_flags_onto_settings

    risk_flags_onto_settings(getattr(state, "settings", None), {key: honor})
    orch = getattr(state, "orchestrator", None)
    sizing_flags = getattr(orch, "sizing_flags", None)
    if isinstance(sizing_flags, dict):
        sizing_flags[key] = honor
    runner = getattr(state, "baseline_runner", None)
    if runner is not None and hasattr(runner, key):
        setattr(runner, key, honor)
    broker = getattr(state, "baseline_broker", None)
    # P.98 review2 [K1] — this governs LEGACY export rows only (written before
    # orders recorded their own ceiling). An order that recorded the ceiling
    # it was placed under restores against that, so flipping the toggle never
    # re-cuts a position that is already open.
    if broker is not None and hasattr(broker, "restore_hold_cap_seconds"):
        try:
            from app.modules.risk.config import MAX_HOLD_CAP_MULTI_DAY_SECONDS

            broker.restore_hold_cap_seconds = (
                int(MAX_HOLD_CAP_MULTI_DAY_SECONDS) if honor else None
            )
        except Exception:  # noqa: BLE001
            pass


@router.get("/api/settings/risk-flags", response_model=RiskFlagsOut)
async def get_risk_flags(request: Request) -> RiskFlagsOut:
    state_repo = getattr(request.app.state, "engine_state_repo", None)
    stored: dict[str, Any] | None = None
    if state_repo is not None:
        with contextlib.suppress(Exception):
            stored = await state_repo.get("risk_flags")
    return _risk_flags_out(request.app.state.settings, stored)


@router.post("/api/settings/risk-flags", response_model=RiskFlagsOut)
async def update_risk_flags(
    body: RiskFlagsIn, request: Request,
) -> RiskFlagsOut:
    state = request.app.state
    state_repo = getattr(state, "engine_state_repo", None)
    if state_repo is None:
        raise HTTPException(status_code=503, detail="engine_state unavailable")
    stored: dict[str, Any] = (await state_repo.get("risk_flags")) or {}
    if body.honor_registered_holds_multi_day is not None:
        stored["honor_registered_holds_multi_day"] = bool(
            body.honor_registered_holds_multi_day
        )
    await state_repo.set("risk_flags", stored)
    apply_risk_flags(state, stored)
    audit = getattr(state, "audit_logger", None)
    if audit is not None:
        with contextlib.suppress(Exception):
            await audit.record(
                action="RISK_FLAGS_CHANGED",
                user="operator",
                payload=dict(stored),
            )
    return _risk_flags_out(state.settings, stored)


# ─────────────────────────── Onboarding ───────────────────────────


class OnboardingStatus(BaseModel):
    first_run: bool
    keychain_ok: bool
    keychain_backend: str
    have_alpaca_keys: bool
    have_anthropic_key: bool
    quiz_completed: bool
    user_data_dir: str
    # P.91 — LIVE-slot presence + the one-time boot migration note.
    have_alpaca_live_keys: bool = False
    credential_migration_note: str | None = None


@router.get("/api/onboarding/status", response_model=OnboardingStatus)
async def onboarding_status(request: Request) -> OnboardingStatus:
    keychain_ok, backend = secrets.keychain_available()
    return OnboardingStatus(
        first_run=paths.is_first_run(),
        keychain_ok=keychain_ok,
        keychain_backend=backend,
        have_alpaca_keys=bool(
            secrets.get(DEFAULT_TENANT_ID, "alpaca_key")
            and secrets.get(DEFAULT_TENANT_ID, "alpaca_secret")
        ),
        have_alpaca_live_keys=bool(
            secrets.get(DEFAULT_TENANT_ID, "alpaca_live_key")
            and secrets.get(DEFAULT_TENANT_ID, "alpaca_live_secret")
        ),
        have_anthropic_key=bool(secrets.get(DEFAULT_TENANT_ID, "anthropic_key")),
        quiz_completed=paths.quiz_completed_path().exists(),
        user_data_dir=str(paths.user_data_dir()),
        credential_migration_note=getattr(
            request.app.state, "credential_migration_note", None
        ),
    )


@router.post("/api/onboarding/complete")
async def onboarding_complete() -> dict[str, Any]:
    paths.mark_onboarded()
    return {"ok": True, "first_run": paths.is_first_run()}


# ─────────────────────────── Soft restart (broker rewire) ───────────────────────────


@dataclass(slots=True, frozen=True)
class TradingCredentials:
    """P.91 — the resolved trading credential for a mode.

    `paper` is the VENUE the client must be built with (True → paper-api,
    False → the real-money host) and is a pure function of `slot`. `slot`
    is "paper" | "live" | None; `origin` is "user" | "builtin" | None.
    """
    key: str
    secret: str
    origin: str | None
    paper: bool
    slot: str | None

    @property
    def present(self) -> bool:
        return bool(self.key and self.secret)

    @property
    def venue(self) -> str | None:
        if not self.present:
            return None
        return "paper" if self.paper else "live"


def resolve_trading_credentials(settings, mode: str) -> TradingCredentials:
    """P.91 — resolve TRADING credentials for PAPER/LIVE with the venue
    derived from MODE (never from a free-standing flag).

    PAPER: the user's PAPER-slot key (`alpaca_key`/`alpaca_secret`) wins;
           otherwise the built-in bundled paper key. Either way paper=True.
    LIVE:  the user's LIVE-slot key (`alpaca_live_key`/`alpaca_live_secret`)
           ONLY, paper=False. The built-in key is paper-only and the paper
           slot is never consulted for LIVE — Alpaca issues distinct keypairs
           per venue, so a paper key could not authenticate on the live host
           anyway; refusing here keeps the failure loud and early.
    Anything else (DEMO / unknown) → empty (DEMO uses DemoBroker; its
    data-feed client is a separate data_only channel).
    """
    from app.lifespan import _effective_credentials  # type: ignore[attr-defined]

    creds = _effective_credentials(settings)
    m = (mode or "").upper()
    if m == "LIVE":
        k = creds.get("alpaca_live_key", "")
        s = creds.get("alpaca_live_secret", "")
        if k and s:
            return TradingCredentials(k, s, "user", False, "live")
        return TradingCredentials("", "", None, False, None)
    if m == "PAPER":
        k = creds.get("alpaca_key", "")
        s = creds.get("alpaca_secret", "")
        if k and s:
            return TradingCredentials(k, s, "user", True, "paper")
        try:
            from app.defaults import builtin_data_credentials

            bk, bs = builtin_data_credentials()
            if bk and bs:
                return TradingCredentials(bk, bs, "builtin", True, "paper")
        except Exception:
            pass
        return TradingCredentials("", "", None, True, None)
    return TradingCredentials("", "", None, True, None)


def trading_credentials_for_mode(
    settings, mode: str
) -> tuple[str, str, str | None]:
    """P.53 API kept as a thin shim over `resolve_trading_credentials`
    (P.91). Returns (key, secret, origin) — callers that need the venue
    must use the resolver directly."""
    tc = resolve_trading_credentials(settings, mode)
    if tc.present:
        return tc.key, tc.secret, tc.origin
    return "", "", None


def _rewire_drawdown_throttle(state, orchestrator, kill_switch) -> None:
    """P.60.A fix-up — re-point the long-lived DrawdownThrottle after a
    runtime mode switch (soft_restart).

    The throttle is built ONCE at boot and its periodic loop captures that
    instance, but soft_restart never re-pointed it (it rebuilt the
    DailyLossBreaker — P.49.A — but not the throttle). After P.60.A made the
    PAPER ladder (20/35/50) DIFFERENT from LIVE (5/8/10), a PAPER->LIVE
    switch left the throttle on the loose PAPER levels guarding REAL capital
    (~4x under-protection), and on stale orchestrator/kill_switch refs that
    pointed at torn-down instances. This re-applies the boot wiring
    (lifespan.py:1006-1017) with the current mode's levels. Best-effort:
    never aborts the mode switch."""
    throttle = getattr(state, "drawdown_throttle", None)
    if throttle is None:
        return
    try:
        from app.modules.risk.drawdown_throttle import (
            DEFAULT_LEVELS,
            DEMO_LEVELS,
            PAPER_LEVELS,
        )

        m = (getattr(state.settings, "mode", None) or "PAPER").upper()
        throttle.mode = m
        throttle.levels = (
            DEMO_LEVELS if m == "DEMO"
            else PAPER_LEVELS if m == "PAPER"
            else DEFAULT_LEVELS
        )
        # P.79 R4 — re-apply the mode-aware starting_equity anchor. Boot sets it
        # (lifespan.py:313-320) but the old rewire left it at the boot-mode value,
        # so a DEMO->PAPER switch kept the $50k DEMO anchor guarding a $100k paper
        # account — a wrong legacy-path min-peak threshold + a phantom POSITIVE
        # absolute_loss_dollars in the hash-chained audit. Mirror the boot logic.
        s = getattr(state, "settings", None)
        throttle.starting_equity = float(
            (
                getattr(s, "demo_starting_equity", 50_000.0)
                if m == "DEMO"
                else getattr(s, "account_equity_baseline_default", 100_000.0)
            )
            or 100_000.0
        )
        throttle.orchestrator = orchestrator
        throttle.kill_switch = kill_switch

        # P.60 readiness fix — the throttle de-risks by reducing a strategy's
        # orchestrator-slot sleeve_pct (the SAME field it reads current sleeves
        # from). The old wiring targeted a non-existent SleeveAllocator.set_sleeve
        # behind a hasattr guard that always failed → de-risking silently no-op'd.
        # Read the orchestrator fresh each call so it survives a later restart.
        # P.97 post-ship audit — the clamp-to-operator-lock (P.97 review
        # [25]) lived only in the BOOT closure; this rebuilt closure dropped
        # it, so a throttle RECOVERY after any soft_restart overwrote the
        # operator's sleeve lock. One shared helper for both call sites.
        from app.modules.risk.sleeve_write import make_throttle_sleeve_setter

        throttle.sleeve_setter = make_throttle_sleeve_setter(lambda: state)
    except Exception:
        log.exception("soft_restart.throttle_rewire_err")


def _rewire_per_strategy_throttle(state, orchestrator) -> None:
    """P.68.A1 — re-point the long-lived PerStrategyThrottle after a runtime
    mode switch (soft_restart).

    The throttle (`app.state.per_strategy_throttle`, evaluated by the
    conviction loop — P.63.D) is built ONCE at boot. soft_restart rebuilds the
    orchestrator + its strategy instances but never re-pointed the throttle, so
    it carried (a) a stale `_throttled` set — a strategy marked throttled
    pre-restart stayed "already throttled", so its NEW instance
    (`micro_throttle_mult=1.0`) was never re-de-risked even while in drawdown —
    and (b) its boot-mode thresholds (a DEMO->PAPER switch kept the looser DEMO
    0.20/0.13 ladder). Reset the lever on every current slot, clear the set,
    and re-point mode + thresholds. Best-effort; never aborts the switch.
    Fail-safe-open by one eval cycle (per_strategy_throttle.py:17-21)."""
    pst = getattr(state, "per_strategy_throttle", None)
    if pst is None:
        return
    try:
        from app.modules.risk.per_strategy_throttle import _mode_thresholds

        m = (getattr(state.settings, "mode", None) or "PAPER").upper()
        pst.mode = m
        pst.throttle_at, pst.restore_below = _mode_thresholds(m)
        # New strategy instances default to 1.0; reset any that survived a
        # rebuild so a cleared set can't strand a lever at the reduced mult.
        if orchestrator is not None:
            for slot in orchestrator.slots.values():
                strat = getattr(slot, "strategy", None)
                if strat is not None:
                    strat.micro_throttle_mult = 1.0
        pst._throttled.clear()
    except Exception:
        log.exception("soft_restart.per_strategy_throttle_rewire_err")


def _design_sleeve_of(strategy: object) -> float:
    """CLASS-default (design) sleeve; the instance attr may already be cut."""
    try:
        return float(getattr(type(strategy), "sleeve_pct", 0.0) or 0.0)
    except (TypeError, ValueError):
        return 0.0


async def _rewire_sleeve_locks(state, sleeve, orchestrator) -> None:
    """P.97 B2 — carry the operator's sleeve pins (and the weekly
    reallocation's cuts) across a soft_restart / a process boot.

    The rebuilt SleeveAllocator starts with an empty `_operator_locks` and
    the rebuilt strategy instances start at their class-default sleeves,
    so a mode switch silently dropped every operator pin (the P.61/P.68
    soft-restart-drops-long-lived-objects class). Re-apply the locks onto
    the fresh allocator AND write them through to the new slots exactly
    like the P.97 B1 lock endpoint (clamped to the design sleeve — the
    sizer's relative-to-base multiplier is capped at 1.0, so a lock can
    only cut).

    P.97 post-ship audit:
      * the pins come from the in-memory capture (`state._prior_sleeve_locks`)
        when present, else from the AUTHORITATIVE persisted store
        (`engine_state.sleeve_operator_locks`). A dashboard-only boot had
        no allocator to capture from, so the old code dropped the pins on
        the runtime mode switch — and the next `/sleeve/lock` persist then
        overwrote the store with the empty set. Now the persisted pins win;
      * the weekly reallocation's applied cuts (`engine_state.
        sleeve_realloc_applied`) are re-applied too — they were memory-only,
        so a relaunch reset every cut to design and the loop watermark
        deferred re-application by up to 7 days. Clamped to design and
        never above a lock (a lock wins).
    Best-effort; never aborts the switch.
    """
    try:
        prior = dict(getattr(state, "_prior_sleeve_locks", None) or {})
        repo = getattr(state, "engine_state_repo", None)
        unusable_locks: dict[str, str] = {}
        if not prior and repo is not None:
            try:
                from app.api.strategies import SLEEVE_LOCKS_KEY

                saved = await repo.get(SLEEVE_LOCKS_KEY)
                if isinstance(saved, dict):
                    from app.api.strategies import _usable_sleeve_value

                    prior = {}
                    for k, v in saved.items():
                        # P.101 review 11 — a saved lock that is not a
                        # usable number (NaN, negative, a bool, text) holds
                        # the strategy at 0 until the operator locks or
                        # unlocks it again. Skipping it (review 10) ran a
                        # strategy that a negative lock had held at 0 at its
                        # full design sleeve, and the next save of the locks
                        # dropped the pin. Before review 10 a NaN lock
                        # already ran the strategy at design and blocked the
                        # weekly reallocator's saved cut for it.
                        f = _usable_sleeve_value(v)
                        # P.101 review 12 — above 1.0 is not a lock the
                        # allocator can hold (it refused it, silently, and
                        # the entry still blocked the reallocator's cut).
                        if f is None or f > 1.0:
                            unusable_locks[str(k)] = repr(v)[:40]
                            f = 0.0
                        prior[str(k)] = f
            except Exception:
                log.warning(
                    "soft_restart.sleeve_locks_persisted_read_err",
                    exc_info=True,
                )
        for _sid, _raw in unusable_locks.items():
            log.error(
                "soft_restart.sleeve_lock_unusable",
                strategy_id=_sid,
                raw=_raw,
                applied_pct=0.0,
            )
            _al = getattr(state, "audit_logger", None)
            if _al is not None:
                with contextlib.suppress(Exception):
                    await _al.record(
                        action="SLEEVE_LOCK_UNUSABLE_ON_REWIRE",
                        user="system",
                        payload={
                            "strategy_id": _sid,
                            "raw": _raw,
                            "applied_pct": 0.0,
                            "note": (
                                "the saved lock is not a usable number, so the "
                                "strategy is held at 0 until its sleeve is set "
                                "again (the Strategy Lab slider saves a new "
                                "lock); an unlock through the API can also end "
                                "the hold, depending on the saved pre-lock sleeve"
                            ),
                        },
                    )
        # P.101 review 12 — save the 0 pins, so the next relaunch reads a
        # usable lock instead of repeating the error (the audit row keeps
        # the raw value).
        if unusable_locks and repo is not None:
            try:
                from app.api.strategies import SLEEVE_LOCKS_KEY as _SLK

                await repo.set(_SLK, {str(k): float(v) for k, v in prior.items()})
            except Exception:
                log.warning(
                    "soft_restart.sleeve_lock_unusable_save_err", exc_info=True
                )
        if sleeve is not None:
            for sid, pct in prior.items():
                with contextlib.suppress(Exception):
                    sleeve.lock(sid, pct)
                slot = (
                    orchestrator.slots.get(sid)
                    if orchestrator is not None
                    else None
                )
                strat = getattr(slot, "strategy", None) if slot is not None else None
                if strat is None:
                    continue
                base = _design_sleeve_of(strat)
                if base <= 0.0:
                    continue
                strat.sleeve_pct = min(base, float(pct))
        if repo is not None and orchestrator is not None:
            try:
                applied = await repo.get("sleeve_realloc_applied")
                targets = (
                    applied.get("targets") if isinstance(applied, dict) else None
                )
                n_re = 0
                unusable_targets: dict[str, str] = {}
                if isinstance(targets, dict):
                    for sid, pct in targets.items():
                        if sid in prior:
                            continue  # an operator lock wins
                        slot = orchestrator.slots.get(sid)
                        strat = (
                            getattr(slot, "strategy", None)
                            if slot is not None
                            else None
                        )
                        if strat is None:
                            continue
                        base = _design_sleeve_of(strat)
                        if base <= 0.0:
                            continue
                        from app.api.strategies import _usable_sleeve_value

                        # P.101 review 11 — a saved cut that is not a
                        # usable number holds the strategy at 0 until the
                        # weekly reallocation rewrites it (that pass reads
                        # the same value as its own 0 cut). Skipping it
                        # (review 10) ran the strategy at its design sleeve.
                        tgt = _usable_sleeve_value(pct)
                        if tgt is None:
                            log.error(
                                "sleeve_realloc.unusable_target_on_rewire",
                                strategy_id=str(sid),
                                raw=repr(pct)[:40],
                                applied_pct=0.0,
                            )
                            unusable_targets[str(sid)] = repr(pct)[:40]
                            tgt = 0.0
                        cur = float(getattr(strat, "sleeve_pct", base) or 0.0)
                        strat.sleeve_pct = min(base, cur, tgt)
                        n_re += 1
                if n_re:
                    log.info("sleeve_realloc.reapplied_on_rewire", n=n_re)
                # P.101 review 12 — save the 0 in place of each unusable
                # cut (the weekly pass then reads it as its own) and audit it
                # once; it repeated at every relaunch before.
                if unusable_targets and isinstance(targets, dict):
                    for _sid in unusable_targets:
                        targets[_sid] = 0.0
                    try:
                        await repo.set("sleeve_realloc_applied", applied)
                    except Exception:
                        log.warning(
                            "sleeve_realloc.unusable_target_save_err",
                            exc_info=True,
                        )
                    _al = getattr(state, "audit_logger", None)
                    if _al is not None:
                        for _sid, _raw in unusable_targets.items():
                            with contextlib.suppress(Exception):
                                await _al.record(
                                    action="SLEEVE_REALLOC_TARGET_UNUSABLE_ON_REWIRE",
                                    user="system",
                                    payload={
                                        "strategy_id": _sid,
                                        "raw": _raw,
                                        "applied_pct": 0.0,
                                        "note": (
                                            "the weekly reallocator's saved cut is "
                                            "not a usable number, so the strategy is "
                                            "held at 0 until a weekly reallocation "
                                            "that sizes it re-derives the cut (one "
                                            "the reallocator stops sizing returns "
                                            "to its design sleeve at the next "
                                            "relaunch, unless LIVE's long-only "
                                            "posture excluded it, which keeps the 0); "
                                            "a drawdown-throttle recovery can also "
                                            "change it"
                                        ),
                                    },
                                )
            except Exception:
                log.warning(
                    "soft_restart.sleeve_realloc_reapply_err", exc_info=True
                )
            # The lifecycle's correlation cuts were memory-only too: a
            # relaunch or mode switch put a cut strategy back at its design
            # sleeve while `correlation_cuts_applied` still listed it (and
            # the weekly run skipped it). Re-apply the cut level; like the
            # runtime cut, it applies under an operator lock, and min()
            # keeps it from compounding on repeated rewires.
            try:
                from app.modules.strategies.correlation_cuts import read_cut_caps

                # The level the cut actually set (it may sit on a lock or a
                # reallocation cut), scaled if this build changed the design
                # sleeve; design * 0.5 for a cut recorded without a level.
                caps = await read_cut_caps(repo, orchestrator.slots)
                n_cut = 0
                for sid, cap in (caps or {}).items():
                    slot = orchestrator.slots.get(str(sid))
                    strat = (
                        getattr(slot, "strategy", None)
                        if slot is not None
                        else None
                    )
                    if strat is None:
                        continue
                    base = _design_sleeve_of(strat)
                    if base <= 0.0:
                        continue
                    cur = float(getattr(strat, "sleeve_pct", base) or 0.0)
                    strat.sleeve_pct = min(cur, cap)
                    n_cut += 1
                if n_cut:
                    log.info("lifecycle.correlation_cuts_reapplied_on_rewire", n=n_cut)
            except Exception:
                log.warning(
                    "soft_restart.correlation_cut_reapply_err", exc_info=True
                )
    except Exception:
        log.exception("soft_restart.sleeve_locks_rewire_err")
    # P.101 review 15 — an active drawdown tier is re-applied last, after
    # the locks and cuts (it only ever cuts), and before the first tick:
    # a rebuilt strategy started at its design sleeve while the tier read
    # 'active', and the throttle's STAY runs never write.
    try:
        from app.modules.risk.drawdown_throttle import reapply_active_tier

        _mode = getattr(getattr(state, "settings", None), "mode", None)
        if _mode:
            await reapply_active_tier(
                getattr(state, "engine_state_repo", None),
                orchestrator,
                mode=str(_mode).upper(),
                audit_logger=getattr(state, "audit_logger", None),
            )
        else:
            log.warning("soft_restart.throttle_reapply_skipped", reason="mode unknown")
    except Exception:
        log.exception("soft_restart.throttle_reapply_err")


async def _ensure_live_ramp(state):
    """P.91 review C11 — guarantee `state.live_ramp` exists across a
    soft_restart. Lifespan §5.8 builds it before the broker block, so it is
    normally already present; this covers a boot that predates §5.8 or a
    test harness that constructed app.state by hand. Restores from
    `engine_state["live_ramp_state"]` + applies `settings.live_ramp_week_caps`
    exactly like boot. Returns the (existing or new) allocator; never
    raises."""
    ramp = getattr(state, "live_ramp", None)
    if ramp is not None:
        return ramp
    try:
        from app.modules.strategies.live_ramp import LiveRampAllocator

        raw = None
        es = getattr(state, "engine_state_repo", None)
        if es is not None:
            with contextlib.suppress(Exception):
                raw = await es.get("live_ramp_state")
        ramp = LiveRampAllocator.restore(raw)
        with contextlib.suppress(Exception):
            caps = list(
                getattr(getattr(state, "settings", None), "live_ramp_week_caps", None)
                or ramp.week_caps
            )
            if caps:
                ramp.week_caps = tuple(float(x) for x in caps)
        state.live_ramp = ramp
        log.info("soft_restart.live_ramp_built", strategies=len(ramp.states))
        return ramp
    except Exception:
        log.exception("soft_restart.live_ramp_build_err")
        return None


async def _live_promotion_inputs(state, settings):
    """P.91 Batch 4 — REAL PromotionGate inputs for a LIVE (re)registration
    (mirrors lifespan). None outside LIVE or on any failure — the registry
    then falls back to nulls, whose LIVE verdict is a refusal (fail
    CLOSED); the strategy stays DISABLED either way under "connect only"."""
    if (getattr(settings, "mode", None) or "").upper() != "LIVE":
        return None
    try:
        from app.modules.strategies.promotion_inputs import (
            build_all_promotion_inputs,
        )
        from app.modules.strategies.registry import _build_suite
        from app.paths import user_data_dir as _udd

        return await build_all_promotion_inputs(
            getattr(state, "db", None),
            strategy_ids=[s.id for s in _build_suite(settings)],
            mode="LIVE",
            backtest_results_dir=_udd() / "backtest",
            risk_breaches_repo=getattr(state, "risk_breaches_repo", None),
        )
    except Exception:
        log.exception("soft_restart.live_promotion_inputs_err")
        return None


async def _replay_strategy_overrides(state, settings, orchestrator) -> None:
    """P.91 Batch 4 — replay the persisted enable/disable overrides onto a
    REBUILT orchestrator (parity with lifespan boot). MODE-SPLIT: LIVE reads
    ONLY `strategy_enabled_overrides_live` and re-runs the paper-consistency
    gate with real inputs (`live_enable.replay_live_overrides`); DEMO/PAPER
    replay the flat key. Both honour the review-C6 sticky structural
    disable (`orchestrator.enable` returns False → logged, never silently
    "restored"). Best-effort; never aborts the restart."""
    try:
        mode = (getattr(settings, "mode", None) or "").upper()
        if mode == "LIVE":
            from app.modules.strategies.live_enable import (
                make_live_disable_sink,
                replay_live_overrides,
            )

            # P.91 Batch 4 review R1 — soft_restart rebuilds the
            # orchestrator, so the LIVE safety-disable persistence sink must
            # be re-attached (same class of gotcha as the drawdown throttle
            # / conviction gate re-wiring).
            orchestrator.on_disable = make_live_disable_sink(state)
            outcomes = await replay_live_overrides(state, orchestrator=orchestrator)
            if outcomes:
                log.info("soft_restart.live_override_replay", outcomes=outcomes)
            return
        es = getattr(state, "engine_state_repo", None)
        if es is None:
            return
        ov = await es.get("strategy_enabled_overrides")
        if not isinstance(ov, dict):
            return
        for _sid, _en in ov.items():
            sid = str(_sid)
            slot = orchestrator.slots.get(sid)
            if slot is None or bool(slot.enabled) == bool(_en):
                continue
            if _en:
                if not orchestrator.enable(sid):
                    log.warning(
                        "soft_restart.strategy_override_enable_refused",
                        strategy_id=sid,
                        reason=orchestrator.disabled_reason_for(sid),
                    )
                    continue
            else:
                orchestrator.disable(sid, reason="restored_operator_override")
            log.info(
                "soft_restart.strategy_override_restored",
                strategy_id=sid,
                enabled=bool(_en),
            )
    except Exception:
        log.exception("soft_restart.strategy_override_replay_err")


def _rewire_lifecycle_manager(state, orchestrator) -> None:
    """P.79 R8 — re-point the long-lived LifecycleManager after a soft_restart.

    The LifecycleManager (`app.state.lifecycle_manager`, run by the weekly
    `_lifecycle_loop`) is built ONCE at boot (lifespan.py:2076) with the boot
    orchestrator AND a boot-closure sleeve_setter that captures it. soft_restart
    rebuilds the orchestrator + its strategy instances but never re-pointed the
    manager, so its Tier-3 auto-disable / correlation sleeve-cuts / DECAY_FLAG
    halving acted on the DEAD orchestrator's slots (a no-op that still wrote a
    false STRATEGY_AUTO_DISABLED / sleeve-cut audit row). Re-point .orchestrator
    and rebuild .sleeve_setter as a state-reading closure so it also survives a
    LATER restart. Best-effort; never aborts the switch."""
    lm = getattr(state, "lifecycle_manager", None)
    if orchestrator is None:
        return
    if lm is None:
        # P.91 Batch 7 review — lifespan builds the manager only when an
        # orchestrator exists at BOOT. A LIVE boot with no live key lands
        # dashboard-only (no broker -> no orchestrator), an EXPECTED day-1
        # state in the connect-only flow; the operator then saves their key,
        # soft_restart builds a real LIVE engine — and re-POINTING a None
        # left the Tier-3 auto-disable / correlation sleeve-cuts / decay
        # halving absent for the rest of the process. Build it here.
        try:
            from app.modules.strategies.lifecycle_manager import LifecycleManager

            lm = LifecycleManager(
                orchestrator=orchestrator,
                trades_repo=getattr(state, "trades_repo", None),
                track_record_repo=getattr(state, "track_record_repo", None),
                engine_state_repo=getattr(state, "engine_state_repo", None),
                audit_logger=getattr(state, "audit_logger", None),
                sleeve_setter=None,  # replaced by the closure below
            )
            state.lifecycle_manager = lm
            log.info("soft_restart.lifecycle_manager_constructed")
        except Exception:
            log.exception("soft_restart.lifecycle_manager_build_err")
            return
    try:
        lm.orchestrator = orchestrator

        async def _setter(sid: str, new_sleeve: float) -> None:
            orch = getattr(state, "orchestrator", None)
            if orch is None:
                return
            slot = orch.slots.get(sid)
            if slot is not None:
                # p41.9.4 — sleeve lives on slot.strategy (StrategySlot has none).
                slot.strategy.sleeve_pct = float(new_sleeve)

        lm.sleeve_setter = _setter
    except Exception:
        log.exception("soft_restart.lifecycle_manager_rewire_err")



def _ensure_emit_watchdog(state) -> None:
    """P.91 Batch 7 review — build the emit-storm watchdog when boot could not.

    Same gap as the LifecycleManager above: lifespan constructs the watchdog
    inside the broker branch, so a dashboard-only boot (LIVE mode with no
    live key yet — the documented day-1 connect-only state) leaves
    `state.emit_watchdog` unset, and both soft_restart branches then pass
    `None` into the rebuilt orchestrator. The emit-rate containment that
    stops a runaway strategy from machine-gunning real orders would simply
    not exist for the rest of the process. Best-effort; never aborts the
    switch."""
    if getattr(state, "emit_watchdog", None) is not None:
        return
    try:
        import os
        from contextlib import suppress as _suppress

        from app.modules.strategies.emit_watchdog import EmitWatchdog

        holder: dict = {"orchestrator": getattr(state, "orchestrator", None)}

        def _disable(strategy_id: str, reason: str) -> None:
            orch = holder.get("orchestrator")
            if orch is not None:
                with _suppress(Exception):
                    orch.disable(strategy_id, reason=reason)

        async def _wd_audit(action: str, user: str, payload: dict) -> None:
            al = getattr(state, "audit_logger", None)
            if al is not None:
                with _suppress(Exception):
                    await al.record(action=action, user=user, payload=payload)

        state.emit_watchdog = EmitWatchdog(
            window_seconds=float(os.environ.get("TRA_EMIT_WATCHDOG_WINDOW_S", "60")),
            default_cap=int(os.environ.get("TRA_EMIT_WATCHDOG_CAP", "100")),
            cool_off_seconds=float(
                os.environ.get("TRA_EMIT_WATCHDOG_COOL_OFF_S", str(24 * 3600))
            ),
            disable_callback=_disable,
            audit_callback=_wd_audit,
        )
        state.emit_watchdog_holder = holder
        log.info("soft_restart.emit_watchdog_constructed")
    except Exception:
        log.exception("soft_restart.emit_watchdog_build_err")


def _rewire_conviction_gate(state):
    """P.61 fix-up — preserve the conviction gate across a soft_restart.

    The gate is built ONCE at boot (lifespan.py) and passed into the
    orchestrator constructor; the periodic _conviction_loop keeps mutating it
    via app.state.conviction_gate. But soft_restart rebuilds the orchestrator,
    and without re-passing the gate the new orchestrator gets conviction_gate=
    None — so EVERY unproven strategy would resume trading full primary capital
    after any runtime mode switch or credential-triggered rebuild (the exact
    bleed P.61 stops). Reuse the surviving gate (keeping the proven set the
    evaluator built up), refresh its mode, and return it to pass to
    build_orchestrator. P.62 — FAILS CLOSED: on ANY error we still return a
    fresh ConvictionGate (never None), because a None gate would leave the
    rebuilt orchestrator un-gated and resume the exact bleed P.61 stops.
    P.101 review 19 — a fresh gate is empty-seeded and hydrated from the
    saved proven set (read by soft_restart into
    ``state._conviction_ids_for_rebuild``); with none saved it proves
    nothing until the next _conviction_loop evaluation.
    """
    from app.modules.strategies.conviction_gate import ConvictionGate

    mode = getattr(getattr(state, "settings", None), "mode", None) or "PAPER"
    # P.73 — after the real-price cutover the default seed
    # {PAIRS,ORB,SMALL_CAP} is stale (those were proven on random-walk
    # noise), so a fallback rebuild must NOT resurrect it. Post-cutover →
    # empty seed; the surviving gate (primary path) already carries the
    # correctly re-proven set.
    # P.101 review 19 — a fresh gate is ALWAYS empty-seeded and hydrated
    # from the saved proven set. The default {PAIRS, ORB} seed predates the
    # real-price cutover (P.73), and a dashboard-only boot never stamped the
    # cutover on app.state, so the fallback here resurrected it.
    def _fresh() -> ConvictionGate:
        g = ConvictionGate(mode=mode, proven=set())
        with contextlib.suppress(Exception):
            g.hydrate(getattr(state, "_conviction_ids_for_rebuild", None))
        return g

    try:
        gate = getattr(state, "conviction_gate", None)
        if gate is None:
            gate = _fresh()
        else:
            gate.mode = mode
        state.conviction_gate = gate
        return gate
    except Exception:
        # Fail CLOSED: a fresh gate, NOT None — never trade un-gated.
        log.exception("soft_restart.conviction_rewire_err")
        try:
            gate = _fresh()
            state.conviction_gate = gate
            return gate
        except Exception:
            log.exception("soft_restart.conviction_rewire_fallback_err")
            return None


def kill_row_applies_to_mode(row: Any, mode: str | None) -> bool:
    """P.100 review S04 — does a persisted `kill_paused` row belong here?

    A row stamped for a mode belongs to that mode: a LIVE kill is restored
    into LIVE and nowhere else, so it cannot be erased by pressing Start in
    DEMO or PAPER. A legacy row with no stamp (written before p50.1) is
    honoured in every mode, which is what it always meant.
    """
    if not (isinstance(row, dict) and row.get("killed")):
        return False
    stamped = str(row.get("mode") or "").upper()
    m = str(mode or "").upper()
    if not stamped or stamped == m:
        return True
    # P.100 verification V08 — another mode's kill riding on a LIVE row.
    others = row.get("other_modes") or {}
    return bool(m and isinstance(others, dict) and (others.get(m) or {}).get("killed"))


def kill_row_reason_for_mode(row: Any, mode: str | None) -> str | None:
    """The reason recorded for this mode's kill on a persisted row."""
    if not isinstance(row, dict):
        return None
    stamped = str(row.get("mode") or "").upper()
    m = str(mode or "").upper()
    if not stamped or stamped == m:
        r = row.get("reason")
    else:
        others = row.get("other_modes") or {}
        r = (others.get(m) or {}).get("reason") if isinstance(others, dict) else None
    return str(r) if r else None


def _capture_prior_kill(state: Any, target_mode: str) -> tuple[bool, str | None]:
    """P.100 review C05 + verification V10 — snapshot the in-memory kill of
    the switch being torn down and decide whether it carries into the
    rebuild for `target_mode`. Returns (carry, reason)."""
    _cur_ks = getattr(state, "kill_switch", None)
    if _cur_ks is not None:
        _new_pk = {
            "killed": bool(getattr(_cur_ks, "killed", False)),
            "mode": str(getattr(_cur_ks, "mode", "") or "").upper(),
            "reason": getattr(_cur_ks, "_kill_reason", None),
        }
        # P.100 verification V10 — a LIVE kill held only in memory must not
        # be forgotten when the operator visits DEMO/PAPER first: that
        # snapshot (un-killed, another mode) used to REPLACE it, and the
        # return to LIVE started un-killed. The LIVE kill rides along as
        # `live_killed` until a LIVE rebuild takes it back (the rebuilt LIVE
        # switch is then killed, and the next capture records it directly).
        _prev_pk = getattr(state, "_prior_kill", None) or {}
        if _new_pk["mode"] != "LIVE" and (
            (_prev_pk.get("killed") and _prev_pk.get("mode") == "LIVE")
            or _prev_pk.get("live_killed")
        ):
            _new_pk["live_killed"] = True
            _new_pk["live_reason"] = _prev_pk.get("live_reason") or (
                _prev_pk.get("reason") if _prev_pk.get("mode") == "LIVE" else None
            )
        state._prior_kill = _new_pk
    _pk = getattr(state, "_prior_kill", None) or {}
    _target_mode = target_mode
    _carry_prior_kill = (bool(_pk.get("killed")) and (
        _pk.get("mode") in ("", _target_mode) or _target_mode == "LIVE"
    )) or (_target_mode == "LIVE" and bool(_pk.get("live_killed")))
    _carry_prior_reason = (
        _pk.get("live_reason")
        if (_target_mode == "LIVE" and _pk.get("live_killed") and not (
            _pk.get("killed") and _pk.get("mode") == "LIVE"
        ))
        else _pk.get("reason")
    )
    return _carry_prior_kill, _carry_prior_reason


async def _restore_kill_state(
    state,
    kill_switch,
    orchestrator,
    *,
    prior_killed: bool = False,
    prior_reason: str | None = None,
) -> None:
    """P.100 P0.5 — re-hydrate the kill (and an operator pause) onto the
    REBUILT kill switch and orchestrator, BEFORE the orchestrator starts.

    `soft_restart` constructs a fresh KillSwitch and orchestrator, which
    start un-killed and un-paused. Without this a mode switch — or a
    credential save, which also soft-restarts — silently lifted an engaged
    kill and gate 7 (which reads the in-memory state) went green with it.

    P.100 review C02 — this runs before `orchestrator.start()`; the first
    tick used to fire on an un-killed engine during the rebuild's awaits.
    P.100 review C05 — three signals, any one of which re-engages:
      * `prior_killed`: the OLD switch was killed in memory (its persist can
        fail — the kill switch only logs that — so the database alone is not
        proof the kill was lifted);
      * the persisted row, when it belongs to this mode;
      * in LIVE, an unreadable row: fail closed rather than trade.
    """
    mode = str(getattr(getattr(state, "settings", None), "mode", "") or "").upper()
    repo = getattr(state, "engine_state_repo", None)
    kp: Any = None
    read_failed = False
    if repo is not None:
        try:
            kp = await repo.get("kill_paused")
        except Exception as e:  # noqa: BLE001
            read_failed = True
            log.error("soft_restart.kill_state_read_err", mode=mode, err=str(e))
    persisted = kill_row_applies_to_mode(kp, mode)
    engage = bool(prior_killed) or persisted or (read_failed and mode == "LIVE")
    if engage and kill_switch is not None:
        _reason = (kill_row_reason_for_mode(kp, mode) if persisted else None) or prior_reason
        try:
            kill_switch.restore_killed_state(True, reason=_reason)
        except TypeError:
            # A switch without the reason argument must still be killed;
            # swallowing this would restore nothing (fail open).
            with contextlib.suppress(Exception):
                kill_switch.restore_killed_state(True)
        except Exception:  # noqa: BLE001
            pass
        # P.100 verification V10 — a kill carried from MEMORY (the old
        # switch's persist failed) was never written, so the next relaunch —
        # or a mode round trip that does not carry it — lifted it. Write it
        # now, best-effort, when the row was readable and does not already
        # show this kill. `_ensure_kill_persisted` keeps a LIVE row intact.
        if prior_killed and not persisted and not read_failed and repo is not None:
            try:
                if prior_reason and not getattr(kill_switch, "_kill_reason", None):
                    kill_switch._kill_reason = str(prior_reason)
                ensure = getattr(kill_switch, "_ensure_kill_persisted", None)
                if ensure is not None:
                    await ensure(str(prior_reason or "restored_from_memory"))
                    log.warning(
                        "soft_restart.kill_state_repersisted",
                        mode=mode,
                        persisted=bool(getattr(kill_switch, "_kill_persisted", False)),
                    )
            except Exception as e:  # noqa: BLE001
                log.warning("soft_restart.kill_state_repersist_err", mode=mode, err=str(e))
        if orchestrator is not None:
            with contextlib.suppress(Exception):
                await orchestrator.pause()
        log.warning(
            "soft_restart.kill_state_restored",
            mode=mode,
            from_memory=bool(prior_killed),
            from_row=persisted,
            fail_closed_on_read_error=bool(read_failed and mode == "LIVE"),
            # P.101 review 20 — this mode's reason (its stamp or its rider).
            reason=kill_row_reason_for_mode(kp, mode) if isinstance(kp, dict) else None,
        )
    # An operator pause survives a rebuild too (boot already restores it).
    if repo is not None and orchestrator is not None:
        try:
            op = await repo.get("operator_paused")
        except Exception as e:  # noqa: BLE001
            log.warning("soft_restart.operator_pause_read_err", err=str(e))
            op = None
        if isinstance(op, dict) and op.get("paused"):
            with contextlib.suppress(Exception):
                await orchestrator.pause()
            log.warning("soft_restart.operator_pause_restored")


@router.post("/api/control/restart")
async def restart_engine(request: Request) -> dict[str, Any]:
    """P.103 round 25 (API-2) — the HTTP face of `soft_restart`.

    The rebuild tears the engine down BEFORE it rebuilds, so a failure
    leaves nothing trading: no orchestrator, no reconciler, no market data,
    and the kill switch and daily-loss breaker down with them. `soft_restart`
    reports that in its body (`ok: false`), but the route answered 200, and
    a caller that reads only the status code (the RESTART ENGINE button did)
    saw a successful restart. A failure is a 503 now, with the same body as
    its detail; every in-process caller still calls `soft_restart` directly
    and reads the dict.
    """
    out = await soft_restart(request)
    if not out.get("ok"):
        raise HTTPException(status_code=503, detail=out)
    return out


async def soft_restart(request: Request) -> dict[str, Any]:
    """Tear down + rebuild every broker-dependent component using the
    latest credentials in the keychain. Avoids requiring a full app
    relaunch when the user updates Alpaca keys.

    The orchestrator is stopped, market_data streams are torn down,
    and a fresh stack is built reading from the keychain. Strategies
    re-register with the new orchestrator instance.
    """
    state = request.app.state
    settings = state.settings

    # P.101 review 19 — one rebuild at a time. Overlapping rebuilds each
    # started a full stack before assigning app.state, and the loser's
    # orchestrator / reconciler / market-data streams kept running,
    # referenced and stopped by nothing. A second caller now waits for the
    # first to finish, then rebuilds from the state it left.
    async with _soft_restart_lock(state):
        # P.92 diff review (confirmed) — the 10-minute ops loop's wiring check
        # must not evaluate the HALF-rebuilt state (orchestrator re-pointed,
        # _rewire_* helpers not yet run, with an awaited broker call in
        # between): it would record false WIRING_GAP audits and consume the
        # announce-once entries for the real regressions those checks catch.
        # The flag is cleared in the finally below; the branches' own final
        # checks pass force=True and run on the fully re-wired state.
        state.soft_restart_in_progress = True
        try:
            return await _soft_restart_inner(request, state, settings)
        finally:
            state.soft_restart_in_progress = False
            # P.101 review 20 (LOOPS19-9) — record the rebuilt engine's
            # account equity now, not up to 30 min later. After a switch
            # into LIVE the drawdown throttle read an empty or days-old LIVE
            # series until the writer's next cycle and turned the badge red.
            # Set only once the flag is clear: the writer skips a cycle that
            # runs during a rebuild.
            _ew = getattr(state, "equity_writer_wake", None)
            if _ew is not None:
                with contextlib.suppress(Exception):
                    _ew.set()


def _soft_restart_lock(state: Any) -> asyncio.Lock:
    """P.101 review 19 — see soft_restart. One lock per app (created on first
    use, inside the running loop; no await between the read and the set)."""
    lock = getattr(state, "_soft_restart_lock", None)
    if lock is None:
        lock = asyncio.Lock()
        state._soft_restart_lock = lock
    return lock


def _rewire_learning_loops(state: Any, orchestrator: Any) -> None:
    """P.101 review 19 — soft_restart rebuilt the engine but never
    re-pointed these: the param tuner and the walk-forward CV kept the BOOT
    mode (a LIVE-booted process switched to PAPER Tier-2-wrote the relaxed
    params the P.55 rule protects; PAPER -> LIVE skipped re-validating them),
    and the self-refine rotation kept reading the torn-down orchestrator."""
    mode = str(getattr(getattr(state, "settings", None), "mode", "") or "").upper()
    for name in ("param_tuner", "walk_forward_cv"):
        obj = getattr(state, name, None)
        if obj is not None and mode:
            with contextlib.suppress(Exception):
                obj.mode = mode
    rd = getattr(state, "refine_dispatcher", None)
    if rd is not None:
        with contextlib.suppress(Exception):
            rd.orchestrator = orchestrator


class _SkipBaselineBuild(Exception):
    """P.101 review 20 — the saved validation-book setting could not be
    read: no build (already logged as a read failure)."""


async def _after_engine_rebuilt(state: Any, orchestrator: Any, market_data: Any) -> None:
    """P.101 review 19 — the rebuild steps both branches share, run after
    the new engine is assigned to app.state. Each is best-effort."""
    _rewire_learning_loops(state, orchestrator)
    # G4-2 — build the baseline validation subsystem when it is enabled and
    # none exists (the boot could not build one: a dashboard-only boot or a
    # warmup that raised). It is never torn down here.
    if (
        getattr(state, "baseline_runner", None) is None
        and orchestrator is not None
    ):
        # P.101 review 20 — read the saved setting first: a failed read was
        # logged as a build error although no build was attempted. The
        # setting (maybe 'off') is unknown, so nothing is built.
        es = getattr(state, "engine_state_repo", None)
        cfg, cfg_ok = None, True
        if es is not None:
            try:
                cfg = await es.get("baseline_config")
            except Exception:
                cfg_ok = False
                log.exception("soft_restart.baseline_config_read_err")
        try:
            from app.modules.baseline.bootstrap import (
                build_baseline_subsystem,
                effective_baseline_config,
            )

            if not cfg_ok:
                raise _SkipBaselineBuild()
            enabled, starting, pause = effective_baseline_config(
                cfg, state.settings
            )
            if enabled:
                runner, book_manager, broker, trade_repo = (
                    await build_baseline_subsystem(
                        state=state,
                        settings=state.settings,
                        db=state.db,
                        orchestrator=orchestrator,
                        market_data=market_data,
                        anthropic=getattr(state, "anthropic", None),
                        finnhub=getattr(state, "finnhub", None),
                        audit_logger=getattr(state, "audit_logger", None),
                        engine_state_repo=es,
                        starting_equity=starting,
                        drawdown_pause_pct=pause,
                    )
                )
                state.baseline_runner = runner
                state.baseline_book_manager = book_manager
                state.baseline_broker = broker
                state.baseline_trade_repo = trade_repo
                log.info(
                    "soft_restart.baseline_subsystem_built",
                    strategies=[s.id for s in runner.strategies],
                )
        except _SkipBaselineBuild:
            pass
        except Exception:
            log.exception("soft_restart.baseline_build_err")
    # g5-3 — evaluate the (possibly fresh) gate within minutes.
    wake = getattr(state, "conviction_wake", None)
    if wake is not None:
        with contextlib.suppress(Exception):
            wake.set()


def _capture_stream_record(state: Any) -> None:
    """P.103 (F1b) — keep the old market data's websocket-stream record
    (where the stream's own bars reached, and since when each symbol was
    waited on) for the rebuilt instance. With no market data (an aborted
    earlier rebuild) the record already captured is kept for the next one.

    P.103 round 22 (feed#0) — only a real broker's stream: a DEMO market
    data's bars come from DemoBroker (REST, replay or synthetic) through the
    same handler, and round 21 carried them into a PAPER/LIVE rebuild as the
    websocket stream's record (the new stream then read as having delivered,
    and a stream dead from the start was flagged late). The health check
    keys on the broker's class name the same way. Never raises."""
    old_md = getattr(state, "market_data", None)
    if old_md is None:
        return
    try:
        if type(getattr(old_md, "alpaca", None)).__name__ != "AlpacaClient":
            state._prior_ws_stream = None
            return
        state._prior_ws_stream = (
            dict(getattr(old_md, "_ws_stream_end", None) or {}),
            dict(getattr(old_md, "_ws_watch_since", None) or {}),
        )
    except Exception:  # noqa: BLE001
        pass


async def _soft_restart_inner(
    request: Request, state: Any, settings: Any
) -> dict[str, Any]:
    from app.lifespan import _effective_credentials  # type: ignore[attr-defined]

    creds = _effective_credentials(settings)
    alpaca_key = creds.get("alpaca_key", "")
    alpaca_secret = creds.get("alpaca_secret", "")

    # P.101 review 19 — the saved proven set, for a conviction gate this
    # rebuild has to build fresh (see _rewire_conviction_gate).
    state._conviction_ids_for_rebuild = None
    with contextlib.suppress(Exception):
        state._conviction_ids_for_rebuild = await state.engine_state_repo.get(
            "conviction_proven_ids"
        )

    # P.101 review 12 — remember what is torn down, so shutdown can stop
    # every generation again: a mode switched twice left the middle
    # generation's last save of its close ids without a retry at exit.
    # P.101 review 13 — reconcilers only, the last five. P.101 review 14 —
    # an old engine stopped again at shutdown would drain a second time a
    # tick that outlived soft_restart's own bounded drain; that tick is not
    # waited for at exit (a documented gap), and the old engines and market
    # data are not kept alive for it.
    for _n in ("reconciler",):
        _old = getattr(state, _n, None)
        if _old is None:
            continue
        _lst = getattr(state, f"_retired_{_n}", None)
        if not isinstance(_lst, list):
            _lst = []
            setattr(state, f"_retired_{_n}", _lst)
        if all(x is not _old for x in _lst):
            _lst.append(_old)
            del _lst[:-5]

    # Stop existing components (idempotent).
    if getattr(state, "orchestrator", None) is not None:
        with contextlib.suppress(Exception):
            await state.orchestrator.stop()
    if getattr(state, "reconciler", None) is not None:
        with contextlib.suppress(Exception):
            await state.reconciler.stop()
    if getattr(state, "market_data", None) is not None:
        with contextlib.suppress(Exception):
            await state.market_data.stop()

    # P.103 (F1b) — capture where the stream's own bars reached before the
    # market data is replaced (stop() leaves the record intact), so the
    # rebuilt instance does not read a stream that was already dead as fresh.
    _capture_stream_record(state)

    # P.97 B2 — capture the operator's sleeve locks BEFORE the teardown
    # nulls the allocator. A mode switch used to build a fresh
    # SleeveAllocator, silently dropping every operator pin (the same
    # soft-restart-drops-long-lived-objects class as P.61/P.68); the
    # locks are re-applied onto the rebuilt allocator + slots by
    # `_rewire_sleeve_locks` in both branches.
    # P.97 review [27] — capture ONLY when the current allocator exists.
    # An aborted prior rebuild (e.g. the no_credentials early-return)
    # leaves sleeve_allocator=None; capturing {} there would wipe the
    # real prior locks. Leave `_prior_sleeve_locks` untouched in that
    # case so the NEXT successful rebuild still re-applies them.
    _cur_alloc = getattr(state, "sleeve_allocator", None)
    if _cur_alloc is not None:
        state._prior_sleeve_locks = dict(
            getattr(_cur_alloc, "_operator_locks", None) or {}
        )
    # P.100 review C05 — capture the in-memory kill BEFORE the teardown
    # nulls the switch. Same rule as the sleeve locks: only when a switch
    # exists, so an aborted earlier rebuild cannot erase a real kill. A kill
    # is carried into the SAME mode, or into LIVE (conservative); a LIVE kill
    # is not dragged into DEMO/PAPER, where its persisted row governs.
    _carry_prior_kill, _carry_prior_reason = _capture_prior_kill(
        state, str(getattr(settings, "mode", "") or "").upper()
    )

    # Null everything broker-dependent so /api/health reflects the
    # transition.
    for k in (
        "alpaca", "market_data", "signal_engine", "sizer", "executor",
        "reconciler", "kill_switch", "engine", "orchestrator",
        "sleeve_allocator", "daily_loss_breaker",
    ):
        setattr(state, k, None)
    # P.91 review B2-17 — the venue tags describe the broker that was JUST
    # torn down. Clear them here so an aborted rebuild (no credentials /
    # construction failure) can't leave /api/health claiming venue="live"
    # with no live client behind it. Every successful branch re-sets them.
    state.trading_venue = None
    state.credential_origin = None

    # P.49 — DEMO branch: rebuild a DemoBroker (virtual fills) wired with
    # the real-time Alpaca DATA feed, so switching to DEMO at runtime picks
    # up live prices without a relaunch. The bundled paper DATA key is
    # data-only (can never trade); user's own key takes precedence.
    is_demo = (settings.mode or "").upper() == "DEMO"
    if is_demo:
        try:
            from app.modules.executor.kill_switch import KillSwitch
            from app.modules.executor.paper import PaperExecutor
            # (Reconciler intentionally NOT imported here — DEMO has no
            # real broker to reconcile; reconciler stays None.)
            from app.modules.market_data.aggregator import MarketData
            from app.modules.market_data.alpaca_client import AlpacaClient
            from app.modules.market_data.demo_broker import DemoBroker
            from app.modules.signals.aggregator import SignalEngine
            # P.53 — strategy suite + orchestrator/sizer construction
            # come from the shared registry so this rebuild is
            # IDENTICAL to lifespan boot (it used to register only
            # 2 strategies + hardcode rth_only=True — the "only
            # MOMENTUM_DEMO runs after a mode switch" drift bug).
            from app.modules.strategies.registry import (
                boot_symbols,
                build_orchestrator,
                build_sizer,
                register_all_strategies,
            )
            from app.modules.strategies.sleeve_allocator import SleeveAllocator

            # Data-feed precedence: user key → bundled paper DATA key → none.
            data_client = None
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
                with contextlib.suppress(Exception):
                    data_client = AlpacaClient(
                        api_key=_dk, secret_key=_ds, paper=True,
                        data_feed="iex", data_only=True,
                    )
                    if data_client is None:
                        data_origin = None

            alpaca = DemoBroker(
                starting_equity=settings.demo_starting_equity,
                poll_seconds=settings.demo_poll_seconds,
                slippage_bps=settings.demo_slippage_bps,
                replay_loop=settings.demo_replay_loop,
                yfinance=state.yfinance,
                alpaca_data=data_client,
                real_refresh_interval_s=float(
                    getattr(settings, "demo_alpaca_refresh_seconds", 60)
                ),
            )
            market_data = MarketData(
                alpaca=alpaca,
                yfinance=state.yfinance,
                finnhub=state.finnhub,
                anthropic=state.anthropic,
                flexis=state.flexis,
            )
            paper_executor = PaperExecutor(
                alpaca=alpaca,
                trades=state.trades_repo,
                slippage=state.slippage_repo,
                broadcaster=state.broadcaster,
                # P.53 (V2 drift fix) — without the mode tag, trades
                # placed after a runtime switch lost their
                # source='DEMO' label, polluting per-mode history.
                mode=settings.mode,
                # P.91 — re-inject the SAME shared seven-gate lock.
                live_lock=getattr(state, "live_lock", None),
                # P.91 — and the SAME shared LIVE limits + margin monitor +
                # audit sink (parity with lifespan; the executor must never
                # fall back to self-built defaults after a mode switch).
                live_ceilings=getattr(state, "live_ceiling_config", None),
                intraday_margin=getattr(state, "intraday_margin", None),
                # P.98 B2 — the close-slippage fallback reference (last ring
                # close) reads this; without it that fallback was dead.
                market_data=market_data,
                audit_logger=getattr(state, "audit_logger", None),
                # P.91 Batch 7 review — DB-backed LIVE daily counters so a
                # restart mid-session cannot reset max_trades_per_day /
                # the daily $-risk cap to zero.
                engine_state_repo=getattr(state, "engine_state_repo", None),
            )
            # P.49.A — DEMO has no real broker to reconcile against;
            # virtual fills are recorded directly via the on_fill
            # callback. Mirror lifespan (reconciler = None in DEMO);
            # constructing/starting a Reconciler here was wrong.
            reconciler = None
            kill_switch = KillSwitch(
                alpaca=alpaca,
                engine_state_repo=state.engine_state_repo,
                broadcaster=state.broadcaster,
                # P.90 A4 — own-book scoping (see lifespan wiring).
                trades_repo=state.trades_repo,
                # P.91 Batch 5 §F — parity: the cancel pass needs the
                # executor's order index to recognize our own bracket legs.
                executor=paper_executor,
                # P.100 P0.3 — parity: mode-scoped OPEN-book read.
                mode=(getattr(settings, "mode", None) or "PAPER"),
                # P.100 verification V11 — parity: self-audited incomplete kills.
                audit_logger=getattr(state, "audit_logger", None),
            )
            signal_engine = SignalEngine(market_data=market_data)
            sizer = build_sizer(settings)
            sleeve = SleeveAllocator()
            orchestrator = build_orchestrator(
                settings=settings,
                market_data=market_data,
                sizer=sizer,
                executor=paper_executor,
                kill_switch=kill_switch,
                broadcaster=state.broadcaster,
                audit_logger=state.audit_logger,
                anthropic=state.anthropic,
                finnhub=state.finnhub,
                edgar=getattr(state, "edgar", None),
                event_router=getattr(state, "event_router", None),
                db=state.db,
                regime_history=state.regime_history,
                engine_state_repo=state.engine_state_repo,
                # P.91 Batch 7 review — construct it if boot could not
                # (dashboard-only LIVE boot), never pass a silent None.
                emit_watchdog=(_ensure_emit_watchdog(state) or getattr(state, "emit_watchdog", None)),
                conviction_gate=_rewire_conviction_gate(state),
                # P.77.0 — soft_restart parity: the rebuilt orchestrator keeps
                # the last-known-equity fallback (factory nulls it in LIVE).
                equity_curve_repo=getattr(state, "equity_curve_repo", None),
                # P.91 — shared LIVE limits (allow_shorts → the SELL veto).
                live_ceiling_config=getattr(state, "live_ceiling_config", None),
                tenant_id=DEFAULT_TENANT_ID,
            )
            # P.91 — parity: the LIVE ramp rides along to the rebuilt engine
            # (review C11 — built here if a pre-§5.8 boot never made one).
            orchestrator.live_ramp = await _ensure_live_ramp(state)
            registration = register_all_strategies(
                orchestrator,
                settings=settings,
                live_ceiling_config=getattr(state, "live_ceiling_config", None),
                # DEMO: the gate is bypassed — no real inputs needed.
                promotion_inputs=None,
            )
            state.promotion_gate = registration.promotion_gate
            state.registration_report = registration

            # P.76 — re-apply the start-unlocked seed on soft_restart (parity
            # with lifespan boot). One-time PER strategy via the persisted
            # seeded-ids set, so a mode switch never re-unlocks a strategy the
            # demote loop has LOCKED; the happy-path _rewire_conviction_gate
            # already preserved the surviving proven set.
            with contextlib.suppress(Exception):
                from app.modules.strategies.conviction_gate import (
                    apply_start_unlocked_seed,
                )

                await apply_start_unlocked_seed(
                    getattr(state, "conviction_gate", None),
                    list(orchestrator.slots.keys()),
                    state.engine_state_repo,
                    getattr(state, "audit_logger", None),
                    enabled=bool(
                        getattr(settings, "conviction_start_unlocked", True)
                    ),
                )
            # P.91 Batch 4 — replay the operator's persisted enable/disable
            # overrides onto the REBUILT orchestrator (parity with boot; a
            # runtime mode switch used to drop them until the next launch).
            await _replay_strategy_overrides(state, settings, orchestrator)

            # P.55 — PAPER serves the small-caps by REST polling, not
            # WS (no-op in DEMO: poll_only_symbols returns empty).
            from app.modules.strategies.registry import poll_only_symbols

            with contextlib.suppress(Exception):
                market_data.mark_poll_only(poll_only_symbols(settings))
            # P.103 (F1b) — keep the stream record across the rebuild.
            with contextlib.suppress(Exception):
                market_data.adopt_stream_history(
                    *(getattr(state, "_prior_ws_stream", None) or ({}, {}))
                )
            await market_data.start(symbols=boot_symbols(settings))
            # Best-effort daily-bar cache so SMALL_CAP_RUNNER's
            # prior-close gate works immediately after the rebuild
            # (the lifespan 24h refresh loop picks up the new
            # market_data instance on its next cycle).
            _bf = getattr(market_data, "backfill_daily_cache", None)
            if _bf is not None:
                # P.60.E — deep daily cache over the multi-day universe so
                # the rank-and-hold strategies have their ≥1yr history after
                # a runtime restart (boot_symbols stays the WS set above).
                from app.modules.strategies.registry import (
                    daily_cache_symbols,
                )

                with contextlib.suppress(Exception):
                    await _bf(daily_cache_symbols(settings), lookback_days=420)
            # No reconciler.start() in DEMO — reconciler is None.

            async def _fanout_fill_demo(fill):
                with contextlib.suppress(Exception):
                    await paper_executor.handle_fill(fill, signal_price=None)
                with contextlib.suppress(Exception):
                    await orchestrator.fanout_fill(fill)
            alpaca.on_fill(_fanout_fill_demo)
            # P.90 B4 / P.101 review 9 — wire the close fan-out and re-attach
            # the adaptive learner BEFORE the first tick (lifespan order). Both
            # used to run after the state assignments below, so a close on the
            # rebuilt engine's first tick (max-hold / EOD sweep) found on_close
            # None and dropped its fan-out. The fan-out reads the orchestrator
            # fresh and falls back to the local one while state.orchestrator
            # is still None.
            async def _fanout_trade_close_demo(trade_row) -> None:
                orch2 = getattr(state, "orchestrator", None)
                if orch2 is None:
                    orch2 = orchestrator
                if orch2 is not None:
                    await orch2.fanout_close(trade_row)

            paper_executor.on_close = _fanout_trade_close_demo
            # P.70.A — re-attach the adaptive learner to the rebuilt
            # orchestrator (soft_restart drops long-lived objects unless
            # re-wired; the learner is dormant <100 trades but must keep
            # accumulating across a mode switch).
            orchestrator.adaptive_learner = getattr(state, "adaptive_learner", None)
            # P.97 post-ship audit — re-apply the operator sleeve pins (and the
            # weekly-reallocation cuts) BEFORE the first tick: `start()` ticks
            # immediately, and the old ordering (rewire after the baseline +
            # event-router awaits) let the first post-restart tick size locked
            # strategies at their DESIGN sleeve.
            await _rewire_sleeve_locks(state, sleeve, orchestrator)
            # P.100 review C02 — the kill (and an operator pause) goes back on
            # BEFORE the first tick, not after the rebuild's later awaits.
            await _restore_kill_state(
                state, kill_switch, orchestrator, prior_killed=_carry_prior_kill,
                prior_reason=_carry_prior_reason,
            )
            # P.103 round 23 (surfaces#1) — KILL reaches the new engine from
            # its first tick. Round 22 stored the kill switch only after the
            # baseline re-warm and the event-router start, so a press while
            # the new orchestrator was already ticking answered 503.
            state.kill_switch = kill_switch
            await orchestrator.start()
            # P.54 — rewire the baseline runner onto the NEW strategy
            # instances + market_data. It captured the boot-time ones;
            # without this it kept ticking STALE strategies against a
            # STOPPED feed after every restart, silently corrupting the
            # per-strategy comparison books.
            _br = getattr(state, "baseline_runner", None)
            if _br is not None:
                with contextlib.suppress(Exception):
                    # P.97 A4 — SEPARATE instances for the baseline engine
                    # (shared objects let it burn the primary's one-shot
                    # budgets; see registry.build_baseline_strategies).
                    from app.modules.strategies.registry import (
                        build_baseline_strategies as _bbs,
                    )

                    _br.market_data = market_data
                    _br.anthropic = state.anthropic
                    # P.97 post-ship audit — the BROKER marks every open
                    # virtual order via ITS OWN market_data ref (set once at
                    # boot); re-pointing only the runner left the validation
                    # book marking against the STOPPED boot feed after every
                    # mode switch (frozen marks → stops/targets never fire).
                    _brk = getattr(_br, "broker", None)
                    if _brk is not None:
                        _brk.market_data = market_data
                    # P.97 review [17] — re-warm the fresh baseline
                    # instances (reload their scoped state) instead of a
                    # bare `.strategies =` assignment that left them cold.
                    await _br.rewire_strategies(
                        _bbs(
                            state.settings,
                            list(orchestrator.slots.keys()),
                        )
                    )
            # (pairs rescan moved below the state assignments — P.97
            # post-ship audit.)
            # P.53 — restart the event router so EDGAR/Finnhub polling
            # resumes feeding LLM_EVENT (idempotent start; the old
            # rebuild dropped the router entirely).
            _er = getattr(state, "event_router", None)
            if _er is not None:
                with contextlib.suppress(Exception):
                    await _er.start()
            # (The LLM cost governor re-run moved below
            # `state.orchestrator = orchestrator` — P.101 review 9.)

            state.alpaca = alpaca
            state.market_data = market_data
            state.signal_engine = signal_engine
            state.sizer = sizer
            state.executor = paper_executor
            state.reconciler = reconciler
            state.kill_switch = kill_switch
            # P.49.A — set BOTH the legacy `engine` alias and
            # `orchestrator` (mirrors the PAPER/LIVE block); engine-status
            # readers go stale if `state.engine` is left None.
            state.engine = orchestrator
            state.orchestrator = orchestrator
            # P.101 review 19 — learning loops, baseline build, conviction wake.
            await _after_engine_rebuilt(state, orchestrator, market_data)
            # (The P.70.A adaptive-learner re-attach runs BEFORE
            # orchestrator.start() above — P.101 review 9.)
            # (P.100 P0.5 kill-state restore runs BEFORE orchestrator.start()
            # above — review C02 ordering fix.)
            state.sleeve_allocator = sleeve
            # (P.97 B2 sleeve-lock re-apply now runs BEFORE orchestrator.start()
            # above — post-ship audit ordering fix.)
            # P.53 — re-run the LLM cost governor once so a budget-disabled
            # LLM_EVENT doesn't silently resurrect on the fresh orchestrator.
            # P.101 review 9 — only AFTER the state assignments: the governor
            # reads the orchestrator from state, and before them it got None,
            # so a DISABLE never reached the rebuilt slot until the next daily
            # run (up to 24 h). No await separates this spot from the old one.
            _gov = getattr(state, "run_llm_governor_once", None)
            if _gov is not None:
                with contextlib.suppress(Exception):
                    await _gov()
            # P.54 — re-run the pairs cointegration scan for the NEW
            # PAIRS_STAT_ARB instance. P.97 post-ship audit — this MUST run
            # AFTER `state.orchestrator = orchestrator`: the scan reads the
            # orchestrator from app.state at its first await, and the old
            # placement (before the state assignments, with real awaits in
            # between) let it observe the torn-down `None` and silently no-op
            # for BOTH engines' PAIRS instances until the weekly loop.
            _scan = getattr(state, "run_pairs_scan_once", None)
            if _scan is not None:
                with contextlib.suppress(Exception):
                    import asyncio as _asyncio

                    # P.68.A2 — cancel any prior rescan task so repeated mode
                    # switches don't accumulate orphaned one-shots.
                    _old = getattr(state, "_pairs_rescan_task", None)
                    if _old is not None and not _old.done():
                        _old.cancel()
                    state._pairs_rescan_task = _asyncio.create_task(
                        _scan(from_rebuild=True), name="soft_restart.pairs_rescan"
                    )

            # (The P.90 B4 close fan-out is wired BEFORE orchestrator.start()
            # above — P.101 review 9.)

            # P.49.A / P.43.A2 — the teardown loop nulled
            # `state.daily_loss_breaker`; rebuild it (DEMO keeps its
            # mode-aware bypass via `mode="DEMO"`). Without this, the
            # daily-loss breaker stayed dead after a runtime switch to
            # DEMO — a P.43 regression. Same factory + wiring as lifespan
            # boot and the PAPER/LIVE rebuild below.
            try:
                from app.modules.risk.daily_loss_breaker import (
                    build_daily_loss_breaker,
                )

                breaker = build_daily_loss_breaker(
                    kill_switch=kill_switch,
                    orchestrator=orchestrator,
                    broadcaster=state.broadcaster,
                    alert_sink=getattr(state, "alert_sink", None),
                    mode=(getattr(state.settings, "mode", None) or "DEMO"),
                    audit_logger=getattr(state, "audit_logger", None),
                    risk_breaches_repo=getattr(state, "risk_breaches_repo", None),
                )
                breaker.reset_for_new_session()
                state.daily_loss_breaker = breaker
            except Exception as e:  # pragma: no cover — defensive
                state.daily_loss_breaker = None
                if state.audit_logger is not None:
                    with contextlib.suppress(Exception):
                        await state.audit_logger.record(
                            action="BREAKER_REBUILD_FAILED",
                            user="system",
                            payload={"error": str(e)},
                        )

            # P.60.A fix-up — re-point the drawdown throttle to the
            # rebuilt orchestrator/kill_switch + DEMO levels.
            _rewire_drawdown_throttle(state, orchestrator, kill_switch)
            # P.91 Batch 5 — parity: re-resolve the drawdown anchor from THIS
            # mode's baseline (a DEMO->LIVE switch must stop anchoring the
            # audit math on the $100k config default).
            try:
                from app.modules.analytics.account_equity import (
                    apply_drawdown_anchor,
                )

                await apply_drawdown_anchor(
                    getattr(state, "drawdown_throttle", None),
                    engine_state_repo=getattr(state, "engine_state_repo", None),
                    settings=settings,
                    alpaca=alpaca,
                    # DEMO seeds from the demo broker's virtual starting
                    # equity; credential origin is a PAPER-only distinction.
                    credential_origin=None,
                )
            except Exception:
                log.exception("soft_restart.drawdown_anchor_failed")
            # P.68.A1 — re-point the per-strategy micro-throttle (clear stale
            # `_throttled` membership + reset levers) so a strategy throttled
            # pre-restart isn't left un-de-risked on its new instance.
            _rewire_per_strategy_throttle(state, orchestrator)
            # P.79 R8 — re-point the LifecycleManager (Tier-3 auto-disable +
            # sleeve cuts) onto the rebuilt orchestrator so it doesn't act on
            # the torn-down one + write false audit rows.
            _rewire_lifecycle_manager(state, orchestrator)
            # P.79 R10 — re-point the EmitWatchdog's disable_callback holder.
            _ewh = getattr(state, "emit_watchdog_holder", None)
            if isinstance(_ewh, dict):
                _ewh["orchestrator"] = orchestrator

            log.info(
                "soft_restart.demo_rebuilt",
                data_origin=data_origin or "yfinance",
                strategies=registration.registered,
                enabled=registration.enabled,
            )
            # P.91 — DEMO has no trading venue (DemoBroker fills virtually).
            state.credential_origin = None
            state.trading_venue = None
            _ll = getattr(state, "live_lock", None)
            if _ll is not None:
                with contextlib.suppress(Exception):
                    _ll.invalidate()
            # P.92 — verify every handoff on the REBUILT engine before
            # reporting success (fail-safe; a checker bug never breaks the
            # restart).
            try:
                from app.modules.ops.wiring_check import run_wiring_check

                await run_wiring_check(state, source="soft_restart", force=True)
            except Exception:
                log.exception("soft_restart.wiring_check_err")
            return {
                "ok": True,
                "rebuilt": True,
                "broker": "demo",
                "data_origin": data_origin or "yfinance",
                "strategies": registration.registered,
                "enabled": registration.enabled,
                "note": "DEMO rebuilt with the full strategy suite + live data feed.",
            }
        except Exception as e:
            log.exception("soft_restart.demo_rebuild_failed", err=str(e))
            return {"ok": False, "rebuilt": False, "reason": f"demo_rebuild_failed: {e}"}

    # P.53/P.91 — resolve TRADING credentials for the target mode with the
    # VENUE derived from MODE: PAPER → paper slot or the built-in paper key
    # (paper=True); LIVE → the LIVE-slot key only (paper=False). The
    # retired `alpaca_paper` flag is never consulted.
    mode_u = (settings.mode or "").upper()
    tc = resolve_trading_credentials(settings, mode_u)
    t_key, t_secret, cred_origin = tc.key, tc.secret, tc.origin
    if not tc.present:
        return {
            "ok": False,
            "rebuilt": False,
            "reason": "no_credentials",
            "next_step": (
                "LIVE requires your own LIVE-account Alpaca keys in the "
                "'LIVE account' slot (Settings → Credentials). The paper "
                "slot and the built-in key are paper-only."
                if mode_u == "LIVE"
                else "set Alpaca keys via /api/settings/credentials"
            ),
        }

    try:
        from app.modules.executor.kill_switch import KillSwitch
        from app.modules.executor.paper import PaperExecutor
        from app.modules.executor.reconciler import Reconciler
        from app.modules.market_data.aggregator import MarketData
        from app.modules.market_data.alpaca_client import AlpacaClient
        from app.modules.signals.aggregator import SignalEngine
        # P.53 — shared registry (see DEMO branch comment).
        from app.modules.strategies.registry import (
            boot_symbols,
            build_orchestrator,
            build_sizer,
            register_all_strategies,
        )
        from app.modules.strategies.sleeve_allocator import SleeveAllocator

        # P.91 — the venue is a pure function of the resolved SLOT
        # (paper slot / built-in → paper=True; LIVE slot → paper=False).
        alpaca_paper = tc.paper
        if cred_origin == "builtin":
            # The bundled key is a PAPER key on the free data plan —
            # force IEX regardless of stored prefs.
            plan = "BASIC"
        else:
            plan = creds.get("alpaca_data_plan", "BASIC") or "BASIC"
        alpaca = AlpacaClient(
            api_key=t_key,
            secret_key=t_secret,
            paper=alpaca_paper,
            data_feed="sip" if plan in {"ALGO_TRADER_PLUS", "ELITE"} else "iex",
        )
        market_data = MarketData(
            alpaca=alpaca,
            yfinance=state.yfinance,
            finnhub=state.finnhub,
            anthropic=state.anthropic,
            flexis=state.flexis,
        )
        paper_executor = PaperExecutor(
            alpaca=alpaca,
            trades=state.trades_repo,
            slippage=state.slippage_repo,
            broadcaster=state.broadcaster,
            # P.53 (V2 drift fix) — trades keep their per-mode source tag
            # after a runtime mode switch.
            mode=settings.mode,
            # P.91 — re-inject the SAME shared seven-gate lock (never rebuilt;
            # its cached report is invalidated once the rebuild lands).
            live_lock=getattr(state, "live_lock", None),
            # P.91 — and the SAME shared LIVE limits + margin monitor + audit
            # sink (parity with lifespan; a mode switch to LIVE must never
            # leave the executor on self-built defaults).
            live_ceilings=getattr(state, "live_ceiling_config", None),
            intraday_margin=getattr(state, "intraday_margin", None),
            # P.98 B2 — the close-slippage fallback reference (last ring
            # close) reads this; without it that fallback was dead.
            market_data=market_data,
            audit_logger=getattr(state, "audit_logger", None),
            # P.91 Batch 7 review — DB-backed LIVE daily counters so a
            # restart mid-session cannot reset max_trades_per_day /
            # the daily $-risk cap to zero.
            engine_state_repo=getattr(state, "engine_state_repo", None),
        )
        # P.91 Batch 5 §F — PARITY GAP: lifespan rehydrates the executor's
        # order index at boot but soft_restart never did, so after a
        # runtime mode switch `_order_index` was EMPTY. The kill switch's
        # cancel pass now uses that index to recognize our own bracket
        # child legs (their coids are broker-generated UUIDs), so an empty
        # index would leave the protective leg holding the shares and the
        # flatten would fail on insufficient qty. Best-effort: a failure
        # only costs attribution, never the restart.
        try:
            await paper_executor.rehydrate_order_index()
        except Exception:
            log.exception("soft_restart.order_index_rehydrate_err")
        reconciler = Reconciler(
            alpaca=alpaca,
            trades=state.trades_repo,
            broadcaster=state.broadcaster,
            interval_seconds=settings.reconciler_period_seconds,
            # P.91 Batch 4 review R6 — parity: the adopted-own-fill source
            # tag must follow the mode across a runtime mode switch.
            mode=settings.mode,
            # P.91 Batch 5 - parity: own-account ingest bounding must
            # follow a runtime credential/mode switch (a swap from the
            # shared builtin key to the operator's own key changes which
            # history is theirs).
            own_account=(cred_origin != "builtin"),
            # P.80 — parity with the lifespan construction: reconciler
            # actions stay audited after a runtime mode switch.
            audit_logger=state.audit_logger,
            # P.82 — parity: recovered entry fills record realized slippage.
            slippage_repo=getattr(state, "slippage_repo", None),
            # P.90 review — parity: persisted liquidation ids survive a
            # runtime mode switch too.
            engine_state_repo=getattr(state, "engine_state_repo", None),
            # P.101 review 19 (C-01) — liveness of the REST fill/close sync.
            heartbeat_repo=getattr(state, "heartbeat_repo", None),
        )
        kill_switch = KillSwitch(
            alpaca=alpaca,
            engine_state_repo=state.engine_state_repo,
            broadcaster=state.broadcaster,
            # P.90 A4 — own-book scoping (see lifespan wiring).
            trades_repo=state.trades_repo,
            # P.91 Batch 5 §F — parity: the cancel pass needs the
            # executor's order index to recognize our own bracket legs.
            executor=paper_executor,
            # P.100 P0.3 — parity: mode-scoped OPEN-book read.
            mode=(getattr(settings, "mode", None) or "PAPER"),
            # P.100 verification V11 — parity: self-audited incomplete kills.
            audit_logger=getattr(state, "audit_logger", None),
        )
        signal_engine = SignalEngine(market_data=market_data)
        sizer = build_sizer(settings)
        sleeve = SleeveAllocator()
        orchestrator = build_orchestrator(
            settings=settings,
            market_data=market_data,
            sizer=sizer,
            executor=paper_executor,
            kill_switch=kill_switch,
            broadcaster=state.broadcaster,
            audit_logger=state.audit_logger,
            anthropic=state.anthropic,
            finnhub=state.finnhub,
            edgar=getattr(state, "edgar", None),
            event_router=getattr(state, "event_router", None),
            db=state.db,
            regime_history=state.regime_history,
            engine_state_repo=state.engine_state_repo,
            # P.91 Batch 7 review — construct it if boot could not
            # (dashboard-only LIVE boot), never pass a silent None.
            emit_watchdog=(_ensure_emit_watchdog(state) or getattr(state, "emit_watchdog", None)),
            conviction_gate=_rewire_conviction_gate(state),
            # P.77.0 — soft_restart parity: the rebuilt orchestrator keeps
            # the last-known-equity fallback (factory nulls it in LIVE).
            equity_curve_repo=getattr(state, "equity_curve_repo", None),
            # P.91 — shared LIVE limits (allow_shorts → the SELL veto).
            live_ceiling_config=getattr(state, "live_ceiling_config", None),
            tenant_id=DEFAULT_TENANT_ID,
        )
        # P.91 — parity: the LIVE ramp rides along to the rebuilt engine
        # (review C11 — built here if a pre-§5.8 boot never made one).
        orchestrator.live_ramp = await _ensure_live_ramp(state)
        registration = register_all_strategies(
            orchestrator,
            settings=settings,
            live_ceiling_config=getattr(state, "live_ceiling_config", None),
            # P.91 Batch 4 — REAL gate inputs in LIVE (None elsewhere).
            promotion_inputs=await _live_promotion_inputs(state, settings),
        )
        state.promotion_gate = registration.promotion_gate
        state.registration_report = registration

        # P.76 — re-apply the start-unlocked seed on soft_restart (parity with
        # lifespan boot); one-time per strategy via the persisted seeded-ids set.
        with contextlib.suppress(Exception):
            from app.modules.strategies.conviction_gate import (
                apply_start_unlocked_seed,
            )

            await apply_start_unlocked_seed(
                getattr(state, "conviction_gate", None),
                list(orchestrator.slots.keys()),
                state.engine_state_repo,
                getattr(state, "audit_logger", None),
                enabled=bool(
                    getattr(settings, "conviction_start_unlocked", True)
                ),
            )
        # P.91 Batch 4 — replay persisted overrides onto the rebuilt engine
        # (LIVE → `_live` key re-gated; PAPER → flat key).
        await _replay_strategy_overrides(state, settings, orchestrator)

        # P.55 — PAPER serves the small-caps by REST polling, not WS
        # (the lifespan smallcap_rest_poll loop reads the fresh
        # market_data instance from app.state each cycle).
        from app.modules.strategies.registry import poll_only_symbols

        with contextlib.suppress(Exception):
            market_data.mark_poll_only(poll_only_symbols(settings))
        # P.103 (F1b) — keep the stream record across the rebuild.
        with contextlib.suppress(Exception):
            market_data.adopt_stream_history(
                *(getattr(state, "_prior_ws_stream", None) or ({}, {}))
            )
        await market_data.start(symbols=boot_symbols(settings))
        _bf = getattr(market_data, "backfill_daily_cache", None)
        if _bf is not None:
            # P.60.E — deep daily cache over the multi-day universe (see
            # the DEMO branch). boot_symbols stays the WS set above.
            from app.modules.strategies.registry import daily_cache_symbols

            with contextlib.suppress(Exception):
                await _bf(daily_cache_symbols(settings), lookback_days=420)
        # P.101 review 8 — store the reconciler and wire its hooks BEFORE its
        # loop starts (lifespan order: store, then start). Its first pass runs
        # at the next await, and the rebuilt orchestrator's first tick can
        # close an overdue row while this function still awaits the
        # baseline / event-router / governor rewires below. Wired after all
        # that, a pass that saw the position flat found close_in_flight None
        # and booked the review 6 #13 mis-booking (RECONCILED_EXTERNAL at the
        # residual close's price for the whole row). The closures read state
        # fresh and fall back to the local objects: the executor hooks to the
        # local paper_executor, the only closer in that window
        # (state.executor / state.kill_switch are still None), and the close
        # fan-out to the local orchestrator (P.101 review 9 — it read only
        # state.orchestrator, still None in that window, and dropped the
        # fan-out of a close on the rebuilt engine's first tick).
        state.reconciler = reconciler

        # P.90 B4 — re-wire the close fan-out on the rebuilt executor +
        # reconciler (reads the orchestrator fresh so it can't go stale).
        async def _fanout_trade_close_live(trade_row) -> None:
            orch2 = getattr(state, "orchestrator", None)
            if orch2 is None:
                orch2 = orchestrator  # P.101 review 9 — see above.
            if orch2 is not None:
                await orch2.fanout_close(trade_row)

        paper_executor.on_close = _fanout_trade_close_live
        if reconciler is not None:
            reconciler.on_close = _fanout_trade_close_live

            # P.100 verification V04 — REST-recovered entry fills true up the
            # LIVE daily risk counter on the rebuilt executor.
            async def _entry_fill_true_up_live(oid, px, filled_qty, terminal) -> None:
                ex2 = getattr(state, "executor", None) or paper_executor
                fn = getattr(ex2, "_true_up_live_risk", None)
                if fn is None:
                    return
                await fn(
                    oid, float(px), int(filled_qty), int(filled_qty),
                    cumulative=True, terminal=bool(terminal),
                )

            reconciler.on_entry_fill = _entry_fill_true_up_live

            # P.101 review 6 — leave a row alone while a close of it runs.
            def _close_in_flight_live(tid) -> bool:
                ex2 = getattr(state, "executor", None) or paper_executor
                fn = getattr(ex2, "close_in_flight", None)
                return bool(fn(tid)) if fn is not None else False

            reconciler.close_in_flight = _close_in_flight_live

        # P.70.A — re-attach the adaptive learner to the rebuilt orchestrator
        # (soft_restart drops long-lived objects unless re-wired). P.101
        # review 9 — BEFORE either loop starts (lifespan order), so a close
        # the fan-out above delivers in the start-up window still accrues.
        orchestrator.adaptive_learner = getattr(state, "adaptive_learner", None)
        await reconciler.start()

        async def _fanout_fill(fill):
            with contextlib.suppress(Exception):
                await paper_executor.handle_fill(fill, signal_price=None)
            with contextlib.suppress(Exception):
                await orchestrator.fanout_fill(fill)
        alpaca.on_fill(_fanout_fill)
        # P.97 post-ship audit — see the DEMO branch: pins before the first tick.
        await _rewire_sleeve_locks(state, sleeve, orchestrator)
        # P.100 review C02 — kill + operator pause before the first tick.
        await _restore_kill_state(
            state, kill_switch, orchestrator, prior_killed=_carry_prior_kill,
            prior_reason=_carry_prior_reason,
        )
        # P.103 round 23 (surfaces#1) — KILL reaches the new engine from
        # its first tick. Round 22 stored the kill switch only after the
        # baseline re-warm and the event-router start, so a press while
        # the new orchestrator was already ticking answered 503.
        state.kill_switch = kill_switch
        await orchestrator.start()
        # P.54 — rewire baseline runner + re-run pairs scan (see the
        # DEMO branch for rationale).
        _br = getattr(state, "baseline_runner", None)
        if _br is not None:
            with contextlib.suppress(Exception):
                # P.97 A4 — SEPARATE instances for the baseline engine
                # (shared objects let it burn the primary's one-shot
                # budgets; see registry.build_baseline_strategies).
                from app.modules.strategies.registry import (
                    build_baseline_strategies as _bbs,
                )

                _br.market_data = market_data
                _br.anthropic = state.anthropic
                # P.97 post-ship audit — re-point the broker's feed too (see
                # the DEMO branch).
                _brk = getattr(_br, "broker", None)
                if _brk is not None:
                    _brk.market_data = market_data
                # P.97 review [17] — re-warm the fresh baseline instances
                # (reload their scoped state) rather than a bare
                # `.strategies =` assignment that left them cold.
                await _br.rewire_strategies(
                    _bbs(state.settings, list(orchestrator.slots.keys()))
                )
        # (pairs rescan moved below the state assignments — P.97
        # post-ship audit.)
        # P.53 — restart the event router (see DEMO branch). The LLM cost
        # governor re-run is below `state.orchestrator = orchestrator` —
        # P.101 review 9.
        _er = getattr(state, "event_router", None)
        if _er is not None:
            with contextlib.suppress(Exception):
                await _er.start()

        state.alpaca = alpaca
        state.market_data = market_data
        state.signal_engine = signal_engine
        state.sizer = sizer
        state.executor = paper_executor
        # (state.reconciler is stored BEFORE reconciler.start() above —
        # P.101 review 8.)
        state.kill_switch = kill_switch
        state.engine = orchestrator
        state.orchestrator = orchestrator
        # P.101 review 19 — learning loops, baseline build, conviction wake.
        await _after_engine_rebuilt(state, orchestrator, market_data)
        # (The P.70.A adaptive-learner re-attach runs BEFORE reconciler.start()
        # above — P.101 review 9.)
        # (P.100 P0.5 kill-state restore runs BEFORE orchestrator.start()
        # above — review C02 ordering fix.)
        state.sleeve_allocator = sleeve
        # (P.97 B2 sleeve-lock re-apply now runs BEFORE orchestrator.start()
        # above — post-ship audit ordering fix.)
        # P.53 / P.101 review 9 — the LLM cost governor re-run, AFTER the
        # state assignments (see the DEMO branch).
        _gov = getattr(state, "run_llm_governor_once", None)
        if _gov is not None:
            with contextlib.suppress(Exception):
                await _gov()
        # P.54 / P.97 post-ship audit — pairs rescan AFTER the state
        # assignments (see the DEMO branch for rationale).
        _scan = getattr(state, "run_pairs_scan_once", None)
        if _scan is not None:
            with contextlib.suppress(Exception):
                import asyncio as _asyncio

                # P.68.A2 — cancel any prior rescan task so repeated mode
                # switches don't accumulate orphaned one-shots.
                _old = getattr(state, "_pairs_rescan_task", None)
                if _old is not None and not _old.done():
                    _old.cancel()
                state._pairs_rescan_task = _asyncio.create_task(
                    _scan(from_rebuild=True), name="soft_restart.pairs_rescan"
                )

        # (The P.90 B4 close fan-out and the reconciler hooks are wired
        # BEFORE reconciler.start() above — P.101 review 8 ordering fix.)

        # P.43.A2 — rebuild the DailyLossBreaker. The teardown loop
        # above nulls `state.daily_loss_breaker`; before this fix the
        # rebuild block never reconstructed it, so after ANY mode
        # switch (DEMO/PAPER/LIVE all route through soft_restart) the
        # daily-loss safety breaker was dead until a full app
        # relaunch — live trading with no -5% circuit breaker. The
        # shared `build_daily_loss_breaker` factory keeps the wiring
        # identical to the lifespan startup path.
        try:
            from app.modules.risk.daily_loss_breaker import (
                build_daily_loss_breaker,
            )

            breaker = build_daily_loss_breaker(
                kill_switch=kill_switch,
                orchestrator=orchestrator,
                broadcaster=state.broadcaster,
                alert_sink=getattr(state, "alert_sink", None),
                # P.45.AA — keep the breaker's DEMO-bypass alive across
                # mode switches. Without `mode` here the breaker would
                # default to PAPER after every soft_restart and start
                # writing kill flags again in DEMO.
                mode=(getattr(state.settings, "mode", None) or "PAPER"),
                audit_logger=getattr(state, "audit_logger", None),
                risk_breaches_repo=getattr(state, "risk_breaches_repo", None),
            )
            breaker.reset_for_new_session()
            state.daily_loss_breaker = breaker
        except Exception as e:  # pragma: no cover — defensive
            # A breaker rebuild failure must not abort the broker
            # rewire, but it MUST be loud — live trading without the
            # breaker is unsafe.
            state.daily_loss_breaker = None
            if state.audit_logger is not None:
                with contextlib.suppress(Exception):
                    await state.audit_logger.record(
                        action="BREAKER_REBUILD_FAILED",
                        user="system",
                        payload={"error": str(e)},
                    )

        # P.60.A fix-up — re-point the drawdown throttle to the rebuilt
        # orchestrator/kill_switch + the mode's levels (PAPER->LIVE must
        # drop from the loose 20/35/50 ladder to the real-money 5/8/10).
        _rewire_drawdown_throttle(state, orchestrator, kill_switch)
        # P.91 Batch 5 — parity: re-resolve the drawdown anchor from THIS
        # mode's baseline (a DEMO->LIVE switch must stop anchoring the
        # audit math on the $100k config default).
        try:
            from app.modules.analytics.account_equity import (
                apply_drawdown_anchor,
            )

            await apply_drawdown_anchor(
                getattr(state, "drawdown_throttle", None),
                engine_state_repo=getattr(state, "engine_state_repo", None),
                settings=settings,
                alpaca=alpaca,
                credential_origin=cred_origin,
            )
        except Exception:
            log.exception("soft_restart.drawdown_anchor_failed")
        # P.68.A1 — re-point the per-strategy micro-throttle (clear stale
        # `_throttled` membership + reset levers + re-point mode thresholds).
        _rewire_per_strategy_throttle(state, orchestrator)
        # P.79 R8 — re-point the LifecycleManager onto the rebuilt orchestrator.
        _rewire_lifecycle_manager(state, orchestrator)
        # P.79 R10 — re-point the EmitWatchdog's disable_callback holder.
        _ewh = getattr(state, "emit_watchdog_holder", None)
        if isinstance(_ewh, dict):
            _ewh["orchestrator"] = orchestrator

        if state.audit_logger is not None:
            await state.audit_logger.record(
                action="BROKER_REWIRED",
                user="system",
                payload={
                    "alpaca_paper": alpaca_paper,
                    # P.91 — the EFFECTIVE venue + slot the client was built
                    # for (derived from mode, never from a flag).
                    "venue": tc.venue,
                    "slot": tc.slot,
                    "data_plan": plan,
                    # P.53 — visible trail of which credential source
                    # powers trading ("user" | "builtin").
                    "credential_origin": cred_origin,
                },
            )

        # P.91 — surface the effective venue/origin for /api/health.
        state.credential_origin = cred_origin
        state.trading_venue = tc.venue
        # P.91 — the seven-gate report cached before the rebuild may be stale
        # (venue / client changed); drop it so the next order re-evaluates.
        _ll = getattr(state, "live_lock", None)
        if _ll is not None:
            with contextlib.suppress(Exception):
                _ll.invalidate()

        # P.92 — verify every handoff on the REBUILT engine before
        # reporting success (fail-safe; a checker bug never breaks the
        # restart).
        try:
            from app.modules.ops.wiring_check import run_wiring_check

            await run_wiring_check(state, source="soft_restart", force=True)
        except Exception:
            log.exception("soft_restart.wiring_check_err")
        log.info(
            "soft_restart.rebuilt",
            mode=mode_u,
            venue=tc.venue,
            credential_origin=cred_origin,
            strategies=registration.registered,
            enabled=registration.enabled,
        )
        return {
            "ok": True,
            "rebuilt": True,
            "alpaca_paper": alpaca_paper,
            "venue": tc.venue,
            "credential_origin": cred_origin,
            "strategies": registration.registered,
            "enabled": registration.enabled,
        }
    except Exception as e:
        return {"ok": False, "rebuilt": False, "error": str(e)}
