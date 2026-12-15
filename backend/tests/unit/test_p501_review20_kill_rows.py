"""P.101 review 20 — kill rows carrying other modes' kills.

1. THR-R19-5 / CLM19-KILLROW-1 / R19-DEMO-RIDER-ON-LIVE-ROW — a DEMO boot
   pops DEMO's own rider from a LIVE-stamped kill row (LIVE's kill untouched);
   the S04 LIVE-stamp return used to run first, so DEMO booted killed.
2. RK19-5 — the health summary and /api/health/kill-reason explain the
   running mode's kill (its stamp or its rider), never another mode's.
3. RK19-6 — a DEMO/PAPER kill over its own mode's killed row keeps the other
   modes' kills riding on it.
4. RK19-7 — Start in LIVE with the kill row unreadable leaves the row as it
   is, and (the skeptic) the Start's audit row says the stored kill was left
   as it is, so the feed does not read "cleared" alone.

Each test fails on the pre-round-20 code unless labelled control.
"""
from __future__ import annotations

import copy
from types import SimpleNamespace
from typing import Any

import app.lifespan as lifespan_mod
import app.modules.executor.kill_switch as ks_mod
import pytest
from app.api import control as control_api
from app.api import health as health_api
from app.api.settings import kill_row_applies_to_mode
from app.lifespan import _auto_kill_clear_decision
from app.modules.executor.kill_switch import KillSwitch

from tests.unit.test_p100_kill_switch_bounded import _Broker as _P100Broker
from tests.unit.test_p100_kill_switch_bounded import _Repo
from tests.unit.test_p100_verify_kill import _ES
from tests.unit.test_p501_review7_kill import _KwLogSpy
from tests.unit.test_p501_review15_kill import _logged
from tests.unit.test_p501_review18_sleeves import _demo_launch, _kill_tier
from tests.unit.test_p501_review19_loops import _summary_state

DEMO_SWEPT = "DEMO_STUCK_KILL_CLEARED_ON_BOOT"
PAPER_SWEPT = "STUCK_AUTO_KILL_CLEARED_ON_BOOT"
KILL = "kill_paused"


@pytest.fixture(autouse=True)
def _fast(monkeypatch):
    monkeypatch.setattr(ks_mod, "KILL_FLATTEN_BUDGET_S", 60.0)
    monkeypatch.setattr(ks_mod, "KILL_REST_CONFIRM_POLL_S", 0.0)


@pytest.fixture
def kill_log(monkeypatch):
    spy = _KwLogSpy()
    monkeypatch.setattr(ks_mod, "log", spy)
    return spy


def _mode_switch(mode: str, es):
    ks = KillSwitch(  # type: ignore[arg-type]
        alpaca=_P100Broker(), trades_repo=_Repo([]), mode=mode, engine_state_repo=es,
    )
    ks._verify_delay_s = 0.0
    return ks


# ─────────── 1. a DEMO boot pops its own rider from a LIVE-stamped row ───────────

_DEMO_RIDER = {"killed": True, "reason": "operator_kill_via_ui", "ts": "2026-09-21T15:00:00+00:00"}
_PAPER_RIDER = {"killed": True, "reason": "DAILY_LOSS_5PCT", "ts": "2026-09-21T13:00:00+00:00"}
_LIVE_KILL = {
    "killed": True, "reason": "operator_kill_via_ui", "ts": "2026-09-21T14:00:00+00:00",
    "mode": "LIVE",
}
_LIVE_ROWS: dict[str, dict[str, Any]] = {
    "demo_rider": {**_LIVE_KILL, "other_modes": {"DEMO": dict(_DEMO_RIDER)}},
    "demo_and_paper_riders": {
        **_LIVE_KILL, "other_modes": {"DEMO": dict(_DEMO_RIDER), "PAPER": dict(_PAPER_RIDER)},
    },
}


@pytest.mark.parametrize("case", list(_LIVE_ROWS))
def test_a_demo_boot_clears_its_rider_on_a_live_row(case):
    """review 20 (THR-R19-5) — (True, DEMO label) for a LIVE-stamped kill
    carrying DEMO's rider; the sweep's row keeps LIVE's kill (and any PAPER
    rider) exactly. Round 19 returned False at the S04 LIVE-stamp check."""
    row = _LIVE_ROWS[case]
    assert _auto_kill_clear_decision("DEMO", copy.deepcopy(row)) == (True, DEMO_SWEPT)
    after = lifespan_mod._boot_kill_row_after_clear(
        copy.deepcopy(row), "DEMO", DEMO_SWEPT, now_iso="t9",
    )
    want = dict(_LIVE_KILL)
    if case == "demo_and_paper_riders":
        want["other_modes"] = {"PAPER": dict(_PAPER_RIDER)}
    assert after == want
    assert kill_row_applies_to_mode(after, "LIVE") is True
    assert kill_row_applies_to_mode(after, "DEMO") is False


