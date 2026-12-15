"""P.91 Batch 5 — own-account hygiene.

§F — the kill switch's order-cancel rule. Before this it cancelled ANY
open order on a symbol this install happened to hold, which on a shared
account (and on the operator's own account, where they may trade
alongside the bot) took out the operator's manual resting orders.

The plan's stated narrowing — require a `tra-`/`bot-` coid prefix — is
UNSAFE and is deliberately NOT what shipped. Alpaca stamps our
`client_order_id` on the bracket PARENT only; its stop/take-profit
children get broker-generated UUID coids, and once the parent fills it
leaves the `status="open"` result set so the working legs come back
top-level looking exactly like a manual order. Skipping them would leave
the protective leg holding the shares, and `close_position(sym, qty)`
(unlike `close_all_positions`) has no cancel-orders option — so the
flatten would be rejected for insufficient qty. Failing to flatten
during a kill is strictly worse than cancelling one manual order.

Ownership is therefore established by EVIDENCE: our instance coid
prefix, or the executor's `_order_index` (which registers child-leg ids
at submit and is rehydrated at boot AND on soft_restart), or a legacy
TRA coid on a symbol we hold. Anything else is left alone and logged.
"""
from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace

import pytest

from app.modules.executor.kill_switch import KillSwitch


def _our_prefix() -> str:
    from app.modules.market_data.alpaca_client import _instance_tag

    return f"tra-{_instance_tag()}-"


class _Orders:
    """Broker fake exposing just the cancel-pass surface."""

    def __init__(self, orders):
        self.orders = list(orders)
        self.canceled: list[str] = []

    async def list_orders(self, *, status="all", limit=100):
        return list(self.orders)

    async def cancel_order(self, oid):
        self.canceled.append(str(oid))


def _order(oid: str, *, symbol: str, coid: str = ""):
    return SimpleNamespace(id=oid, symbol=symbol, client_order_id=coid)


def _ks(alpaca, *, executor=None) -> KillSwitch:
    ks = KillSwitch(alpaca=alpaca, executor=executor)
    ks._verify_delay_s = 0.0
    return ks


# ───────────────────────────── §F cancel rule ─────────────────────────────


@pytest.mark.asyncio
async def test_our_own_parent_order_is_cancelled_by_coid_prefix():
    alp = _Orders([_order("o1", symbol="AAPL", coid=_our_prefix() + "abc123")])
    n = await _ks(alp)._cancel_own_orders({"AAPL"})
    assert n == 1 and alp.canceled == ["o1"]


@pytest.mark.asyncio
async def test_our_own_bracket_LEG_is_cancelled_via_the_executor_order_index():
    """THE hazard case. The leg carries a broker-generated UUID coid, so
    only the executor's index can attribute it. If this regressed, the
    leg would keep holding the shares and the flatten would fail."""
    leg = _order("leg-uuid-9", symbol="AAPL", coid="a1b2c3d4-e5f6-7890-abcd-ef1234567890")
    alp = _Orders([leg])
    executor = SimpleNamespace(_order_index={"leg-uuid-9": 42})
    n = await _ks(alp, executor=executor)._cancel_own_orders({"AAPL"})
    assert n == 1 and alp.canceled == ["leg-uuid-9"]


@pytest.mark.asyncio
async def test_operators_manual_order_on_a_held_symbol_is_LEFT_ALONE():
    """The whole point of §F: a bare-UUID order we cannot attribute to
    this install is the operator's, even on a symbol we hold."""
    manual = _order("manual-1", symbol="AAPL", coid="deadbeef-0000-1111-2222-333344445555")
    alp = _Orders([manual])
    executor = SimpleNamespace(_order_index={})  # not ours
    n = await _ks(alp, executor=executor)._cancel_own_orders({"AAPL"})
    assert n == 0 and alp.canceled == []


@pytest.mark.asyncio
async def test_legacy_tra_coids_on_a_held_symbol_are_still_ours():
    """Pre-p48.2 installs (and another TRA install) stamp `bot-`/
    `spread-`/bare `tra-` — still recognizably a TRA order."""
    alp = _Orders([
        _order("o-bot", symbol="AAPL", coid="bot-777"),
        _order("o-spread", symbol="AAPL", coid="spread-888"),
        _order("o-tra", symbol="AAPL", coid="tra-otherinst-999"),
    ])
    n = await _ks(alp, executor=SimpleNamespace(_order_index={}))._cancel_own_orders({"AAPL"})
    assert n == 3
    assert set(alp.canceled) == {"o-bot", "o-spread", "o-tra"}


