"""P.79 — regression tests for the deep-audit fixes.

Covers the highest-value confirmed findings:
  R1/R3 — DrawdownThrottle no longer inert on a real sub-baseline account,
          and never mixes real + fallback bases in the series.
  R2    — TrackRecordWriter skips SYNTHETIC backtest Sharpes.
  R16   — audit verify_chain is not falsely BROKEN across a month boundary.
  R6    — reconciler exit price descends into nested bracket child legs.
  R7    — conviction does not re-graduate while the recent window bleeds.
"""
from __future__ import annotations

import json
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from app.modules.risk.drawdown_throttle import (
    DEFAULT_LEVELS,
    DrawdownThrottle,
    _has_real_account_equity,
    compute_drawdown_equity,
)


def _ae(*values):
    """Rows carrying a real broker account_equity (the P.56 column)."""
    return [SimpleNamespace(account_equity=v) for v in values]


# ─────────────────────────── R1 / R3 — DrawdownThrottle ───────────────────────────


def test_r3_never_mixes_fallback_into_a_real_account_series():
    """A transient get_account failure writes account_equity=None for ONE row;
    the ~$100k fallback for it must NOT create a phantom peak above the real
    ~$92.6k series."""
    rows = [
        SimpleNamespace(account_equity=92_600.0, combined_pnl=100.0),
        SimpleNamespace(account_equity=None, combined_pnl=50.0),  # transient miss
        SimpleNamespace(account_equity=92_400.0, combined_pnl=-100.0),
    ]
    dd, peak, cur = compute_drawdown_equity(rows, starting_equity=100_000.0)
    # Peak is the real $92.6k, NOT the $100,050 fallback for the None row.
    assert peak == 92_600.0
    assert cur == 92_400.0
    assert dd == pytest.approx((92_600.0 - 92_400.0) / 92_600.0)


def test_r3_all_fallback_rows_still_use_combined_pnl_path():
    """When NO row carries real account_equity, the legacy combined_pnl path
    is unchanged."""
    rows = [SimpleNamespace(combined_pnl=v) for v in (100.0, 50.0, -100.0)]
    dd, peak, cur = compute_drawdown_equity(rows, starting_equity=10_000.0)
    assert peak == 10_100.0 and cur == 9_900.0


def test_has_real_account_equity():
    assert _has_real_account_equity(_ae(92_000.0)) is True
    assert _has_real_account_equity([SimpleNamespace(combined_pnl=5.0)]) is False
    assert _has_real_account_equity([SimpleNamespace(account_equity=None)]) is False
    assert _has_real_account_equity([SimpleNamespace(account_equity=0.0)]) is False


def test_r1_throttle_not_inert_on_real_sub_baseline_account():
    """The static-anchor min-peak guard must NOT disable the throttle on the
    real-account-equity path. A $92.6k account (below the $100k config anchor)
    that draws ~6% from its real peak must fire a tier, not STAY 'inert'."""
    t = DrawdownThrottle(
        equity_repo=None,
        engine_state_repo=None,
        mode="LIVE",  # 5/8/10 ladder — a 6% DD crosses tier-1
        starting_equity=100_000.0,
        min_peak_fraction=1.005,  # $100,500 — the anchor that used to kill it
        min_history_rows=2,
        levels=DEFAULT_LEVELS,
    )
    # Real account: peak $92,000, current $86,480 → 6.0% DD (tier-1, no kill).
    rows = _ae(92_000.0, 92_000.0, 90_000.0, 86_480.0)
    out = t.evaluate(rows, prior_state={}, current_sleeves={"A": 0.20})
    assert out.kind != "STAY"
    assert not any("peak_below_starting" in r for r in out.reasons)
    assert out.current_dd_pct == pytest.approx(0.06, abs=1e-6)


def test_r1_legacy_fallback_path_keeps_the_min_peak_guard():
    """On the legacy combined_pnl path (no real account_equity), the static
    min-peak guard still protects against firing on a tiny peak."""
    t = DrawdownThrottle(
        equity_repo=None,
        engine_state_repo=None,
        mode="LIVE",
        starting_equity=10_000.0,
        min_peak_fraction=1.005,  # peak must exceed $10,050
        min_history_rows=2,
        levels=DEFAULT_LEVELS,
    )
    rows = [SimpleNamespace(combined_pnl=30.0), SimpleNamespace(combined_pnl=-56.0)]
    out = t.evaluate(rows, prior_state={}, current_sleeves={"A": 0.20})
    assert out.kind == "STAY"
    assert any("peak_below_starting" in r for r in out.reasons)


