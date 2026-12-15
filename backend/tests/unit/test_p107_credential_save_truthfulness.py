"""P.107 — what the operator is told after saving a credential.

Three confirmed defects, all in `store_credentials`:

1. CRITICAL — the Anthropic auto-rebuild TEARS THE ENGINE DOWN before
   rebuilding it. When the rebuild failed, the endpoint still returned
   `ok: true` with `restart_recommended: false` and a green "engine
   rebuilt" note. The operator was told the save succeeded while NOTHING
   was trading.

2. HIGH — saving ANY alert credential cleared `alert_channel_verified`
   for EVERY channel, so saving a Slack webhook silently revoked a
   verified ntfy channel (the one gate that blocks arming in LIVE) while
   the drawer said "Credential saved."

3. HIGH/MEDIUM ×4 — the post-save note read "POST /api/control/restart to
   rewire the broker stack with new credentials" — an HTTP instruction,
   rendered as a green success, to a non-developer, while the RESTART
   ENGINE button sat directly above it.

These exercise the note/flag logic directly rather than booting the app.
"""
from __future__ import annotations

import inspect
import re

import pytest

from app.api import settings as settings_mod

SRC = inspect.getsource(settings_mod.store_credentials)


def _code_only(src: str) -> str:
    """Source with comment lines stripped — the endpoint name legitimately
    appears in the comment explaining why it was REMOVED from the operator
    text, and a naive substring check would match that."""
    return chr(10).join(
        ln for ln in src.splitlines() if not ln.lstrip().startswith("#")
    )


# ───────────── 1. the rebuild-failure lie ─────────────


def test_a_failed_rebuild_is_reported_as_failed_not_as_success():
    assert "rebuild_failed" in SRC
    # It must be derived from the rebuild NOT having rebuilt…
    assert re.search(
        r"rebuild_failed\s*=\s*bool\(\s*auto_rebuild is not None and not auto_rebuild\.get\(\"rebuilt\"\)",
        SRC,
    ), "a rebuild that did not rebuild must be treated as a failure"
    # …and it must force a restart recommendation.
    assert re.search(r"needs_restart and auto_rebuild is None\)\s*or rebuild_failed", SRC)


def test_the_failed_rebuild_note_says_nothing_is_trading():
    i = SRC.index("if rebuild_failed:")
    block = SRC[i : i + 500]
    assert "Nothing is trading" in block
    assert "RESTART ENGINE" in block


def test_the_response_carries_the_rebuild_error_for_the_ui():
    assert '"engine_rebuild_failed": rebuild_failed' in SRC
    assert '"engine_rebuild_error": rebuild_error' in SRC


# ───────────── 2. the over-broad alert revocation ─────────────


def test_the_alert_stamp_is_cleared_only_for_the_channel_that_changed():
    # The stamp holds ONE channel; clearing it unconditionally revoked a
    # channel the operator had not touched.
    assert "_written_channels" in SRC
    assert '_written_channels.add("slack")' in SRC
    assert '_written_channels.add("email")' in SRC
    assert '_written_channels.add("ntfy")' in SRC
    assert "_verified_channel in _written_channels" in SRC


def test_an_unattributable_stamp_still_fails_safe():
    # An older stamp with no `channel` field cannot be matched — it must
    # still be cleared rather than silently trusted.
    assert "not _verified_channel" in SRC


def test_the_revocation_is_reported_to_the_operator():
    assert '"alert_channel_unverified": alert_channel_unverified' in SRC


# ───────────── 3. the raw HTTP instruction ─────────────


def test_no_operator_facing_string_tells_them_to_POST_to_an_endpoint():
    # The whole class: endpoint names are not operator language.
    code = _code_only(SRC)
    assert "POST /api/control/restart" not in code
    assert "/api/control/" not in code


def test_the_restart_note_points_at_the_button_that_does_it():
    i = SRC.index("elif needs_restart:")
    block = SRC[i : i + 400]
    assert "RESTART ENGINE" in block


def test_a_machine_readable_action_is_returned_so_the_ui_can_render_a_control():
    assert '"action": (' in SRC
    assert '"restart_engine"' in SRC


# ───────────── 4. the LIVE key swapped under a running engine ─────────────


def test_swapping_the_live_key_while_in_live_is_reported():
    assert "live_key_changed_while_live" in SRC
    i = SRC.index("elif live_key_changed_while_live:")
    block = SRC[i : i + 400]
    assert "STILL CONNECTED" in block
    assert "previous live account" in block


def test_the_save_is_neither_refused_nor_silently_auto_restarted_in_live():
    # Refusing would block a key rotation; auto-restarting would tear down
    # real-money management mid-session without consent. Neither is right.
    i = SRC.index("live_key_changed_while_live = True")
    block = SRC[max(0, i - 900) : i + 300]
    assert "HTTPException" not in block
    assert "soft_restart(request)" not in block


def test_gate_two_refuses_a_stamp_that_describes_a_different_account():
    # The real safety half: the engine does not rebuild on a key swap, so
    # the running client can be on the OLD account while the stamp
    # verifies the NEW key.
    import app.lifespan as lifespan_mod

    src = inspect.getsource(lifespan_mod.build_live_lock)
    assert "verified_key_is_not_the_running_account" in src
    assert "account_last4" in src
