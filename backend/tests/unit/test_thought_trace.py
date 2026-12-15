"""P.51 — ThoughtTrace unit tests.

The trace is the in-memory channel behind the dashboard's "BOT
THINKING" surface. These tests pin the ring semantics, the engine
tagging, the primary-preferred summary merge, and the TickThoughts
summary composition.
"""
from __future__ import annotations

from app.modules.strategies.thought_trace import (
    ENGINE_VAR,
    ThoughtTrace,
    TickThoughts,
    get_thought_trace,
)


def _mk(maxlen: int = 100) -> ThoughtTrace:
    return ThoughtTrace(maxlen=maxlen)


def test_record_and_snapshot_newest_first():
    tr = _mk()
    tr.record("MOMENTUM_V2", "skip", "AAPL spread 12bps > 10 cap", symbol="AAPL")
    tr.record("MOMENTUM_V2", "skip", "MSFT score 2.1 < 4.5", symbol="MSFT")
    snap = tr.snapshot(limit=10)
    assert len(snap) == 2
    assert snap[0].text.startswith("MSFT")  # newest first
    assert snap[1].symbol == "AAPL"
    assert snap[0].seq > snap[1].seq


def test_seq_monotonic_and_max_seq():
    tr = _mk()
    for i in range(5):
        tr.record("S", "info", f"t{i}")
    seqs = [t.seq for t in tr.snapshot(limit=10)]
    assert seqs == sorted(seqs, reverse=True)
    assert tr.max_seq == 5


def test_ring_eviction_at_maxlen():
    tr = _mk(maxlen=100)
    for i in range(250):
        tr.record("S", "info", f"t{i}")
    snap = tr.snapshot(limit=1000)
    assert len(snap) == 100
    assert snap[0].text == "t249"  # newest kept
    assert snap[-1].text == "t150"  # oldest evicted


def test_snapshot_filters():
    tr = _mk()
    tr.record("A", "skip", "a-skip", symbol="X")
    tr.record("B", "gate", "b-gate")
    tr.record("A", "emit", "a-emit", symbol="Y")
    assert [t.text for t in tr.snapshot(strategy="A")] == ["a-emit", "a-skip"]
    assert [t.text for t in tr.snapshot(kind="gate")] == ["b-gate"]
    assert tr.snapshot(strategy="A", kind="emit")[0].symbol == "Y"


def test_since_seq_excludes_older():
    tr = _mk()
    tr.record("S", "info", "old")
    cut = tr.max_seq
    tr.record("S", "info", "new")
    snap = tr.snapshot(since_seq=cut)
    assert [t.text for t in snap] == ["new"]


def test_engine_tagging_via_contextvar():
    tr = _mk()
    tr.record("S", "info", "from-primary")
    token = ENGINE_VAR.set("baseline")
    try:
        tr.record("S", "info", "from-baseline")
    finally:
        ENGINE_VAR.reset(token)
    tr.record("S", "info", "primary-again")
    engines = [t.engine for t in tr.snapshot(limit=10)]
    assert engines == ["primary", "baseline", "primary"]
    assert [t.engine for t in tr.snapshot(engine="baseline")] == ["baseline"]


def test_latest_summaries_prefers_primary():
    tr = _mk()
    token = ENGINE_VAR.set("baseline")
    try:
        tr.record("S", "summary", "baseline summary")
    finally:
        ENGINE_VAR.reset(token)
    # Baseline-only strategy: falls back to baseline.
    assert tr.latest_summaries()["S"].text == "baseline summary"
    # Primary summary arrives — it wins even though baseline is newer after.
    tr.record("S", "summary", "primary summary")
    token = ENGINE_VAR.set("baseline")
    try:
        tr.record("S", "summary", "baseline newer")
    finally:
        ENGINE_VAR.reset(token)
    assert tr.latest_summaries()["S"].text == "primary summary"


def test_latest_summary_survives_ring_churn():
    tr = _mk(maxlen=100)
    tr.record("S", "summary", "the summary")
    for i in range(300):  # churn the ring far past maxlen
        tr.record("S", "skip", f"noise {i}")
    assert tr.latest_summaries()["S"].text == "the summary"


def test_disabled_switch(monkeypatch):
    monkeypatch.setenv("TRA_THOUGHTS_DISABLED", "1")
    tr = ThoughtTrace(maxlen=100)
    tr.record("S", "info", "should not record")
    assert tr.snapshot() == []
    assert tr.max_seq == 0


def test_invalid_kind_coerced_to_info():
    tr = _mk()
    tr.record("S", "bogus-kind", "text")
    assert tr.snapshot()[0].kind == "info"


def test_singleton():
    assert get_thought_trace() is get_thought_trace()


# ── TickThoughts ─────────────────────────────────────────────────────


def test_tick_thoughts_blocked_summary():
    tr = _mk()
    t = TickThoughts(tr, "ORB_BREAKOUT")
    t.block("regime BEAR not in whitelist")
    t.finish()
    summaries = tr.latest_summaries()
    assert summaries["ORB_BREAKOUT"].text == "blocked: regime BEAR not in whitelist"
    # The block itself also streamed as a gate entry.
    assert tr.snapshot(kind="gate")[0].text == "regime BEAR not in whitelist"