@pytest.mark.parametrize(
    ("mode", "row", "label"),
    [
        ("DEMO", dict(_LIVE_KILL), DEMO_SWEPT),
        ("DEMO", {**_LIVE_KILL, "other_modes": {"PAPER": dict(_PAPER_RIDER)}}, DEMO_SWEPT),
        ("DEMO", {**_LIVE_KILL, "mode": "live"}, DEMO_SWEPT),
        ("PAPER", _LIVE_ROWS["demo_and_paper_riders"], PAPER_SWEPT),
    ],
    ids=["live_no_rider", "live_paper_rider_only", "live_lowercase", "paper_boot"],
)
def test_a_boot_never_clears_a_live_kill_control(mode, row, label):
    """control — without DEMO's rider a DEMO boot keeps a LIVE row (S04); a
    PAPER boot never lifts a LIVE row, its own rider included."""
    assert _auto_kill_clear_decision(mode, copy.deepcopy(row)) == (False, label)


@pytest.mark.timeout(300)
async def test_a_demo_launch_pops_its_own_rider_from_a_live_row(monkeypatch, tmp_path):
    """review 20 (THR-R19-5) — the real lifespan's DEMO launch over LIVE's
    kill with DEMO's riding on it and LIVE's DRAWDOWN_KILL tier: the row is
    LIVE's kill exactly as stored minus other_modes, LIVE's tier is kept, the
    DEMO engine boots un-killed, one sweep audit (cleared_keys
    ["kill_paused"], the prior row). Round 19 wrote nothing and DEMO booted
    killed on every launch."""
    row = _LIVE_ROWS["demo_rider"]
    tier = _kill_tier("LIVE")

    kill_after, tier_after, killed, swept = await _demo_launch(
        monkeypatch, tmp_path, kill=row, tier=tier,
    )

    assert kill_after == _LIVE_KILL
    assert kill_row_applies_to_mode(kill_after, "LIVE") is True
    assert kill_row_applies_to_mode(kill_after, "DEMO") is False
    assert tier_after == tier
    assert killed is False
    assert len(swept) == 1
    assert swept[0]["cleared_keys"] == [KILL]
    assert swept[0]["kill_paused_prior"] == row


# ─────────── 2. RK19-5 — health explains the running mode's own kill ───────────


def _killed_state(cfg_mode: str, row: Any, **switch: Any):
    async def _get(key):
        return copy.deepcopy(row) if key == KILL else None

    st = _summary_state(cfg_mode)
    kill = SimpleNamespace(killed=True, **switch)
    st.engine = SimpleNamespace(running=True, paused=False, kill=kill)
    st.kill_switch = kill
    st.engine_state_repo = SimpleNamespace(get=_get)
    return st


def _req(st):
    return SimpleNamespace(app=SimpleNamespace(state=st))


_DAILY5 = "Daily loss reached -5% — all positions flattened."
_OPERATOR = "Operator engaged the kill switch via the UI button."

# (running mode, the row, this mode's reason, decoded, its ts)
_RIDING = {
    "paper_on_a_demo_row": (
        "PAPER",
        {"killed": True, "reason": "operator_kill_via_ui", "ts": "2026-09-19T10:00:00+00:00",
         "mode": "DEMO", "other_modes": {"PAPER": dict(_PAPER_RIDER)}},
        "DAILY_LOSS_5PCT", _DAILY5, _PAPER_RIDER["ts"],
    ),
    "demo_on_a_paper_row": (
        "DEMO",
        {"killed": True, "reason": "DAILY_LOSS_5PCT", "ts": "2026-09-19T10:00:00+00:00",
         "mode": "PAPER", "other_modes": {"DEMO": dict(_DEMO_RIDER)}},
        "operator_kill_via_ui", _OPERATOR, _DEMO_RIDER["ts"],
    ),
    "paper_on_a_live_row": (
        "PAPER",
        {**_LIVE_KILL, "other_modes": {"PAPER": dict(_PAPER_RIDER)}},
        "DAILY_LOSS_5PCT", _DAILY5, _PAPER_RIDER["ts"],
    ),
}


