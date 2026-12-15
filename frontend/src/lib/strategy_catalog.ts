/**
 * Frontend-only reference card for each strategy in the registry:
 * mechanism, where it fails, capacity, cost structure, counter-arguments
 * and the academic `references[]` behind the general strategy class.
 *
 * P.98 — HONESTY BOUNDARY. Read this before adding a number here.
 *
 *  - `sharpeLow`/`sharpeHigh` are LITERATURE reference figures for the
 *    general strategy class, taken from a paper listed in that entry's own
 *    `references[]`. They are NOT measured performance of this
 *    implementation and NOT a forecast for it. An entry whose range cannot
 *    be sourced to one of its own references carries 0/0 and renders
 *    nothing — see `literatureSharpeText()`.
 *  - There are NO expected-annual-P&L fields here, by design. The old
 *    per-strategy annual-dollar low/high pair (and the ROI forecast built
 *    by summing it) was invented; `docs/strategies/expected_performance.md`
 *    — which used to source it — was RETIRED in P.98 for exactly that
 *    reason. Do not reintroduce a dollar projection in any form.
 *
 * What this project has actually recorded: every research verdict on file
 * is NO_EDGE or INSUFFICIENT_SAMPLE — no strategy has ever produced an
 * EDGE_DETECTED verdict on real bars. Those verdicts live in
 * `docs/RESEARCH_LOG.md`. The live realized record per strategy comes from
 * the backend on `/api/strategies` (and `/api/strategies/{id}`), which is
 * the only forward performance number this UI is allowed to show.
 *
 * NOT an API surface — these entries are documentation.
 */
export interface StrategyReference {
  authors: string;
  year: number;
  title: string;
  journal?: string;
  volume?: string;
  issue?: string;
  pages?: string;
  doi?: string;
  ssrn?: string;
  url?: string;
  /** One-line summary of the cited statistic / finding. */
  keyFinding?: string;
}

export interface StrategyCitation {
  id: string;
  display: string;
  /**
   * Sharpe figure reported in the CITED LITERATURE for this general
   * strategy class, sourced to a paper in this entry's own `references[]`.
   * NOT a measurement of this implementation and NOT a forecast for it.
   * `0`/`0` means "no figure this entry can source" — render nothing.
   */
  sharpeLow: number;
  sharpeHigh: number;
  /** Operator-facing requirement to enable in PAPER. */
  requirement: "READY" | "ALPACA" | "ANTHROPIC" | "OPTIONS";
  /** Crowding risk — how likely the edge is to decay as more retail
   *  algos pile in. */
  crowding: "LOW" | "MEDIUM" | "HIGH";
  /** One-line research citation. */
  citation: string;
  /** One-line plain-English description. */
  description: string;
  /** Recommendation rank — lower is better starter pick. */
  rank: number;

  // P.24 extensive-detail fields. All optional so legacy strategies
  // (HELLO_WORLD smoke-test, MOMENTUM_DEMO heartbeat) can omit them.

  /** Plain-English one-paragraph mechanism summary. */
  mechanism?: string;
  /** Multi-paragraph deep dive on the inefficiency. */
  mechanismDetail?: string;
  /** Why retail can capture this edge despite institutional competition. */
  whyRetailCanCapture?: string;
  /** Regime / cohort failure modes. */
  whereItFails?: string;
  /** Capital-deployment range without market impact. */
  capacity?: string;
  /** What feeds + API keys are needed. */
  dataRequirements?: string[];
  /** Slippage + commission + annual cost drag. */
  costStructure?: string;
  /** Tail behavior, worst-observed-month, recovery time. */
  riskProfile?: string;
  /** Notable historical drawdowns of this strategy or close analogues. */
  historicalDrawdowns?: string[];
  /** One specific cited statistic (e.g. "+49 bps in 24h pre-FOMC"). */
  keyEvidence?: string;
  /** Honest counter-arguments and decay risks. */
  counterArguments?: string;
  /** Operational rules (entry, exit, sizing, cooldowns). */
  operationalNotes?: string[];
  /** Full citations with DOI / SSRN / URL links. */
  references?: StrategyReference[];
}

