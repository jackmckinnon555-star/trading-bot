"""P.95 P1 — the wiring check surfaces an unverified alert channel.

A verified alert channel is a HARD refusal for arming any strategy in
LIVE (`live_enable.py` ~:538). The pre-real-money audit found the
operator's machine has none: no `alert_channel_verified` row in
`engine_state`, and zero `REPORT_EMAILED` / `REPORT_EMAIL_FAILED` rows in
3,505 audit rows since 2026-04-30.

Nothing surfaced that until the operator tried to arm a strategy and got
refused. Worse, it is possible to CONNECT a live account with no alerting
at all — the refusal only guards arming — so an operator can be attached
to a real-money account with no way to hear about a kill switch or a
breaker fire when they are not looking at the dashboard.

One `WiringExpectation` fixes it, reusing the path A3 already uses: a red
gap is audited `WIRING_GAP_CRITICAL`, which is already in
`_CRITICAL_EXACT` and already fans out to the alert sink and the incident
ledger. `live_red` — amber in PAPER (where it genuinely is optional), RED
the moment the mode is LIVE.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace


from app.modules.ops.wiring_check import build_registry

_KEY = "alert_channel_verified"


class _Repo:
    def __init__(self, stamp=None):
        self._stamp = stamp

    async def get(self, key):
        return self._stamp if key == "alert_channel_verified" else None


def _state(*, stamp=None, mode="PAPER"):
    return SimpleNamespace(
        settings=SimpleNamespace(mode=mode),
        engine_state_repo=_Repo(stamp),
        alert_channel_verified=stamp,
    )


def _exp():
    match = [e for e in build_registry() if e.key == _KEY]
    assert match, (
        f"no WiringExpectation keyed {_KEY!r} — an unverified alert channel "
        "is invisible until an arming attempt is refused"
    )
    return match[0]


def test_the_expectation_exists_and_is_live_red():
    exp = _exp()
    assert exp.severity == "live_red"
    assert exp.effective_severity(_state()) == "amber"
    assert exp.effective_severity(_state(mode="LIVE")) == "red"


def test_gap_when_no_channel_has_ever_been_verified():
    """The operator's actual current state."""
    res = _exp().check(_state(stamp=None))
    assert res is not True
    assert isinstance(res, str) and res


def test_no_gap_when_a_channel_was_verified_recently():
    stamp = {"channel": "email", "at": datetime.now(UTC).isoformat()}
    assert _exp().check(_state(stamp=stamp)) is True


def test_gap_when_the_verification_has_expired():
    """The stamp expires after 7 days; a stale one is not a channel."""
    from app.modules.strategies.live_enable import ALERT_MAX_AGE_DAYS

    old = datetime.now(UTC) - timedelta(days=ALERT_MAX_AGE_DAYS + 2)
    stamp = {"channel": "email", "at": old.isoformat()}
    res = _exp().check(_state(stamp=stamp))
    assert res is not True, "an expired verification must register as a gap"


def test_a_malformed_stamp_is_a_gap_not_a_pass():
    """Fail closed on anything unparsable."""
    for bad in ("", 0, [], {"channel": "email"}, {"at": "not-a-date"}):
        res = _exp().check(_state(stamp=bad))
        assert res is not True, f"malformed stamp passed the gate: {bad!r}"