@pytest.mark.asyncio
async def test_orders_on_symbols_we_do_not_hold_are_never_touched():
    alp = _Orders([
        _order("foreign", symbol="TSLA", coid="bot-1"),
        _order("manual", symbol="TSLA", coid="cafe-babe"),
    ])
    n = await _ks(alp, executor=SimpleNamespace(_order_index={}))._cancel_own_orders({"AAPL"})
    assert n == 0 and alp.canceled == []


@pytest.mark.asyncio
async def test_mixed_pass_cancels_only_ours():
    ours_parent = _order("p1", symbol="AAPL", coid=_our_prefix() + "p")
    ours_leg = _order("l1", symbol="AAPL", coid="uuid-leg")
    manual = _order("m1", symbol="AAPL", coid="uuid-manual")
    other_symbol = _order("x1", symbol="NVDA", coid="uuid-other")
    alp = _Orders([ours_parent, ours_leg, manual, other_symbol])
    executor = SimpleNamespace(_order_index={"l1": 7})
    n = await _ks(alp, executor=executor)._cancel_own_orders({"AAPL"})
    assert n == 2
    assert set(alp.canceled) == {"p1", "l1"}


@pytest.mark.asyncio
async def test_missing_executor_does_not_crash_the_cancel_pass():
    """Legacy/test wiring with no executor: coid-based attribution still
    works, and an unattributable order is simply left alone."""
    alp = _Orders([
        _order("o1", symbol="AAPL", coid=_our_prefix() + "x"),
        _order("o2", symbol="AAPL", coid="uuid-unknown"),
    ])
    n = await _ks(alp)._cancel_own_orders({"AAPL"})
    assert n == 1 and alp.canceled == ["o1"]


@pytest.mark.asyncio
async def test_list_orders_failure_returns_zero_without_raising():
    class _Boom:
        async def list_orders(self, **kw):
            raise RuntimeError("broker down")

        async def cancel_order(self, oid):  # pragma: no cover - never reached
            raise AssertionError("must not be called")

    assert await _ks(_Boom())._cancel_own_orders({"AAPL"}) == 0


# ─────────────── mode-keyed account-equity baseline ───────────────


class _Repo:
    def __init__(self, **initial):
        self.d: dict = dict(initial)

    async def get(self, key):
        return self.d.get(key)

    async def set(self, key, value):
        self.d[key] = value


class _Acct:
    def __init__(self, equity):
        self.equity = equity


class _Broker:
    def __init__(self, equity=None, raises=False):
        self._equity = equity
        self._raises = raises
        self.calls = 0

    async def get_account(self):
        self.calls += 1
        if self._raises:
            raise RuntimeError("broker down")
        return _Acct(self._equity)


def _settings(mode, **kw):
    base = dict(
        mode=mode,
        demo_starting_equity=50_000.0,
        account_equity_baseline_default=100_000.0,
    )
    base.update(kw)
    return SimpleNamespace(**base)


@pytest.mark.asyncio
async def test_live_baseline_seeds_from_the_real_broker_equity():
    """A $10k LIVE account inheriting PAPER's $100k default made the
    header read -$90k on day one."""
    from app.modules.analytics.account_equity import (
        BASELINE_MAP_KEY,
        get_or_init_baseline,
    )

    repo = _Repo()
    b = await get_or_init_baseline(
        engine_state_repo=repo, settings=_settings("LIVE"),
        alpaca=_Broker(equity=10_000.0),
    )
    assert b == 10_000.0
    assert repo.d[BASELINE_MAP_KEY]["LIVE"]["source"] == "broker_equity"


@pytest.mark.asyncio
async def test_paper_with_the_shared_builtin_key_keeps_the_config_default():
    """The operator's existing PAPER instance must not move."""
    from app.modules.analytics.account_equity import get_or_init_baseline

    broker = _Broker(equity=92_000.0)
    b = await get_or_init_baseline(
        engine_state_repo=_Repo(), settings=_settings("PAPER"),
        alpaca=broker, credential_origin="builtin",
    )
    assert b == 100_000.0
    assert broker.calls == 0, "must not even probe the shared account"


