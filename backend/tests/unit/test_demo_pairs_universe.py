"""P.45.G1 — PAIRS_STAT_ARB has a usable universe in keyless DEMO.

The real Russell-2000 JSON fixture is not bundled in the packaged
exe, so `Russell2000Universe.load()` returns empty and `scan()` keeps
zero pairs — the strategy sits silent all day. `demo_universe()`
gives it the ~18 mega/large-cap DEMO names (the only symbols the
DEMO intraday feed carries) with sector tags, and the DEMO config
disables the ADV band so every name survives `select()`.
"""
from __future__ import annotations

from app.modules.strategies.pairs_stat_arb import (
    PairsStatArbConfig,
    PairsStatArbStrategy,
)
from app.modules.universe_optimizer.russell_2000 import (
    Russell2000Universe,
    candidate_pairs,
)


def test_demo_universe_has_all_demo_symbols():
    u = Russell2000Universe.demo_universe()
    assert len(u.entries) == 18
    # Every entry carries a sector — within-sector pairing needs it.
    assert all(e.sector for e in u.entries)


def test_demo_universe_survives_strategy_select():
    """With the DEMO config (ADV band disabled) every name passes
    `select()` — the real config's $2M-$10M band would drop them all
    (the DEMO entries have no ADV)."""
    u = Russell2000Universe.demo_universe()
    demo_cfg = PairsStatArbConfig(universe_min_adv=0.0, universe_max_adv=None)
    selected = u.select(
        min_adv=demo_cfg.universe_min_adv, max_adv=demo_cfg.universe_max_adv
    )
    assert len(selected) == 18

    # The real default band filters every ADV-less DEMO name out —
    # this is exactly the bug the DEMO config sidesteps.
    default_cfg = PairsStatArbConfig()
    assert default_cfg.universe_min_adv > 0
    assert (
        len(
            u.select(
                min_adv=default_cfg.universe_min_adv,
                max_adv=default_cfg.universe_max_adv,
            )
        )
        == 0
    )


def test_demo_universe_yields_within_sector_pairs():
    """Cointegration only gets tested for within-sector pairs — the
    DEMO universe must produce some or `scan()` has nothing to do."""
    u = Russell2000Universe.demo_universe()
    pairs = candidate_pairs(u.entries, sector_match=True)
    assert len(pairs) >= 10
    # Every pair is genuinely within one sector.
    assert all(a.sector == b.sector for a, b in pairs)


def test_strategy_built_on_demo_universe_is_not_empty():
    strat = PairsStatArbStrategy(
        config=PairsStatArbConfig(
            universe_min_adv=0.0, universe_max_adv=None
        ),
        universe=Russell2000Universe.demo_universe(),
    )
    assert len(strat.universe.entries) == 18
    # scan() filters by the strategy's own config — confirm the DEMO
    # config keeps the names rather than dropping them.
    selected = strat.universe.select(
        min_adv=strat.config.universe_min_adv,
        max_adv=strat.config.universe_max_adv,
    )
    assert len(selected) == 18
