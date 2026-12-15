"""Regime transition history — persists regime changes to regime_history.

Transitions are persisted as rows (the open row is the regime in force); a
repeat reading of the same label writes nothing.

P.98 review2 [K2] — FRESHNESS. A label is reported as `current` only while it
has been MEASURED recently: every reading (a repeat included) refreshes the
window to STALE_AFTER_CYCLES x the loop cadence that follows it (300 s in
RTH, 1800 s off-hours — `regime.loop.cadence_s`). A skipped cycle (VIX
outage, missing inputs) refreshes nothing, so after STALE_AFTER_CYCLES
unmeasured cycles `current` is None: the pre-P.98 "no label" state every gate
already treats as inert — never an invented label, never a flip. The newest
open row stays the TRANSITION ANCHOR regardless (a later reading of the same
label continues it; a different label closes it), so staleness never
rewrites the DB.

Boot: `restore(detector_enabled=...)`. With the detector OFF nothing is
restored (the loop never runs, so nothing could replace it). With it ON the
newest open row becomes the anchor and its `started_at` — the only proven
measurement time — seeds the window: a row opened minutes ago is current
until its window ends; an old row is not current until it is measured again.
"""
from __future__ import annotations

from contextlib import suppress
from datetime import UTC, datetime, timedelta

import structlog
from sqlalchemy import select, update

from app.db.models import RegimeHistoryModel
from app.modules.regime import loop as _loop
from app.modules.regime.detector import RegimeReading

log = structlog.get_logger("regime.history")

# A label nobody has measured for this many loop cycles is not current.
# A data-freshness bound — not an entry gate or a trading threshold.
STALE_AFTER_CYCLES = 3


def _as_utc(dt: datetime) -> datetime:
    """DB DateTime columns come back naive (stored as UTC)."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


class RegimeHistory:
    def __init__(self, db, *, broadcaster=None, clock=None):
        self.db = db
        self.broadcaster = broadcaster
        # Test seam: a zero-arg callable returning the current datetime.
        self._clock = clock
        self._current: RegimeHistoryModel | None = None
        self._last_reading_at: datetime | None = None
        self._fresh_until: datetime | None = None

    def _now(self) -> datetime:
        if self._clock is not None:
            return _as_utc(self._clock())
        return datetime.now(UTC)

    def _mark_measured(self, at: datetime) -> None:
        at = _as_utc(at)
        self._last_reading_at = at
        cadence = _loop.cadence_s(at.astimezone(_loop.ET))
        self._fresh_until = at + timedelta(seconds=STALE_AFTER_CYCLES * cadence)

    def clear_current(self) -> None:
        """Stop reporting a label (in-memory only). The open row stays the
        transition anchor; the DB is never written."""
        self._last_reading_at = None
        self._fresh_until = None

    async def restore(self, *, detector_enabled: bool = True) -> str | None:
        if not detector_enabled:
            self._current = None
            self.clear_current()
            log.info("regime.history_restore_skipped", reason="detector_disabled")
            return None
        async with self.db.session() as s:
            r = await s.execute(
                select(RegimeHistoryModel)
                .where(RegimeHistoryModel.ended_at.is_(None))
                .order_by(RegimeHistoryModel.started_at.desc())
                .limit(1)
            )
            row = r.scalar_one_or_none()
        self._current = row
        self.clear_current()
        if row is not None and row.started_at is not None:
            self._mark_measured(row.started_at)
        return row.regime if row else None

    async def note(self, reading: RegimeReading) -> bool:
        """Record a reading. Returns True on a transition (a new row)."""
        new_regime = reading.regime
        cur_regime = self._current.regime if self._current else None
        now = self._now()
        if new_regime == cur_regime:
            # A measurement, not a transition: refresh freshness, write nothing.
            self._mark_measured(now)
            return False

        # The market was just measured as something else — stop reporting the
        # old label FIRST, whatever happens to the write below.
        self.clear_current()
        async with self.db.session() as s:
            if self._current is not None:
                await s.execute(
                    update(RegimeHistoryModel)
                    .where(RegimeHistoryModel.id == self._current.id)
                    .values(ended_at=now)
                )
            row = RegimeHistoryModel(
                started_at=now,
                regime=new_regime,
                vix=reading.inputs.vix,
                spy_pct=reading.inputs.spy_pct,
                breadth_pct=reading.inputs.breadth_pct,
                dispersion=reading.inputs.dispersion,
            )
            s.add(row)
            await s.commit()
            # P.98 review 3 — the commit is the fact: point at the new row
            # before anything else can fail. A refresh that raised here used
            # to leave `_current` on the row this commit had just CLOSED, so
            # the next reading closed it again and inserted a duplicate open
            # row. Sessions use expire_on_commit=False, so the committed row
            # keeps its loaded attributes; the refresh is best-effort.
            self._current = row
            with suppress(Exception):
                await s.refresh(row)
        self._mark_measured(now)

        if self.broadcaster is not None:
            self.broadcaster.publish(
                "REGIME",
                {
                    "regime": new_regime,
                    "vix": reading.inputs.vix,
                    "spy_pct": reading.inputs.spy_pct,
                    "breadth_pct": reading.inputs.breadth_pct,
                    "dispersion": reading.inputs.dispersion,
                    "started_at": now.isoformat(),
                    "reason": reading.reason,
                },
            )
        log.info(
            "regime.transition",
            from_regime=cur_regime,
            to=new_regime,
            reason=reading.reason,
        )
        return True

    @property
    def current(self) -> str | None:
        """The regime label, or None when no reading is fresh enough.

        P.98 review 3 — the window is the SHORTER of the one stamped when the
        label was measured and STALE_AFTER_CYCLES × the cadence in force NOW.
        A reading taken at 09:29:59 ET was stamped with the off-hours window
        (3 × 1800 s) and kept the label current for the first 90 minutes of
        the session; from the open the RTH window (15 minutes) applies."""
        if self._current is None or self._fresh_until is None:
            return None
        now = self._now()
        if now > self._fresh_until:
            return None
        if self._last_reading_at is not None:
            cadence = _loop.cadence_s(now.astimezone(_loop.ET))
            limit = self._last_reading_at + timedelta(
                seconds=STALE_AFTER_CYCLES * cadence
            )
            if now > limit:
                return None
        return self._current.regime

    @property
    def last_reading_at(self) -> datetime | None:
        """When the regime was last measured (None before any reading)."""
        return self._last_reading_at