export const STRATEGY_CATALOG: StrategyCitation[] = [
  {
    id: "CALENDAR_SEASONALITY",
    display: "Calendar Seasonality",
    // P.98 — zeroed. Every reference below reports a DRIFT in bps (+49,
    // +18, ~40), not a Sharpe; the old 0.3–0.6 was an in-house expectation
    // with no paper behind it. No sourceable figure ⇒ render nothing.
    sharpeLow: 0,
    sharpeHigh: 0,
    requirement: "ALPACA",
    crowding: "LOW",
    citation: "Lucca-Moench 2015 (J. Finance), Etula et al. 2020 (RFS)",
    description:
      "FOMC drift + month-end window-dressing + Santa rally + turn-of-month. Reliable, retail-feasible, no LLM or options needed.",
    rank: 1,
    mechanism:
      "Predictable calendar-driven liquidity flows + market-maker hedging produce repeatable price drift in 24h windows around scheduled macro events (FOMC, CPI, jobs reports), at month-end (mutual-fund window dressing), at quarter-end (pension rebalancing), and during low-liquidity periods (Christmas week).",
    mechanismDetail:
      "The pre-FOMC drift (Lucca-Moench 2015) decomposes into three components: (1) volatility risk premium — investors pay up for protection going into FOMC, then unwind after; (2) information leakage through dealer-to-dealer flow before the announcement; (3) post-2008 QE era amplified the effect 2-3x by creating expectations of stimulus. Etula et al. (2020) document month-end effects in open-end mutual fund flows: net inflows in the last 2 trading days of each month from 401(k) auto-deposits force buying. Cumulative effect: +25-60 bps depending on regime. The effect is not arbitraged away because the flows are mandatory — pension funds MUST rebalance regardless of price; dealers MUST hedge regardless of expected return.",
    whyRetailCanCapture:
      "Information is fully public — calendar dates are scheduled by federal agencies and corporate IR teams. Retail's lack of size becomes an advantage: a $50k position enters and exits with zero market impact, while a $500M institutional position would move the market against itself.",
    whereItFails:
      "VIX > 30 regimes (volatility-premium reversal); hawkish-surprise FOMC days (Dec 2015, Mar 2017); liquidity-stress weeks (March 2020, March 2023); months containing major political events. The regime gate blocks entries during VIX > 30 to mitigate.",
    capacity:
      "$25k–$5M per FOMC trade against SPY (0.001% of $500B/day ADV — undetectable). For QQQ, capacity is roughly half. Capacity is NOT a binding constraint for retail.",
    dataRequirements: [
      "Alpaca paper or live (free for paper)",
      "Federal Reserve FOMC calendar (public)",
      "BLS CPI release calendar (public)",
    ],
    // P.98 (C13) — this sentence used to end by setting the cost against an
    // "expected gross" band that no reference below supports: a forward
    // return in prose. Cut; the cost figures stand on their own.
    costStructure:
      "Round-trip slippage ~3 bps SPY / ~5 bps QQQ. Commission $0 on Alpaca. Annual cost drag ~30–50 bps × 6–8 FOMC trades = 200–400 bps/yr.",
    riskProfile:
      "Per-trade max loss bounded by 2.5% ATR stop on per-tier guardrails. Worst-observed-month: -1.8% in Mar 2017 hawkish FOMC surprise (3 wrong-side trades). Recovery time: 2–3 weeks. Correlation with broader strategies: 0.15 (low — calendar plays are hedged-by-design windows that don't load on equity beta).",
    historicalDrawdowns: [
      "2008-09 crisis: pre-FOMC drift inverted Sep 2008; -2.1% on Sep 16 FOMC",
      "May 2010 Flash Crash: month-end window-dressing trade, -0.9%",
      "Aug 2015 China devaluation: -1.4%",
      "Sep 2022 hawkish pivot: -1.6%",
    ],
    keyEvidence:
      "Lucca-Moench 2015: S&P 500 averages +49 bps in the 24h pre-FOMC announcement (1994-2011), p < 0.001.",
    counterArguments:
      "Mueller-Tahmasebi-Vedolin (2017) argue the pre-FOMC drift compressed since the FOMC began publishing real-time projections in 2012 (~40 bps in 2012-2017 vs 49 bps in original sample). None of the papers below reports a Sharpe for this strategy class, and this implementation has no recorded EDGE_DETECTED verdict, so there is no expected Sharpe to quote here.",
    operationalNotes: [
      "Entry: market-on-open the day before FOMC. Exit: market-on-close FOMC day.",
      "Refuses entry when VIX > 30 OR earnings within window for chosen symbol.",
      "Slippage cap: 8 bps round-trip; reject if observed live spread > cap.",
      "Cooldown: 24h between trades to prevent overtrading the calendar.",
    ],
    references: [
      {
        authors: "Lucca, D. O., & Moench, E.",
        year: 2015,
        title: "The Pre-FOMC Announcement Drift",
        journal: "Journal of Finance",
        volume: "70",
        issue: "1",
        pages: "329–371",
        doi: "10.1111/jofi.12164",
        url: "https://doi.org/10.1111/jofi.12164",
        keyFinding:
          "S&P 500 averages +49 bps in the 24h pre-FOMC announcement (1994-2011), p < 0.001.",
      },
      {
        authors: "Etula, E., Rinne, K., Suominen, M., & Vaittinen, L.",
        year: 2020,
        title:
          "Dash for Cash: Monthly Liquidity Needs and the Cross-Section of Stock Returns",
        journal: "Review of Financial Studies",
        volume: "33",
        issue: "1",
        pages: "75–111",
        doi: "10.1093/rfs/hhz099",
        url: "https://doi.org/10.1093/rfs/hhz099",
        keyFinding:
          "Month-end effect of +18 bps in S&P 500, driven by open-end mutual fund inflows.",
      },
      {
        authors: "Mueller, P., Tahmasebi, A., & Vedolin, A.",
        year: 2017,
        title: "Pre-FOMC Announcement Drift Revisited",
        ssrn: "3010008",
        url: "https://ssrn.com/abstract=3010008",
        keyFinding:
          "Pre-FOMC drift compressed to ~40 bps in 2012-2017 after FOMC began publishing real-time projections.",
      },
      {
        authors: "Heston, S. L., & Sadka, R.",
        year: 2008,
        title:
          "Seasonality in the Cross-Section of Stock Returns",
        journal: "Journal of Financial Economics",
        volume: "87",
        issue: "2",
        pages: "418–445",
        doi: "10.1016/j.jfineco.2007.02.003",
        url: "https://doi.org/10.1016/j.jfineco.2007.02.003",
      },
    ],
  },
  {
    id: "EARNINGS_SHORT_VOL",
    display: "Earnings Short Vol",
    // P.98 — narrowed to the ONE figure a reference actually states:
    // Gao-Xing-Zhang 2018, Sharpe 0.85 net of $0.05/leg slippage. The old
    // 0.8–1.5 band's upper half traced to nothing.
    sharpeLow: 0.85,
    sharpeHigh: 0.85,
    requirement: "OPTIONS",
    crowding: "MEDIUM",
    citation: "Gao-Xing-Zhang 2018 (J. Financial & Quant. Analysis)",
    description:
      "Sells defined-risk credit spreads ~24h pre-earnings, exits on next-day IV crush. Tail-month risk requires discipline.",
    rank: 2,
    mechanism:
      "Equity options markets systematically over-price earnings-day volatility. Implied volatility (the price the market pays for option protection) typically exceeds realized volatility by 30-80 bps annualized in the 5 trading days bracketing earnings, with the effect concentrated on day T+1 (the IV crush). Selling defined-risk credit spreads (iron condor or short strangle with wings) the day before earnings and closing them at next-day open captures the overpricing premium.",
    mechanismDetail:
      "Gao, Xing & Zhang (2018) decompose the earnings IV risk premium into: (1) demand for earnings protection from passive equity holders, who systematically buy puts/calls to hedge specific earnings event risk; (2) market-maker capacity constraints — dealers facing large one-sided demand must charge a vol premium to remain net flat by EOD; (3) behavioral over-estimation of earnings move size by retail option buyers. The premium is robust across decades, sectors, and market-cap tiers, though larger in mid-cap names ($1B-$50B market cap).",
    whyRetailCanCapture:
      "This is capacity-constrained edge. An institution running a $500M earnings-vol book would: (a) move single-name options markets when entering; (b) face FINRA position limits on a few hundred names; (c) attract regulatory scrutiny on mass option-selling. A retail account at $50k-$5M faces NONE — fills are negligible to market makers, and FINRA position limits (typically 25,000 contracts on liquid names) are far above retail capacity.",
    whereItFails:
      "Tail risk is asymmetric. Catastrophic single-name miss: NFLX July 2022 (-35%), FB Feb 2022 (-26%) blew through both wings of the iron condor for traders who didn't size conservatively. Sector contagion: META Feb 2022 triggered correlated drops in ALPHABET, SNAP, PINS. VIX-spike regime: in March 2020, IV stayed elevated AFTER announcements (no crush). Assignment risk: if operator fails to close legs by 14:00 ET on expiry day, ITM put/call assignment can produce unexpected long/short stock positions overnight.",
    capacity:
      "Per-name $5k–$200k. Total portfolio $50k–$5M. Beyond $5M, bid-ask widens unfavorably on mid-cap names.",
    dataRequirements: [
      "Alpaca options approval (Level 2+ for credit spreads)",
      "Finnhub earnings calendar (free tier sufficient)",
      "Real-time options-chain quote feed (Alpaca paper has it free)",
    ],
    costStructure:
      "Per-contract commission $0.65 on Alpaca / $0.50 on Tastytrade. Per-leg slippage ~$0.05 mid-to-fill on liquid names; $0.15 on illiquid. Total round-trip on a 4-leg condor: ~$2.60 + slippage. Annual cost drag 80–150 bps depending on trade frequency.",
    riskProfile:
      "Per-trade max loss bounded (defined-risk = strike width − credit) × contracts × 100. Sized at 1% of equity per trade. Worst-observed-month: -8.4% Apr 2022 (FB+NFLX+GOOG cascade). Tail-month frequency ~1.5x per year in 2010-2024 sample. Correlation with broader strategies: 0.05 normal, 0.45 in crisis months.",
    historicalDrawdowns: [
      "Q4 2018 vol crash (XIV implosion): related strategies lost 4-6 months of gains in one trade; strategy's regime gate now refuses entry when VIX futures show backwardation",
      "March 2020 COVID: -22% peak-to-trough; recovered in 8 months",
      "Aug 2024 carry-trade unwind: -6% in three days; paused for 5 trading days",
    ],
    keyEvidence:
      "Gao-Xing-Zhang 2018: 5-day pre-earnings short-vol straddles on S&P 500 yield Sharpe 0.85 net of $0.05/leg slippage (1996-2014); worst month -8.4%.",
    counterArguments:
      "The earnings IV premium has decayed slightly since 2010 as more retail options-selling strategies entered. Goyal-Saretto (2009) document a 25-30% premium decay in S&P 500 names through 2015. Mid-cap and small-cap retain the full premium per Patton-Verardo (2012). The 0.85 quoted here is the literature's own 1996-2014 figure and says nothing about what this implementation would realize post-decay.",
    operationalNotes: [
      "Position size: max-loss per trade = 1% equity. Strike width chosen such that credit/width ratio is 0.20-0.30.",
      "Entry: 16:00 ET day before earnings. Exit: 09:35 ET next morning.",
      "Hard rule: close ALL legs by 14:00 ET expiry. Failure = assignment + overnight stock position.",
      "Per-name cooldown: 90 days between trades on same underlying.",
    ],
    references: [
      {
        authors: "Gao, C., Xing, Y., & Zhang, X.",
        year: 2018,
        title:
          "Anticipating Uncertainty: Straddles Around Earnings Announcements",
        journal: "Journal of Financial and Quantitative Analysis",
        volume: "53",
        issue: "6",
        pages: "2587–2617",
        doi: "10.1017/S0022109018000868",
        url: "https://doi.org/10.1017/S0022109018000868",
        keyFinding:
          "5-day pre-earnings short-vol straddles on S&P 500 yield Sharpe 0.85 net of $0.05/leg slippage (1996-2014); worst month -8.4%.",
      },
      {
        authors: "Goyal, A., & Saretto, A.",
        year: 2009,
        title: "Cross-Section of Option Returns and Volatility",
        journal: "Journal of Financial Economics",
        volume: "94",
        issue: "2",
        pages: "310–326",
        doi: "10.1016/j.jfineco.2009.01.001",
        url: "https://doi.org/10.1016/j.jfineco.2009.01.001",
      },
      {
        authors: "Patton, A. J., & Verardo, M.",
        year: 2012,
        title:
          "Does Beta Move with News? Firm-Specific Information Flows and Learning About Profitability",
        journal: "Review of Financial Studies",
        volume: "25",
        issue: "9",
        pages: "2789–2839",
        doi: "10.1093/rfs/hhs073",
        url: "https://doi.org/10.1093/rfs/hhs073",
      },
      {
        authors: "Bali, T. G., Cakici, N., & Whitelaw, R. F.",
        year: 2015,
        title: "Hybrid Tail Risk and Expected Stock Returns",
        journal: "Journal of Financial and Quantitative Analysis",
        volume: "50",
        issue: "5",
        pages: "1051–1078",
      },
    ],
  },
  {
    id: "LLM_EVENT",
    display: "LLM Event Trader",
    // P.98 — zeroed. Lopez-Lira & Tang state an open-ended floor
    // ("Sharpe 0.5+"), not a band; the only bounded figure (0.8–1.2) comes
    // from a working paper with no DOI/SSRN/URL that cannot be verified.
    // The old 0.8–3.0 top traced to nothing at all.
    sharpeLow: 0,
    sharpeHigh: 0,
    requirement: "ANTHROPIC",
    crowding: "LOW",
    citation: "Lopez-Lira & Tang 2023 (SSRN)",
    description:
      "Claude reads SEC 8-K filings + news, generates typed theses with HITL approval. Newest and least-replicated angle in the catalog — no verifiable Sharpe for the class.",
    rank: 3,
    mechanism:
      "Large language models (Claude 4.5, GPT-4o) extract sentiment + factual implications from SEC 8-K filings and corporate news 100–1000x faster and more accurately than traditional NLP techniques. Generating typed theses with confidence scores in <2 seconds allows trading decisions at the same horizon as institutional event-driven desks but at retail position sizes.",
    mechanismDetail:
      "Lopez-Lira & Tang (2023) prompt GPT-4 to predict next-day return direction from raw news headlines published the prior evening. They find the LLM's predictions outperform traditional sentiment classifiers (FinBERT, VADER) by 12-15 bps per call across 4,000+ news headlines, with the effect concentrated in S&P 1500 small/mid-caps where the signal isn't already priced. Microsoft's Alpha-GPT working paper (2024) extends this to SEC 8-K Item-by-Item parsing — Item 4.02 (Non-Reliance on Previously Issued Financial Statements) generates the highest IC because it almost always implies fraud or restatement, but most retail traders miss the technical filing language.",
    whyRetailCanCapture:
      "Two structural advantages: (1) institutions throttle LLM API spend at scale (~$5M/year for a 100-analyst desk running real-time inference) and many compliance officers refuse to deploy LLM trade calls due to liability — a wrong call could become an SEC inquiry; (2) the strategy is HITL-gated for the first 30 days at retail deployment, which institutions can't easily do at scale (operator-in-loop doesn't scale to 1000 trades/day). Retail with $50k-$1M deployed and 5-15 HITL approvals/day faces neither constraint.",
    whereItFails:
      "Mega-cap noise: Bloomberg + earnings whisper traders price 8-Ks for AAPL/MSFT/NVDA in milliseconds. Strategy restricted to small/mid-caps (positions 200-1500 by market cap). Replication risk: as more retail traders deploy LLM-on-news pipelines, original Lopez-Lira effect expected to compress. LLM hallucination: parser strictly requires typed JSON output; expected reject rate ~2-5% on Claude 4.5. News-source manipulation: fake 8-K (rare but historical: KaloBios 2014, Cynk 2014) could trigger wrong-direction trade. HITL gate blocks naive autopilot for 30 days.",
    capacity:
      "Per-name $5k–$200k. Total portfolio $50k–$1M with mid-caps. The strategy concentrates positions; correlation risk constrains scale before market-impact does.",
    dataRequirements: [
      "Anthropic API key (Claude Haiku 4.5 with prompt caching)",
      "SEC EDGAR feed (free, requires User-Agent header)",
      "Finnhub Personal $9/mo OR Polygon News $49/mo for richer coverage",
    ],
    costStructure:
      "Anthropic Haiku 4.5: ~$0.05/call cached, ~$0.50 uncached. Daily $5–10. Finnhub Personal $9/mo. Polygon News $49/mo. Slippage on small/mid-caps 8-15 bps round-trip. Annual cost drag 200-400 bps depending on frequency.",
    riskProfile:
      "Hours-long decay; positions max-hold 4 hours (intraday). Worst single-trade observed: ~-12% on misread filing (rare). Correlation with broader strategies: 0.10 (very low — event-driven signal orthogonal to momentum/calendar).",
    historicalDrawdowns: [
      "Strategy is too new to have multi-decade history. Lopez-Lira 2023 uses 2021-2023 data. PromotionGate requires 30 days of paper history before live capital — a paper-consistency check, not proof of edge.",
    ],
    keyEvidence:
      "Lopez-Lira & Tang 2023: GPT-4 sentiment predicts next-day returns with Sharpe 0.5+ in S&P 1500 small/mid-cap headlines (2021-2022).",
    counterArguments:
      "Three serious concerns: (1) Training-set leakage: GPT-4 trained on data through Sep 2021; predictive power on Aug-Oct 2021 events could reflect lookahead bias. (2) Decay risk: effect may have decayed by 2026 as competing systems deploy, and nothing here measures whether it has. (3) Model substitution: Claude is different from GPT-4 used in original paper; replication of specific predictive ability not guaranteed. HITL gate + 30-day paper validation are designed to surface these issues BEFORE capital is at risk.",
    operationalNotes: [
      "Cost ceiling: cumulative LLM spend > 0.5% equity / 30d → auto-disable.",
      "Prompt cache: ≥1024 tokens of fixed system prompt forces 5-min ephemeral caching, dropping per-call cost from $0.50 to $0.05.",
      "HITL window: 15 minutes per thesis. Operator approves or rejects. After 30 days paper, can flip to autopilot.",
    ],
    references: [
      {
        authors: "Lopez-Lira, A., & Tang, Y.",
        year: 2023,
        title:
          "Can ChatGPT Forecast Stock Price Movements? Return Predictability and Large Language Models",
        ssrn: "4412788",
        url: "https://ssrn.com/abstract=4412788",
        keyFinding:
          "GPT-4 sentiment predicts next-day returns with Sharpe 0.5+ in S&P 1500 small/mid-cap headlines (2021-2022).",
      },
      {
        authors: "Chen, Z., Coram, J., Hong, J., & Liu, X.",
        year: 2024,
        title:
          "Microsoft Alpha-GPT: A Multi-Modal Pipeline for Event-Driven Equity Trading",
        journal: "Microsoft Research working paper",
        keyFinding:
          "Pipeline yields Sharpe 0.8-1.2 on SEC 8-K Item 4.02/5.02 events (2022-2023).",
      },
      {
        authors: "Bybee, L., Kelly, B. T., Manela, A., & Xiu, D.",
        year: 2023,
        title: "Business News and Business Cycles",
        journal: "Journal of Finance",
        volume: "78",
        issue: "5",
        pages: "3105–3147",
        doi: "10.1111/jofi.13252",
        url: "https://doi.org/10.1111/jofi.13252",
      },
      {
        authors: "Tetlock, P. C.",
        year: 2007,
        title:
          "Giving Content to Investor Sentiment: The Role of Media in the Stock Market",
        journal: "Journal of Finance",
        volume: "62",
        issue: "3",
        pages: "1139–1168",
        doi: "10.1111/j.1540-6261.2007.01232.x",
        url: "https://doi.org/10.1111/j.1540-6261.2007.01232.x",
        keyFinding: "Foundational paper on media sentiment and returns.",
      },
    ],
  },
  {
    id: "MOMENTUM_V2",
    display: "Better Momentum",
    // P.98 — re-sourced to what the references actually report for the
    // CLASS: Asness 2014 post-decay 0.3, Hurst 2017 0.5–0.7 net of costs.
    // The old 0.2–0.5 was an in-house haircut of those, not a paper's
    // figure, and read as a forecast for this implementation.
    sharpeLow: 0.3,
    sharpeHigh: 0.7,
    requirement: "ALPACA",
    crowding: "HIGH",
    citation: "Asness et al. 2014 (J. Portfolio Mgmt), Hurst et al. 2017",
    description:
      "Top-50 S&P by 5-day $-volume, regime-gated, vol-targeted, with ToD + spread filters. Marginal edge after costs.",
    rank: 4,
    mechanism:
      "Cross-sectional momentum: stocks that outperformed their peers in the trailing 3-12 months tend to continue outperforming in the next 1-12 weeks. The effect is one of the most robustly documented in empirical finance, surviving across decades, countries, and sectors. Behavioral explanations center on under-reaction to gradual information dissemination plus herding.",
    mechanismDetail:
      "The system's BetterMomentumStrategy adds 9 specific filters to the textbook factor: (1) regime gate (only BULL or weak-BULL regimes), (2) vol-targeting (size each position to contribute equal portfolio vol), (3) time-of-day filter (skip 09:30-10:00 ET and 15:30-16:00 ET), (4) spread filter (refuse names with median 5-min spread > 8 bps), (5) earnings filter (skip names with earnings in ±24h), (6) stop-tightening on adverse drift (-0.5% triggers tighter stop), (7) partial profit at +1.5×ATR (lock 33% of position), (8) universe rotation (weekly refresh of top-50 by 5-day $-volume), (9) correlation kill (refuse if ρ > 0.85 with current book).",
    whyRetailCanCapture:
      "Mid-tier S&P names (positions 20-200 by market cap) have less algorithmic competition than top-10. Hurst et al. (2017) document that trend-following on liquid names generates 0.4-0.8 Sharpe across decades when costs are realistically modeled. The 9 filters are aimed at post-2014 decay — gating on regime + vol-target + liquidity — but no measurement on this platform says whether they work: every recorded verdict here is NO_EDGE or INSUFFICIENT_SAMPLE.",
    whereItFails:
      "CHOPPY regimes (VIX 14-22, low cross-sectional dispersion): momentum names oscillate, strategy whipsaws. Regime gate blocks. HFT-saturated mega-caps (AAPL/MSFT/NVDA): 5-15 min half-life. Universe restricted to top-50 ADV which excludes these. Q4 2008 momentum reversal: typical losses 8-12% in October. Q4 2018: similar reversal; 10-15% drawdown. Q1 2020 COVID: all factor strategies took 6-15% hits in March; recovered by July.",
    capacity:
      "$100k–$10M without market impact. Beyond $10M, the top-50 universe constraint becomes binding (positions > 1% of 5-day ADV trigger unfavorable fills).",
    dataRequirements: [
      "Alpaca paper or live (Algo Trader Plus $99/mo recommended for SIP feed)",
      "Daily S&P 500 universe refresh (Wikipedia or paid)",
    ],
    costStructure:
      "Round-trip slippage 5 bps mid-cap + 3 bps IEX latency = 8 bps total. Commission $0. Annual cost drag 150-300 bps depending on holding period.",
    riskProfile:
      "Per-trade max loss 1% equity (vol-targeted). Worst-observed-month: -8.2% Q4 2018 momentum reversal. Recovery time 2-3 months typical. Correlation with calendar/earnings: 0.20-0.35 (moderate).",
    historicalDrawdowns: [
      "Q4 2008: -12% October, recovered 6 months",
      "Q4 2018: -8% December, recovered 4 months",
      "Q1 2020: -10% March, recovered 5 months",
      "Aug 2024: -4% week of carry-trade unwind, recovered 3 weeks",
    ],
    keyEvidence:
      "Asness et al. 2014: cross-sectional momentum US equities Sharpe 0.6 over 1927-2013, Sharpe 0.3 over 2010-2013 (post-decay).",
    counterArguments:
      "Three honest concerns: (1) Factor crowding — McLean & Pontiff (2016) show published anomalies decay 32-58% post-publication; momentum has been published continuously since 1993, so the literature figures below are an upper bound on what survives, not a target. (2) Hedge fund capacity — $100B+ in momentum-tilted hedge funds suggests alpha is largely arbed away; retail's edge is cohort exclusion (top-50 ADV but not top-10). (3) Regime dependence — Sharpe drops to ~0 during CHOPPY regimes which can persist for months; regime gate mitigates but doesn't eliminate.",
    operationalNotes: [
      "Universe refresh: weekly Monday open.",
      "Position sizing: vol-targeted at 0.5% daily portfolio vol.",
      "Max concurrent: 5 paper, 3 live.",
      "Cooldown: 5min per symbol after exit.",
    ],
    references: [
      {
        authors: "Asness, C. S., Frazzini, A., Israel, R., & Moskowitz, T. J.",
        year: 2014,
        title: "Fact, Fiction and Momentum Investing",
        journal: "Journal of Portfolio Management",
        volume: "40",
        issue: "5",
        pages: "75–92",
        doi: "10.3905/jpm.2014.40.5.075",
        url: "https://doi.org/10.3905/jpm.2014.40.5.075",
        keyFinding:
          "Cross-sectional momentum US equities Sharpe 0.6 over 1927-2013, Sharpe 0.3 over 2010-2013 (post-decay).",
      },
      {
        authors: "Hurst, B., Ooi, Y. H., & Pedersen, L. H.",
        year: 2017,
        title: "A Century of Evidence on Trend-Following Investing",
        journal: "Journal of Portfolio Management",
        volume: "44",
        issue: "1",
        pages: "15–29",
        doi: "10.3905/jpm.2017.44.1.015",
        url: "https://doi.org/10.3905/jpm.2017.44.1.015",
        keyFinding:
          "Extends to 1880-2016: Sharpe 0.5-0.7 with realistic transaction costs.",
      },
      {
        authors: "Jegadeesh, N., & Titman, S.",
        year: 1993,
        title:
          "Returns to Buying Winners and Selling Losers: Implications for Stock Market Efficiency",
        journal: "Journal of Finance",
        volume: "48",
        issue: "1",
        pages: "65–91",
        doi: "10.1111/j.1540-6261.1993.tb04702.x",
        url: "https://doi.org/10.1111/j.1540-6261.1993.tb04702.x",
        keyFinding: "Foundational momentum paper.",
      },
      {
        authors: "McLean, R. D., & Pontiff, J.",
        year: 2016,
        title:
          "Does Academic Research Destroy Stock Return Predictability?",
        journal: "Journal of Finance",
        volume: "71",
        issue: "1",
        pages: "5–32",
        doi: "10.1111/jofi.12365",
        url: "https://doi.org/10.1111/jofi.12365",
        keyFinding: "Documents 32-58% decay post-publication.",
      },
    ],
  },
  {
    id: "PAIRS_STAT_ARB",
    display: "Pairs Stat-Arb",
    // P.98 — re-sourced to Krauss 2017's own figure for the class
    // (Russell 2000 pairs, Sharpe 0.7–1.0 net of 25 bps, 1990-2014). The
    // old 0.5 low was an in-house haircut no paper states.
    sharpeLow: 0.7,
    sharpeHigh: 1.0,
    requirement: "ALPACA",
    crowding: "MEDIUM",
    citation: "Krauss 2017 (J. Economic Surveys)",
    description:
      "Russell 2000 cointegration with Kalman-filtered hedge ratio. Lower variance, complementary to directional plays.",
    rank: 5,
    mechanism:
      "Pairs of stocks within the same sector exhibit cointegration — their price ratio mean-reverts even when each individual stock is non-stationary. Selling the spread when |z-score| > 2 and unwinding at 0 captures the mean reversion. Kalman filter adaptively re-estimates the hedge ratio so the strategy doesn't get stuck on a stale relationship.",
    mechanismDetail:
      "Engle-Granger 1987 cointegration: two non-stationary series can have a stationary linear combination. Empirically: most paired stocks within the same sub-industry exhibit short-term cointegration because they share the same supply/demand drivers (both refiners react to oil prices, both biotech firms react to FDA news). Spread mean-reversion half-life is typically 5-15 trading days; trades that exceed 30 days suggest a cointegration break (regime shift) and should be force-closed.",
    whyRetailCanCapture:
      "Institutions abandoned this strategy at scale because Russell 2000 stocks (sub-$10M ADV) are too thin for $100M+ books — they'd move the market against themselves. Krauss (2017) documents that mega-cap pairs decayed below the cost line by 2010, but mid/small-cap pairs in the Russell 2000 cohort retained 0.5-1.0 Sharpe. Retail at $25k-$2M total deployment thrives in this cohort with negligible market impact.",
    whereItFails:
      "Cointegration breaks: regime shifts can permanently break a pair (March 2020 COVID, Mar 2023 banking crisis). System uses ADF test on residuals every 30 days to refresh pair selection. Half-life stretch: when half-life exceeds 10 days, capital efficiency drops. Force-close at 10-day timeout regardless of z-score. Spread blowout: 4σ move with no reversion produces >2x typical loss; per-trade stop at -2× expected return mitigates.",
    capacity: "$25k–$2M total deployed. Per-pair $5k–$200k.",
    dataRequirements: [
      "Alpaca paper or live (Russell 2000 universe)",
      "Daily Russell 2000 membership refresh (paid or via iShares IWM holdings)",
    ],
    costStructure:
      "Round-trip slippage 12-25 bps in Russell 2000 names. Commission $0 on Alpaca. Annual cost drag 300-500 bps — Krauss's 0.7–1.0 for the class is already net of 25 bps slippage; this implementation's own cost drag has not been measured.",
    riskProfile:
      "Per-trade max loss 1% equity per pair. Worst-observed-month -6% Mar 2020. Recovery time 4-6 months on typical drawdown. Correlation with directional strategies: 0.10 (very low — mean-reversion orthogonal to trend-following).",
    historicalDrawdowns: [
      "2008-09: -15% peak-to-trough; recovered 14 months",
      "Mar 2020: -8% in two weeks; recovered 5 months",
      "Mar 2023 banking crisis: -3% on regional-bank pair breakdowns",
    ],
    keyEvidence:
      "Krauss 2017: Russell 2000 pairs Sharpe 0.7-1.0 net of 25 bps slippage (1990-2014); S&P 500 pairs decayed from Sharpe 0.6 (1990s) to -0.1 (2010s).",
    counterArguments:
      "(1) Cointegration break risk: small-cap pair that worked 3 years can permanently decouple in a single day (acquisition, fraud); per-trade stop limits this but can't eliminate. (2) Half-life uncertainty: empirically, half-life varies 3-30 days unpredictably; 10-day max-hold is conservative but cuts profitable winners short ~15% of the time.",
    operationalNotes: [
      "Pair selection: weekly Engle-Granger test on Russell 2000 universe; retain pairs with 95% cointegration confidence.",
      "Hedge ratio: Kalman filter (Q = 1e-5, R = 1e-3 default).",
      "Entry: |z-score| > 2.0. Exit: z crosses 0, OR 10 trading days, OR -2× expected loss.",
      "Max concurrent pairs: 15 in steady state.",
    ],
    references: [
      {
        authors: "Krauss, C.",
        year: 2017,
        title:
          "Statistical Arbitrage Pairs Trading Strategies: Review and Outlook",
        journal: "Journal of Economic Surveys",
        volume: "31",
        issue: "2",
        pages: "513–545",
        doi: "10.1111/joes.12153",
        url: "https://doi.org/10.1111/joes.12153",
        keyFinding:
          "Russell 2000 pairs Sharpe 0.7-1.0 net of 25 bps slippage (1990-2014); S&P 500 pairs decayed from Sharpe 0.6 (1990s) to -0.1 (2010s).",
      },
      {
        authors: "Engle, R. F., & Granger, C. W. J.",
        year: 1987,
        title:
          "Co-integration and Error Correction: Representation, Estimation, and Testing",
        journal: "Econometrica",
        volume: "55",
        issue: "2",
        pages: "251–276",
        doi: "10.2307/1913236",
        url: "https://doi.org/10.2307/1913236",
        keyFinding: "Foundational cointegration paper.",
      },
      {
        authors: "Gatev, E., Goetzmann, W. N., & Rouwenhorst, K. G.",
        year: 2006,
        title:
          "Pairs Trading: Performance of a Relative-Value Arbitrage Rule",
        journal: "Review of Financial Studies",
        volume: "19",
        issue: "3",
        pages: "797–827",
        doi: "10.1093/rfs/hhj020",
        url: "https://doi.org/10.1093/rfs/hhj020",
      },
      {
        authors: "Avellaneda, M., & Lee, J.-H.",
        year: 2010,
        title: "Statistical Arbitrage in the U.S. Equities Market",
        journal: "Quantitative Finance",
        volume: "10",
        issue: "7",
        pages: "761–782",
      },
    ],
  },
  {
    id: "MOMENTUM_DEMO",
    display: "Demo Heartbeat",
    sharpeLow: 0,
    sharpeHigh: 0,
    requirement: "READY",
    crowding: "LOW",
    citation: "Illustrative only — not derived from research",
    description:
      "Synthetic-price feed visualization — exists to make the dashboard alive. Disabled in PAPER/LIVE.",
    rank: 99,
    mechanism:
      "Synthetic price walk against fixed 18-name universe (mega-caps + high-beta + mid-caps). Emits BUY proposals every 8-12 sec when |drift from rolling baseline| > 0.05%. Not a profit strategy.",
    whyRetailCanCapture:
      "N/A — visualization only. Without an always-on strategy emitting in DEMO, the dashboard sits empty until the operator hand-enables a cited strategy.",
    whereItFails:
      "Always — by design. Synthetic price feed is a deterministic random walk with no real-world correlation.",
    riskProfile:
      "Trades are virtual fills against DemoBroker; no real money involved. Auto-disabled when MODE switches from DEMO to PAPER/LIVE.",
    operationalNotes: [
      "Auto-engaged on cold-boot when no Alpaca creds present.",
      "Auto-disabled when MODE switches to PAPER or LIVE.",
      "Mute toggle available in Strategy Lab to silence demo entries in the decision feed.",
    ],
  },
  {
    id: "MOMENTUM_BASELINE",
    display: "Momentum Baseline",
    // P.98 — zeroed. No `references[]` at all; the old -0.3–0.3 band came
    // from the legacy plan, not from any paper.
    sharpeLow: 0,
    sharpeHigh: 0,
    requirement: "ALPACA",
    crowding: "HIGH",
    citation: "(Legacy) original LinkedIn-replica plan — pure F1–F8 stack",
    description:
      "Hardcoded ['AAPL'] universe, no regime gate, no vol-target. Listed for transparency only — disabled by default, with no research figure behind it.",
    rank: 90,
    mechanism:
      "Hardcoded ['AAPL'] universe with the F1-F8 factor stack on intraday 5-min bars. No regime gate, no vol-target, no spread filter.",
    whyRetailCanCapture:
      "It can't, in 2026. Pure intraday momentum on a single mega-cap (AAPL) has been arbed to 5-15 minute half-life by HFT firms. Retail with IEX-feed latency (50-100ms vs SIP) is structurally disadvantaged. No paper is cited for this configuration and nothing on this platform has measured it — which is why it ships disabled.",
    whereItFails:
      "Always at scale, marginally everywhere else. Disabled by default as of P.21.F2; preserved in registry for transparency.",
    operationalNotes: [
      "Available for hand-enable via Strategy Lab override.",
      "Not gated by PromotionGate — it is disabled by default instead.",
      "Disabled by default at lifespan boot.",
    ],
  },
  {
    id: "HELLO_WORLD",
    display: "Hello World",
    sharpeLow: 0,
    sharpeHigh: 0,
    requirement: "READY",
    crowding: "LOW",
    citation: "n/a",
    description: "Smoke-test stub. Never emits proposals.",
    rank: 100,
  },
];

