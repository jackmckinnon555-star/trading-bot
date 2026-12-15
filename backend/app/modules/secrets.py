"""Per-user secret storage backed by the OS keychain.

Why: when packaged as a desktop app, secrets MUST NOT live in plaintext
on disk. The OS-native keystore is encrypted at rest, locked to the user
account, and survives backups appropriately:

  Windows :  Credential Manager (DPAPI-encrypted blob, per-Windows-user)
  macOS   :  Keychain (AES-256, locked to user; prompts for unlock)
  Linux   :  Secret Service (gnome-keyring / KWallet)

The `keyring` library transparently picks the right backend.

We namespace credentials by tenant: `<service>` is fixed at the app id;
`<username>` is `<tenant_id>:<credential_name>`. This means a single OS
user can run TRA Trading with multiple tenants and the secrets stay
separated.

Read order at startup:
  1. OS keychain (this module's `get`) — TRUSTED source
  2. Process env vars — ONLY for dev / CI / the operator manually pinning
  3. Otherwise: empty string → broker stack stays unwired

When the user POSTs new credentials via /api/settings/credentials, we
write to the keychain. Existing broker components keep running with
their old creds; the user must restart the app to apply changes (a
one-line endpoint can trigger a soft restart, but we keep the explicit
relaunch as the safer default).
"""
from __future__ import annotations

import sys
from dataclasses import dataclass

import structlog

log = structlog.get_logger("secrets")
SERVICE_ID = "com.tra-trading.desktop"


# Canonical credential keys. Anything not in this list is rejected by the API.
#
# P.91 — TWO Alpaca slots, venue derived from MODE (never from a flag):
#   alpaca_key / alpaca_secret            → the PAPER account key (paper=True)
#   alpaca_live_key / alpaca_live_secret  → the LIVE account key  (paper=False)
# Alpaca issues distinct keypairs per venue, so a wrong-venue order is
# structurally impossible: PAPER only ever reads the paper slot (or the
# bundled paper key), LIVE only ever reads the live slot. The old
# free-standing `alpaca_paper` flag (which let mode=PAPER route REAL orders
# to the live host, and mode=LIVE route to paper-api) is RETIRED — see
# `CRED_NAMES_RETIRED` + `migrate_retired_credentials()`.
CRED_NAMES = (
    "alpaca_key",
    "alpaca_secret",
    "alpaca_live_key",
    "alpaca_live_secret",
    "alpaca_data_plan",      # "BASIC" | "ALGO_TRADER_PLUS" | "ELITE"
    "anthropic_key",
    "finnhub_key",
    "polygon_news_key",
    "flexis_key",
    # P.21.F5 — alert routing for breaker fires + kill switch + decay flags.
    "slack_alerts_webhook",  # incoming-webhook URL
    "email_alerts_to",       # comma-separated email list
    # P.58.C — SMTP sender for emailing the end-of-day reports. The
    # operator stores their sending Gmail + an App Password (NOT their
    # normal password — Gmail blocks that for SMTP). Both live in the OS
    # keychain, never logged.
    "smtp_user",             # sending email address (e.g. contact1@example.com)
    "smtp_password",         # Gmail App Password (16 chars)
    # P.100 — ntfy push (free, no account). The app POSTs to
    # `<server>/<topic>`; the phone app subscribes to the topic. On a public
    # server the TOPIC is the only secret: anyone who learns it can read the
    # alerts AND send convincing fakes — hence NO_PREVIEW_NAMES below.
    "ntfy_topic",            # e.g. "tra-7f3c9a12e0b4" (SECRET)
    "ntfy_server",           # default https://ntfy.sh (not secret)
    "ntfy_token",            # optional access token for a private server
    # P.104 — the ONLY alert path that survives this app or this machine
    # dying. Every other channel dispatches on our own event loop, so the
    # process that would send the alert is the one that stopped: all 6 host
    # crashes and 185.9 h of S3 sleep in 32 days notified nobody. This is a
    # healthchecks.io-style ping URL we GET on a timer while alive; when the
    # pings stop, THEIR server pages the operator. Secret-ish (anyone with
    # the URL can resolve the check), so it lives in the keychain.
    "external_heartbeat_url",
)

# P.91 — names that used to be accepted and may still sit in an existing
# install's keychain. They are never READ by the app anymore; `--reset` /
# `delete_all` still wipe them, and `migrate_retired_credentials()` acts on
# them exactly once at boot.
CRED_NAMES_RETIRED = (
    "alpaca_paper",          # "true" | "false" — venue now derives from MODE
)


@dataclass(slots=True)
class StoredCredential:
    name: str
    is_set: bool
    preview: str | None  # last 4 chars when set, never the full value


