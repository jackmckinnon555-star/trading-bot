"""P.56 — account-equity baseline + live account-P&L snapshot.

The dashboard's top headline (operator chose "Both") shows:
  - total P&L  = account_equity − baseline
  - today P&L  = account_equity − last_equity   (Alpaca's prior close)

`baseline` is persisted ONCE in engine_state so the total is stable
across restarts. DEMO uses the virtual broker's starting equity;
PAPER/LIVE use `settings.account_equity_baseline_default` ($100k, the
Alpaca paper default — so a fresh operator sees their real gain
immediately). `today_pnl` is correct regardless of the baseline.

Both `AlpacaClient` and `DemoBroker` implement `get_account()`
(returning `Account{equity, last_equity}`), so this works in every
mode.
"""
from __future__ import annotations

import time
from datetime import UTC, datetime
from dataclasses import dataclass
from typing import Any

import structlog

log = structlog.get_logger("analytics.account_equity")

ENGINE_STATE_KEY = "account_equity_baseline"


class BrokerModeMismatch(ValueError):
    """P.101 review 20 — the connected broker is another mode's account (a
    mode switch still finishing). Raised by reset_baseline; the API answers
    409 with this message."""
# P.91 Batch 5 — the baseline is now MODE-KEYED:
#   {"DEMO": {"baseline": ..., "source": ..., "at": ...}, "PAPER": {...}}
# One global baseline meant a $10k real LIVE account inherited PAPER's
# $100k default and the header read -$90k on day one. The legacy single
# row (a dict with an optional "mode", or a bare float from before P.56)
# is migrated into the map on first read.
BASELINE_MAP_KEY = "account_equity_baselines"

# P.77.0 — rate-limit the get_account failure warning. The /account endpoint
# is polled every few seconds by the header, so a persistent broker error
# (the July-2026 None-equity stall logged it ×625/day) floods the log and
# buries real errors. One warning per 10 minutes keeps the outage visible.
_GET_ACCOUNT_WARN_INTERVAL_S = 600.0
_get_account_warn_last: float = 0.0


def _warn_get_account_err(err: str) -> None:
    global _get_account_warn_last
    now = time.monotonic()
    if now - _get_account_warn_last >= _GET_ACCOUNT_WARN_INTERVAL_S:
        _get_account_warn_last = now
        log.warning("account_equity.get_account_err", err=err)


@dataclass(slots=True)
class AccountSnapshot:
    available: bool
    equity: float
    last_equity: float
    baseline: float
    total_pnl: float
    today_pnl: float
    open_positions: int
    # P.65 — the bot's own trading result today, sourced from its trades,
    # shown as a second header line beneath the account-equity "today". In
    # PAPER the account-equity delta (`today_pnl`) reads $0 whenever the
    # account is flat; these surface the bot's actual activity instead.
    realized_today: float = 0.0   # sum of pnl over trades CLOSED today (ET)
    unrealized_open: float = 0.0  # live mark-to-market of currently-open positions
    bot_today: float = 0.0        # realized_today + unrealized_open
    # P.71 — the BASELINE validation-book (VIRTUAL) realized P&L, surfaced so
    # the operator's visible shadow-book trades aren't invisible to the header.
    # Kept SEPARATE from the real-account numbers above (never blended into
    # `total_pnl`/`bot_today`); `combined_today` is a clearly-labeled sum of the
    # real-capital bot result + the virtual validation book, for the "one
    # number" view only.
    baseline_realized_today: float = 0.0
    baseline_realized_total: float = 0.0
    combined_today: float = 0.0   # bot_today + baseline_realized_today
    # P.74 — resilience. When a live get_account() fails (a transient
    # broker/DNS outage — common on flaky networks), the equity figure falls
    # back to the last persisted `account_equity` snapshot (P.56, written every
    # 30 min) instead of blanking the whole header to $0. `stale=True` +
    # `equity_as_of` tell the UI to show a "last known · reconnecting" marker.
    # `equity_source`: "live" | "last_known" | "none".
    stale: bool = False
    equity_as_of: str | None = None
    equity_source: str = "live"
    # P.96 D — own-book scoping. `unrealized_open`/`bot_today` used to sum
    # EVERY position on the account, so on the shared built-in paper key a
    # line labelled "Bot" carried other installs' money (the operator's
    # header read -$1,389.02 from a position their bot did not hold — the
    # "-6,000 yet the reports show nothing" report). They now count ONLY
    # positions with an OPEN row in THIS install's book, pro-rated by own
    # qty on shared symbols, with TODAY's session delta (not lifetime open
    # P/L) — the same three P.90 fixes the daily-loss breaker already had.
    own_open_positions: int = 0   # OPEN rows in this install's book
    shared_key: bool = False      # True = built-in shared paper key
    # P.98 H — THIS system's own P&L, for the header's default view. Own book
    # = rows whose `source` is this install's mode (RECONCILED and other
    # modes' rows are not this system's). The total counts trades closed
    # since this mode's baseline anchor (the moment the whole-account total
    # counts from) plus the own book's open P/L now. None = not computable;
    # `own_total_partial` = the open P/L could not be read, so the figure is
    # closed trades only.
    own_total_pnl: float | None = None
    own_realized_since: float | None = None
    own_estimated_since: float = 0.0        # part of realized from estimated marks
    own_unrealized_lifetime: float | None = None
    own_total_since: str | None = None      # ISO anchor; None = all time
    own_total_anchor_source: str | None = None  # operator_reset | baseline_set | all_time
    own_total_partial: bool = False
    own_closed_trades_since: int = 0
    own_unpriced_closed_since: int = 0      # CLOSED rows with no pnl — not summed
    own_estimated_closed_since: int = 0
    own_entered_before_since: int = 0       # counted positions opened before the anchor
    session_date_et: str | None = None
    # How "today" treats open positions: session_delta | lifetime_no_session_marks
    # | no_open_positions | unavailable.
    today_unrealized_basis: str | None = None