# ─────────────────────────── R2 — synthetic Sharpe filter ───────────────────────────


def test_r2_track_record_skips_synthetic_bar_source(tmp_path):
    from app.modules.strategies.track_record_writer import TrackRecordWriter

    (tmp_path / "REAL-results.json").write_text(
        json.dumps(
            {
                "strategy_id": "PAIRS_STAT_ARB",
                "sharpe_net_annualized": 1.4,
                # P.100 B5 — `pairs_replay` is a FIXTURE source (a seeded
                # RNG instrument) and no longer counts as a baseline; this
                # case is about the `synthetic*` prefix, so use a real one.
                "bar_source": "daily_replay",
                "finished_at": "2026-01-02T00:00:00",
            }
        ),
        encoding="utf-8",
    )
    (tmp_path / "SYN-results.json").write_text(
        json.dumps(
            {
                "strategy_id": "MOMENTUM_V2",
                "sharpe_net_annualized": 3.1,  # parametric artifact
                "bar_source": "synthetic_realvol",
                "verdict": "NO_EDGE",
                "finished_at": "2026-01-02T00:00:00",
            }
        ),
        encoding="utf-8",
    )
    w = TrackRecordWriter.__new__(TrackRecordWriter)
    w.backtest_results_dir = tmp_path
    out = w._load_backtest_sharpes()
    assert out.get("PAIRS_STAT_ARB") == 1.4
    assert "MOMENTUM_V2" not in out  # synthetic Sharpe never persisted


def test_p100_b5_fixture_bar_source_is_not_a_baseline(tmp_path):
    """P.100 B5 — a SYNTHESIZED instrument (seeded RNG pairs / event
    replay) stays visible but contributes no `backtest_sharpe`."""
    from app.modules.strategies.track_record_writer import (
        TrackRecordWriter,
        load_backtest_records,
    )

    (tmp_path / "FIX-results.json").write_text(
        json.dumps(
            {
                "strategy_id": "PAIRS_STAT_ARB",
                "sharpe_net_annualized": 34.864,
                "bar_source": "pairs_replay",
                "verdict": "EDGE_DETECTED",
                "finished_at": "2026-01-02T00:00:00",
            }
        ),
        encoding="utf-8",
    )
    w = TrackRecordWriter.__new__(TrackRecordWriter)
    w.backtest_results_dir = tmp_path
    assert "PAIRS_STAT_ARB" not in w._load_backtest_sharpes()
    # ...but the record itself is still readable, and labelled.
    rec = load_backtest_records(tmp_path)["PAIRS_STAT_ARB"]
    assert rec.is_fixture is True
    assert rec.as_dict()["is_fixture"] is True


# ─────────────────────────── R16 — audit chain month boundary ───────────────────────────


def test_r16_verify_chain_ok_across_month_boundary(tmp_path):
    from app.modules.audit.audit_logger import (
        AuditLogger,
        GENESIS_HASH,
        hash_entry,
    )

    # A new month's file: its first entry's prev_hash is the PRIOR month's last
    # entry hash (restore() chains _last_hash continuously), NOT GENESIS.
    prior_month_last = "a" * 64
    assert prior_month_last != GENESIS_HASH

    def _entry(action: str, prev: str) -> dict:
        base = {
            "ts": "2026-02-01T00:00:00+00:00",
            "action": action,
            "user": "test",
            "payload": {"n": action},
            "prev_hash": prev,
        }
        base["entry_hash"] = hash_entry(base, prev)
        return base

    e1 = _entry("A", prior_month_last)
    e2 = _entry("B", e1["entry_hash"])
    path = tmp_path / "2026-02.jsonl"
    path.write_text(json.dumps(e1) + "\n" + json.dumps(e2) + "\n", encoding="utf-8")

    logger = AuditLogger(audit_dir=tmp_path)
    ok, reason = logger.verify_chain(file_path=path)
    assert ok is True, reason
    assert reason is None


