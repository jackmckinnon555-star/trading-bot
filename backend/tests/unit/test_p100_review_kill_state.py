"""P.100 review — a kill stays engaged until someone lifts it, in its own mode.

The adversarial review of p50.1 confirmed five ways the new kill machinery
could let real-money entries resume with nobody lifting the kill:

  * C02 — soft_restart started the rebuilt orchestrator BEFORE restoring the
    kill, and gate 7 read "not killed" while the switch was torn down.
  * C05 — the restore trusted only the database row; a failed persist (the
    kill switch just logs it) or a failed read lifted an engaged kill.
  * S04 — the row is one key for every mode, so pressing Start in DEMO or
    PAPER erased a LIVE kill.
  * C03 — a later -5% FLATTEN flag overwrote a longer 24h / 7-day lockout.
  * C04 — a FLATTEN firing before the open wrote a flag that expired at that
    same morning's open, blocking no session at all.
And one more real-money class (C25): the breaker's own book was not scoped to
the running mode, so the PAPER rows left open counted against the LIVE ladder.
"""
from __future__ import annotations

import inspect
import re
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from app.api.settings import _restore_kill_state, kill_row_applies_to_mode
from app.lifespan import _auto_kill_clear_decision, build_live_lock
from app.modules.executor.kill_switch import KillSwitch
from app.modules.executor.live_trading_lock import LiveTradingLock
from app.modules.risk.daily_loss_breaker import _next_session_open_utc

ET = ZoneInfo("America/New_York")


class _Repo:
    def __init__(self, data=None, *, raise_on_get=False):
        self.data = dict(data or {})
        self.raise_on_get = raise_on_get
        self.sets: list[tuple[str, object]] = []

    async def get(self, key):
        if self.raise_on_get:
            raise RuntimeError("database is locked")
        return self.data.get(key)

    async def set(self, key, value):
        self.data[key] = value
        self.sets.append((key, value))


class _Orch:
    def __init__(self):
        self.paused = False

    async def pause(self):
        self.paused = True


def _state(mode, repo):
    return SimpleNamespace(settings=SimpleNamespace(mode=mode), engine_state_repo=repo)


# ───────────────────── S04 — which mode a kill row belongs to ─────────────────────


def test_a_live_kill_belongs_to_live_only():
    row = {"killed": True, "mode": "LIVE"}
    assert kill_row_applies_to_mode(row, "LIVE")
    assert not kill_row_applies_to_mode(row, "PAPER")
    assert not kill_row_applies_to_mode(row, "DEMO")


def test_a_legacy_unstamped_kill_applies_everywhere():
    row = {"killed": True}
    for m in ("LIVE", "PAPER", "DEMO"):
        assert kill_row_applies_to_mode(row, m)


def test_a_lifted_kill_applies_nowhere():
    assert not kill_row_applies_to_mode({"killed": False, "mode": "LIVE"}, "LIVE")
    assert not kill_row_applies_to_mode(None, "LIVE")


# ───────────────────── C05 — the restore has three signals ─────────────────────


@pytest.mark.asyncio
async def test_an_in_memory_kill_survives_a_rebuild_with_no_database_row():
    ks, orch = KillSwitch(alpaca=None, mode="LIVE"), _Orch()
    await _restore_kill_state(_state("LIVE", _Repo()), ks, orch, prior_killed=True)
    assert ks.killed is True and orch.paused is True


@pytest.mark.asyncio
async def test_an_unreadable_row_fails_closed_in_live():
    ks, orch = KillSwitch(alpaca=None, mode="LIVE"), _Orch()
    await _restore_kill_state(_state("LIVE", _Repo(raise_on_get=True)), ks, orch)
    assert ks.killed is True and orch.paused is True


@pytest.mark.asyncio
async def test_an_unreadable_row_does_not_kill_paper():
    ks, orch = KillSwitch(alpaca=None, mode="PAPER"), _Orch()
    await _restore_kill_state(_state("PAPER", _Repo(raise_on_get=True)), ks, orch)
    assert ks.killed is False