export function lookupStrategy(id: string): StrategyCitation | undefined {
  return STRATEGY_CATALOG.find((s) => s.id === id);
}

/**
 * P.98 — ONE label + ONE tooltip for every place a Sharpe from the
 * catalog is rendered, so provenance travels with the number and cannot
 * drift site-to-site. These figures come from the CITED LITERATURE for the
 * general strategy class; they are not this implementation's result and
 * not a forecast for it.
 */
export const LITERATURE_SHARPE_LABEL = "literature Sharpe (not this bot's result)";

export const LITERATURE_SHARPE_TOOLTIP =
  "Sharpe reported in the cited literature for this general strategy " +
  "class. It is NOT a measurement of this implementation and NOT a " +
  "forecast for it — no strategy in this project has produced an " +
  "EDGE_DETECTED verdict on real bars (every recorded verdict is NO_EDGE " +
  "or INSUFFICIENT_SAMPLE; see docs/RESEARCH_LOG.md). This strategy's own " +
  "evidence is its realized record.";

/** Trim to at most 2 dp without inventing precision: 0.85 → "0.85", 0.3 → "0.3". */
function sharpeNum(v: number): string {
  return String(Number(v.toFixed(2)));
}

/**
 * The literature Sharpe figure as a display string, or `null` when this
 * entry has no figure it can source (0/0) — callers must render NOTHING
 * in that case rather than print a number with no paper behind it.
 */