def _persisted_baseline(raw: Any) -> float | None:
    if isinstance(raw, dict):
        v = raw.get("baseline")
        if isinstance(v, (int, float)) and v > 0:
            return float(v)
    elif isinstance(raw, (int, float)) and raw > 0:
        return float(raw)
    return None


def _config_default(settings) -> float:
    """The shipped fallback baseline. Returned UNPERSISTED whenever the real
    account figure could not be established, so a transient failure never
    freezes a wrong baseline into engine_state."""
    return float(
        getattr(settings, "account_equity_baseline_default", 100_000.0)
        or 100_000.0
    )


async def _read_baseline_map(engine_state_repo) -> dict[str, Any]:
    """P.91 Batch 5 — the mode-keyed map. Never raises."""
    if engine_state_repo is None:
        return {}
    try:
        raw = await engine_state_repo.get(BASELINE_MAP_KEY)
    except Exception:  # noqa: BLE001
        return {}
    return dict(raw) if isinstance(raw, dict) else {}


async def _persist_baseline(
    engine_state_repo,
    mode: str,
    baseline: float,
    *,
    source: str,
    reset: bool = False,
) -> None:
    """Write ONE mode entry into the map, preserving the others (a PAPER
    rebase must never move the LIVE headline). Best-effort."""
    if engine_state_repo is None:
        return
    try:
        cur = await _read_baseline_map(engine_state_repo)
        entry: dict[str, Any] = {
            "baseline": float(baseline),
            "source": source,
            "at": datetime.now(UTC).isoformat(),
        }
        if reset:
            entry["reset"] = True
        cur[mode] = entry
        await engine_state_repo.set(BASELINE_MAP_KEY, cur)
        log.info(
            "account_equity.baseline_set",
            baseline=baseline,
            mode=mode,
            source=source,
        )
    except Exception:  # noqa: BLE001
        pass


async def _migrate_legacy_baseline(engine_state_repo, mode: str) -> float | None:
    """Fold a pre-P.91 single-key baseline into the mode map.

    The legacy row is either `{"baseline": ..., "mode": ...}` (post-P.56)
    or a bare float (older). It belongs to whichever mode it was written
    under; when that is unknown we attribute it to the CURRENT mode --
    the only honest reading, and correct for the single-mode installs it
    came from. Returns the value only when it belongs to `mode`."""
    if engine_state_repo is None:
        return None
    try:
        raw = await engine_state_repo.get(ENGINE_STATE_KEY)
    except Exception:  # noqa: BLE001
        return None
    val = _persisted_baseline(raw)
    if val is None:
        return None
    owner = mode
    if isinstance(raw, dict):
        m = str(raw.get("mode") or "").upper()
        if m:
            owner = m
    if owner != mode:
        # Belongs to a DIFFERENT mode: file it there and let the current
        # mode resolve its own baseline from scratch.
        cur = await _read_baseline_map(engine_state_repo)
        if owner not in cur:
            await _persist_baseline(
                engine_state_repo, owner, val, source="legacy_migrated"
            )
        return None
    return val