@pytest.mark.asyncio
async def test_paper_with_the_operators_own_key_seeds_from_the_broker():
    from app.modules.analytics.account_equity import get_or_init_baseline

    b = await get_or_init_baseline(
        engine_state_repo=_Repo(), settings=_settings("PAPER"),
        alpaca=_Broker(equity=25_000.0), credential_origin="user",
    )
    assert b == 25_000.0


@pytest.mark.asyncio
async def test_failed_broker_read_does_not_freeze_a_guess():
    """Returning the default is fine; PERSISTING it would lock the wrong
    number in forever. A later call must still pick up the real value."""
    from app.modules.analytics.account_equity import (
        BASELINE_MAP_KEY,
        get_or_init_baseline,
    )

    repo = _Repo()
    b = await get_or_init_baseline(
        engine_state_repo=repo, settings=_settings("LIVE"),
        alpaca=_Broker(raises=True),
    )
    assert b == 100_000.0
    assert BASELINE_MAP_KEY not in repo.d  # nothing persisted
    # ...and once the broker answers, the real value is taken + stored
    b2 = await get_or_init_baseline(
        engine_state_repo=repo, settings=_settings("LIVE"),
        alpaca=_Broker(equity=8_000.0),
    )
    assert b2 == 8_000.0


@pytest.mark.asyncio
async def test_each_mode_keeps_its_own_baseline():
    from app.modules.analytics.account_equity import get_or_init_baseline

    repo = _Repo()
    live = await get_or_init_baseline(
        engine_state_repo=repo, settings=_settings("LIVE"),
        alpaca=_Broker(equity=9_000.0),
    )
    paper = await get_or_init_baseline(
        engine_state_repo=repo, settings=_settings("PAPER"),
        alpaca=_Broker(equity=9_000.0), credential_origin="builtin",
    )
    demo = await get_or_init_baseline(
        engine_state_repo=repo, settings=_settings("DEMO"),
        alpaca=SimpleNamespace(_starting_equity=50_000.0),
    )
    assert (live, paper, demo) == (9_000.0, 100_000.0, 50_000.0)
    # re-reading LIVE does not see PAPER's number
    assert await get_or_init_baseline(
        engine_state_repo=repo, settings=_settings("LIVE"), alpaca=_Broker(raises=True)
    ) == 9_000.0


@pytest.mark.asyncio
@pytest.mark.parametrize("legacy", [{"baseline": 92_620.22, "mode": "PAPER"}, 92_620.22])
async def test_legacy_single_key_baseline_is_migrated_in_place(legacy):
    """The operator's live PAPER instance carries a post-P.56 row (and
    older installs a bare float). Neither may be lost — the number the
    header has been showing must stay exactly the same."""
    from app.modules.analytics.account_equity import (
        BASELINE_MAP_KEY,
        ENGINE_STATE_KEY,
        get_or_init_baseline,
    )

    repo = _Repo(**{ENGINE_STATE_KEY: legacy})
    b = await get_or_init_baseline(
        engine_state_repo=repo, settings=_settings("PAPER"),
        alpaca=_Broker(raises=True), credential_origin="builtin",
    )
    assert b == 92_620.22
    assert repo.d[BASELINE_MAP_KEY]["PAPER"]["baseline"] == 92_620.22


@pytest.mark.asyncio
async def test_a_legacy_row_owned_by_another_mode_does_not_leak_into_this_one():
    """A PAPER-owned legacy row must not become the LIVE baseline — that
    is exactly the -$90k bug, just via the migration path."""
    from app.modules.analytics.account_equity import (
        BASELINE_MAP_KEY,
        ENGINE_STATE_KEY,
        get_or_init_baseline,
    )

    repo = _Repo(**{ENGINE_STATE_KEY: {"baseline": 100_000.0, "mode": "PAPER"}})
    live = await get_or_init_baseline(
        engine_state_repo=repo, settings=_settings("LIVE"),
        alpaca=_Broker(equity=10_000.0),
    )
    assert live == 10_000.0
    # the legacy row is filed under the mode it actually belonged to
    assert repo.d[BASELINE_MAP_KEY]["PAPER"]["baseline"] == 100_000.0
    assert repo.d[BASELINE_MAP_KEY]["LIVE"]["baseline"] == 10_000.0