def test_r16_verify_chain_still_catches_a_broken_link(tmp_path):
    from app.modules.audit.audit_logger import AuditLogger, hash_entry

    def _entry(action: str, prev: str) -> dict:
        base = {
            "ts": "2026-02-01T00:00:00+00:00",
            "action": action,
            "user": "test",
            "payload": {"n": action},
            "prev_hash": prev,
        }
        base["entry_hash"] = hash_entry(base, prev)
        return base

    e1 = _entry("A", "b" * 64)
    e2 = _entry("B", e1["entry_hash"])
    e2["prev_hash"] = "deadbeef" * 8  # tamper the link
    path = tmp_path / "2026-03.jsonl"
    path.write_text(json.dumps(e1) + "\n" + json.dumps(e2) + "\n", encoding="utf-8")

    ok, reason = AuditLogger(audit_dir=tmp_path).verify_chain(file_path=path)
    assert ok is False
    assert "prev_hash mismatch" in (reason or "")


# ─────────────────────────── R6 — nested bracket-leg exit price ───────────────────────────


def test_r6_resolve_exit_price_finds_nested_child_leg():
    from app.modules.executor.reconciler import Reconciler

    # P.90 B3 — the trade's own parent order id marks ownership (the
    # own-order filter skips unprovable orders on the shared account).
    trade = SimpleNamespace(symbol="AAPL", side="BUY", alpaca_order_id="par-1")
    # The parent bracket entry (BUY) + its filled take-profit CHILD leg (SELL).
    child = SimpleNamespace(
        symbol="AAPL", side="SELL", filled_avg_price=210.0,
        filled_at=datetime(2026, 1, 2, 15, tzinfo=UTC), submitted_at=None, legs=[],
    )
    parent = SimpleNamespace(
        id="par-1", symbol="AAPL", side="BUY", filled_avg_price=200.0,
        filled_at=datetime(2026, 1, 2, 14, tzinfo=UTC), submitted_at=None,
        legs=[child],
    )
    px = Reconciler._resolve_exit_price(trade, [parent])
    # The real close fill (the nested SELL leg) is used, not None / a quote mid.
    assert px == 210.0


def test_r6_no_close_leg_returns_none():
    from app.modules.executor.reconciler import Reconciler

    trade = SimpleNamespace(symbol="AAPL", side="BUY")
    # Only the BUY entry exists (same side as the trade) — no close fill.
    parent = SimpleNamespace(
        symbol="AAPL", side="BUY", filled_avg_price=200.0,
        filled_at=datetime(2026, 1, 2, 14, tzinfo=UTC), submitted_at=None, legs=[],
    )
    assert Reconciler._resolve_exit_price(trade, [parent]) is None


# ─────────────────────────── data-dir isolation (launch-verify safety) ───────────────────────────


def test_tra_data_dir_override_isolates_all_state(tmp_path, monkeypatch):
    """P.79 — TRA_DATA_DIR must redirect the WHOLE data dir (audit/logs/…),
    so a launch-verify instance never writes into the operator's real audit
    hash-chain. Unset → the OS per-user dir (unchanged)."""
    import importlib

    from app import paths as paths_mod
    importlib.reload(paths_mod)

    scratch = tmp_path / "scratch_state"
    monkeypatch.setenv("TRA_DATA_DIR", str(scratch))
    assert paths_mod.user_data_dir() == scratch
    assert paths_mod.audit_dir() == scratch / "audit"
    assert paths_mod.user_log_dir() == scratch / "logs"
    # The DB also lands under the isolated dir (db_path derives from it).
    assert str(scratch) in str(paths_mod.db_path())

    # P.99 — with TRA_DATA_DIR unset a pytest process refuses the real
    # per-user folder; opt in explicitly against a PATCHED default so this
    # test never touches the operator's machine state.
    import platformdirs

    monkeypatch.setattr(
        platformdirs, "user_data_dir",
        lambda *a, **k: str(tmp_path / "platform-default"),
    )
    monkeypatch.setenv("TRA_ALLOW_DEFAULT_DATA_DIR", "1")
    monkeypatch.delenv("TRA_DATA_DIR", raising=False)
    # Back to the platform dir (not the scratch path).
    assert str(scratch) not in str(paths_mod.user_data_dir())
    assert paths_mod.user_data_dir() == tmp_path / "platform-default"


# ─────────────────────────── R8 — LifecycleManager soft_restart rewire ───────────────────────────