async def get_or_init_baseline(
    *,
    engine_state_repo,
    settings,
    alpaca,
    credential_origin: str | None = None,
    persist: bool = True,
    mode: str | None = None,
) -> float:
    """Resolve THIS MODE's account baseline, persisting it on first call.

    P.91 Batch 5 — mode-keyed, and seeded from the BROKER for a real
    account. A PAPER account opened with the operator's OWN key, and any
    LIVE account, starts from its actual equity instead of the $100k
    config default (a $10k LIVE account otherwise reads -$90k on day
    one). The shared built-in PAPER key keeps the $100k default, so the
    operator's existing PAPER instance sees no change.

    Never raises. A FAILED broker read does not persist anything, so the
    real value can still be picked up on a later call rather than being
    frozen at a guess.

    P.101 review 20 — ``persist=False`` (a header / equity-curve poll during
    a soft_restart, when credential_origin and the broker are mid-rebuild)
    returns what it would persist and writes nothing; and a broker of
    ANOTHER mode (a switch still finishing) never seeds this mode's
    baseline: the config default is returned unpersisted.

    P.103 (P1) — ``mode``: the mode the caller already read (a header or
    equity-curve poll reads it ONCE and pairs this baseline with that
    mode's equity); None reads ``settings.mode`` here."""
    mode = (
        mode if mode is not None else (getattr(settings, "mode", "") or "")
    ).upper()

    # 1. Already persisted for THIS mode?
    existing = _persisted_baseline((await _read_baseline_map(engine_state_repo)).get(mode))
    if existing is not None:
        return existing

    # 1b. Legacy single-key row (pre-P.91) -> migrate in place.
    legacy = await _migrate_legacy_baseline(engine_state_repo, mode)
    if legacy is not None:
        if persist:
            await _persist_baseline(
                engine_state_repo, mode, legacy, source="legacy_migrated"
            )
        return legacy

    # P.101 review 20 — never seed this mode's baseline from another mode's
    # account (settings.mode flips before the old broker is torn down).
    from app.modules.market_data.broker_protocol import broker_mode_of

    _bm = broker_mode_of(alpaca)
    if mode and _bm is not None and _bm != mode:
        log.warning(
            "account_equity.baseline_broker_mode_mismatch",
            mode=mode,
            broker_mode=_bm,
        )
        return _config_default(settings)

    # 2. Compute.
    baseline = 0.0
    source = "config_default"
    if mode == "DEMO":
        # DemoBroker exposes its virtual starting equity.
        sb = getattr(alpaca, "_starting_equity", None)
        if isinstance(sb, (int, float)) and sb > 0:
            baseline, source = float(sb), "demo_starting_equity"
        else:
            baseline = float(getattr(settings, "demo_starting_equity", 0) or 0)
            if baseline > 0:
                source = "demo_starting_equity"
    elif mode == "LIVE" or (mode == "PAPER" and credential_origin == "user"):
        # A REAL account (the operator's own money in LIVE, or their own
        # paper account) -- seed from what the broker actually reports.
        try:
            acct = await alpaca.get_account()
            eq = float(getattr(acct, "equity", 0.0) or 0.0)
        except Exception as e:  # noqa: BLE001
            log.warning(
                "account_equity.baseline_broker_read_failed",
                mode=mode,
                err=str(e),
            )
            return _config_default(settings)
        if eq > 0:
            baseline, source = eq, "broker_equity"
        else:
            # P.91 Batch 5 review — a SUCCESSFUL read reporting zero/absent
            # equity (an unfunded live account, or the documented Alpaca
            # null-money-field response the P.77.0 coercion already had to
            # defend against) is NOT permission to stamp $100k as this
            # account's permanent baseline. Persisting here is exactly the
            # freeze the exception path above refuses; return the default
            # UNPERSISTED so the real figure is picked up on a later call.
            log.warning(
                "account_equity.baseline_broker_equity_unusable",
                mode=mode,
                equity=eq,
                note="not persisting a default over a real account",
            )
            return _config_default(settings)
    if baseline <= 0:
        # Reached only by DEMO with no virtual starting equity configured,
        # and by the shared built-in PAPER key (which intentionally keeps
        # the $100k default). The real-account paths return above rather
        # than persist a guess.
        baseline = _config_default(settings)

    # 3. Persist (best-effort).
    if persist:
        await _persist_baseline(engine_state_repo, mode, baseline, source=source)
    return baseline