def test_tick_thoughts_scan_skip_best_summary():
    tr = _mk()
    t = TickThoughts(tr, "MOMENTUM_V2")
    t.scanned(18)
    t.skip("AAPL", "spread", "AAPL spread 12.3bps > 10.0 cap")
    t.skip("TSLA", "spread", "TSLA spread 14.1bps > 10.0 cap")
    t.skip("MSFT", "score", "MSFT score 2.1 < 4.5")
    t.best("score", "3.1 < 4.5")
    t.finish()
    s = tr.latest_summaries()["MOMENTUM_V2"].text
    assert "scanned 18" in s
    assert "spread ×2" in s
    assert "score ×1" in s
    assert "best score 3.1 < 4.5" in s
    assert "no entry" in s
    # Full per-symbol detail streamed.
    skips = tr.snapshot(kind="skip")
    assert len(skips) == 3
    assert skips[-1].symbol == "AAPL"


def test_tick_thoughts_emit_summary():
    tr = _mk()
    t = TickThoughts(tr, "S")
    t.scanned(5)
    t.emit("NVDA", "NVDA BUY breakout confirmed")
    t.finish()
    s = tr.latest_summaries()["S"].text
    assert "emitted 1" in s
    assert "no entry" not in s
    assert tr.snapshot(kind="emit")[0].symbol == "NVDA"


def test_tick_thoughts_skip_quiet_counts_without_streaming():
    tr = _mk()
    t = TickThoughts(tr, "CALENDAR")
    for _ in range(12):
        t.skip_quiet(None, "outside entry window")
    t.finish()
    assert "outside entry window ×12" in tr.latest_summaries()["CALENDAR"].text
    # Nothing streamed for the quiet skips — only the summary entry.
    assert tr.snapshot(kind="skip") == []


def test_tick_thoughts_idle_summary():
    tr = _mk()
    t = TickThoughts(tr, "S")
    t.finish()
    assert tr.latest_summaries()["S"].text == "no entry"


# ──────────────── P.52 — consecutive-dedupe (ring noise) ────────────────


def test_identical_consecutive_summary_dedupes_ring():
    """Idle strategies repeat the same summary every ~5s — only the
    first hits the ring within the 60s window; the per-strategy line
    stays FRESH regardless."""
    tr = _mk()
    tr.record("S", "summary", "blocked: outside RTH")
    first = tr.latest_summaries()["S"]
    tr.record("S", "summary", "blocked: outside RTH")
    tr.record("S", "summary", "blocked: outside RTH")
    # Ring: exactly one entry.
    assert len(tr.snapshot(kind="summary")) == 1
    # Latest-summary line refreshed (newer seq) despite the ring skip.
    assert tr.latest_summaries()["S"].seq > first.seq


def test_identical_consecutive_gate_dedupes_ring():
    tr = _mk()
    tr.record("S", "gate", "past entry cutoff 14:30 ET")
    tr.record("S", "gate", "past entry cutoff 14:30 ET")
    assert len(tr.snapshot(kind="gate")) == 1


def test_text_change_always_streams():
    tr = _mk()
    tr.record("S", "summary", "blocked: outside RTH")
    tr.record("S", "summary", "scanned 18 · no entry")
    tr.record("S", "summary", "blocked: outside RTH")  # state flipped back
    assert len(tr.snapshot(kind="summary")) == 3


def test_dedupe_window_expires_after_60s(monkeypatch):
    # Patch the trace module's clock indirection, NOT the process-global
    # time.monotonic (pytest-timeout's timer thread + asyncio loops read
    # the global; freezing it process-wide is a hazard).
    clock = {"v": 1000.0}
    monkeypatch.setattr(
        "app.modules.strategies.thought_trace._monotonic", lambda: clock["v"]
    )
    tr = _mk()
    tr.record("S", "summary", "blocked: outside RTH")
    clock["v"] += 30.0
    tr.record("S", "summary", "blocked: outside RTH")  # inside window
    assert len(tr.snapshot(kind="summary")) == 1
    clock["v"] += 61.0
    tr.record("S", "summary", "blocked: outside RTH")  # heartbeat re-append
    assert len(tr.snapshot(kind="summary")) == 2


def test_per_symbol_skips_never_deduped():
    """The operator chose full detail — identical skip texts still
    stream (their values normally change tick-to-tick anyway)."""
    tr = _mk()
    tr.record("S", "skip", "AAPL spread 12bps > 10 cap", symbol="AAPL")
    tr.record("S", "skip", "AAPL spread 12bps > 10 cap", symbol="AAPL")
    assert len(tr.snapshot(kind="skip")) == 2


def test_dedupe_keys_are_engine_scoped():
    """Primary and baseline repeating the same text are separate keys —
    each engine gets its own first append."""
    tr = _mk()
    tr.record("S", "summary", "blocked: outside RTH")
    token = ENGINE_VAR.set("baseline")
    try:
        tr.record("S", "summary", "blocked: outside RTH")
    finally:
        ENGINE_VAR.reset(token)
    assert len(tr.snapshot(kind="summary")) == 2
