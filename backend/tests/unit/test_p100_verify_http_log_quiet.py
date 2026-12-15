"""P.100 verification V18 — the ntfy topic must never reach the log file.

httpx logs "HTTP Request: POST <full url>" at INFO. The topic is part of the
URL and is the channel's only secret.
"""
from __future__ import annotations

import logging

import httpx
import pytest

from app.logging_setup import HTTP_CLIENT_LOGGERS, setup_logging


def test_setup_logging_quiets_http_client_loggers():
    for name in HTTP_CLIENT_LOGGERS:
        logging.getLogger(name).setLevel(logging.NOTSET)
    setup_logging()
    for name in HTTP_CLIENT_LOGGERS:
        assert logging.getLogger(name).getEffectiveLevel() >= logging.WARNING


def test_cli_file_logging_quiets_them_in_the_frozen_build(monkeypatch, tmp_path):
    import cli

    monkeypatch.setattr(cli, "IS_FROZEN", True)

    class _P:
        @staticmethod
        def user_log_dir():
            return tmp_path

    monkeypatch.setattr(cli, "_paths_for_logging", lambda: _P)
    for name in HTTP_CLIENT_LOGGERS:
        logging.getLogger(name).setLevel(logging.NOTSET)
    root = logging.getLogger()
    before = list(root.handlers)
    try:
        cli._setup_file_logging()
        for name in HTTP_CLIENT_LOGGERS:
            assert logging.getLogger(name).getEffectiveLevel() >= logging.WARNING
    finally:
        for h in list(root.handlers):
            if h not in before:
                root.removeHandler(h)
                h.close()


@pytest.mark.asyncio
async def test_an_ntfy_push_does_not_log_the_topic(caplog):
    setup_logging()
    topic = "tra-secret-topic-abcdef0123456789"

    def _handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200)

    caplog.set_level(logging.INFO)
    async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as c:
        await c.post(f"https://ntfy.sh/{topic}", content=b"hi")
    assert topic not in caplog.text
