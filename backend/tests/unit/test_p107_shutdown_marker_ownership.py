"""P.107 — a dying instance must not erase a live instance's crash marker.

The defect (audit, 3/3 HIGH): boot writes
`clean_shutdown = {"clean": False, "pid": <me>, ...}`; teardown wrote
`{"clean": True, ...}` unconditionally, with no pid and no compare-and-set.

uvicorn closes its listening socket at the START of shutdown, so cli.py's
port guard lets a NEW instance bind and finish its ~14 s startup while the
old lifespan teardown is still draining (alert sink, adaptive.persist,
stream stops). The old process then overwrote the NEW instance's
`{clean: False, pid: <new>}` row with `{clean: True}` — and
`classify_previous_shutdown` returns None for a clean row, so the entire
restart-probe chain (P.95/P.99/P.104), the only thing that tells the
operator the bot died unattended, was silently disarmed until the next
clean cycle. The same overwrite happens on every PROCESS_DUPLICATE_LAUNCH.

The teardown now only closes a record it OWNS, and carries its pid so the
next boot can tell whose shutdown it was.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

LIFESPAN = Path(__file__).resolve().parents[2] / "app" / "lifespan.py"


def _teardown_stamp_source() -> str:
    """The teardown block that writes the clean flag."""
    src = LIFESPAN.read_text(encoding="utf-8")
    i = src.index('"clean": True')
    # Anchor on the block's own marker so the slice covers the whole
    # compare-and-set, not just the inner read.
    start = src.rindex("P.107 - COMPARE-AND-SET", 0, i) if "P.107 - COMPARE-AND-SET" in src[:i] else src.rindex("COMPARE-AND-SET", 0, i)
    end = src.index("shutdown.clean_flag_err", i)
    return src[start:end]


def test_teardown_reads_the_record_before_writing_it():
    block = _teardown_stamp_source()
    assert 'engine_state_repo.get("clean_shutdown")' in block, (
        "the teardown must READ the existing record — writing "
        "unconditionally is what erased a newer instance's crash marker"
    )


def test_teardown_compares_the_owning_pid_against_its_own():
    block = _teardown_stamp_source()
    assert "os.getpid()" in block
    # The guard: only write when the record has no pid or the pid is ours.
    assert re.search(r"_owner is not None and int\(_owner\) != _me", block), (
        "the clean stamp must be a compare-and-set on the pid"
    )


def test_a_foreign_record_is_left_alone_and_logged():
    block = _teardown_stamp_source()
    assert "shutdown.clean_flag_not_ours" in block
    # …and the write must be in the `else` of that guard, not after it.
    guard = block.index("_owner is not None")
    write = block.index('"clean": True')
    assert guard < write, "the write must be guarded, not unconditional"


def test_the_clean_record_carries_its_pid_for_the_next_boot():
    block = _teardown_stamp_source()
    clean = block[block.index('"clean": True'):]
    assert '"pid": _me' in clean, (
        "a clean row with no pid cannot be attributed, which is how the "
        "overwrite went unnoticed"
    )


def test_boot_still_stamps_its_own_pid():
    # The other half of the pair — unchanged, but the guard depends on it.
    src = LIFESPAN.read_text(encoding="utf-8")
    i = src.index('"clean": False')
    assert '"pid": os.getpid()' in src[i : i + 200]
