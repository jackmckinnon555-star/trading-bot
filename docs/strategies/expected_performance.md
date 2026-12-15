# Expected Strategy Performance — RETIRED (P.98, 2026-09-09)

> **This document has been retired. Do not cite it, and do not restore it
> from git history to answer a performance question.**

## Why

Everything this file used to publish was **invented**. The per-strategy
"Sharpe (net)" ranges, the per-strategy "Annual $ on $50k" columns, the
per-gate "modeled contribution" table, the per-event "modeled $-edge"
figures and the headline **"$5–10k/yr (10–20% annualized)"** book target
were not measured on this platform, by anyone, ever. They were written
forward from a plan, dressed with real academic citations, and then read
back as if the citations had produced the numbers. Citing a real paper
next to a number this project made up does not make the number real — it
makes it harder to catch.

This is the same class of claim P.95 deleted from `SHARE.md`, removed for
the same reason.

Nothing here was ever a backtest, a forward record, or a measurement, and
no strategy on this platform was ever validated against these ranges — so
retiring the file removes a false evidence source, not a real one.

## Where performance claims actually come from

There are exactly two sources of truth, and both are records rather than
forecasts:

1. **`docs/RESEARCH_LOG.md` — recorded verdicts.** Every candidate is
   pre-registered in full BEFORE any run, run through the honest harness
   ONCE (`scripts/backtest.py --bar-source real`), and its verdict is
   written down verbatim — including, so far, `NO_EDGE` for every single
   one of R-001 … R-006. A verdict in that log is a measurement of one
   pre-registered expression over one stated window, nothing more.
2. **The live conviction snapshot on `/api/strategies`.** Realized,
   forward, per-strategy — what the platform has actually done with real
   (paper) orders, not what a plan hoped it would do.

The verdict gate itself lives in
`app/modules/strategies/bar_replay.py::edge_verdict`: `EDGE_DETECTED`
requires real bars, ≥ 20 trades, net Sharpe ≥ 0.5, DSR ≥ 0.95, and the
three fragility gates (time-of-day bias < 0.30, regime-variance < 0.50,
cost drag < 2.0× gross). That bar has never been moved to accommodate a
result, and no forward-looking expectation is permitted to stand in for
clearing it.

## What replaces it

Nothing. There is no honest per-strategy Sharpe forecast to publish, so
none is published. A strategy carries its recorded verdict (usually
`NO_EDGE`) and its live record; an operator-adopted probe carries the
label "operator-chosen probe, recorded verdict NO_EDGE" and never an edge
claim.

If you need the academic grounding for why a given strategy exists, read
the strategy module's own docstring. Some name their paper inline
(`calendar_seasonality.py`, `earnings_short_vol.py`, `pairs_stat_arb.py`,
`quality_largecap_tilt.py`, `vol_managed_spy.py`, `tsmom_etf.py` — the
research modules additionally transcribe their pre-registered spec, whose
"economic rationale (a-priori, cited)" line lives in
`docs/RESEARCH_LOG.md`); `better_momentum.py` and
`llm_event.py` do not, and nothing in this repository now supplies a
citation for them — which is itself worth knowing, and is stated here
rather than papered over. Either way a citation motivates a rule; it is
never evidence that the rule earns anything on this platform.