async def reset_baseline(*, engine_state_repo, settings, alpaca) -> float:
    """P.65 — rebase the account baseline to the CURRENT broker equity so
    `total_pnl = equity − baseline` reads 0 from now on ("start from here").

    Returns the new baseline (the current equity). Raises only if the broker
    read fails — the caller surfaces that to the operator (never silently
    rebases to a stale/zero value).

    P.101 review 20 — refuses (BrokerModeMismatch) when the connected broker
    is another mode's account: a reset during a mode switch rebased the new
    mode's baseline on the old account's equity."""
    from app.modules.market_data.broker_protocol import broker_mode_of

    mode = (getattr(settings, "mode", "") or "").upper()
    _bm = broker_mode_of(alpaca)
    if mode and _bm is not None and _bm != mode:
        raise BrokerModeMismatch(
            f"the connected broker is the {_bm} account, not {mode} - a mode "
            "switch is still finishing; try again in a moment"
        )
    acct = await alpaca.get_account()
    equity = float(getattr(acct, "equity", 0.0) or 0.0)
    if equity <= 0:
        raise ValueError("broker equity unavailable — refusing to rebase to 0")
    # P.91 Batch 5 -- writes THIS mode entry; other modes are untouched.
    await _persist_baseline(
        engine_state_repo, mode, equity, source="operator_reset", reset=True
    )
    log.info("account_equity.baseline_reset", baseline=equity, mode=mode)
    return equity


async def apply_drawdown_anchor(
    throttle,
    *,
    engine_state_repo,
    settings,
    alpaca,
    credential_origin: str | None = None,
) -> float | None:
    """P.91 Batch 5 - point the DrawdownThrottle's starting-equity anchor at
    THIS MODE's resolved account baseline.

    Both construction sites previously anchored on the CONFIG default
    (`account_equity_baseline_default`, $100k). On a real LIVE account that
    is simply the wrong number: a $10k account would have every
    `DRAWDOWN_KILL` audit row report `absolute_loss_dollars` against a
    $100k anchor (off by 10x in a CRITICAL, hash-chained row the operator
    reads to decide what happened), and on the legacy / DEMO fallback path
    the min-peak guard would compare a real peak to an anchor it can never
    reach - the P.79 R1 failure mode, in a different mode.

    Not load-bearing on the P.69 real-account-equity path (the min-peak
    guard is skipped there and the DD math reads the broker series
    directly) - this makes the anchor and the audit arithmetic honest.

    Never raises: a failed resolution leaves the boot anchor in place.
    Returns the applied baseline, or None when nothing was applied."""
    if throttle is None:
        return None
    try:
        baseline = await get_or_init_baseline(
            engine_state_repo=engine_state_repo,
            settings=settings,
            alpaca=alpaca,
            credential_origin=credential_origin,
        )
    except Exception as e:  # noqa: BLE001
        log.warning("account_equity.drawdown_anchor_resolve_failed", err=str(e))
        return None
    if not isinstance(baseline, (int, float)) or baseline <= 0:
        return None
    try:
        prior = float(getattr(throttle, "starting_equity", 0.0) or 0.0)
        throttle.starting_equity = float(baseline)
    except Exception as e:  # noqa: BLE001
        log.warning("account_equity.drawdown_anchor_apply_failed", err=str(e))
        return None
    if abs(prior - float(baseline)) > 0.005:
        log.info(
            "account_equity.drawdown_anchor_set",
            mode=(getattr(settings, "mode", "") or "").upper(),
            prior=round(prior, 2),
            baseline=round(float(baseline), 2),
        )
    return float(baseline)