@pytest.mark.asyncio
async def test_a_live_row_is_restored_into_live_but_not_into_paper():
    repo = _Repo({"kill_paused": {"killed": True, "mode": "LIVE"}})
    live_ks = KillSwitch(alpaca=None, mode="LIVE")
    await _restore_kill_state(_state("LIVE", repo), live_ks, _Orch())
    assert live_ks.killed is True
    paper_ks = KillSwitch(alpaca=None, mode="PAPER")
    await _restore_kill_state(_state("PAPER", repo), paper_ks, _Orch())
    assert paper_ks.killed is False


@pytest.mark.asyncio
async def test_an_operator_pause_survives_a_rebuild():
    repo = _Repo({"operator_paused": {"paused": True}})
    orch = _Orch()
    await _restore_kill_state(_state("PAPER", repo), KillSwitch(alpaca=None, mode="PAPER"), orch)
    assert orch.paused is True


# ───────────────────── C02 — restored BEFORE the first tick ─────────────────────


def _branch_order(src: str) -> list[tuple[int, int]]:
    starts = [m.start() for m in re.finditer(r"await orchestrator\.start\(\)", src)]
    out = []
    for st in starts:
        window = src[max(0, st - 1500):st]
        idx = window.rfind("_restore_kill_state(")
        out.append((idx, st))
    return out


def test_both_soft_restart_branches_restore_the_kill_before_starting_the_orchestrator():
    import app.api.settings as settings_mod

    src = inspect.getsource(settings_mod._soft_restart_inner)
    pairs = _branch_order(src)
    assert len(pairs) == 2, "expected exactly two orchestrator.start() calls (DEMO + PAPER/LIVE)"
    for idx, _ in pairs:
        assert idx != -1, "an orchestrator.start() is not preceded by _restore_kill_state"
    # And no late restore after the state assignments any more.
    tail = src[max(p[1] for p in pairs):]
    assert "await _restore_kill_state(state, kill_switch, orchestrator)" not in tail


def test_the_prior_kill_is_captured_before_the_teardown():
    import app.api.settings as settings_mod

    src = inspect.getsource(settings_mod._soft_restart_inner)
    # P.100 verification V10 (deliberate update) — the capture moved into the
    # `_capture_prior_kill` helper; it must still run before the teardown.
    capture = src.find("_capture_prior_kill(")
    teardown = src.find('"reconciler", "kill_switch", "engine", "orchestrator"')
    assert capture != -1 and teardown != -1 and capture < teardown


@pytest.mark.asyncio
async def test_gate_seven_fails_closed_while_a_soft_restart_is_rebuilding():
    app = SimpleNamespace(state=SimpleNamespace(
        settings=SimpleNamespace(live_trading_enabled=False),
        alpaca=None, trading_venue=None,
        kill_switch=None, soft_restart_in_progress=True,
    ))
    lock = build_live_lock(app, engine_state_repo=_Repo())
    assert await lock._engine_kill_engaged() is True
    app.state.soft_restart_in_progress = False
    assert await lock._engine_kill_engaged() is False


# ───────────────────── S04 — Start outside LIVE cannot erase a LIVE kill ─────────────────────


@pytest.mark.asyncio
async def test_persisted_kill_carries_its_mode():
    repo = _Repo()
    ks = KillSwitch(alpaca=None, mode="LIVE", engine_state_repo=repo)
    await ks._persist_kill_state("MANUAL")
    assert repo.data["kill_paused"]["mode"] == "LIVE"


@pytest.mark.asyncio
async def test_start_in_paper_leaves_a_live_kill_row_in_place():
    repo = _Repo({"kill_paused": {"killed": True, "mode": "LIVE"}})
    ks = KillSwitch(alpaca=None, mode="PAPER", engine_state_repo=repo)
    ks.restore_killed_state(True)
    await ks.reset()
    assert ks.killed is False
    assert repo.data["kill_paused"]["killed"] is True
    assert repo.sets == []


@pytest.mark.asyncio
async def test_start_in_paper_clears_a_paper_kill_row():
    repo = _Repo({"kill_paused": {"killed": True, "mode": "PAPER"}})
    ks = KillSwitch(alpaca=None, mode="PAPER", engine_state_repo=repo)
    ks.restore_killed_state(True)
    await ks.reset()
    assert repo.data["kill_paused"]["killed"] is False


