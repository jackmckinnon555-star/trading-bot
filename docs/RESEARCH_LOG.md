# Strategy Research Log

> **P.84 (July 21 2026) — the standing weekly research cadence.**
> ONE candidate per week: the spec is written HERE, in full, BEFORE any
> backtest is run (the pre-registration timestamp is this file's git/edit
> history plus the entry's own `Spec registered:` date). The candidate
> then gets exactly ONE run through the honest daily-replay harness
> (`scripts/backtest.py --bar-source real`), and the verdict is recorded
> verbatim — whatever it says. No re-runs to fish, no parameter changes
> after seeing results, no window shopping.
>
> **Adoption rule (unchanged gates):** a candidate joins the live roster
> only on `EDGE_DETECTED` (net Sharpe ≥ 0.5, DSR ≥ 0.95, real bars,
> time-of-day bias < 0.30, regime-variance < 0.50, cost drag < 2.0×).
> A non-clearing candidate may join as an UNLOCKED probe only by
> explicit operator choice (the P.76 posture), never by default.
>
> **Design bias (the P.82 lesson):** cost drag killed every
> high-frequency idea this project ever tested — measured round-trip
> friction consumed 60–320% of gross edge on daily/intraday entries.
> All candidates are therefore LOW-TURNOVER by construction: weekly or
> longer holding periods, liquid instruments (index/sector ETFs +
> mega-caps already in the daily cache), one-entry rules.
>
> Review ritual: the weekly deep report + this log, alongside the
> `trading-baseline-review` agent cadence.

## Entry template

```
### R-NNN — <name>
- Spec registered: YYYY-MM-DD (before any run)
- Economic rationale (a-priori, cited):
- Universe / instruments:
- Entry rule (exact):
- Exit rule (exact):
- Bracket / risk (exact):
- Expected turnover:
- Harness command:
- Run date:            ← filled AFTER the single run
- Verdict (verbatim):  ← n, WR, gross/net Sharpe, DSR, cost drag
- Decision:            ← adopted / probe (operator choice) / rejected
```

---

## Pre-registered backlog (specs fixed July 21 2026 — none yet run)

### R-001 — Weekly index mean-reversion (SPY/QQQ)
- **Spec registered:** 2026-07-21 (before any run)
- **Economic rationale:** short-horizon index mean-reversion is the
  best-documented post-1990s equity-index anomaly (the same family as
  RSI2/IBS — the roster's two best REALIZED records — but at weekly
  frequency, where the ~9 bps round-trip friction is amortized over a
  5-day hold instead of 1–2 days).
- **Universe:** SPY, QQQ.
- **Entry:** BUY at the close of any week whose Friday close is below
  the prior Friday close for 2 consecutive weeks AND the close remains
  above the 40-week SMA (uptrend filter — mean-reversion, not
  falling-knife catching). One position per symbol.
- **Exit:** close of the 5th trading day after entry (time exit), OR
  the catastrophe stop.
- **Bracket:** stop = entry − 2.5 × daily ATR(14); target = entry +
  5 × ATR (time exit dominates by design).
- **Expected turnover:** ~8–14 round-trips/year/symbol.
- **Harness:** daily replay, 10-year window, per-symbol calibrated costs.

### R-002 — Quality large-cap monthly tilt
- **Spec registered:** 2026-07-21 (before any run)
- **Economic rationale:** gross-profitability quality premium
  (Novy-Marx 2013) — one of the few cross-sectional factors that
  survived post-publication replication with economically explicable
  persistence (mispricing of boring profitability).
- **Universe:** the existing 18-name mega-cap daily-cache universe
  (no new data source).
- **Entry:** first trading day of each month, rank by trailing 12-month
  price stability proxy (lowest downside-deviation tercile of the
  universe — the implementable stand-in for balance-sheet quality with
  price data only, stated honestly as such); BUY the top 3 not already
  held.
- **Exit:** position replacement at the next monthly rebalance;
  catastrophe stop entry − 3 × daily ATR(14).
- **Expected turnover:** ~1–3 replacements/month.
- **Harness:** daily replay, 10-year window.

### R-003 — Sector-pair weekly relative value
- **Spec registered:** 2026-07-21 (before any run)
- **Economic rationale:** extends the roster's ONE strategy with a
  strong real profit record across eras (PAIRS_STAT_ARB, +$609 at 65%
  WR pre-cutover) to cheaper, more liquid instruments: SPDR sector
  ETFs have ~1 bp spreads vs the equity pairs' 2–14 bps.
- **Universe:** fixed pairs (XLK/XLC, XLE/XLB, XLF/XLI, XLP/XLU,
  XLV/XLY) — economically linked sectors, pre-listed, never re-picked.
- **Entry:** weekly close z-score of the log-ratio (26-week window)
  beyond ±2.0 → long the laggard / (long-only book: skip short leg,
  documented) with a 4-week max hold.
- **Exit:** z crosses 0, OR 4-week time exit, OR catastrophe stop
  −2.5 × weekly ATR.
- **Expected turnover:** ~10–20 round-trips/year across all pairs.
- **Harness:** daily replay, 10-year window (ETF daily bars).

### R-004 — Volatility-managed SPY exposure
- **Spec registered:** 2026-07-21 (before any run)
- **Economic rationale:** volatility-managed portfolios (Moreira &
  Muir, JF 2017) — scaling equity exposure inversely to realized
  variance raised Sharpe across every major factor they tested;
  economically it harvests the volatility-timing wedge (variance is
  persistent, returns are not).
- **Universe:** SPY only.
- **Entry/exit:** hold SPY sized to `min(1, target_var / realized_var)`
  where realized_var = trailing 21-day variance and target_var = its
  10-year median; rebalance only when the target weight moves ≥ 20%
  (trade-suppression band → monthly-ish turnover). Implemented in the
  harness as position-resize events.
- **Bracket:** none (always-in-the-index with scaled size); the
  account-level breaker/throttle machinery is the risk control.
- **Expected turnover:** ~8–15 resizes/year.
- **Harness:** daily replay, 15-year window (covers 2 vol regimes).

---

## Pre-registered — Round 2 (P.97)

### R-005 — Time-series momentum (12-1, monthly) on liquid ETFs
- **Spec registered:** 2026-09-01 (before any run; this entry IS the
  registration — the strategy file transcribes it and was written after
  this text).
- **Direction rationale:** Round 1's conclusion was explicit — cost is
  no longer the binding constraint (R-004's drag was 0.63%); the next
  candidates must target a genuinely LARGER effect, not a cheaper one.
  Time-series momentum is the largest, most broadly replicated
  effect implementable on this stack's data.
- **Economic rationale (a-priori, cited):** Moskowitz, Ooi & Pedersen
  (JFE 2012) — the sign of an instrument's trailing 12-month return
  predicts its next-month return across 58 futures instruments, with
  among the largest and most persistent t-statistics in the cross-asset
  literature; Hurst, Ooi & Pedersen (2017) extend the result over a
  century and every major asset class. Economically: initial
  under-reaction plus herding sustain trends; the effect survives
  publication.
- **Universe / instruments:** SPY, QQQ, IWM, DIA, EFA, TLT — the
  existing daily-cache ETF set (no new data source). Long-or-flat per
  instrument (LIVE is long-only; the short half of TSMOM is out of
  scope by platform posture, stated honestly: this halves the
  published effect's expression).
- **Entry rule (exact):** on the FIRST trading day of each calendar
  month, independently per ETF: compute the 12-1 momentum
  `r = close[-22] / close[-253] - 1` on the daily-close series through
  and INCLUDING the entry session's close (the standard 12-month return
  excluding the most recent month, which is reversal-prone). The entry
  bar's own close is knowable at entry, so this is the standard
  no-look-ahead TSMOM formulation. If `r > 0` and the ETF is not
  already held → BUY at that session's close. Names with fewer than 253
  daily closes are excluded from the check entirely (never measured on
  a short window). *(Wording reconciliation, review [43]: an earlier
  draft said "close series ending at the prior session"; the
  implementation — and this corrected spec — measure through the entry
  session's close, which is what the harness ran. The 1-bar labeling
  does not create look-ahead and the NO_EDGE verdict is unaffected.)*
- **Exit rule (exact):** 21-trading-day time exit (position replacement
  at the next monthly check — the CHURN reading, per R-002's R4
  precedent: a name that stays positive is sold and re-bought monthly
  and pays a full extra round-trip; the higher-cost reading).
- **Bracket / risk (exact):** catastrophe stop = entry − 3 × daily
  ATR(14); target = entry + 20 × ATR (non-binding placeholder, R-002's
  R5 precedent — the replay engine requires both legs; the registered
  exits are the time exit and the catastrophe stop).
- **Conservative readings (recorded before the run):**
  - The monthly budget is consumed by the first session of a new
    calendar month whether or not the check succeeds (R-002 R3).
  - The 12-1 window uses closes through and INCLUDING the entry
    session's close (reconciled with the spec above and the harness,
    review [43] / P.97 post-ship audit): the entry bar's close is known
    at the close that trades it; no FUTURE bar contributes.
  - No vol scaling, no cross-sectional ranking — the pure per-
    instrument sign rule as published. Composing TSMOM with R-004's
    vol targeting would be a new, untested composite.
- **Expected turnover:** up to 6 positions × ~12 re-entries/year ≈
  40–72 round-trips/year (liquid ETFs, monthly cadence).
- **Harness command:** `python -m scripts.backtest TsmomEtfStrategy
  --from 2013-09-01 --to 2026-09-01 --bar-source real
  --lookback-years 17`
- **Run date:** 2026-09-02 (single run, as registered)
- **Verdict (verbatim):** n=539, win rate 54.7%, gross $19,918, costs
  $2,767 (13.89% of gross), net $17,151, profit factor 1.31, max DD
  9.629%, Sharpe gross 1.939 / net 1.681, Sortino 4.672, Calmar 3.804,
  **DSR 0.346**, bar_source daily_replay — **NO_EDGE**.
- **Decision:** REJECTED — not adopted, not probed. Clears the
  net-Sharpe ≥ 0.5 floor comfortably but fails DSR ≥ 0.95 by a wide
  margin (0.346). The long-only, monthly-churn, equities+bonds-only
  expression captures too small and too inconsistent a slice of the
  published cross-asset effect to survive the multiple-testing
  correction. The bar does not move; the runtime id `TSMOM_ETF_BT`
  stays absent from `registry._build_suite`. Reading for future
  candidates: even the largest documented effect families thin out
  badly when restricted to long-only US-listed ETFs — the constraint
  to attack next is instrument breadth, not signal choice.

---

## Pre-registered — Round 3 (P.98)

### R-006 — QUALITY tilt with a top-3-buy / top-5-hold band + the full 21-trading-day hold
- **Spec registered:** 2026-09-09 — P.98's spec date. **Exact provenance,
  since a pre-registration is only worth its timestamp:** this text was
  written into the log on 2026-09-10 and the single run followed it later
  the same day. The registration preceded the run, not the reverse, and
  nothing below was altered after a number was seen — where the run
  contradicted a pre-run reading, the reading is CORRECTED IN PLACE in
  the completed entry and left standing here.
- **Direction rationale:** R-002 is the closest miss this project has
  recorded (DSR 0.9265) and its own spec named the reason it should be
  close to costly: reading R4 renders "position replacement at the next
  monthly rebalance" as a hard 21-trading-day time exit, so a name that
  stays best-in-class is SOLD and RE-BOUGHT every month and pays a full
  extra round-trip for exposure it never actually gave up. R-006 tests
  exactly one lever — whether removing that self-inflicted churn, and
  nothing else, changes the verdict. It is a TURNOVER experiment, not a
  signal experiment: the rank, the tercile restriction, the monthly
  budget, the bracket and the hold length are the R-002 registration
  verbatim.
- **Economic rationale (a-priori, cited):** unchanged from R-002 — the
  gross-profitability quality premium (Novy-Marx 2013), expressed through
  the SAME price-only downside-deviation stand-in. **The honesty note from
  R-002 stands and is not weakened here: this is NOT the Novy-Marx factor
  and a result on the proxy is not evidence for the published premium.**
  The banding itself follows the standard buy/hold-buffer construction
  used to cut rebalance turnover in published factor implementations
  (e.g. Novy-Marx & Velikov 2016, *RFS* — "A Taxonomy of Anomalies and
  Their Trading Costs": banding is one of the mitigation techniques whose
  effect on net-of-cost performance they measure).
- **Universe / instruments:** unchanged — the existing 18-name mega-cap
  daily-cache universe (no new data source).
- **Entry rule (exact):** unchanged from R-002 — on the first trading day
  of each month, rank the universe by trailing-252-session downside
  deviation (reading R1), restrict candidates to the lowest tercile
  (reading R2), and BUY the top **3** that are not already held. The band
  changes nothing about how a name is chosen to BUY.
- **Exit / hold rule (exact) — the ONE change:** with `hold_band_n = 5`
  (K = 5 > N = 3), a name ALREADY HELD is KEPT while it still ranks within
  the top-5 of the full stability rank, and is BOUGHT only when it ranks
  within the top-3. A kept name whose 21-trading-day tranche ends by the
  TIME exit is ROLLED — re-entered at that session's close — so its
  exposure is continuous in 21-day tranches, **each paying its own full
  round-trip** (the higher-cost reading, consistent with R4: banding here
  buys continuity of exposure, not free carry). A name that falls out of
  the top-5 leaves the book, runs off at its tranche's time exit and is
  never rolled. The catastrophe stop (or any non-time exit) removes the
  name from the book; it returns only by re-qualifying as a top-3 buy.
- **Bracket / risk (exact):** unchanged from R-002 — catastrophe stop =
  entry − 3 × daily ATR(14); target = entry + 20 × ATR (the non-binding
  R5 placeholder; the replay engine requires both legs). Hold = the
  registered **21 TRADING days**, which is what the harness measures: the
  bracket carries `max_hold_seconds = 21 × 86400` and
  `BarReplayBacktest` counts max-hold in trading SESSIONS
  (`_OpenPos.days_held` increments once per session with a fresh bar), so
  a time exit lands on the 21st session after entry. Pinned by
  `tests/unit/test_research_r006_band.py::test_band_none_keeps_the_registered_21_trading_day_hold`.
- **Expected turnover:** FEWER new positions than R-002 (a top-5 member is
  kept instead of being replaced by a reach-down buy) but a similar or
  slightly higher round-trip count, because every kept name still rolls
  every 21 sessions. Recorded as measured, whichever way it lands.
- **Conservative readings (recorded before the run):**
  - The registered command carries **no `--lookback-years`**, so the fetch
    is the CLI default of 6 years against R-002's 13. The effective
    measured window is therefore SHORTER than R-002's (≈5 years of trading
    after the 253-session warmup, not 10), which makes this run's DSR
    correction harder to clear, not easier. Recorded here BEFORE the run;
    the command is not being changed to fix it.
  - A tranche the engine never filled is never "rolled": a closure that
    cannot be positively identified as the registered TIME exit (stop
    first, then target, then time — the engine's own precedence) is
    treated as a termination and the name leaves the book. Fewer trades.
  - A kept name that cannot be priced at a roll session leaves the book
    rather than holding a slot shut.
- **`hold_band_n = None` reproduces R-002 EXACTLY** — the band code is not
  entered. The live probe `QUALITY_LARGECAP_TILT` (operator-adopted Sep 1
  from R-002, recorded verdict NO_EDGE) is **NOT re-parameterised by this
  entry** and never sets the lever; pinned by
  `test_research_r006_band.py::test_band_none_matches_r002_trades`.
- **Adoption rule: UNCHANGED.** `EDGE_DETECTED` requires DSR ≥ 0.95, net
  Sharpe ≥ 0.5, real bars, ≥ 20 trades, time-of-day bias < 0.30,
  regime-variance < 0.50, cost drag < 2.0× gross. A non-clearing result
  may join only as an operator-chosen UNLOCKED probe, never by default,
  and never by moving the bar.
- **Harness command:**
  `python -m scripts.backtest QualityLargeCapTiltStrategy --from 2016-08-26 --to 2026-08-26 --bar-source real --hold-band 5`
- **Run date:** 2026-09-10 (single run, as registered — see the completed
  entry below for the verdict).
- **Verdict (verbatim):** recorded under "Completed entries" → R-006.
- **Decision:** REJECTED — see the completed entry.

### ORB_SIP — probe spec (validation-book-only; NOT a backtested candidate)
- **Spec registered:** 2026-09-09 (before any live exposure).
- **What it is:** `ORB_BREAKOUT`'s registered rule UNCHANGED, plus ONE
  additional entry gate: an opening RELATIVE-VOLUME filter — a name may be
  taken only if its opening relative volume is **≥ 1.0** AND it is among
  the day's **top 5 by RVOL** across the 59-name polled universe.
- **Economic rationale (a-priori, cited):** Zarattini & Aziz (2024),
  *"Stocks in Play"* — opening-range breakouts concentrate their measured
  edge in the names that are unusually active that morning; the RVOL
  screen is the paper's selection step, not a threshold this project
  tuned.
- **HONEST CAPABILITY STATEMENT (the reason this is a probe and not a
  candidate):**
  - The paper screens ~7,000 names. This platform polls **59**. A top-5
    slice of 59 names is not the same object as a top-5 slice of 7,000,
    and the published effect size does not transfer.
  - Ring history is **~9 trading days** (extendable to a 20-day baseline),
    so "relative" volume is measured against a very short baseline.
  - The small-cap leg of the polled universe carries a **~60-second data
    lag**, so the entry an operator gets is not the entry the rule names.
  - **NO BACKTEST IS POSSIBLE.** `bar_replay` returns
    `INSUFFICIENT_HISTORY` for an INTRADAY timeframe by design (the
    keyless stack has far too few 5-minute bars to produce a credible
    Sharpe across regimes), and the intraday harness returns
    `INSUFFICIENT_SAMPLE` on the days that do exist. There is therefore no
    DSR, no net Sharpe and no `EDGE_DETECTED`/`NO_EDGE` verdict for
    ORB_SIP, and none may be quoted for it.
- **The only evidence path:** the **$10k validation book**. Forward,
  recorded, un-tuned. The parameters above are never adjusted in response
  to the book's results; a disappointing book is recorded as a
  disappointing book.
- **Promotion rule:** **PROVEN on the validation book is the PRECONDITION
  for the operator to lift the flag — never the trigger.** Nothing about
  this probe promotes itself, and clearing the precondition does not
  create an entitlement to LIVE; the operator decides, explicitly, or it
  stays where it is.
- **Run date / verdict:** N/A by construction (see above) — the
  validation-book record IS the entry, and it is written as it accrues.

---

## Completed entries

### Round 1 — R-001 … R-004 (run 2026-08-26, P.95)

All four candidates pre-registered 2026-07-21; all four run ONCE on real
daily bars with the parameters exactly as registered. No parameter was
changed after seeing a result, no window was shopped, no gate was
touched. **Verdict for all four: NO_EDGE.** None joins the live roster.

| # | Candidate | n | Win rate | Net Sharpe | DSR | Cost drag | Max DD | Verdict |
|---|---|---|---|---|---|---|---|---|
| R-001 | Weekly index mean-reversion (SPY/QQQ) | 116 | 56.0% | 1.443 | 0.354 | 16.1% | 3.63% | **NO_EDGE** |
| R-002 | Quality large-cap monthly tilt | 338 | 56.2% | 3.572 | **0.9265** | 3.7% | 5.75% | **NO_EDGE** |
| R-003 | Sector-pair weekly relative value | 142 | 64.8% | 1.832 | 0.438 | 17.8% | 3.93% | **NO_EDGE** |
| R-004 | Volatility-managed SPY exposure | 3771† | 54.9%† | 0.918 | **0.9209** | **0.63%** | 8.87% | **NO_EDGE** |

† R-004's rows are SESSIONS HELD (mark-to-market), not round-trips — see
the R-004 entry below. Its realized turnover was **253 resizes / 16.9 per
year**.

**Every candidate cleared the net-Sharpe ≥ 0.5 bar. All four failed on
DSR ≥ 0.95** — i.e. after the multiple-testing correction, none of these
results is distinguishable from luck at the project's chosen confidence.
Two came close (R-002 at 0.9265, R-004 at 0.9209) and are the strongest
research results this project has recorded, but "close" is not the bar,
and the bar does not move to accommodate a result. Neither cleared the
EDGE_DETECTED gate, so neither was adopted on its numbers.

**Update (P.97, 2026-09-01) — operator adopted BOTH R-002 and R-004 as
live UNLOCKED probes by explicit choice.** This is the one path this log
permits for a non-clearing candidate (the adoption-rule clause above: "A
non-clearing candidate may join as an UNLOCKED probe only by explicit
operator choice, never by default"), and this is that choice, recorded.
It is NOT a reversal of the verdicts: R-002 and R-004 remain **NO_EDGE**
everywhere — the DSR bar did not move, the results were not re-run or
re-parameterised, and both probes are labelled as operator-chosen probes
with recorded verdict NO_EDGE (never as edges) throughout the codebase,
catalog, and operator dossier. The probes trade paper capital under the
PromotionGate, which keeps them out of LIVE regardless. See the R-002 and
R-004 Decision lines below.

**The design bias worked, and it wasn't enough.** The P.82 lesson was
that cost drag consumed 60–320% of gross edge on higher-frequency ideas.
These four were built low-turnover on purpose and the friction duly
collapsed: R-002 3.7%, R-004 **0.63%** — the cheapest instrument this
project has ever measured. Cost is no longer the binding constraint. The
binding constraint is now statistical: the edges are not large or
consistent enough to survive the DSR correction. That is a more honest
place to be stuck than the previous one, and it redirects future
candidates away from "make it cheaper" toward "find a genuinely larger
effect".

---

### R-001 — Weekly index mean-reversion — NO_EDGE
- **Run date:** 2026-08-26 (single run, as registered)
- **Command:** `python -m scripts.backtest WeeklyIndexReversionStrategy
  --from 2016-08-26 --to 2026-08-26 --bar-source real --lookback-years 13`
- **Result:** n=116, win rate 56.0%, gross $2,485, costs $400 (16.1% of
  gross), net $2,085, profit factor 1.252, max DD 3.63%, Sharpe gross
  1.718 / net 1.443, Sortino 3.279, Calmar 3.369, **DSR 0.3539**.
- **Verdict: NO_EDGE.** Clears the Sharpe floor comfortably; fails DSR by
  a wide margin. 116 round-trips over 10 years is a thin sample for a
  Sharpe of this size to survive the correction.
- **Runtime id:** `WEEKLY_INDEX_REVERSION_BT` (backtest-only; absent from
  `registry._build_suite`).

### R-002 — Quality large-cap monthly tilt — NO_EDGE
- **Run date:** 2026-08-26 (single run, as registered)
- **Command:** `python -m scripts.backtest QualityLargeCapTiltStrategy
  --from 2016-08-26 --to 2026-08-26 --bar-source real --lookback-years 13`
- **Result:** n=338, win rate 56.2%, gross $22,880, costs $850 (3.72% of
  gross), net $22,029, profit factor 1.724, max DD 5.75%, Sharpe gross
  3.697 / net 3.572, Sortino 14.848, Calmar 10.114, **DSR 0.9265**.
- **Verdict: NO_EDGE.** The closest any candidate has come to the 0.95
  DSR bar. Recorded as-is; **not** re-run and **not** re-parameterised.
  The honesty note from its spec stands and matters here: this is NOT the
  Novy-Marx gross-profitability factor — it is a PRICE-ONLY
  downside-deviation stand-in, because this stack has no keyless
  fundamentals. What was measured is the proxy, not the published
  premium, and a strong proxy result is not evidence for the factor.
- **Decision (P.97, 2026-09-01): PROBE — operator choice.** The backtest
  verdict stays NO_EDGE (the closest miss on record, DSR 0.9265). By
  explicit operator choice it was adopted as a live UNLOCKED probe under
  the adoption-rule clause, and shipped as the runtime strategy
  `QUALITY_LARGECAP_TILT` (monthly rebalance, sleeve 0.06). It is labelled
  an operator-chosen probe with recorded verdict NO_EDGE everywhere it
  appears — never an edge claim — and the PromotionGate keeps it out of
  LIVE.
- **Runtime ids:** `QUALITY_LARGECAP_TILT_BT` (backtest-only, this run) +
  `QUALITY_LARGECAP_TILT` (live probe, P.97; the `_BT` id stays isolated
  from the live track record per the P.82 precedent).

### R-003 — Sector-pair weekly relative value — NO_EDGE
- **Run date:** 2026-08-26 (single run, as registered)
- **Command:** `python -m scripts.backtest SectorPairRelValueStrategy
  --from 2016-08-26 --to 2026-08-26 --bar-source real --lookback-years 13`
- **Result:** n=142, win rate 64.8%, gross $3,044, costs $543 (17.84% of
  gross), net $2,501, profit factor 1.331, max DD 3.93%, Sharpe gross
  2.237 / net 1.832, Sortino 2.175, Calmar 2.569, **DSR 0.4375**.
- **Verdict: NO_EDGE.** The highest win rate of the four (64.8%, echoing
  PAIRS_STAT_ARB's real 65%) but the smallest gross edge per trade, so
  17.8% cost drag on ~1bp-spread ETFs still left too little to clear DSR.
  The premise that cheaper instruments would rescue the pairs craft is
  not supported: friction fell as predicted and the edge fell with it.
- **Runtime id:** `SECTOR_PAIR_RELVALUE_BT`.

### R-004 — Volatility-managed SPY exposure — NO_EDGE
- **Run date:** 2026-08-26 (single run, as registered)
- **Command:** `python -m scripts.backtest VolManagedSpyStrategy
  --from 2011-08-26 --to 2026-08-26 --bar-source real --lookback-years 26`
- **Result:** n=3771 sessions held, up-day share 54.9%, gross $68,149,
  costs $427 (**0.63% of gross**), net $67,722, profit factor 1.174, max
  DD 8.87%, Sharpe gross 0.924 / net 0.918, Sortino 1.175, Calmar 1.02,
  **DSR 0.9209**.
- **Realized turnover: 253 resizes over 14.96 years = 16.9/year**, above
  the spec's expected 8–15. Recorded as measured; the band was not
  widened to bring it into the expected range. Average held weight 0.756
  (min 0.016 in the deepest vol spike, max 1.000, 28.5% of sessions at
  the no-leverage cap).
- **Verdict: NO_EDGE.** Sharpe clears; DSR 0.9209 does not.
- **Instrument note (important for reading `n` and `win_rate`):** R-004
  has no bracket and no round-trip — it is a continuously-held position
  whose SIZE changes, which the bracket-replay engine cannot express. It
  therefore runs through its own direct path
  (`_volmanaged_daily_replay`), the same precedent as OVERNIGHT_DRIFT's
  close→open path and the bespoke pairs replay. That path emits **one row
  per SESSION (mark-to-market), not per resize**, deliberately: the
  results layer derives the daily-return series by grouping trade P&L by
  date, so a row-per-resize ledger would book a whole multi-week segment
  on a single date and then annualize ~250 lumpy observations by √252 —
  an inflated, meaningless Sharpe. Row-per-session makes the daily-return
  series the strategy's TRUE return series, so Sharpe, DSR, drawdown and
  cost drag are all correct. The price of that choice is that `n_trades`
  counts sessions held and `win_rate` is the share of up days; the real
  turnover figure is the 253 resizes above.
- **No lookahead:** the weight scaling session *t*'s return is computed
  from returns and a rolling 10-year variance median ending at *t−1*
  (pinned by `test_vol_managed_spy.py::test_weight_path_no_lookahead`,
  which alters only post-split bars and asserts pre-split weights are
  unchanged). The 10-year median is rolling and point-in-time; a
  full-sample median would leak the future into every weight. This is why
  the run loads ~26 years of SPY and measures only the last 15.
- **Decision (P.97, 2026-09-01): PROBE — operator choice (the risky
  build).** The backtest verdict stays NO_EDGE (DSR 0.9209, cost drag
  0.63% — the cheapest instrument on record). By explicit operator choice
  it was adopted as a live UNLOCKED probe under the adoption-rule clause,
  and shipped as the runtime strategy `VOL_MANAGED_SPY` (sleeve 0.06).
  Because the platform is bracket-based and R-004 is a bracket-less
  continuously-resized position, P.97 built an execution adapter: it holds
  SPY at `min(1, target_var/realized_var)` reusing the `_BT` class's
  no-lookahead weight math verbatim, resizes only on a ≥20% weight change
  (the registered band), executes resizes as MULTI_DAY entries / partial
  closes via a `wants_close` orchestrator hook, and carries a far
  catastrophe stop (entry − 3×daily ATR) to satisfy the bracket contract —
  a documented risk-REDUCING deviation from the bracket-less backtest.
  Labelled an operator-chosen probe with recorded verdict NO_EDGE
  everywhere; the PromotionGate keeps it out of LIVE.
- **Runtime ids:** `VOL_MANAGED_SPY_BT` (backtest-only, this run) +
  `VOL_MANAGED_SPY` (live probe, P.97; the `_BT` id stays isolated from
  the live track record, and the probe reuses the `_BT` weight math).

---

### R-006 — QUALITY tilt, top-3 buy / top-5 hold band — NO_EDGE
- **Run date:** 2026-09-10 (single run, as registered on 2026-09-09).
- **Command (registered):** `python -m scripts.backtest
  QualityLargeCapTiltStrategy --from 2016-08-26 --to 2026-08-26
  --bar-source real --hold-band 5`
- **Command (as executed):** the registered command plus
  `--results-dir <scratch>` and nothing else. The redirect was required
  because the registered command's default output path is
  `user_data_dir()/backtest`, where the results filename
  (`QualityLargeCapTiltStrategy-2016-08-26-2026-08-26-results.json`) is
  IDENTICAL to R-002's — running it in place would have overwritten the
  R-002 artifact behind a recorded verdict. `--results-dir` is an output
  path and touches no measurement parameter; the artifacts were then
  copied into `backend/data/backtest/research/` under a `-holdband5-`
  name so both runs' evidence survives side by side.
- **Result (verbatim from the harness):** n=344, win rate 57.6%, gross
  $26,706, costs $850 (**3.18% of gross**), net $25,856, profit factor
  1.884, max DD 6.879%, Sharpe gross 4.265 / net 4.14, Sortino 16.737,
  Calmar 9.196, **DSR 0.982**, bar_source daily_replay — **NO_EDGE**.
- **Verdict: NO_EDGE.** Recorded exactly as printed. **The DSR bar was
  cleared for the first time in this project's history (0.982 ≥ 0.95) and
  the result is STILL NO_EDGE**, because `edge_verdict`'s
  regime-fragility honesty gate fails: the measured
  `regime_sharpe_variance` is **2.0048**, four times the 0.50 ceiling.
  The four equal consecutive blocks of the net daily-return series print
  Sharpes of **6.178 / 4.576 / 2.777 / 2.786** — a monotonic decay, not a
  stable edge. This is the gate doing exactly the job it was written for:
  the full-sample Sharpe of 4.14 is an average over a series whose first
  quarter is more than twice as strong as its last, and no bar was moved
  to let it through.
- **Not a like-for-like improvement on R-002 — read this before quoting
  the DSR.** The registered command omits `--lookback-years`, and the
  pre-run caveat above predicted that would shorten the window to ~5
  years. That prediction was WRONG in the operator's favour and is
  corrected here rather than deleted: `YFinanceClient._period_str` rounds
  the default 6-year request (2190 days) up to the `"10y"` rung, so the
  fetch was ten years and the effective measured span is **2017-10-31 →
  2026-07-31 (206 P&L dates)** against R-002's **2016-08-30 → 2026-08-26
  (191 P&L dates)**. The two runs therefore do NOT measure the identical
  window, and the DSR difference (0.9265 → 0.982) **cannot be attributed
  to the band alone**. Any claim that "banding fixed R-002" is
  unsupported by this run.
- **What the lever did do (measured):** recomputing the fragility proxy on
  R-002's OWN recorded ledger (a recomputation from the stored trades CSV,
  not a re-run) gives `regime_sharpe_variance` **3.8031** with block
  Sharpes 3.834 / 6.259 / 0.782 / 3.18. R-006's 2.0048 is roughly half
  that, so the band made the return series somewhat less erratic — and
  still four times too erratic to pass. **R-002 would have failed this
  same gate on its own recorded ledger**, so fragility is a property of
  the expression, not something the band introduced. Measured turnover:
  344 round-trips against R-002's 338, cost drag 3.18% against 3.72%.
  (The split between new buys and rolls was not recorded by the harness
  and is therefore not reported; the fixture tests pin the mechanism, not
  this run's mix.)
- **Decision: REJECTED** — not adopted, not probed. The bar does not move.
  The runtime id `QUALITY_LARGECAP_TILT_BT` stays absent from
  `registry._build_suite`, and **the live probe `QUALITY_LARGECAP_TILT`
  is unchanged: it never sets `hold_band_n`, so it still runs the R-002
  registration verbatim with its own recorded verdict of NO_EDGE.** This
  entry is not an edge claim for either.
- **Reading for future candidates:** the binding constraint has moved
  again. R-001…R-005 all failed DSR (which is where each was recorded as
  failing; whether they would ALSO have failed a fragility gate was not
  computed at the time, and R-002's recomputation above says it would
  have). R-006 is the first to CLEAR DSR, and it fails on fragility. The
  next candidate has to be stable ACROSS the sample, not merely large
  enough to survive the multiple-testing correction on a full-sample
  average.
- **Artifacts:** `backend/data/backtest/research/QualityLargeCapTiltStrategy-2016-08-26-2026-08-26-holdband5-results.json`
  (+ `-trades.csv`), alongside R-002's untouched original in the same
  directory.

---

### Defect found while building R-004 (fixed, not research-scoped)

`YFinanceClient.daily()` returned **all-NaN closes for any SINGLE-symbol
fetch**. With `group_by="ticker"` yfinance returns MultiIndex columns
(`("SPY","Close")`) even for one ticker, but the parser used the raw
frame whenever exactly one symbol was requested, so every
`row.get("Close")` missed its key.

This was live, not theoretical: `vix()` fetches `["^VIX"]` alone and was
returning `nan` in production — every NaN comparison is False, so the
regime classifier was silently degraded — and `/api/analytics` fetches
`["SPY"]` alone for its benchmark. Verified before/after against the live
API: `vix()` `nan` → `15.45`. Fixed via a shared `_frame_for_symbol`
helper used by both the daily and intraday parsers, plus a guard that
drops a bar it cannot price rather than emitting a NaN close that
silently poisons every downstream consumer. Pinned by
`tests/unit/test_yfinance_single_symbol_parse.py` (7 cases).

---

### Note — P.101 (p50.1, 2026-09-14): fixture verdicts and the journal review

Two changes that bear on how this log is used. No entry above changes.

- **Fixture replays can no longer print `EDGE_DETECTED`.** The harness's
  `pairs_replay`, `earnings_replay` and `event_replay` sources replay
  curated or seeded-random data through the real strategy code. They prove
  the pipeline runs; they cannot measure a market edge (a constructed pair
  reverts because it was built to). `_compute_results` now returns `NO_EDGE`
  for all three, and `bar_replay.FIXTURE_BAR_SOURCES` is the one list both
  that verdict and the promotion gate's `backtest_sharpe` exclusion read.
  PAIRS' stored Sharpe 34.9 result was already excluded from promotion
  (P.100 B5); re-running it now prints `NO_EDGE` as well.
- **The dashboard's journal review produces candidates, not conclusions.**
  Its findings (exit mix, same-day re-entry after a stop, the trade after a
  loss, hold-time and entry-hour buckets, per-strategy results, slippage) are
  computed on this system's own recent trades and shown with counts. The
  per-breakdown win rate, average, total and slippage medians are suppressed
  under five trades; streak lengths and single-trade P/L are shown at any
  count. A pattern worth pursuing goes through this log like
  any other idea: write the spec here first — with the window, the test and
  the gate fixed before looking at new data — then run it once. The review
  never feeds a parameter, the review queue or the engine.

---

*Next scheduled round: the standing weekly cadence resumes with R-007
(R-006 ran once on 2026-09-10 as pre-registered — NO_EDGE on the
regime-fragility gate despite the first DSR ≥ 0.95 on record, recorded
above).*