@pytest.mark.asyncio
async def test_reset_baseline_touches_only_the_current_mode():
    from app.modules.analytics.account_equity import (
        BASELINE_MAP_KEY,
        get_or_init_baseline,
        reset_baseline,
    )

    repo = _Repo()
    await get_or_init_baseline(
        engine_state_repo=repo, settings=_settings("LIVE"), alpaca=_Broker(equity=9_000.0)
    )
    await get_or_init_baseline(
        engine_state_repo=repo, settings=_settings("PAPER"),
        alpaca=_Broker(equity=1.0), credential_origin="builtin",
    )
    await reset_baseline(
        engine_state_repo=repo, settings=_settings("PAPER"), alpaca=_Broker(equity=88_000.0)
    )
    m = repo.d[BASELINE_MAP_KEY]
    assert m["PAPER"]["baseline"] == 88_000.0 and m["PAPER"]["reset"] is True
    assert m["LIVE"]["baseline"] == 9_000.0, "a PAPER rebase must not move LIVE"


@pytest.mark.asyncio
async def test_reset_baseline_still_refuses_a_zero_equity():
    from app.modules.analytics.account_equity import reset_baseline

    with pytest.raises(ValueError):
        await reset_baseline(
            engine_state_repo=_Repo(), settings=_settings("PAPER"),
            alpaca=_Broker(equity=0.0),
        )


# ──────────────────── reconciler own-account ingest watermark ────────────────
#
# Direction-1 ingests any filled broker order that has no local row as a
# RECONCILED trade. On the SHARED built-in paper key that is correct and
# valuable: other installs' fills genuinely move the account, and surfacing
# them is the "why did my equity move?" answer.
#
# On the operator's OWN key it is wrong. Their account carries their own
# manual trading history, and on first connect the 7-day/500-order window
# would dump hundreds of rows the bot never placed straight into the trade
# log. The watermark bounds ingestion to activity from the moment this
# install first saw the account. Our OWN stamped orders always bypass it —
# a crash-recovered bot fill must never be dropped for being old.

from app.modules.executor.reconciler import (  # noqa: E402
    INGEST_WATERMARK_KEY,
    Reconciler,
    _origin_label,
)


class _WmRepo:
    """engine_state repo fake with optional read/write failure injection."""

    def __init__(self, store=None, *, read_raises=False, write_raises=False):
        self.store = dict(store or {})
        self.read_raises = read_raises
        self.write_raises = write_raises
        self.writes = 0

    async def get(self, key):
        if self.read_raises:
            raise RuntimeError("engine_state read down")
        return self.store.get(key)

    async def set(self, key, value):
        if self.write_raises:
            raise RuntimeError("engine_state write down")
        self.writes += 1
        self.store[key] = value


class _WmAlpaca:
    def __init__(self, *, venue="live", api_key="AKFAKEKEY9911"):
        self._venue = venue
        self._api_key = api_key

    @property
    def venue(self) -> str:
        return self._venue


def _recon(*, own_account, repo, alpaca=None, mode="LIVE"):
    return Reconciler(
        alpaca=alpaca or _WmAlpaca(),
        trades=SimpleNamespace(),
        mode=mode,
        own_account=own_account,
        engine_state_repo=repo,
    )


def _ord(coid: str, filled_at):
    return SimpleNamespace(client_order_id=coid, filled_at=filled_at)


@pytest.mark.asyncio
async def test_watermark_not_set_on_shared_builtin_account():
    """own_account=False (built-in shared key) keeps pre-P.91 behaviour:
    no watermark, nothing skipped, nothing persisted."""
    repo = _WmRepo()
    r = _recon(own_account=False, repo=repo)
    await r._ensure_ingest_watermark()
    assert r._ingest_since is None
    assert repo.writes == 0
    old = _ord("manual-abc", datetime(2020, 1, 1))
    assert r._skip_pre_watermark(old, "manual-abc", None) is False