@pytest.mark.parametrize("case", list(_RIDING))
async def test_the_summary_explains_a_riding_kill_with_its_own_reason(case):
    """review 20 (RK19-5) — a kill riding on another mode's row: the summary's
    kill_reason / kill_reason_decoded / idle_detail are the running mode's
    rider (the switch double has no in-memory reason). Round 19 gave the
    stamp's reason (e.g. 'Operator engaged...' for PAPER's -5% kill)."""
    mode, row, reason, decoded, _ts = _RIDING[case]
    body = await health_api.build_health_summary(_killed_state(mode, row, mode=mode))
    assert body["kill_switch_engaged"] is True
    assert body["kill_reason"] == reason
    assert body["kill_reason_decoded"] == decoded
    assert body["idle_detail"] == decoded


@pytest.mark.parametrize("case", list(_RIDING))
async def test_the_kill_reason_endpoint_reports_this_modes_rider(case):
    """review 20 (RK19-5) — /api/health/kill-reason: the rider's reason,
    decoded text, ts and the running mode. Round 19 returned the stamp's
    reason, ts (days old) and mode."""
    mode, row, reason, decoded, ts = _RIDING[case]
    out = await health_api.health_kill_reason(_req(_killed_state(mode, row, mode=mode)))
    assert out == {
        "status": "ok", "killed": True, "reason": reason, "decoded": decoded,
        "ts": ts, "engaged_by": None, "mode": mode,
    }


_DEMO_ONLY_ROW = {"killed": True, "reason": "operator_kill_via_ui", "ts": "t0", "mode": "DEMO"}


async def test_a_row_with_no_kill_for_this_mode_is_not_its_reason():
    """review 20 (RK19-5) — PAPER killed in memory, the row DEMO's alone:
    the summary and the endpoint give the switch's own in-memory reason (or
    None, decoded 'reason unknown'), never DEMO's. The endpoint still reports
    the kill (the skeptic: 'killed: false' would hide the StatusCard banner
    while the engine is KILLED). Round 19 gave DEMO's operator reason in
    both."""
    st = _killed_state("PAPER", _DEMO_ONLY_ROW, mode="PAPER", _kill_reason="DAILY_LOSS_5PCT")
    body = await health_api.build_health_summary(st)
    assert body["kill_reason"] == "DAILY_LOSS_5PCT"
    assert body["kill_reason_decoded"] == _DAILY5
    assert await health_api.health_kill_reason(_req(st)) == {
        "status": "ok", "killed": True, "reason": "DAILY_LOSS_5PCT", "decoded": _DAILY5,
        "ts": None, "engaged_by": None, "mode": "PAPER",
    }

    st = _killed_state("PAPER", _DEMO_ONLY_ROW, mode="PAPER")
    body = await health_api.build_health_summary(st)
    assert body["kill_reason"] is None
    assert body["kill_reason_decoded"] == "Engine paused — reason unknown."
    assert await health_api.health_kill_reason(_req(st)) == {
        "status": "ok", "killed": True, "reason": None,
        "decoded": "Engine paused — reason unknown.",
        "ts": None, "engaged_by": None, "mode": "PAPER",
    }


@pytest.mark.parametrize("mem", ["DAILY_LOSS_7PCT", None])
async def test_a_kill_with_no_row_is_explained_by_the_switch(mem):
    """review 20 (RK19-5, the skeptic) — LIVE killed in memory and no row at
    all (its first write failed): the summary gives the switch's own reason
    and its decoded text. Round 19 gave none (the fallback sat inside the row
    guard): kill_reason None, decoded None."""
    sw = {"mode": "LIVE"}
    if mem:
        sw["_kill_reason"] = mem
    st = _killed_state("LIVE", None, **sw)
    body = await health_api.build_health_summary(st)
    assert body["kill_reason_decoded"] == health_api._decode_kill_reason(mem)
    assert body["kill_reason"] == mem


@pytest.mark.parametrize(
    ("mode", "row", "switch"),
    [
        ("LIVE", {**_LIVE_KILL, "reason": "DAILY_LOSS_7PCT",
                  "other_modes": {"PAPER": dict(_PAPER_RIDER)}}, {"mode": "LIVE"}),
        ("PAPER", {"killed": True, "reason": "DAILY_LOSS_7PCT", "ts": "t0"}, {"mode": "PAPER"}),
        ("PAPER", {"killed": True, "reason": "DAILY_LOSS_7PCT", "ts": "t0", "mode": "PAPER"}, {}),
    ],
    ids=["own_stamp_with_a_rider", "legacy_unstamped", "switch_without_a_mode"],
)
async def test_an_own_or_legacy_kill_keeps_its_reason_control(mode, row, switch):
    """control — the row's own kill (its stamp, an unstamped legacy row, or a
    switch with no mode read through the configured mode) keeps the row's
    reason in the summary and the endpoint."""
    st = _killed_state(mode, row, **switch)
    body = await health_api.build_health_summary(st)
    out = await health_api.health_kill_reason(_req(st))
    assert body["kill_reason"] == "DAILY_LOSS_7PCT"
    assert out["killed"] is True
    assert out["reason"] == "DAILY_LOSS_7PCT"
    assert out["mode"] == row.get("mode")