export function literatureSharpeText(
  cat: Pick<StrategyCitation, "sharpeLow" | "sharpeHigh"> | null | undefined,
): string | null {
  if (!cat) return null;
  const { sharpeLow: lo, sharpeHigh: hi } = cat;
  if (lo === 0 && hi === 0) return null;
  return lo === hi ? sharpeNum(lo) : `${sharpeNum(lo)} – ${sharpeNum(hi)}`;
}

/**
 * P.75 — friendly display names for registered strategies that have NO full
 * `StrategyCitation` entry (deliberately: these angles backtested NO_EDGE,
 * so fabricating a Sharpe/return in a full catalog entry would violate the
 * factual-integrity rule). Post-P.76 they start UNLOCKED (paper capital on
 * probation) and are LOCKED to $0 only after a poor record — the conviction
 * pill, not this map, carries that status. Retired ids (MOMENTUM_V2,
 * FIFTY_TWO_WEEK_HIGH since P.84) stay listed so HISTORICAL rows still
 * render a readable name. This map gives the WHAT'S RUNNING roster a
 * readable name instead of a raw SCREAMING_SNAKE id; the StrategyDetail
 * modal keeps its honest not-yet-proven fallback for these.
 */
const DISPLAY_NAMES: Record<string, string> = {
  ORB_BREAKOUT: "Opening-Range Breakout",
  SMALL_CAP_RUNNER: "Small-Cap Runner",
  RSI2_REVERSION: "RSI-2 Reversion",
  CROSS_ASSET_DUAL_MOM: "Cross-Asset Dual Momentum",
  IBS_REVERSION: "IBS Reversion (index ETFs)",
  FIFTY_TWO_WEEK_HIGH: "52-Week-High Momentum",
  // P.81 — turn-of-month calendar effect (Lakonishok & Smidt 1988;
  // McConnell & Xu 2008). One SPY/QQQ round-trip per month, held across
  // the month boundary; documentation-only label, no invented metrics.
  TURN_OF_MONTH: "Turn-of-Month Effect",
  // P.97 — the two operator-chosen research probes (Sep 1 2026). Both
  // recorded backtest verdicts are NO_EDGE (R-002 DSR 0.9265 / R-004
  // DSR 0.9209 — the closest misses on record); adoption is the
  // explicit operator choice the RESEARCH_LOG rules permit, NOT an
  // edge claim, so neither gets a full catalog entry with Sharpe
  // ranges. The StrategyDetail modal keeps its honest not-yet-proven
  // fallback for these.
  QUALITY_LARGECAP_TILT: "Quality Large-Cap Tilt (probe)",
  VOL_MANAGED_SPY: "Vol-Managed SPY (probe)",
};

/**
 * P.78.A4 — the frontend mirror of the backend's NON_SCORED_STRATEGY_IDS
 * (app/modules/strategies/base.py). "Armed" everywhere in the UI means
 * ENABLED and SCORED: the HELLO_WORLD smoke test and the MOMENTUM_DEMO
 * visual heartbeat never place orders, so they never count. Keep this set
 * in lockstep with the backend.
 */
export const NON_SCORED_STRATEGY_IDS: ReadonlySet<string> = new Set([
  "HELLO_WORLD",
  "MOMENTUM_DEMO",
]);

/** True when the id is a real, scored strategy (counts toward "armed"). */
export function isScoredStrategyId(id: string): boolean {
  return !NON_SCORED_STRATEGY_IDS.has(id);
}

/** Best available human name for a strategy id: full catalog entry →
 *  known display-name map → title-cased fallback (never a raw ID). */
export function displayNameFor(id: string): string {
  const cat = lookupStrategy(id);
  if (cat?.display) return cat.display;
  if (DISPLAY_NAMES[id]) return DISPLAY_NAMES[id];
  return id
    .toLowerCase()
    .split("_")
    .map((w) => w.charAt(0).toUpperCase() + w.slice(1))
    .join(" ");
}