async def _latest_account_equity_scoped(repo, mode: str | None):
    """P.91 Batch 5 review — mode-scoped last-known equity, tolerant of a
    repo double that predates the `mode` kwarg (the same TypeError-fallback
    shape the reconciler uses for `list_orders(after=...)`). Production
    always takes the scoped path; only stubs fall back, and an unscoped
    read is what they had before."""
    try:
        return await repo.latest_account_equity(mode=mode)
    except TypeError:
        return await repo.latest_account_equity()


# Baseline sources whose `at` is the moment the whole-account total counts
# from: the equity the account itself reported when the entry was written.
_BASELINE_SET_AT_SOURCES = frozenset({"broker_equity", "demo_starting_equity"})


def _anchor_from_entry(entry: Any) -> tuple[datetime | None, str]:
    """P.98 H — the own-total anchor from THIS mode's baseline-map entry.

    `at` is when the entry was written. After a reset, or when the baseline
    was taken from the account's own equity, that is also the moment the
    whole-account total counts from ("operator_reset" / "baseline_set"). A
    config-default or legacy-migrated entry's `at` is only when this app
    first recorded a baseline — the whole-account total may count from
    earlier — so it is labelled "baseline_recorded". No usable stamp → all
    time, labelled."""
    if not isinstance(entry, dict) or not entry.get("at"):
        return None, "all_time"
    try:
        at = datetime.fromisoformat(str(entry["at"]))
    except ValueError:
        return None, "all_time"
    if at.tzinfo is None:
        at = at.replace(tzinfo=UTC)
    if entry.get("reset"):
        label = "operator_reset"
    elif entry.get("source") in _BASELINE_SET_AT_SOURCES:
        label = "baseline_set"
    else:
        label = "baseline_recorded"
    return at.astimezone(UTC), label


async def own_book_anchor(
    engine_state_repo, mode: str
) -> tuple[datetime | None, str]:
    """P.99 UPG-2 — the instant THIS mode's own P/L total counts from, and its
    label. The header's total and its daily bars both read it here, so the
    bars can never mute a different set of days than the total leaves out."""
    return _anchor_from_entry(
        (await _read_baseline_map(engine_state_repo)).get(mode)
    )


async def _own_book_since_anchor(
    *, trades_repo, engine_state_repo, mode: str
) -> dict[str, Any] | None:
    """P.98 H — this system's own closed book since the mode's baseline
    anchor (DB-sourced, so it survives a broker outage). None when there is
    no trade store that can scope by mode, or the read fails: the own view
    then says unavailable rather than guessing."""
    summary = getattr(trades_repo, "own_closed_summary_since", None)
    if summary is None or not mode:
        return None
    anchor, anchor_source = await own_book_anchor(engine_state_repo, mode)
    try:
        out = dict(await summary(source=mode, since=anchor))
    except Exception as e:  # noqa: BLE001
        log.warning("account_equity.own_book_read_failed", mode=mode, err=str(e))
        return None
    out["anchor"] = anchor
    out["anchor_source"] = anchor_source
    return out


def _opened_before(rows: list | None, anchor: datetime | None) -> int:
    if anchor is None:
        return 0
    cut = anchor.astimezone(UTC).replace(tzinfo=None)
    n = 0
    for t in rows or []:
        entry = getattr(t, "entry_time", None)
        if not isinstance(entry, datetime):
            continue
        if entry.tzinfo is not None:
            entry = entry.astimezone(UTC).replace(tzinfo=None)
        if entry < cut:
            n += 1
    return n


def _own_total_fields(
    own: dict[str, Any] | None,
    *,
    unrealized_lifetime: float | None,
    open_rows: list | None,
    session_date_et: str,
    today_unrealized_basis: str | None,
) -> dict[str, Any]:
    """P.98 H — the own-total fields for AccountSnapshot.

    total = own closes since the anchor + the own book's open P/L now.
    Partial when the open P/L could not be read. Positions in the figure that
    were opened before the anchor are counted in `own_entered_before_since`,
    because part of their P/L predates it — open positions only when their
    P/L is actually in the figure (not when it is partial)."""
    fields: dict[str, Any] = {
        "session_date_et": session_date_et,
        "today_unrealized_basis": today_unrealized_basis,
    }
    if own is None:
        return fields
    realized = float(own.get("realized") or 0.0)
    partial = unrealized_lifetime is None
    unreal = 0.0 if partial else float(unrealized_lifetime)
    anchor = own.get("anchor")
    fields.update(
        own_total_pnl=round(realized + unreal, 2),
        own_realized_since=round(realized, 2),
        own_estimated_since=round(float(own.get("estimated") or 0.0), 2),
        own_unrealized_lifetime=None if partial else round(unreal, 2),
        own_total_since=anchor.isoformat() if anchor is not None else None,
        own_total_anchor_source=own.get("anchor_source"),
        own_total_partial=partial,
        own_closed_trades_since=int(own.get("n_closed") or 0),
        own_unpriced_closed_since=int(own.get("n_unpriced") or 0),
        own_estimated_closed_since=int(own.get("n_estimated") or 0),
        own_entered_before_since=int(own.get("n_entered_before") or 0)
        + (0 if partial else _opened_before(open_rows, anchor)),
    )
    return fields