# ─────────── 3. RK19-6 — a kill over its own row keeps the riders ───────────

_DEMO_ROW_PAPER_RIDER = {
    "killed": True, "reason": "operator_kill_via_ui", "ts": "2026-09-21T14:00:00+00:00",
    "mode": "DEMO", "other_modes": {"PAPER": dict(_PAPER_RIDER)},
}


@pytest.mark.parametrize("path", ["start_write_failed", "restore_missed"])
async def test_a_kill_over_its_own_modes_row_keeps_the_other_modes_riding_on_it(kill_log, path):
    """review 20 (RK19-6) — the row is DEMO's kill with PAPER's riding on it
    and the DEMO switch is un-killed in memory (Start's write failed, or the
    restore missed the row). A DEMO kill keeps PAPER's rider: PAPER still
    reads as killed; kill.persist_kept_other_mode_kills is logged. Round 19
    wrote a fresh row without other_modes, and PAPER started un-killed."""
    es = _ES(kill_paused=copy.deepcopy(_DEMO_ROW_PAPER_RIDER))
    demo = _mode_switch("DEMO", es)
    if path == "start_write_failed":
        demo.restore_killed_state(True, "operator_kill_via_ui")
        es.fail_set = True
        await demo.reset()
        es.fail_set = False
        assert demo.killed is False
        assert es.d[KILL] == _DEMO_ROW_PAPER_RIDER

    await demo.engage(reason="operator_kill_via_ui")

    row = es.d[KILL]
    assert kill_row_applies_to_mode(row, "PAPER") is True
    assert row["mode"] == "DEMO"
    assert row["killed"] is True
    assert row.get("other_modes") == {"PAPER": _PAPER_RIDER}
    assert kill_row_applies_to_mode(row, "DEMO") is True
    assert _logged(kill_log, "kill.persist_kept_other_mode_kills") == [
        {"mode": "DEMO", "kept": ["PAPER"]},
    ]


async def test_a_paper_kill_over_its_own_row_keeps_demos_rider(kill_log):
    """review 20 (RK19-6) — PAPER over its own killed row carrying DEMO's
    rider (and a stale PAPER key under other_modes): the new row has PAPER's
    new reason and keeps only DEMO's rider."""
    row0 = {
        "killed": True, "reason": "operator_kill_via_ui", "ts": "t0", "mode": "PAPER",
        "other_modes": {"DEMO": dict(_DEMO_RIDER), "PAPER": {"killed": True, "reason": "old"}},
    }
    es = _ES(kill_paused=copy.deepcopy(row0))
    await _mode_switch("PAPER", es).engage(reason="DAILY_LOSS_5PCT")
    row = es.d[KILL]
    assert kill_row_applies_to_mode(row, "DEMO") is True
    assert row["reason"] == "DAILY_LOSS_5PCT"
    assert row.get("other_modes") == {"DEMO": _DEMO_RIDER}


async def test_a_kill_over_its_own_row_without_riders_writes_the_fresh_row_control(kill_log):
    """control — no rider on the own-stamped row: the fresh row
    {killed, reason, ts, mode} as before, nothing kept, nothing logged."""
    es = _ES(kill_paused={"killed": True, "reason": "old", "ts": "t0", "mode": "DEMO"})
    await _mode_switch("DEMO", es).engage(reason="operator_kill_via_ui")
    row = es.d[KILL]
    assert set(row) == {"killed", "reason", "ts", "mode"}
    assert row["reason"] == "operator_kill_via_ui"
    assert "kill.persist_kept_other_mode_kills" not in kill_log.events


# ─────────── 4. RK19-7 — Start in LIVE with the row unreadable ───────────


class _ReadFailES(_ES):
    def __init__(self, **d):
        super().__init__(**d)
        self.fail_get = False

    async def get(self, k):
        if self.fail_get:
            raise RuntimeError("database is locked")
        return await super().get(k)


_UNREAD_ROWS: dict[str, dict[str, Any]] = {
    "paper_stamp": {"killed": True, "reason": "operator_kill_via_ui", "ts": "t0", "mode": "PAPER"},
    "live_row_paper_rider": {**_LIVE_KILL, "other_modes": {"PAPER": dict(_PAPER_RIDER)}},
}


