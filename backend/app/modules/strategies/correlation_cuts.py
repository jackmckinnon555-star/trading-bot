"""P.101 review 5 — correlation cut levels, read the same way by every sleeve
controller.

Four controllers write a strategy's running sleeve (`slot.strategy.sleeve_pct`):
the lifecycle correlation cut, the drawdown throttle, the weekly reallocation,
and the operator's lock/unlock. The cut used to be honoured only by the
lifecycle itself and by boot/soft_restart, so a reallocation pass, a lock, an
unlock, or a throttle recovery raised a cut strategy above its cut until the
next weekly run or relaunch.

A cut is stored per strategy as ``{"level", "design", "on_lock"}``:

- ``level``  — the sleeve the cut set;
- ``design`` — the strategy's design sleeve when it was cut, so a build that
  changes the design sleeve scales the level instead of silently cancelling or
  deepening the cut;
- ``on_lock`` — the operator lock the cut halved, if it sat on one. Releasing
  that lock re-derives the cut from the restored sleeve, so the cut does not
  keep the released lock's value.

A bare number (the pre-release form) is read as a level with no design.
"""
from __future__ import annotations

from typing import Any

CUTS_KEY = "correlation_cuts_applied"
LEVELS_KEY = "correlation_cut_levels"
#: A correlation cut halves the lower-Sharpe strategy's sleeve.
CUT_FACTOR = 0.50


def design_sleeve(strategy: Any) -> float | None:
    """The class-default sleeve, or None when there is none."""
    if strategy is None:
        return None
    try:
        design = float(getattr(type(strategy), "sleeve_pct", 0.0) or 0.0)
    except (TypeError, ValueError):
        return None
    return design if design > 0 else None


def make_record(
    level: float, *, design: float | None = None, on_lock: float | None = None
) -> dict[str, Any]:
    return {
        "level": round(max(0.0, float(level)), 6),
        "design": (round(float(design), 6) if design else None),
        "on_lock": (round(float(on_lock), 6) if on_lock is not None else None),
    }


def parse_record(value: Any) -> dict[str, Any] | None:
    """A stored level in either form, normalised; None when unusable."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return {"level": float(value), "design": None, "on_lock": None} if value >= 0 else None
    if not isinstance(value, dict):
        return None
    try:
        level = float(value.get("level"))
    except (TypeError, ValueError):
        return None
    if level < 0:
        return None
    out: dict[str, Any] = {"level": level, "design": None, "on_lock": None}
    for k in ("design", "on_lock"):
        try:
            v = value.get(k)
            out[k] = float(v) if v is not None else None
        except (TypeError, ValueError):
            out[k] = None
    return out


def effective_level(record: dict[str, Any] | None, design_now: float | None) -> float | None:
    """The cap a listed cut puts on the running sleeve. A cut recorded without
    a level falls back to half the design sleeve."""
    if record is None:
        return design_now * CUT_FACTOR if design_now else None
    level = float(record["level"])
    design_then = record.get("design")
    if design_then and design_now and abs(float(design_then) - float(design_now)) > 1e-9:
        level = level * float(design_now) / float(design_then)
    return max(0.0, level)


async def read_cut_records(repo: Any) -> tuple[list[str], dict[str, dict[str, Any]]] | None:
    """(listed strategy ids, parsed records) or None when the store cannot be read."""
    if repo is None:
        return ([], {})
    try:
        cuts = await repo.get(CUTS_KEY)
        levels = await repo.get(LEVELS_KEY)
    except Exception:  # noqa: BLE001
        return None
    listed = [str(x) for x in cuts] if isinstance(cuts, list) else []
    records: dict[str, dict[str, Any]] = {}
    if isinstance(levels, dict):
        for sid, val in levels.items():
            rec = parse_record(val)
            if rec is not None:
                records[str(sid)] = rec
    return (listed, records)


async def read_cut_caps(repo: Any, slots: Any) -> dict[str, float] | None:
    """{strategy id: sleeve cap} for every listed cut, or None when unreadable."""
    got = await read_cut_records(repo)
    if got is None:
        return None
    listed, records = got
    caps: dict[str, float] = {}
    for sid in listed:
        slot = slots.get(sid) if hasattr(slots, "get") else None
        design_now = design_sleeve(getattr(slot, "strategy", None))
        cap = effective_level(records.get(sid), design_now)
        if cap is not None:
            caps[sid] = cap
    return caps