@pytest.mark.asyncio
async def test_start_in_live_clears_a_live_kill_row():
    repo = _Repo({"kill_paused": {"killed": True, "mode": "LIVE"}})
    ks = KillSwitch(alpaca=None, mode="LIVE", engine_state_repo=repo)
    ks.restore_killed_state(True)
    await ks.reset()
    assert repo.data["kill_paused"]["killed"] is False


@pytest.mark.asyncio
async def test_the_whole_s04_path_leaves_live_killed():
    """Kill in LIVE → switch to DEMO → press Start → switch back to LIVE."""
    repo = _Repo()
    live = KillSwitch(alpaca=None, mode="LIVE", engine_state_repo=repo)
    await live._persist_kill_state("MANUAL")
    live.restore_killed_state(True)
    # to DEMO: a LIVE kill is not carried in (prior mode LIVE != DEMO) and
    # its row does not apply to DEMO.
    demo = KillSwitch(alpaca=None, mode="DEMO", engine_state_repo=repo)
    await _restore_kill_state(_state("DEMO", repo), demo, _Orch(), prior_killed=False)
    await demo.reset()  # Start pressed in DEMO
    # back to LIVE
    live2, orch = KillSwitch(alpaca=None, mode="LIVE", engine_state_repo=repo), _Orch()
    await _restore_kill_state(_state("LIVE", repo), live2, orch, prior_killed=False)
    assert live2.killed is True and orch.paused is True


def test_a_boot_in_demo_never_sweeps_a_live_kill():
    clear, _ = _auto_kill_clear_decision("DEMO", {"killed": True, "mode": "LIVE", "reason": "MANUAL"})
    assert clear is False
    clear, _ = _auto_kill_clear_decision("DEMO", {"killed": True, "reason": "drawdown_kill"})
    assert clear is True  # an unstamped DEMO-era kill still sweeps


# ───────────────────── C03 — a flag write never shortens a lockout ─────────────────────


@pytest.fixture
def flag(tmp_path, monkeypatch):
    import app.modules.executor.live_trading_lock as ltl

    f = tmp_path / "live_trading_kill.flag"
    monkeypatch.setattr(ltl, "kill_flag_file", lambda: f)
    monkeypatch.setattr(ltl, "_kill_flag_candidates", lambda: [f])
    return f


def test_a_flatten_cannot_shorten_an_active_seven_day_lockout(flag):
    now = datetime.now(UTC)
    LiveTradingLock.write_kill_flag(until=now + timedelta(days=7), tier="KILL_7D", mode="LIVE")
    out = LiveTradingLock.write_kill_flag(until=now + timedelta(hours=18), tier="FLATTEN", mode="LIVE")
    meta = LiveTradingLock.read_kill_flag_meta()
    assert out == "kept_stricter"
    assert meta["tier"] == "KILL_7D"
    assert datetime.fromisoformat(meta["until"]) > now + timedelta(days=6)


def test_a_paper_flatten_cannot_downgrade_or_shorten_a_live_lockout(flag):
    now = datetime.now(UTC)
    LiveTradingLock.write_kill_flag(until=now + timedelta(days=7), tier="KILL_7D", mode="LIVE")
    LiveTradingLock.write_kill_flag(until=now + timedelta(hours=18), tier="FLATTEN", mode="PAPER")
    meta = LiveTradingLock.read_kill_flag_meta()
    assert meta["mode"] == "LIVE" and meta["tier"] == "KILL_7D"


def test_a_longer_lockout_replaces_a_shorter_one_and_keeps_a_live_stamp(flag):
    now = datetime.now(UTC)
    LiveTradingLock.write_kill_flag(until=now + timedelta(hours=18), tier="FLATTEN", mode="LIVE")
    out = LiveTradingLock.write_kill_flag(until=now + timedelta(days=7), tier="KILL_7D", mode="PAPER")
    meta = LiveTradingLock.read_kill_flag_meta()
    assert out == "written"
    assert meta["tier"] == "KILL_7D" and meta["mode"] == "LIVE"


def test_a_live_writer_upgrades_the_stamp_on_an_equal_or_stricter_paper_flag(flag):
    now = datetime.now(UTC)
    LiveTradingLock.write_kill_flag(until=now + timedelta(days=7), tier="KILL_7D", mode="PAPER")
    LiveTradingLock.write_kill_flag(until=now + timedelta(hours=18), tier="FLATTEN", mode="LIVE")
    meta = LiveTradingLock.read_kill_flag_meta()
    assert meta["mode"] == "LIVE" and meta["tier"] == "KILL_7D"


