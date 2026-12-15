"""P.49/P.53 — resolve the built-in Alpaca key (paper account).

The operator wants the app usable out of the box: real-time market data
in DEMO (P.49) AND paper trading in PAPER mode (P.53 — per the
operator's direction, this key is "connected to the app as a whole").
We ship a *paper-account* Alpaca key used two ways:
  - DEMO data feed: wired via `AlpacaClient(data_only=True)` — that
    client instance can never place orders.
  - PAPER trading fallback: when the operator has not saved their own
    key, `trading_credentials_for_mode` (app/api/settings.py) uses this
    key with `paper=True` forced. LIVE never uses it — it is a paper
    key and cannot trade live regardless.

SECURITY POSTURE
----------------
- Anything bundled in the PyInstaller exe is extractable in plaintext by
  anyone who installs it, so this MUST be a paper / no-real-money key.
  Worst case for an extractor is placing PAPER trades on the shared
  paper account (zero real-money exposure) — accepted per the
  operator's explicit P.53 direction; per-origin audit rows
  (`credential_origin`) keep builtin-credential trading visible.
- The secret is NEVER a Python source literal and is NEVER committed. It
  arrives one of two ways, checked in order:
    1. Env vars `TRA_BUILTIN_ALPACA_DATA_KEY` / `TRA_BUILTIN_ALPACA_DATA_SECRET`
       (dev / CI override).
    2. A bundled JSON file `builtin_data_key.json` next to this module
       (gitignored), shape: {"key": "...", "secret": "..."}. In a frozen
       PyInstaller build it lands under `<sys._MEIPASS>/app/defaults/`.
- If neither yields BOTH a key and a secret, returns (None, None) and the
  app falls back to the keyless yfinance feed exactly as before.

USER OVERRIDE
-------------
This built-in key is only consulted when the operator has NOT supplied
their own Alpaca key (lifespan computes the precedence: user key → this
built-in data key → yfinance). A user's own key always wins.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import structlog

log = structlog.get_logger("defaults.builtin_data")

_ENV_KEY = "TRA_BUILTIN_ALPACA_DATA_KEY"
_ENV_SECRET = "TRA_BUILTIN_ALPACA_DATA_SECRET"
_JSON_NAME = "builtin_data_key.json"


def _candidate_json_paths() -> list[Path]:
    """Locations to probe for the bundled key file, most-specific first.

    In a frozen build PyInstaller extracts data files under `sys._MEIPASS`;
    in a dev checkout the file (if present) sits next to this module.
    """
    out: list[Path] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        out.append(Path(meipass) / "app" / "defaults" / _JSON_NAME)
    # Dev working-tree file: skip it under pytest so the test suite stays
    # OFFLINE and never picks up a developer's bundled paper key to make
    # live Alpaca calls. Frozen builds (`_MEIPASS`) and explicit env-var
    # credentials are unaffected — tests that need a key set the env vars.
    if not os.environ.get("PYTEST_CURRENT_TEST"):
        out.append(Path(__file__).resolve().parent / _JSON_NAME)
    return out


def builtin_data_credentials() -> tuple[str | None, str | None]:
    """Return (key, secret) for the built-in DATA-only Alpaca key.

    Returns (None, None) unless BOTH a non-empty key and secret are found.
    Never raises — any failure degrades to (None, None) so DEMO falls back
    to yfinance.
    """
    # 1) Env vars (dev / CI override).
    env_key = (os.environ.get(_ENV_KEY) or "").strip()
    env_secret = (os.environ.get(_ENV_SECRET) or "").strip()
    if env_key and env_secret:
        return env_key, env_secret

    # 2) Bundled JSON file (gitignored; injected at build time).
    for path in _candidate_json_paths():
        try:
            if not path.is_file():
                continue
            data = json.loads(path.read_text(encoding="utf-8"))
            key = str(data.get("key", "")).strip()
            secret = str(data.get("secret", "")).strip()
            if key and secret:
                return key, secret
            # File present but blank/partial → not an error (example file).
            return None, None
        except Exception as e:  # malformed JSON / unreadable → log once, skip
            log.warning(
                "builtin_data.parse_failed",
                path=str(path),
                err=str(e),
            )
            continue

    return None, None


__all__ = ["builtin_data_credentials"]
