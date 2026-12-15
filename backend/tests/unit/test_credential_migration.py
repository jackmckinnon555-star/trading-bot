"""P.91 — one-shot migration of the retired `alpaca_paper` keychain flag.

The pre-P.91 app derived the trading VENUE from this free-standing flag,
so `alpaca_paper=false` + a paper-slot key meant REAL orders were being
routed through the PAPER code path (no LIVE gates, PAPER ceilings, trades
tagged PAPER). The migration moves such a key into the gated LIVE slot,
deletes the flag, and never guesses in any other case.
"""
from __future__ import annotations

import pytest

from app.modules import secrets


class _Kr:
    class errors:  # noqa: N801
        class PasswordDeleteError(Exception):
            pass

    def __init__(self):
        self.storage: dict[tuple[str, str], str] = {}

    def set_password(self, svc, user, val):
        self.storage[(svc, user)] = val

    def get_password(self, svc, user):
        return self.storage.get((svc, user))

    def delete_password(self, svc, user):
        if (svc, user) not in self.storage:
            raise self.errors.PasswordDeleteError()
        del self.storage[(svc, user)]

    def get_keyring(self):
        return self


@pytest.fixture
def kr(monkeypatch):
    k = _Kr()
    monkeypatch.setattr(secrets, "_keyring", lambda: k)
    return k


def _q(name: str) -> tuple[str, str]:
    return (secrets.SERVICE_ID, f"default:{name}")


def test_no_flag_is_a_noop(kr):
    kr.storage[_q("alpaca_key")] = "PK1"
    kr.storage[_q("alpaca_secret")] = "S1"
    out = secrets.migrate_retired_credentials("default")
    assert out["migrated"] is False
    assert kr.storage[_q("alpaca_key")] == "PK1"


def test_flag_false_moves_paper_slot_key_into_live_slot(kr):
    kr.storage[_q("alpaca_key")] = "AKLIVE"
    kr.storage[_q("alpaca_secret")] = "LIVESECRET"
    kr.storage[_q("alpaca_paper")] = "false"
    out = secrets.migrate_retired_credentials("default")
    assert out["migrated"] is True
    assert out["moved_to_live_slot"] is True
    assert out["flag_removed"] is True
    assert kr.storage[_q("alpaca_live_key")] == "AKLIVE"
    assert kr.storage[_q("alpaca_live_secret")] == "LIVESECRET"
    assert _q("alpaca_key") not in kr.storage
    assert _q("alpaca_secret") not in kr.storage
    assert _q("alpaca_paper") not in kr.storage
    # The note is operator-facing and never contains key material.
    assert "AKLIVE" not in str(out["note"])
    assert "LIVE" in str(out["note"])


def test_flag_false_but_live_slot_already_set_leaves_paper_slot(kr):
    kr.storage[_q("alpaca_key")] = "PKPAPER"
    kr.storage[_q("alpaca_secret")] = "PAPERSECRET"
    kr.storage[_q("alpaca_live_key")] = "AKLIVE"
    kr.storage[_q("alpaca_live_secret")] = "LIVESECRET"
    kr.storage[_q("alpaca_paper")] = "false"
    out = secrets.migrate_retired_credentials("default")
    assert out["migrated"] is True
    assert out["moved_to_live_slot"] is False
    assert kr.storage[_q("alpaca_key")] == "PKPAPER"
    assert kr.storage[_q("alpaca_live_key")] == "AKLIVE"
    assert _q("alpaca_paper") not in kr.storage


def test_flag_true_only_removes_the_flag(kr):
    kr.storage[_q("alpaca_key")] = "PKPAPER"
    kr.storage[_q("alpaca_secret")] = "PAPERSECRET"
    kr.storage[_q("alpaca_paper")] = "true"
    out = secrets.migrate_retired_credentials("default")
    assert out["migrated"] is True and out["moved_to_live_slot"] is False
    assert kr.storage[_q("alpaca_key")] == "PKPAPER"
    assert _q("alpaca_paper") not in kr.storage
    assert _q("alpaca_live_key") not in kr.storage


def test_migration_is_idempotent(kr):
    kr.storage[_q("alpaca_key")] = "AKLIVE"
    kr.storage[_q("alpaca_secret")] = "LIVESECRET"
    kr.storage[_q("alpaca_paper")] = "false"
    secrets.migrate_retired_credentials("default")
    second = secrets.migrate_retired_credentials("default")
    assert second["migrated"] is False
    assert kr.storage[_q("alpaca_live_key")] == "AKLIVE"


def test_retired_name_rejected_by_public_get_but_wiped_by_delete_all(kr):
    kr.storage[_q("alpaca_paper")] = "true"
    kr.storage[_q("anthropic_key")] = "sk-ant"
    with pytest.raises(ValueError):
        secrets.get("default", "alpaca_paper")
    assert secrets.get_raw("default", "alpaca_paper") == "true"
    n = secrets.delete_all("default")
    assert n == 2
    assert kr.storage == {}


def test_cred_names_lockstep_with_api_literal():
    """The CredentialIn Literal must equal CRED_NAMES (P.75 drift guard,
    re-pinned for the P.91 slot rename)."""
    from typing import get_args

    from app.api.settings import CredentialIn

    literal = CredentialIn.model_fields["name"].annotation
    assert set(get_args(literal)) == set(secrets.CRED_NAMES)
    assert "alpaca_paper" not in secrets.CRED_NAMES
    assert {"alpaca_live_key", "alpaca_live_secret"} <= set(secrets.CRED_NAMES)