def test_an_unreadable_existing_flag_is_kept(flag):
    flag.write_text("garbage-without-until")
    out = LiveTradingLock.write_kill_flag(until=datetime.now(UTC) + timedelta(hours=1), tier="FLATTEN")
    assert out == "kept_stricter"
    assert flag.read_text() == "garbage-without-until"


def test_an_expired_flag_is_simply_replaced(flag):
    now = datetime.now(UTC)
    LiveTradingLock.write_kill_flag(until=now - timedelta(hours=1), tier="KILL_24H", mode="LIVE")
    assert LiveTradingLock.write_kill_flag(until=now + timedelta(hours=18), tier="FLATTEN", mode="PAPER") == "written"
    assert LiveTradingLock.read_kill_flag_meta()["tier"] == "FLATTEN"


# ───────────────────── C04 — the FLATTEN expiry covers the session ─────────────────────


def _et(y, mo, d, h, mi):
    return datetime(y, mo, d, h, mi, tzinfo=ET).astimezone(UTC)


def test_a_premarket_flatten_expires_after_that_days_session():
    tue_0810 = _et(2026, 9, 15, 8, 10)  # a Tuesday
    out = _next_session_open_utc(tue_0810).astimezone(ET)
    assert out.date().isoformat() == "2026-09-16" and (out.hour, out.minute) == (9, 30)
    assert out > datetime(2026, 9, 15, 16, 0, tzinfo=ET)


def test_an_intraday_flatten_expires_at_the_next_open():
    out = _next_session_open_utc(_et(2026, 9, 15, 11, 0)).astimezone(ET)
    assert out.date().isoformat() == "2026-09-16"


def test_a_friday_after_close_flatten_expires_monday():
    out = _next_session_open_utc(_et(2026, 9, 18, 16, 30)).astimezone(ET)
    assert out.date().isoformat() == "2026-09-21" and out.weekday() == 0


def test_a_saturday_flatten_expires_monday():
    out = _next_session_open_utc(_et(2026, 9, 19, 10, 0)).astimezone(ET)
    assert out.date().isoformat() == "2026-09-21"


# ───────────────────── C25 — the breaker's own book is mode-scoped ─────────────────────


def test_the_breaker_loop_scopes_its_own_book_and_marks_to_the_running_mode():
    import app.lifespan as lifespan_mod

    src = inspect.getsource(lifespan_mod)
    assert re.search(r"trades_repo\.list_open\(\s*source=_breaker_mode or None\s*\)", src), (
        "the breaker's own-book read is not scoped to the running mode"
    )
    # P.100 verification V09 (deliberate update) — marks are kept per mode.
    assert "session_marks_for_mode(" in src and "mode=_breaker_mode" in src, (
        "session marks are not kept per mode"
    )


@pytest.mark.asyncio
async def test_header_ignores_session_marks_from_another_mode():
    from app.modules.analytics import account_equity as ae

    today = datetime.now(ET).date().isoformat()

    class _ES:
        def __init__(self, snap):
            self.snap = snap

        async def get(self, key):
            if key == "breaker_session_unrealized":
                return self.snap
            return None

        async def set(self, key, value):
            pass

    pos = SimpleNamespace(symbol="IWM", qty="27", unrealized_pl="-100.0")

    class _Alp:
        async def get_account(self):
            return SimpleNamespace(equity=100_000.0, last_equity=100_000.0)

        async def list_positions(self):
            return [pos]

    class _Trades:
        async def list_open(self, source=None):
            return [SimpleNamespace(symbol="IWM", qty=27, source="LIVE")]

        async def realized_pnl_today(self, source=None):
            return 0.0

    settings = SimpleNamespace(mode="LIVE", account_equity_baseline_default=100_000.0)
    paper_marks = _ES({"date": today, "mode": "PAPER", "marks": {"IWM": -90.0}})
    snap = await ae.account_snapshot(
        alpaca=_Alp(), engine_state_repo=paper_marks, settings=settings, trades_repo=_Trades()
    )
    # Marks from PAPER are ignored, so the LIVE figure is not a delta against them.
    assert snap.today_unrealized_basis != "session_delta"