@pytest.mark.asyncio
async def test_r8_rewire_lifecycle_manager_repoints_orchestrator_and_setter():
    """After a soft_restart the LifecycleManager must point at the REBUILT
    orchestrator and its sleeve_setter must write to the new slots — not the
    torn-down boot orchestrator (which would no-op + write false audit rows)."""
    from app.api.settings import _rewire_lifecycle_manager

    old_orch = SimpleNamespace(slots={})
    new_slot = SimpleNamespace(strategy=SimpleNamespace(sleeve_pct=1.0))
    new_orch = SimpleNamespace(slots={"PAIRS_STAT_ARB": new_slot})
    lm = SimpleNamespace(orchestrator=old_orch, sleeve_setter=None)
    state = SimpleNamespace(lifecycle_manager=lm, orchestrator=new_orch)

    _rewire_lifecycle_manager(state, new_orch)

    assert lm.orchestrator is new_orch
    # The rebuilt setter writes to the CURRENT orchestrator's slot.strategy.
    await lm.sleeve_setter("PAIRS_STAT_ARB", 0.5)
    assert new_slot.strategy.sleeve_pct == 0.5


def test_r8_rewire_is_a_safe_noop_when_no_lifecycle_manager():
    from app.api.settings import _rewire_lifecycle_manager

    state = SimpleNamespace(lifecycle_manager=None, orchestrator=SimpleNamespace())
    _rewire_lifecycle_manager(state, state.orchestrator)  # must not raise


# ─────────────────────────── R7 — conviction no-flap ───────────────────────────


class _FakeBaselineRepo:
    def __init__(self, pnls_by_sid):
        self.pnls_by_sid = pnls_by_sid

    async def list_for_strategy(self, sid, *, tenant_id="default", limit=2000):
        return [
            SimpleNamespace(status="CLOSED", pnl=p)
            for p in self.pnls_by_sid.get(sid, [])
        ]


class _FakeDB:
    def session(self):
        class _S:
            async def __aenter__(self_):  # noqa: N805
                return self_

            async def __aexit__(self_, *a):  # noqa: N805
                return False

            async def execute(self_, *a, **k):  # noqa: N805
                class _R:
                    def scalars(self__):
                        return self__

                    def all(self__):
                        return []

                return _R()

        return _S()


def _ev(gate, baseline):
    from app.modules.strategies.conviction_gate import ConvictionEvaluator

    return ConvictionEvaluator(
        gate=gate, db=_FakeDB(), baseline_repo=_FakeBaselineRepo(baseline)
    )


# Strong overall edge (n=50, clears the grad bar) + a clearly-losing recent
# window (10 trades, significant negative t).
_STRONG_OLD = [70.0, -20.0] * 25            # n=50, mean 25, PROVEN-grade
_RECENT_LOSERS = [-40.0, -35.0] * 5         # n=10, mean -37.5, t << -1


@pytest.mark.asyncio
async def test_r7_strong_overall_record_graduates_control():
    """Control: the strong overall record (no recent bleed) DOES graduate —
    so meets_bar is genuinely True for this shape."""
    from app.modules.strategies.conviction_gate import ConvictionGate

    g = ConvictionGate(mode="PAPER")
    ev = _ev(g, {"PAIRS_STAT_ARB": list(_STRONG_OLD)})
    assert await ev._evaluate_one("PAIRS_STAT_ARB", []) == "PROVEN"


@pytest.mark.asyncio
async def test_r7_locked_strategy_does_not_re_graduate_while_recently_bleeding():
    """R7 — a LOCKED (not-proven) strategy whose OVERALL record clears the bar
    but whose RECENT window is clearly losing must NOT re-graduate. Without the
    guard it flapped LOCKED<->PROVEN every 6h eval (demote on the recent bleed,
    re-graduate on the strong overall, repeat)."""
    from app.modules.strategies.conviction_gate import ConvictionGate

    g = ConvictionGate(mode="PAPER")  # PAIRS_STAT_ARB NOT in proven (LOCKED)
    ev = _ev(g, {"PAIRS_STAT_ARB": list(_RECENT_LOSERS) + list(_STRONG_OLD)})
    out = await ev._evaluate_one("PAIRS_STAT_ARB", [])
    assert out == "OBSERVING"  # recent bleed blocks re-graduation
    assert "PAIRS_STAT_ARB" not in g.proven
