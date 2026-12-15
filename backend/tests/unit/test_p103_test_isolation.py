"""P.103 (G5) — no test may touch the operator's real keychain or alert channels.

Before P.103 `secrets._keyring()` returned the real `keyring` package in every
test that did not install its own fake — on the operator's machine, Windows
Credential Manager with their live Alpaca key and private ntfy topic. Every
lifespan boot and several endpoint tests read it; a critical audit raised
during a boot could push to the operator's phone.

Each test here FAILS on the pre-P.103 tree.
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest


def test_every_test_gets_an_empty_in_memory_keychain():
    from app.modules import secrets
    from tests.conftest import InMemoryTestKeyring

    kr = secrets._keyring()
    assert isinstance(kr, InMemoryTestKeyring)
    assert kr.storage == {}


def test_a_store_lands_in_the_test_keychain_and_dies_with_the_test(
    _isolated_keychain_and_alerts,
):
    from app.modules import secrets

    secrets.store("default", "ntfy_topic", "tra-test-topic-0001")
    assert secrets.get("default", "ntfy_topic") == "tra-test-topic-0001"
    assert (secrets.SERVICE_ID, "default:ntfy_topic") in _isolated_keychain_and_alerts.storage


def test_a_second_test_starts_from_an_empty_keychain_again():
    from app.modules import secrets
    from tests.conftest import InMemoryTestKeyring

    # never read before proving the store is the in-memory one
    assert isinstance(secrets._keyring(), InMemoryTestKeyring)
    assert secrets.get("default", "ntfy_topic") is None


def test_the_real_backend_is_refused_inside_pytest():
    """The unpatched `_keyring()` (a fresh copy of the module) must refuse,
    so a probe run from outside backend/tests cannot reach the real store."""
    path = Path(__file__).resolve().parents[2] / "app" / "modules" / "secrets.py"
    name = "_secrets_fresh_copy"
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod  # dataclasses resolve their module by name
    try:
        spec.loader.exec_module(mod)  # type: ignore[union-attr]
        with pytest.raises(RuntimeError, match="pytest"):
            mod._keyring()
        # reads fail closed to "not set", never to the real value
        assert mod.get("default", "alpaca_live_key") is None
    finally:
        sys.modules.pop(name, None)


def test_alert_senders_are_inert_by_default():
    from app.modules.notifier.alerts import AlertSink

    assert AlertSink._send_via_ntfy.__name__ == "_inert_ntfy"
    assert AlertSink._send_via_slack.__name__ == "_inert_slack"


def test_the_tray_toast_is_inert():
    """Control: the tray never runs under pytest, so this held before too."""
    import app.tray as tray

    assert tray.notify("title", "body") is False