@pytest.mark.parametrize("case", list(_UNREAD_ROWS))
async def test_a_live_start_with_the_row_unreadable_leaves_the_row_as_it_is(kill_log, case):
    """review 20 (RK19-7) — LIVE's switch (restored killed) is reset with the
    kill row unreadable: LIVE's in-memory kill is lifted, the row is left
    exactly as stored (PAPER's kill kept; a LIVE kill stored on it kept, so it
    re-engages at the next relaunch), kill.reset_preserved_row_unreadable is
    logged for LIVE. Round 19 wrote {killed: False, mode: LIVE}, erasing
    PAPER's kill."""
    row0 = _UNREAD_ROWS[case]
    es = _ReadFailES(kill_paused=copy.deepcopy(row0))
    live = _mode_switch("LIVE", es)
    live.restore_killed_state(True, "operator_kill_via_ui")
    es.fail_get = True

    await live.reset()

    assert live.killed is False
    assert es.d[KILL] == row0
    assert kill_row_applies_to_mode(es.d[KILL], "PAPER") is True
    assert kill_row_applies_to_mode(es.d[KILL], "LIVE") is (case == "live_row_paper_rider")
    assert [kw["mode"] for kw in _logged(kill_log, "kill.reset_preserved_row_unreadable")] == [
        "LIVE",
    ]
    assert live._reset_stored_kill_unchanged is True


async def test_a_live_start_with_the_row_readable_hands_it_to_the_rider_and_is_not_flagged(kill_log):
    """The same LIVE row readable: LIVE's Start promotes PAPER's rider to
    the row's kill, as in round 19, and the Start is not flagged as having
    left the stored kill (the new flag is what fails on round 19)."""
    es = _ReadFailES(kill_paused=copy.deepcopy(_UNREAD_ROWS["live_row_paper_rider"]))
    live = _mode_switch("LIVE", es)
    live.restore_killed_state(True, "operator_kill_via_ui")
    await live.reset()
    assert es.d[KILL] == {**_PAPER_RIDER, "mode": "PAPER"}
    assert live._reset_stored_kill_unchanged is False


class _Audit:
    def __init__(self):
        self.rows: list = []

    async def record(self, *, action, user, payload):
        self.rows.append((action, payload))


class _Orch:
    running = True

    async def resume(self):
        return None

    async def start(self):
        return None


def _start_req(ks, es):
    st = SimpleNamespace(
        orchestrator=_Orch(), kill_switch=ks, audit_logger=_Audit(), engine_state_repo=es,
    )
    return SimpleNamespace(app=SimpleNamespace(state=st)), st


@pytest.mark.parametrize("unreadable", [True, False], ids=["unreadable", "control_readable"])
async def test_a_start_that_left_the_stored_kill_says_so_in_its_audit_row(kill_log, unreadable):
    """review 20 (RK19-7, the skeptic) — the Start's KILL_SWITCH_CLEARED_API
    row carries stored_kill_row_unchanged (and the mode) when the stored kill
    could not be read, so the feed does not say "cleared" alone while a LIVE
    kill stored there comes back at the next relaunch. The readable case
    (control) carries no flag."""
    es = _ReadFailES(kill_paused=copy.deepcopy(_UNREAD_ROWS["live_row_paper_rider"]))
    live = _mode_switch("LIVE", es)
    live.restore_killed_state(True, "operator_kill_via_ui")
    es.fail_get = unreadable
    req, st = _start_req(live, es)
    out = await control_api.start(req)
    assert out["killed"] is False
    rows = [p for a, p in st.audit_logger.rows if a == "KILL_SWITCH_CLEARED_API"]
    if unreadable:
        assert rows == [
            {"via": "control_start", "stored_kill_row_unchanged": True, "mode": "LIVE"},
        ]
    else:
        assert rows == [{"via": "control_start"}]


async def test_a_start_whose_write_fails_says_so_too(kill_log):
    """review 20 — a Start whose read succeeded but whose write failed also
    left the stored kill as it was: flagged the same way."""
    es = _ES(kill_paused={"killed": True, "reason": "x", "ts": "t0", "mode": "PAPER"})
    paper = _mode_switch("PAPER", es)
    paper.restore_killed_state(True, "x")
    es.fail_set = True
    req, st = _start_req(paper, es)
    await control_api.start(req)
    rows = [p for a, p in st.audit_logger.rows if a == "KILL_SWITCH_CLEARED_API"]
    assert rows == [
        {"via": "control_start", "stored_kill_row_unchanged": True, "mode": "PAPER"},
    ]