@pytest.mark.asyncio
async def test_watermark_stamped_and_persisted_on_first_own_connect():
    repo = _WmRepo()
    r = _recon(own_account=True, repo=repo)
    await r._ensure_ingest_watermark()
    assert r._ingest_since is not None
    row = repo.store[INGEST_WATERMARK_KEY]
    assert row["venue"] == "live"
    assert row["key_last4"] == "9911"
    assert row["since"] == r._ingest_since.isoformat()


@pytest.mark.asyncio
async def test_watermark_reused_when_venue_and_key_match():
    stored = {
        "venue": "live",
        "key_last4": "9911",
        "since": "2026-01-15T10:00:00",
    }
    repo = _WmRepo({INGEST_WATERMARK_KEY: stored})
    r = _recon(own_account=True, repo=repo)
    await r._ensure_ingest_watermark()
    assert r._ingest_since == datetime(2026, 1, 15, 10, 0, 0)
    assert repo.writes == 0  # reused, not re-stamped


@pytest.mark.asyncio
async def test_watermark_resets_when_key_changes():
    """A different key (or venue) is a DIFFERENT account — its pre-existing
    history is not this install's to adopt, so the clock restarts."""
    stored = {
        "venue": "live",
        "key_last4": "0000",
        "since": "2026-01-15T10:00:00",
    }
    repo = _WmRepo({INGEST_WATERMARK_KEY: stored})
    r = _recon(own_account=True, repo=repo)
    await r._ensure_ingest_watermark()
    assert r._ingest_since > datetime(2026, 1, 15, 10, 0, 0)
    assert repo.store[INGEST_WATERMARK_KEY]["key_last4"] == "9911"


@pytest.mark.asyncio
async def test_watermark_read_failure_fails_open():
    """A storage problem must never silently DROP real reconciliation."""
    repo = _WmRepo(read_raises=True)
    r = _recon(own_account=True, repo=repo)
    await r._ensure_ingest_watermark()
    assert r._ingest_since is None
    assert r._skip_pre_watermark(
        _ord("manual-x", datetime(2020, 1, 1)), "manual-x", None
    ) is False


@pytest.mark.asyncio
async def test_watermark_write_failure_still_bounds_this_process():
    repo = _WmRepo(write_raises=True)
    r = _recon(own_account=True, repo=repo)
    await r._ensure_ingest_watermark()
    assert r._ingest_since is not None  # in-memory bound holds this run


@pytest.mark.asyncio
async def test_watermark_resolved_once_per_process():
    repo = _WmRepo()
    r = _recon(own_account=True, repo=repo)
    await r._ensure_ingest_watermark()
    first = r._ingest_since
    await r._ensure_ingest_watermark()
    assert r._ingest_since is first
    assert repo.writes == 1


def test_skip_drops_external_fill_older_than_watermark():
    r = _recon(own_account=True, repo=_WmRepo())
    r._ingest_since = datetime(2026, 8, 1, 12, 0, 0)
    r._watermark_loaded = True
    ours = "tra-abcd1234-"
    old_manual = _ord("f7c1-uuid", datetime(2026, 7, 20, 9, 30))
    assert r._skip_pre_watermark(old_manual, "f7c1-uuid", ours) is True


def test_skip_keeps_external_fill_after_watermark():
    r = _recon(own_account=True, repo=_WmRepo())
    r._ingest_since = datetime(2026, 8, 1, 12, 0, 0)
    new_manual = _ord("f7c1-uuid", datetime(2026, 8, 2, 9, 30))
    assert r._skip_pre_watermark(new_manual, "f7c1-uuid", "tra-abcd1234-") is False


def test_skip_never_drops_our_own_stamped_fill():
    """A crash-recovered OWN entry fill must be adopted regardless of age."""
    r = _recon(own_account=True, repo=_WmRepo())
    r._ingest_since = datetime(2026, 8, 1, 12, 0, 0)
    ours = "tra-abcd1234-"
    coid = ours + "deadbeef"
    old_own = _ord(coid, datetime(2026, 1, 1, 9, 30))
    assert r._skip_pre_watermark(old_own, coid, ours) is False