async def account_snapshot(
    *, alpaca, engine_state_repo, settings, trades_repo=None,
    baseline_trade_repo=None, equity_curve_repo=None,
    credential_origin: str | None = None,
    persist: bool = True,
) -> AccountSnapshot:
    """Live account P&L snapshot.

    P.74 — resilient to a transient broker outage. The DB-sourced figures
    (realized-today, the validation book) are computed regardless of the
    broker; only the live account equity needs `get_account()`. When that
    fails (a DNS/network blip — the circuit recovers, but a header poll can
    land on a bad tick) we fall back to the last persisted `account_equity`
    snapshot (P.56, written every 30 min) and flag `stale=True` so the header
    shows a "last known · reconnecting" marker instead of collapsing to $0.
    `available=False` (all zeros) only when there is NO broker AND no persisted
    snapshot — a genuinely cold start.
    """
    # ── DB-sourced figures (no broker needed — always computed) ──
    # P.75 — scope the bot's realized-today to the CURRENT mode's fills so the
    # header's "Bot · today" line reflects only real-mode trades (a same-day
    # DEMO→PAPER switch otherwise blends the morning's virtual DEMO P&L in).
    _mode = (getattr(settings, "mode", "") or "").upper()
    # P.101 review 20 — a broker of ANOTHER mode (a switch still finishing)
    # is not this mode's account: read it as no broker (the header shows the
    # last known equity, or unavailable) and persist nothing.
    from app.modules.market_data.broker_protocol import broker_mode_of

    if _mode and broker_mode_of(alpaca) not in (None, _mode):
        alpaca = None
        persist = False
    realized_today = 0.0
    if trades_repo is not None:
        try:
            realized_today = float(
                await trades_repo.realized_pnl_today(source=_mode or None)
            )
        except Exception:
            pass
    baseline_today = 0.0
    baseline_total = 0.0
    if baseline_trade_repo is not None:
        try:
            baseline_today = float(await baseline_trade_repo.realized_pnl_today())
        except Exception:
            pass
        try:
            baseline_total = float(await baseline_trade_repo.realized_pnl_total())
        except Exception:
            pass

    # P.103 (P1) — the mode read once above: a switch landing during the
    # awaits above paired the new mode's baseline with this mode's equity.
    baseline = await get_or_init_baseline(
        engine_state_repo=engine_state_repo, settings=settings, alpaca=alpaca,
        credential_origin=credential_origin, persist=persist, mode=_mode,
    )

    # P.98 H — this system's own closed book since the same anchor. Read after
    # get_or_init_baseline, so a baseline persisted just now anchors it.
    own_book = await _own_book_since_anchor(
        trades_repo=trades_repo, engine_state_repo=engine_state_repo, mode=_mode,
    )
    from zoneinfo import ZoneInfo as _ET_ZI

    session_date_et = datetime.now(_ET_ZI("America/New_York")).date().isoformat()

    # ── live broker read (equity + open positions) ──
    acct = None
    if alpaca is not None:
        try:
            acct = await alpaca.get_account()
        except Exception as e:
            _warn_get_account_err(str(e))

    if acct is not None:
        equity = float(getattr(acct, "equity", 0.0) or 0.0)
        last_equity = float(getattr(acct, "last_equity", equity) or equity)
        # P.65 — open-position count (account-wide, for the secondary
        # whole-account line) + P.96 D — the BOT's unrealized, scoped to
        # its OWN book. Best-effort; a positions read can fail
        # independently of the account read.
        open_n = 0
        own_open_n = 0
        unrealized_open = 0.0
        # P.98 H — for the this-system total: the own book's open P/L now
        # (lifetime, pro-rated; None = could not be read) and its OPEN rows.
        own_unrealized_lifetime: float | None = None
        own_open_rows: list = []
        own_rows_failed = False
        today_basis = "unavailable"
        try:
            positions = await alpaca.list_positions()
            open_n = len(positions or [])
            # P.96 D — {symbol: own_qty} from THIS install's OPEN rows —
            # the same scoping + pro-rating the daily-loss breaker uses
            # (P.90 A4: Alpaca returns ONE aggregate position per symbol
            # per account, so membership alone charges the foreign qty's
            # P/L whenever another install holds the same name).
            own_symbols: dict[str, float] = {}
            if trades_repo is not None:
                try:
                    _fn = getattr(trades_repo, "list_open", None)
                    _rows = []
                    if _fn is not None:
                        try:
                            _rows = await _fn(source=_mode or None)
                        except TypeError:
                            _rows = await _fn()
                    own_open_rows = list(_rows or [])
                    for _t in own_open_rows:
                        _sym = getattr(_t, "symbol", None)
                        if _sym:
                            own_symbols[_sym] = own_symbols.get(
                                _sym, 0.0
                            ) + abs(float(getattr(_t, "qty", 0) or 0))
                except Exception:
                    own_symbols = {}
                    own_rows_failed = True
            own_open_n = len(own_symbols)
            from app.modules.risk.daily_loss_breaker import (
                own_book_unrealized,
                session_unrealized_delta,
            )

            # P.101 review 20 — strict: an OWN position the broker returned
            # without a price or P&L makes the open P&L unknown (the header
            # reads 'closed trades only'), never a known $0. The raise lands
            # in the except below, exactly like an unreadable positions read.
            # A foreign unpriced row is still skipped.
            own_upl = own_book_unrealized(positions, own_symbols, strict=True)
            own_unrealized_lifetime = (
                None if own_rows_failed else float(sum(own_upl.values()))
            )
            # P.96 D — TODAY's session delta, not lifetime open P/L,
            # against the session-open marks the breaker already persists.
            # READ-ONLY: the breaker owns that key; a display path must
            # never mutate a risk control's state. Marks absent or stale
            # (breaker not yet run today) → {} → the FULL lifetime value
            # counts. Honest residual (P.96 review): for a position opened
            # on a PRIOR day that briefly overstates "today" until the
            # breaker's next cycle seeds fresh marks — unlike the breaker,
            # which seeds before evaluating, this path cannot seed without
            # writing risk state. Transient (≤ one breaker cycle),
            # display-only, and self-correcting; suppressing the value
            # instead would hide today-opened positions' genuine P/L.
            # P.100 review C25 — the breaker now seeds these marks from the
            # MODE-scoped own book and stamps the mode on the snapshot, so
            # the old "unscoped marks vs scoped display" residual is gone;
            # marks written for a different mode are ignored here.
            marks: dict[str, float] = {}
            if engine_state_repo is not None:
                try:
                    _snap = await engine_state_repo.get(
                        "breaker_session_unrealized"
                    )
                    if isinstance(_snap, dict):
                        from zoneinfo import ZoneInfo as _ZI

                        from app.modules.risk.daily_loss_breaker import (
                            session_marks_read,
                        )

                        _today = (
                            datetime.now(_ZI("America/New_York"))
                            .date().isoformat()
                        )
                        marks = session_marks_read(
                            _snap, day=_today, mode=(_mode or "")
                        )
                except Exception:
                    marks = {}
            unrealized_open = session_unrealized_delta(own_upl, marks)
            if not own_upl:
                today_basis = "no_open_positions"
            elif marks:
                today_basis = "session_delta"
            else:
                today_basis = "lifetime_no_session_marks"
        except Exception:
            pass
        # Deliberate P.96 scope line: `realized_today` keeps its P.65/P.75
        # meaning — the FULL lifetime P&L of trades CLOSED today (matching
        # the trade log's per-row pnl) — while only the unrealized term is
        # session-scoped. The daily-loss breaker additionally subtracts a
        # closed position's session-open mark (P.90 U2) because a risk
        # ladder needs the day's increment; the header line is labelled
        # "realized closed-trade P&L today" and deliberately is not that.
        bot_today = round(realized_today + unrealized_open, 2)
        return AccountSnapshot(
            available=True,
            equity=equity,
            last_equity=last_equity,
            baseline=baseline,
            total_pnl=round(equity - baseline, 2),
            today_pnl=round(equity - last_equity, 2),
            open_positions=open_n,
            realized_today=round(realized_today, 2),
            unrealized_open=round(unrealized_open, 2),
            bot_today=bot_today,
            baseline_realized_today=round(baseline_today, 2),
            baseline_realized_total=round(baseline_total, 2),
            combined_today=round(bot_today + baseline_today, 2),
            stale=False,
            equity_source="live",
            own_open_positions=own_open_n,
            shared_key=(credential_origin == "builtin"),
            **_own_total_fields(
                own_book,
                unrealized_lifetime=own_unrealized_lifetime,
                open_rows=own_open_rows,
                session_date_et=session_date_et,
                today_unrealized_basis=today_basis,
            ),
        )

    # ── broker unavailable: fall back to the last-known persisted equity ──
    last_known = None
    if equity_curve_repo is not None:
        try:
            # P.91 Batch 5 review — scope to THIS mode. The baseline is
            # mode-keyed; the snapshots were not, so after a PAPER -> LIVE
            # switch the newest row was a PAPER-account equity and the
            # header subtracted the LIVE baseline from it, turning a ~$0
            # reading into a large fabricated PROFIT. A row that cannot
            # prove which account it measured (pre-0023, mode NULL) is not
            # used at all: "unavailable" is honest, a wrong number is not.
            last_known = await _latest_account_equity_scoped(
                equity_curve_repo, _mode or None
            )
        except Exception:
            last_known = None

    if last_known is not None:
        equity, as_of = last_known
        # We don't know Alpaca's prior close offline, so today_pnl (an
        # account-equity delta) isn't computable — leave it 0 and let the
        # DB-sourced bot/validation lines carry "today". Open positions +
        # their unrealized aren't readable offline either — but the OWN
        # book count and the shared-key marker come from the DB / a
        # constant, not the broker, so the stale header keeps telling the
        # truth about those (P.96 review: this branch used to default them
        # to 0/False while the tooltip promised DB-sourced figures).
        own_open_n = 0
        stale_open_rows: list = []
        stale_open_read_ok = False
        if trades_repo is not None:
            try:
                _fn = getattr(trades_repo, "list_open", None)
                _rows = []
                if _fn is not None:
                    try:
                        _rows = await _fn(source=_mode or None)
                    except TypeError:
                        _rows = await _fn()
                stale_open_rows = list(_rows or [])
                stale_open_read_ok = _fn is not None
                own_open_n = len(
                    {getattr(t, "symbol", None) for t in _rows or []}
                    - {None}
                )
            except Exception:
                own_open_n = 0
        bot_today = round(realized_today, 2)
        return AccountSnapshot(
            available=True,
            equity=equity,
            last_equity=equity,
            baseline=baseline,
            total_pnl=round(equity - baseline, 2),
            today_pnl=0.0,
            open_positions=0,
            realized_today=round(realized_today, 2),
            unrealized_open=0.0,
            bot_today=bot_today,
            baseline_realized_today=round(baseline_today, 2),
            baseline_realized_total=round(baseline_total, 2),
            combined_today=round(bot_today + baseline_today, 2),
            stale=True,
            equity_as_of=as_of.isoformat() if as_of is not None else None,
            equity_source="last_known",
            own_open_positions=own_open_n,
            shared_key=(credential_origin == "builtin"),
            # Offline the open P/L cannot be read — unless the own book
            # provably holds nothing, in which case there is none to read.
            **_own_total_fields(
                own_book,
                unrealized_lifetime=(
                    0.0 if stale_open_read_ok and not stale_open_rows else None
                ),
                open_rows=stale_open_rows,
                session_date_et=session_date_et,
                today_unrealized_basis="unavailable",
            ),
        )

    # ── genuinely cold: no broker and no persisted snapshot ──
    return AccountSnapshot(
        False, 0.0, 0.0, 0.0, 0.0, 0.0, 0, equity_source="none",
        **_own_total_fields(
            own_book,
            unrealized_lifetime=None,
            open_rows=None,
            session_date_et=session_date_et,
            today_unrealized_basis=None,
        ),
    )