class KeychainIsolationError(RuntimeError):
    """P.103 — the real OS keychain was requested from a pytest process."""


def _keyring():
    """Lazy import of keyring so unit tests on systems without a backend
    (or in CI without a Secret Service) can mock this module.

    P.103 — refuses the REAL backend inside a pytest process. On the
    operator's machine that backend is Windows Credential Manager, holding
    their live Alpaca key and private alert topic. backend/tests/conftest.py
    gives every test an in-memory keychain; a probe run from anywhere else
    fails here (reads return None, writes raise) instead of touching it."""
    if "pytest" in sys.modules:
        raise KeychainIsolationError(
            "Refusing the real OS keychain from a pytest process. Run tests "
            "from backend/tests (its conftest provides an in-memory keychain)."
        )
    import keyring
    return keyring


def _qualify(tenant_id: str, name: str) -> str:
    return f"{tenant_id}:{name}"


def store(tenant_id: str, name: str, value: str) -> None:
    """Write a credential to the OS keychain. Empty `value` deletes the entry."""
    if name not in CRED_NAMES:
        raise ValueError(f"unknown credential name {name!r}")
    kr = _keyring()
    qualified = _qualify(tenant_id, name)
    if not value:
        try:
            kr.delete_password(SERVICE_ID, qualified)
            log.info("secrets.deleted", tenant=tenant_id, name=name)
        except kr.errors.PasswordDeleteError:
            pass
        return
    kr.set_password(SERVICE_ID, qualified, value)
    log.info("secrets.stored", tenant=tenant_id, name=name)


def get(tenant_id: str, name: str) -> str | None:
    """Read a credential. Returns None when absent."""
    if name not in CRED_NAMES:
        raise ValueError(f"unknown credential name {name!r}")
    try:
        kr = _keyring()
        return kr.get_password(SERVICE_ID, _qualify(tenant_id, name))
    except Exception as e:
        # Keyring backend unavailable (e.g. no SecretService daemon on Linux).
        # Caller should fall back to env vars.
        log.warning("secrets.backend_unavailable", err=str(e))
        return None


def get_raw(tenant_id: str, name: str) -> str | None:
    """P.91 — read a credential by name WITHOUT the CRED_NAMES allow-list
    (accepts retired names too). Used only by the boot migration + reset
    paths; the API keeps using the allow-listed `get()`."""
    if name not in CRED_NAMES and name not in CRED_NAMES_RETIRED:
        raise ValueError(f"unknown credential name {name!r}")
    try:
        kr = _keyring()
        return kr.get_password(SERVICE_ID, _qualify(tenant_id, name))
    except Exception as e:
        log.warning("secrets.backend_unavailable", err=str(e))
        return None


def _delete_raw(tenant_id: str, name: str) -> None:
    """Delete by name regardless of allow-list (retired names included)."""
    kr = _keyring()
    try:
        kr.delete_password(SERVICE_ID, _qualify(tenant_id, name))
        log.info("secrets.deleted", tenant=tenant_id, name=name)
    except kr.errors.PasswordDeleteError:
        pass


def migrate_retired_credentials(tenant_id: str) -> dict[str, object]:
    """P.91 — one-shot boot migration for the retired `alpaca_paper` flag.

    Behavior (deliberately conservative — never guesses a venue):
      * `alpaca_paper == "false"` AND a paper-slot key present → that key
        was being pointed at the LIVE host from the PAPER code path (the
        worst reachable pre-P.91 state). MOVE it into the LIVE slot
        (`alpaca_live_key/secret`), delete the paper slot, delete the flag.
        The key is now gated behind every LIVE check instead of trading
        real money through the PAPER path.
      * `alpaca_paper == "true"` / anything else → just delete the flag
        (the paper slot already means paper=True under the new model).
      * flag absent → no-op.
    Returns a small dict describing what happened (never the key material)
    so lifespan can audit + surface a one-time banner.
    """
    out: dict[str, object] = {"migrated": False, "moved_to_live_slot": False,
                              "flag_removed": False, "note": None}
    try:
        raw = get_raw(tenant_id, "alpaca_paper")
    except Exception:
        return out
    if not raw:
        return out
    flag = (raw or "").strip().lower()
    try:
        if flag == "false":
            k = get(tenant_id, "alpaca_key") or ""
            s = get(tenant_id, "alpaca_secret") or ""
            live_k = get(tenant_id, "alpaca_live_key") or ""
            if k and s and not live_k:
                store(tenant_id, "alpaca_live_key", k)
                store(tenant_id, "alpaca_live_secret", s)
                store(tenant_id, "alpaca_key", "")
                store(tenant_id, "alpaca_secret", "")
                out["moved_to_live_slot"] = True
                out["note"] = (
                    "Your Alpaca key was stored with the retired 'paper=false' "
                    "flag, which meant it was being used against the LIVE "
                    "venue. It has been moved into the new LIVE account slot "
                    "(Settings → Credentials → LIVE account) and is now gated "
                    "behind every LIVE safety check. PAPER falls back to the "
                    "built-in paper key until you add a paper key."
                )
            elif k and s and live_k:
                out["note"] = (
                    "The retired 'paper=false' flag was removed. A LIVE-slot "
                    "key already exists, so the paper-slot key was left in "
                    "place and now means PAPER only."
                )
        _delete_raw(tenant_id, "alpaca_paper")
        out["flag_removed"] = True
        out["migrated"] = True
        if out["note"] is None:
            out["note"] = (
                "The retired 'alpaca_paper' flag was removed — the trading "
                "venue is now derived from the mode (PAPER uses the paper "
                "key slot, LIVE uses the LIVE key slot)."
            )
        log.info(
            "secrets.retired_flag_migrated",
            tenant=tenant_id,
            moved_to_live_slot=out["moved_to_live_slot"],
        )
    except Exception as e:
        log.warning("secrets.retired_flag_migration_err", err=str(e))
    return out


