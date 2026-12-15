"""Structured logging configuration.

Three sinks (per plan §11):
  1. stdout (dev console)
  2. bot_logs DB table (rotating, 30-day retention)
  3. topic.LOGS WebSocket fanout, throttled to 50 lines/sec

Step 4 wires sink #1 only. Sinks 2 + 3 added in Step 17 once Engine + WS broadcaster exist.
"""
from __future__ import annotations

import logging
import os
import sys

import orjson
import structlog

# Per-module log level overrides (matches plan §F format reference)
LEVELS = {
    "modules.market_data": "INFO",
    "modules.market_data.alpaca_client": "INFO",
    "modules.signals": "INFO",
    "modules.signals.aggregator": "INFO",
    "modules.regime": "INFO",
    "modules.risk": "INFO",
    "modules.executor": "INFO",
    "modules.optimizer": "INFO",
    "modules.ai_lab": "INFO",
    "modules.adaptive": "INFO",
    "modules.training": "INFO",
    "modules.notifier": "INFO",
    "modules.audit": "INFO",
    "main": "INFO",
}


def setup_logging() -> None:
    """Configure structlog with JSON renderer and stdlib logger redirect."""
    level_name = os.environ.get("LOG_LEVEL", "INFO").upper()
    level = getattr(logging, level_name, logging.INFO)

    # Custom serializer that handles datetime, UUID, Decimal via orjson defaults
    def _renderer(logger, name, event_dict):
        return orjson.dumps(event_dict, default=str).decode()

    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.stdlib.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            structlog.processors.StackInfoRenderer(),
            structlog.processors.dict_tracebacks,
            _renderer,
        ],
        wrapper_class=structlog.stdlib.BoundLogger,
        logger_factory=structlog.stdlib.LoggerFactory(),
        cache_logger_on_first_use=True,
    )
    # P.41.N — defensive stream selection. In a windowed PyInstaller
    # build `sys.stdout` is None; `basicConfig` would then build a
    # StreamHandler whose first emit() raises on `None.write`. cli.py
    # rebinds the streams before importing `app.main`, but a non-cli
    # importer (bare `uvicorn app.main`, a test, a script) might not —
    # so fall back through stderr to a NullHandler-equivalent.
    _log_stream = sys.stdout if sys.stdout is not None else sys.stderr
    if _log_stream is not None:
        logging.basicConfig(stream=_log_stream, level=level, format="%(message)s")
    else:
        logging.basicConfig(
            handlers=[logging.NullHandler()], level=level, format="%(message)s"
        )
    for name, lvl in LEVELS.items():
        logging.getLogger(name).setLevel(getattr(logging, lvl, logging.INFO))
    quiet_http_client_loggers()


# P.100 verification V18 — httpx logs every request line at INFO, URL
# included ("HTTP Request: POST https://ntfy.sh/<topic> ..."). The ntfy
# topic IS the secret, so every alert push and every Test press wrote it in
# plain text to stdout and tra-trading.log. Keep these loggers at WARNING.
HTTP_CLIENT_LOGGERS = ("httpx", "httpcore")


def quiet_http_client_loggers() -> None:
    for name in HTTP_CLIENT_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)


# Helper for tests / scripts to redact secrets from log payloads
SECRET_KEYS = {"alpaca_secret", "anthropic_key", "openai_key", "ws_token", "admin_token", "password"}


def redact(payload: dict) -> dict:
    """Return a copy of payload with secret keys redacted."""
    return {k: ("***" if k.lower() in SECRET_KEYS else v) for k, v in payload.items()}