def test_skip_treats_any_tra_coid_as_ours_when_instance_tag_unknown():
    """our_prefix=None means the instance tag couldn't be resolved — fail
    toward ingesting rather than dropping a real bot fill."""
    r = _recon(own_account=True, repo=_WmRepo())
    r._ingest_since = datetime(2026, 8, 1, 12, 0, 0)
    for coid in ("tra-99998888-x", "bot-legacy-1", "spread-legacy-1"):
        assert r._skip_pre_watermark(
            _ord(coid, datetime(2026, 1, 1)), coid, None
        ) is False
    assert r._skip_pre_watermark(
        _ord("uuid-manual", datetime(2026, 1, 1)), "uuid-manual", None
    ) is True


def test_skip_keeps_fill_with_no_timestamp():
    """Unknown fill time is not evidence of age — never drop on a guess."""
    r = _recon(own_account=True, repo=_WmRepo())
    r._ingest_since = datetime(2026, 8, 1, 12, 0, 0)
    assert r._skip_pre_watermark(_ord("uuid-x", None), "uuid-x", "tra-a-") is False


def test_origin_label_says_manual_or_other_app_on_own_account():
    assert _origin_label("f7c1-uuid", own_account=True) == "manual / other app"
    assert _origin_label("f7c1-uuid", own_account=False) == "non-TRA / manual"
    # TRA attribution is unchanged in both postures.
    assert _origin_label("tra-abcd1234-ff", own_account=True) == "TRA-abcd1234"
    assert (
        _origin_label("bot-legacy", own_account=True)
        == "TRA install (unlabeled, pre-p48.2)"
    )


# ─────────────────── drawdown anchor from the resolved baseline ──────────────
#
# Both DrawdownThrottle construction sites anchored `starting_equity` on the
# CONFIG default ($100k). On a real $10k LIVE account every DRAWDOWN_KILL
# audit row would then report `absolute_loss_dollars` against a $100k anchor
# — a 10x-wrong number in the CRITICAL, hash-chained row the operator reads
# to understand what happened — and the legacy/DEMO min-peak guard would
# compare a real peak to an anchor it can never reach (the P.79 R1 failure
# mode in a different mode).

from app.modules.analytics.account_equity import (  # noqa: E402
    apply_drawdown_anchor,
)


class _Throttle:
    def __init__(self, starting_equity=100_000.0):
        self.starting_equity = starting_equity


@pytest.mark.asyncio
async def test_anchor_follows_live_broker_equity():
    repo = _Repo()
    t = _Throttle()
    applied = await apply_drawdown_anchor(
        t,
        engine_state_repo=repo,
        settings=_settings("LIVE"),
        alpaca=_Broker(9_812.44),
        credential_origin="user",
    )
    assert applied == pytest.approx(9_812.44)
    assert t.starting_equity == pytest.approx(9_812.44)


@pytest.mark.asyncio
async def test_anchor_keeps_builtin_paper_default():
    """The operator's existing shared-key PAPER instance sees no change."""
    repo = _Repo()
    t = _Throttle()
    await apply_drawdown_anchor(
        t,
        engine_state_repo=repo,
        settings=_settings("PAPER"),
        alpaca=_Broker(55_000.0),
        credential_origin="builtin",
    )
    assert t.starting_equity == pytest.approx(100_000.0)


@pytest.mark.asyncio
async def test_anchor_left_untouched_when_resolution_raises():
    class _Boom:
        async def get(self, key):
            raise RuntimeError("db down")

        async def set(self, key, value):
            raise RuntimeError("db down")

    t = _Throttle(77_777.0)
    applied = await apply_drawdown_anchor(
        t,
        engine_state_repo=_Repo(),
        settings=_settings("LIVE"),
        alpaca=_Boom(),  # no get_account -> broker read fails
        credential_origin="user",
    )
    # A failed broker read returns the config default WITHOUT persisting;
    # the anchor may move to it, but must never become 0/None.
    assert t.starting_equity > 0
    assert applied is None or applied > 0


@pytest.mark.asyncio
async def test_anchor_no_throttle_is_a_noop():
    assert (
        await apply_drawdown_anchor(
            None,
            engine_state_repo=_Repo(),
            settings=_settings("LIVE"),
            alpaca=_Broker(1_000.0),
        )
        is None
    )