def get_all(tenant_id: str) -> dict[str, str]:
    """Return every set credential. Missing keys are omitted (NOT empty-stringed)."""
    out: dict[str, str] = {}
    for name in CRED_NAMES:
        v = get(tenant_id, name)
        if v:
            out[name] = v
    return out


# P.91 — values that are NOT secrets and may be echoed in full by the
# status listing (a plan name is a choice, not a credential).
#
# P.107 — the two ADDRESSES joined it. `email_alerts_to` (where critical
# alerts go) and `smtp_user` (the sending account) were masked like
# passwords, so the drawer showed "••••.com" — which cannot confirm a typo
# in the one field whose value decides whether an alert reaches a human,
# and cannot confirm which account the reports are sent FROM. The App
# Password (`smtp_password`) stays a secret; an address is not one.
NON_SECRET_NAMES = (
    "alpaca_data_plan",
    "ntfy_server",
    "email_alerts_to",
    "smtp_user",
)

# P.100 — credentials whose last four characters are themselves sensitive.
# The ntfy topic IS the credential: a four-character tail narrows a guess
# enormously, and the whole point of a long random topic is that it cannot
# be guessed. Reported as set / not set, never previewed.
NO_PREVIEW_NAMES = ("ntfy_topic", "ntfy_token")


def list_status(tenant_id: str) -> list[StoredCredential]:
    """For the Settings UI: which keys are set, with a 4-char preview only
    (non-secret choices such as the data plan are echoed in full)."""
    out: list[StoredCredential] = []
    for name in CRED_NAMES:
        v = get(tenant_id, name)
        if v:
            if name in NO_PREVIEW_NAMES:
                preview = None
            elif name in NON_SECRET_NAMES:
                preview = v
            else:
                preview = "…" + v[-4:] if len(v) >= 4 else "set"
            out.append(StoredCredential(name=name, is_set=True, preview=preview))
        else:
            out.append(StoredCredential(name=name, is_set=False, preview=None))
    return out


def delete_all(tenant_id: str) -> int:
    """Wipe every credential for a tenant (retired names included). Returns
    count of items removed."""
    n = 0
    for name in CRED_NAMES:
        if get(tenant_id, name):
            store(tenant_id, name, "")
            n += 1
    for name in CRED_NAMES_RETIRED:
        try:
            if get_raw(tenant_id, name):
                _delete_raw(tenant_id, name)
                n += 1
        except Exception:
            pass
    return n


def keychain_available() -> tuple[bool, str]:
    """Probe whether the OS keychain backend is functional.

    On Linux without a SecretService daemon, keyring falls back to a
    'fail' backend that raises on every operation. Detect that here so
    onboarding can warn the user.
    """
    try:
        kr = _keyring()
        backend = kr.get_keyring()
        backend_name = type(backend).__name__
        # The 'null' / 'fail' backends won't actually persist anything.
        if "fail" in backend_name.lower() or "null" in backend_name.lower():
            return False, f"backend={backend_name} (no working keychain)"
        # Round-trip probe.
        kr.set_password(SERVICE_ID, "_probe", "ok")
        v = kr.get_password(SERVICE_ID, "_probe")
        kr.delete_password(SERVICE_ID, "_probe")
        if v != "ok":
            return False, f"backend={backend_name} (probe round-trip failed)"
        return True, backend_name
    except Exception as e:
        return False, f"error: {e}"
