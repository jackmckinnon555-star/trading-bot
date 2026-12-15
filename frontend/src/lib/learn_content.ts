/**
 * Learn drawer curriculum (P.30).
 *
 * Structured content for the operator-facing day-trading + app
 * education drawer. Decoupling content from the JSX renderer lets
 * us:
 *   - test that every section has the required fields
 *   - swap rendering style (drawer vs page) without rewriting copy
 *   - pull individual sections into other surfaces if useful
 *
 * Style notes:
 *   - Plain English. No insider jargon without an inline definition.
 *   - Every quantitative claim cites a source (paper / regulator / app source).
 *   - "What this is NOT" honesty is mandatory — overpromising is worse than under-explaining.
 */

// ─────────────────────────── types ───────────────────────────


export interface LearnReference {
  title: string;
  authors?: string;
  year?: number;
  journal?: string;
  doi?: string;
  ssrn?: string;
  url?: string;
  /** One-line "why this matters." */
  notes?: string;
}


export interface LearnParagraph {
  kind: "p";
  text: string;
}


export interface LearnHeading {
  kind: "h";
  text: string;
}


export interface LearnList {
  kind: "ul";
  items: string[];
}


export interface LearnNumberedList {
  kind: "ol";
  items: string[];
}


export interface LearnCallout {
  kind: "callout";
  tone: "info" | "warn" | "ok" | "neg";
  text: string;
}


export interface LearnTable {
  kind: "table";
  headers: string[];
  rows: string[][];
}


export interface LearnRefBlock {
  kind: "refs";
  items: LearnReference[];
}


export type LearnBlock =
  | LearnParagraph
  | LearnHeading
  | LearnList
  | LearnNumberedList
  | LearnCallout
  | LearnTable
  | LearnRefBlock;


export interface LearnSection {
  id: string;
  title: string;
  /** Short label for the sidebar nav. */
  navLabel: string;
  /** One-line description that appears under the title. */
  summary: string;
  /** Estimated read time in minutes. */
  minutes: number;
  body: LearnBlock[];
}


export interface GlossaryEntry {
  term: string;
  definition: string;
  /** Cross-reference to a section id where the term is used. */
  seeAlso?: string;
}


// ─────────────────────────── sections ───────────────────────────


export const LEARN_SECTIONS: LearnSection[] = [
  // 1. ───────────────────────── The bot in 60 seconds ─────────────────────────
  {
    id: "overview",
    title: "The bot in 60 seconds",
    navLabel: "Overview",
    summary: "What this is, what it does, what it can't do.",
    minutes: 2,
    body: [
      {
        kind: "p",
        text: "TRA Trading is a self-running algorithmic day-trading platform with a single-page operator dashboard. It boots into DEMO within seconds — real-time market data (built-in Alpaca IEX feed), virtual fills, no API keys required. PAPER also works out of the box: it trades a built-in shared Alpaca paper account, and a key you add in Settings takes precedence (your own paper account). Six independent gates plus a 30-day paper validation stand between paper and real money — LIVE always requires your own Alpaca keys.",
      },
      {
        kind: "h",
        text: "What it does",
      },
      {
        kind: "ul",
        items: [
          "Registers up to 13 strategies in DEMO / 12 in PAPER-LIVE (LLM_EVENT only with an Anthropic key), each emitting proposals through a unified risk harness. In PAPER/DEMO every strategy starts UNLOCKED — it trades paper capital from the start — and is marked PROVEN once its realized record earns a positive edge, or LOCKED ($0, shadow-trading only) if it performs poorly (it re-unlocks by re-proving an edge).",
          "Adapts per-trade weights from outcomes (Tier 1) so factors that stop predicting get muted automatically.",
          "Auto-tunes strategy parameters daily within ±20% bands (Tier 2), validated against historical bars before applying.",
          "Manages strategy lifecycles weekly (Tier 3) — cuts sleeves on correlation, auto-disables on decay.",
          "Asks Claude for periodic critiques (Tier 4) and queues every proposal through operator-in-the-loop approval.",
        ],
      },
      {
        kind: "h",
        text: "What it does NOT do",
      },
      {
        kind: "ul",
        items: [
          "Guarantee profit — or estimate it. P.98 removed the year-1 dollar range that used to sit on this line: it was invented, never measured. No strategy here has produced an EDGE_DETECTED verdict on real bars; every recorded verdict is NO_EDGE or INSUFFICIENT_SAMPLE (docs/RESEARCH_LOG.md). Treat any forward return number you see anywhere as a bug.",
          "Trade autonomously in LIVE. Tier-4 LLM critiques always emit through human approval. The operator owns every live decision.",
          "Replace operator judgment. The dashboard surfaces every choice the bot made; the operator reviews monthly.",
          "Promise edge in any single month. Strategies have variance. The bot is built to survive the variance, not to eliminate it.",
        ],
      },
      {
        kind: "callout",
        tone: "warn",
        text: "Past performance is not indicative of future results. Learning compounds noise as well as signal. Read the Risk + Survival section before deploying real capital.",
      },
    ],
  },

  // 2. ───────────────────────── Day trading 101 ─────────────────────────
  {
    id: "day-trading-101",
    title: "Day trading 101",
    navLabel: "Day trading 101",
    summary: "Market mechanics, order types, and the friction every retail trader faces.",
    minutes: 7,
    body: [
      {
        kind: "h",
        text: "Market hours",
      },
      {
        kind: "p",
        text: "US equities trade Mon-Fri 09:30–16:00 ET (Regular Trading Hours, RTH). Pre-market opens at 04:00 ET; after-hours runs to 20:00 ET. Liquidity outside RTH is thin — spreads widen 5–10× and slippage explodes. This bot only ENTERS trades during RTH (both the real book and the virtual validation book); housekeeping on open positions — like a 'max hold time' exit — can stamp a few minutes after the close, which is bookkeeping, not an after-hours trade. Every timestamp in the app is shown in YOUR computer's local time, so market hours land wherever your timezone puts them (7:30am–2:00pm for Mountain time, for example). Anything stamped outside market hours carries an amber 'AH' marker in the trade tables with a tooltip explaining exactly why.",
      },
      {
        kind: "h",
        text: "Bid-ask spread + slippage",
      },
      {
        kind: "p",
        text: "Every stock has a bid (highest price a buyer will pay) and an ask (lowest price a seller will take). The spread is the gap. To buy at market you cross the spread (pay the ask); to sell at market you cross the spread (take the bid). That difference is friction you pay every trade.",
      },
      {
        kind: "p",
        text: "Slippage is the gap between the price you saw when you decided + the price you actually got. Sources: spread crossing, latency between decision + order arrival, market-impact (your order moves the price against you on illiquid names).",
      },
      {
        kind: "callout",
        tone: "info",
        text: "Round-trip slippage on liquid mega-caps via IEX feed: ~5–15 bps. On Russell 2000 names: 25+ bps. A strategy with Sharpe 1.0 on backtest can be Sharpe 0.3 net of costs.",
      },
      {
        kind: "h",
        text: "Order types you'll see",
      },
      {
        kind: "table",
        headers: ["Type", "Behavior", "When the bot uses it"],
        rows: [
          ["Market", "Fills immediately at whatever price is available", "Never — too risky in fast moves"],
          ["Limit", "Fills only at specified price or better", "Default for entries"],
          ["Stop", "Becomes market when stop price hits", "Used only with stop-limit guard"],
          ["Stop-limit", "Becomes limit when stop hits; protects against gap-fill at -10%", "All bracket stop-losses"],
          ["Bracket", "Entry + stop-loss + take-profit submitted as one unit", "Every trade"],
        ],
      },
      {
        kind: "h",
        text: "ATR (Average True Range)",
      },
      {
        kind: "p",
        text: "ATR is a measure of how much a stock typically moves in a day. The bot sizes stops + targets in multiples of ATR — e.g. stop at 2× ATR below entry, target at 4× ATR above. This way a volatile stock gets wider room than a quiet one, making win-rates comparable across the universe.",
      },
      {
        kind: "h",
        text: "VWAP (Volume-Weighted Average Price)",
      },
      {
        kind: "p",
        text: "VWAP is the average price weighted by traded volume since the open. Institutions use it as a benchmark — buying below VWAP means doing better than the market average. The bot uses an 'above VWAP' factor as one momentum signal.",
      },
      {
        kind: "h",
        text: "Position sizing — % of equity",
      },
      {
        kind: "p",
        text: "The bot sizes every trade in % of total equity (default 0.5% paper, 0.25% live ramp first week). This means a $50k account risks $250 paper / $125 live per trade. Vol-target multiplier scales this up/down per stock so each trade contributes equal *risk*, not equal capital. A high-vol stock (NVDA) gets smaller capital; a low-vol utility gets more.",
      },
      {
        kind: "callout",
        tone: "warn",
        text: "Why retail loses to spreads: a $50k account at 1% per trade × 100 trades/year × 8 bps round-trip = $400/year just in friction. Strategies must beat that floor before any profit shows up.",
      },
    ],
  },

  // 3. ───────────────────── The four-tier learning architecture ─────────────────────
  {
    id: "four-tier-learning",
    title: "The four-tier learning architecture",
    navLabel: "Four tiers",
    summary: "How the bot improves itself + the bounds that keep it honest.",
    minutes: 6,
    body: [
      {
        kind: "p",
        text: "Self-improvement is layered: faster cycles handle smaller changes; slower cycles handle bigger ones. Every tier has a cap on how much it can move things in a single cycle.",
      },
      {
        kind: "table",
        headers: ["Tier", "Cadence", "Max change", "Apply mode"],
        rows: [
          ["Tier 1: per-trade weight adapt", "Every close (instant)", "±5% factor weight", "Auto"],
          ["Tier 2: param tuning", "Daily", "±20% from default", "Auto, after Tier-5 backtest gate"],
          ["Tier 3: lifecycle", "Weekly", "Enable / disable / sleeve %", "Auto, audited"],
          ["Tier 4: Claude critique", "6-hourly", "Anything", "HITL — operator approves every change"],
          ["Tier 5: backtest gateway", "Per proposal", "Filter only", "Sharpe + Calmar + DD≤125% all required"],
        ],
      },
      {
        kind: "h",
        text: "Tier 1 — per-trade weight adaptation",
      },
      {
        kind: "p",
        text: "Every closed trade is one observation. Beta-binomial buckets keyed on (regime × hour × sector × signal × score) update on every close (α += 1 on win, β += 1 on loss). The posterior mean × √n_obs becomes a multiplier on next trade's risk per the same bucket. Auto-mute factors with negative IC over 50+ obs; auto-unmute when IC recovers above +0.05 over 100+ obs.",
      },
      {
        kind: "h",
        text: "Tier 2 — daily parameter tuning",
      },
      {
        kind: "p",
        text: "Once a day, gradient descent on backtest Sharpe. Try ±5% on each tunable param, replay against the parquet bar cache, pick the winning side if both Sharpe AND Calmar improve AND max DD doesn't worsen by > 25%. Bands are ±20% of default; outside that escalates to Tier 4 HITL. Tunes are hot-reloaded into the running strategy within ~5 seconds (no restart required).",
      },
      {
        kind: "h",
        text: "Tier 3 — weekly lifecycle",
      },
      {
        kind: "p",
        text: "Every week the LifecycleManager checks each strategy's edge-decay signal (realized vs backtest Sharpe over 60 days). DECAY_FLAG → halve the sleeve. AUTO_DISABLE → turn it off. Plus: pairwise correlation > 0.85 on returns triggers a sleeve cut on the lower-Sharpe partner. When correlation drops, the cut auto-clears.",
      },
      {
        kind: "h",
        text: "Tier 4 — Claude meta-critique",
      },
      {
        kind: "p",
        text: "Every 6 hours an Anthropic call summarizes the last 30 days of trades + audit + IC + cost drag + LLM spend. Claude returns typed JSON proposals (ADJUST_PARAM / DISABLE / ENABLE / NO_ACTION / REQUEST_BACKTEST). Every proposal lands in a HITL pending-review queue. The operator clicks Approve or Reject. REQUEST_BACKTEST is multi-step: Claude asks for a Tier-5 backtest first; the result feeds back into the next call's history.",
      },
      {
        kind: "h",
        text: "Tier 5 — backtest validation gateway",
      },
      {
        kind: "p",
        text: "Every Tier-2 + Tier-4 ADJUST_PARAM proposal goes through here BEFORE applying. Replay the last 60 days of cached bars at the proposed value vs current. PASS requires Sharpe AND Calmar both improve AND max-DD doesn't worsen by more than 25%. FAIL drops the proposal + audits BACKTEST_REJECTED_PROPOSAL.",
      },
      {
        kind: "callout",
        tone: "info",
        text: "Open the LearningCard on the dashboard to watch all tiers live: per-factor IC, current tunable param overrides, recent Tier-2 proposals, walk-forward CV history, Tier-4 critique log.",
      },
    ],
  },

  // 4. ───────────────────────── Strategy playbook ─────────────────────────
  {
    id: "strategies",
    title: "The strategy playbook",
    navLabel: "Strategies",
    summary: "Each cited strategy in 1 paragraph. Click into Strategy Lab for the deep dive.",
    minutes: 5,
    body: [
      {
        kind: "p",
        text: "Click any strategy in the Strategy Lab drawer (🧪 button or `L`) for full mechanism, capacity, citations, and historical drawdowns. The summaries below are the 30-second versions.",
      },
      {
        kind: "h",
        text: "BetterMomentumStrategy (MOMENTUM_V2)",
      },
      {
        kind: "p",
        text: "Cross-sectional momentum on top-50 S&P names by 5-day $-volume. Trades only in BULL/UNKNOWN regimes; vol-targets per-symbol so high-vol names get smaller positions; skips the first 15 / last 30 minutes (P.50: open skip was 30 min while the data feed was delayed); refuses spreads > 10 bps. The literature reports Sharpe 0.3 post-decay (Asness et al. 2014) to 0.5–0.7 net of realistic costs (Hurst-Ooi-Pedersen 2017) for the general momentum class — that is the papers' number for the class, not a measurement of this implementation and not a forecast for it.",
      },
      {
        kind: "h",
        text: "CalendarSeasonalityStrategy",
      },
      {
        kind: "p",
        text: "Pre-FOMC drift (24h before each scheduled FOMC, long SPY 1× equity), month-end window dressing, turn-of-month, pre-Christmas drift. 67 events scheduled for the year. The cited papers report a DRIFT, not a Sharpe — +49 bps in the 24h pre-FOMC (Lucca-Moench 2015 J.Finance) and +18 bps at month-end (Etula et al. 2020 RFS) — so there is no Sharpe figure to quote here for this class. Lowest crowding of the bunch — institutions abandon scheduled-event trades because of capacity friction.",
      },
      {
        kind: "h",
        text: "EarningsShortVolStrategy",
      },
      {
        kind: "p",
        text: "Sells defined-risk credit spreads (iron condor / vertical) 24h before a known earnings announcement; closes the next morning on IV crush. Defined max-loss = (strike width − credit) × contracts × 100. Gao-Xing-Zhang 2018 report Sharpe 0.85 for the class net of $0.05/leg slippage (1996–2014) — the literature's figure, not this implementation's. Tail-month risk: Q4 2018 / Mar 2020 / Aug 2024 wiped 4–8 months of gains. Cooldown 90 days per name.",
      },
      {
        kind: "h",
        text: "LlmEventStrategy",
      },
      {
        kind: "p",
        text: "Reads SEC 8-K filings + Finnhub news as they arrive; prompts Claude to extract a typed thesis (direction, confidence, hold horizon, rationale); emits a TradeProposal. HITL-gated for the first 30 days of any live deployment. Lopez-Lira & Tang 2023 (SSRN) report an open-ended \"Sharpe 0.5+\" for GPT-4 headline sentiment; no paper gives a bounded range for this class, so none is quoted, and replication on a different model is uncertain. Cost: ~$0.05 per cached call, $0.50 uncached. Cost ceiling auto-disables strategy at $250/30d.",
      },
      {
        kind: "h",
        text: "PairsStatArbStrategy",
      },
      {
        kind: "p",
        text: "Russell 2000 cohort cointegration scan; weekly Engle-Granger test; Kalman-filtered hedge ratio; entry on |z-spread| > 2σ; exit on z crossing zero or 10-day half-life timeout. Krauss 2017 (J.Economic Surveys) reports Sharpe 0.7–1.0 for Russell 2000 pairs net of 25 bps slippage (1990–2014) — the literature's figure for the class, not this implementation's. Mid/small-cap because mega-caps have decayed below the cost line since 2010.",
      },
      {
        kind: "h",
        text: "ORB_BREAKOUT (Opening Range Breakout)",
      },
      {
        kind: "p",
        text: "Tracks the 9:30–10:00 ET high/low per symbol, then on a 5-minute post-OR close beyond that range emits a directional bracket entry — stop at the opposite edge, target at an R-multiple. 8 gates: regime, weekday, OR-lock, range-width ATR sanity, late-day cutoff (no entries past 14:30), one-per-day-per-symbol, spread, and ATR-required for sizing. Crabel 1990 introduced the principle; Zarattini & Aziz 2023 documented Sharpe 1.6 on QQQ post-2017 with disciplined entries. Shipped in p41.5.7; uses the DEMO universe in DEMO.",
      },
      {
        kind: "callout",
        tone: "warn",
        text: "Two gates apply. In DEMO/PAPER the ConvictionGate decides which strategies place primary capital — every scored strategy starts UNLOCKED (trading paper capital) and is marked PROVEN once its realized record earns a positive edge, or LOCKED ($0, shadow-trading the baseline only) if it performs poorly; a locked strategy re-unlocks by re-proving an edge. PromotionGate is the separate LIVE gate — 30 days of paper history clearing Sharpe/profit-factor thresholds — so nothing reaches real money without earning it.",
      },
    ],
  },

  // 4b. ─────────────────────── Baseline parallel subsystem ───────────────────────
  {
    id: "baseline-subsystem",
    title: "Baseline parallel subsystem",
    navLabel: "Baseline subsystem",
    summary: "Every strategy auto-trades a virtual $10k book in parallel — how to read it.",
    minutes: 3,
    body: [
      {
        kind: "p",
        text: "Whatever the primary mode (DEMO/PAPER/LIVE), a background runner owns one virtual book per registered strategy with a configurable starting equity (default $10,000). These baseline books never touch real capital — every fill is virtual — and their trades are tagged source=\"BASELINE\" so the dashboard can distinguish them with an amber pill.",
      },
      {
        kind: "h",
        text: "Why it exists",
      },
      {
        kind: "p",
        text: "Real-money modes block strategies behind PromotionGate (30 days of validated paper history). Baseline runs every cited strategy from day 1 with risk-based sizing, so the operator can see comparative performance across all strategies on day 1 without waiting a month. The weekly/monthly/annual Baseline Reports page at /baseline tracks each book's PnL, win rate, and Sharpe.",
      },
      {
        kind: "h",
        text: "How to read it",
      },
      {
        kind: "ul",
        items: [
          "Dashboard \"BASELINE\" card — tick counter advances every 5s. The book grid shows current equity + open positions for each scored strategy (HELLO_WORLD's smoke test and the visual-only MOMENTUM_DEMO heartbeat are excluded — so ~10-11 books, fewer without an Anthropic key since LLM_EVENT then doesn't register).",
          "LIVE DECISIONS rows tagged BASELINE_STRATEGY_TRADE_SUBMITTED (entry) and BASELINE_STRATEGY_TRADE_CLOSED (exit, green ✓ for wins / red ✗ for losses) — these are the parallel virtual trades.",
          "OPEN POSITIONS (incl. baseline) and TODAY'S TRADES (incl. baseline) panels merge baseline rows into the primary log with the amber pill.",
          "Per-book drawdown over the threshold (default −10%) auto-pauses the book; resume requires manual action in the Settings drawer.",
        ],
      },
      {
        kind: "callout",
        tone: "info",
        text: "The baseline subsystem is also how DEMO operators see real trading activity even when the primary orchestrator's strategies stay quiet outside RTH. The 100× over-leverage bug fixed in p41.5.7 was found because baseline books were tripping the daily-loss breaker; the audit trail led straight to the sizing error in BaselineRunner._submit.",
      },
    ],
  },

  // 4c. ─────────────────────── LLM_EVENT setup + cost cap ───────────────────────
  {
    id: "llm-event-setup",
    title: "LLM event strategy — setup + budget",
    navLabel: "LLM_EVENT setup",
    summary: "Adding an Anthropic key, the daily spend cap, and what it gives you.",
    minutes: 3,
    body: [
      {
        kind: "h",
        text: "What LLM_EVENT does",
      },
      {
        kind: "p",
        text: "Reads incoming SEC 8-K filings + Finnhub news feeds, prompts Claude to extract a typed thesis (direction, confidence, hold horizon, one-line rationale), and emits a TradeProposal. The thesis lands in the audit log so every decision is reviewable. HITL-gated for the first 30 days of live deployment — every proposal sits in the dashboard until the operator approves.",
      },
      {
        kind: "h",
        text: "Adding the key",
      },
      {
        kind: "p",
        text: "Settings drawer (Ctrl+Shift+S) → LLM section → Anthropic key. Paste the key (starts with sk-ant-) and click Test connection — the endpoint actually calls messages.create with one token so a bad key fails fast with the broker's error message. The new client is hot-swapped into market_data immediately; no restart needed.",
      },
      {
        kind: "h",
        text: "Cost ceiling",
      },
      {
        kind: "p",
        text: "LlmCostGovernor enforces a per-feature daily cap. The default cap is $250 / 30 days. Every Anthropic call records the actual API spend (input + output tokens × per-million cost) into engine_state.llm_spend_daily; once the budget is exhausted, the strategy auto-disables until the next 30-day window. Cached calls (same prompt within 24h) are free.",
      },
      {
        kind: "h",
        text: "Self-refine analyzer",
      },
      {
        kind: "p",
        text: "On weekends the analyzer reviews the past week's LLM theses against actual outcomes, scores precision/recall, and suggests prompt refinements. The operator reviews suggestions before applying. The refine cron runs Sundays 17:00 ET (configurable).",
      },
      {
        kind: "callout",
        tone: "info",
        // P.78.B1 — corrected: LLM_EVENT and EARNINGS_SHORT_VOL are BLOCKED
        // without their keys (shown under WHAT'S GATED with the reason —
        // P.77.B4), and DONCHIAN_SWING/LOW_VOL_FACTOR were retired in P.73.
        text: "Without an Anthropic key, LLM_EVENT shows as BLOCKED under WHAT'S GATED (\"needs Anthropic key\") — honest behavior, not a bug. EARNINGS_SHORT_VOL likewise needs a Finnhub key. Every other scored strategy (MOMENTUM_V2, CALENDAR_SEASONALITY, PAIRS_STAT_ARB, ORB_BREAKOUT, SMALL_CAP_RUNNER, RSI2_REVERSION, CROSS_ASSET_DUAL_MOM, IBS_REVERSION, FIFTY_TWO_WEEK_HIGH) runs without any optional keys.",
      },
    ],
  },

  // 5. ───────────────────────── Risk + survival ─────────────────────────
  {
    id: "risk-survival",
    title: "Risk + survival",
    navLabel: "Risk + survival",
    summary: "Drawdown math, kill switches, why 1% per trade is the live cap.",
    minutes: 6,
    body: [
      {
        kind: "h",
        text: "Drawdown math is asymmetric",
      },
      {
        kind: "table",
        headers: ["Drawdown", "Required gain to recover", "Time at 0.5% daily Sharpe"],
        rows: [
          ["5%", "5.3%", "~18 trading days"],
          ["10%", "11.1%", "~35 days (~7 weeks)"],
          ["20%", "25.0%", "~70 days (~3 months)"],
          ["50%", "100%", "indefinite for retail"],
        ],
      },
      {
        kind: "p",
        text: "A retail trader's psychological mistake is treating drawdown as additive. It's multiplicative. Keeping below 10% means recovery in weeks. Crossing 20% means months. The bot's three-tier drawdown throttle (5% / 8% / 10% halve / quarter / kill) is calibrated to keep recovery below 60 days even in worst-case scenarios.",
      },
      {
        kind: "h",
        text: "The five layers of protection",
      },
      {
        kind: "ol",
        items: [
          "Per-trade: 1% max risk (LIVE), 0.5% paper, vol-targeted. Single-trade max-loss bounded.",
          "Per-day: DailyLossBreaker tiers (-2% warn, -3% pause new entries, -5% flatten + cancel, -7% kill 24h, -10% kill 7d).",
          "Per-week: Walk-forward CV reverts any tuned param that fails on held-out data. Tier-3 LifecycleManager auto-disables decayed strategies.",
          "Per-month: Per-tier P&L attribution (counterfactual replay) shows which tier added or subtracted value. Operator monthly review ritual catches systematic issues.",
          "Per-quarter: Operator manual roster review + LIVE ramp adjustment. PromotionGate re-evaluation.",
        ],
      },
      {
        kind: "h",
        text: "Kill switch",
      },
      {
        kind: "p",
        text: "The K hotkey (or POST /api/control/kill) cancels all open orders, closes all positions at market, and engages a kill flag. The bot refuses to trade until the operator explicitly resumes. The kill switch ALWAYS wins over learning — no tier can override it. Tested via integration suite.",
      },
      {
        kind: "h",
        text: "The 6-check live trading lock",
      },
      {
        kind: "p",
        text: "LIVE requires ALL of: (1) LIVE trading enabled — the in-app typed-confirm toggle or LIVE_TRADING_ENABLED=1; (2) a LIVE Alpaca key saved in the LIVE credential slot and verified against the real-money host; (3) armed for today (set from the Go LIVE panel, expires at the next date); (4) the 5-question quiz passed within 30 days; (5) no active kill flag; (6) the broker reporting the live account usable — ACTIVE, not blocked, equity > 0. (7) the engine's kill switch not engaged — a -5% daily-loss FLATTEN, a drawdown kill or your own KILL press. Five of the seven (everything except ‘armed for today’ and the kill switch) must pass to CONNECT; all seven are re-evaluated server-side on EVERY real-money order, cached at most 30 seconds, and any evaluation error fails CLOSED.",
      },
      {
        kind: "callout",
        tone: "warn",
        text: "Don't watch the dashboard during RTH. The platform is designed to run unattended. Operator monitoring during open hours invites override-of-good-strategy and panic-sell mistakes — the failure modes that destroy retail accounts.",
      },
    ],
  },

  // 6. ───────────────────────── Statistical tests ─────────────────────────
  {
    id: "statistics",
    title: "Statistical tests, in plain English",
    navLabel: "Statistics",
    summary: "What Sharpe / Sortino / Calmar / IC / DSR each actually answer.",
    minutes: 6,
    body: [
      {
        kind: "p",
        text: "The dashboard surfaces a battery of tests after each trading window. Each one answers a specific question. None of them alone is sufficient; treat them as a triangulation.",
      },
      {
        kind: "h",
        text: "Sharpe ratio (annualized)",
      },
      {
        kind: "p",
        text: "Mean(daily_returns) ÷ stdev(daily_returns) × √252. Higher is better. Above 1.0 is exceptional retail; 0.5 net of costs is realistic. Beware: Sharpe assumes Gaussian returns. Strategies with fat tails (earnings short-vol) overstate true edge.",
      },
      {
        kind: "h",
        text: "Sortino ratio",
      },
      {
        kind: "p",
        text: "Like Sharpe but stdev only counts negative returns. Better for asymmetric strategies — the bot doesn't punish you for big winning days. A strategy with Sharpe 0.5 + Sortino 1.0 has friendly upside skew.",
      },
      {
        kind: "h",
        text: "Calmar ratio",
      },
      {
        kind: "p",
        text: "Annualized return ÷ abs(max drawdown). Combines reward + worst-drawdown into one number. Useful for capital-allocation decisions: a 30%-return strategy with 60% max DD has Calmar 0.5 — same as a 5%-return strategy with 10% max DD.",
      },
      {
        kind: "h",
        text: "PSR — Probabilistic Sharpe Ratio",
      },
      {
        kind: "p",
        text: "Probability that the true Sharpe is > 0 given the observed returns + their higher moments (skew, kurtosis). Adjusts for the fat-tail problem. PSR ≥ 0.95 is the gold standard for 'this is real, not luck.' Bailey & López de Prado (2014) J.Portfolio Mgmt.",
      },
      {
        kind: "h",
        text: "DSR — Deflated Sharpe Ratio",
      },
      {
        kind: "p",
        text: "PSR adjusted for the fact that you tested N variants and picked the best. The optimizer's 56-combo ATR sweep is exactly the kind of thing that inflates raw Sharpe; DSR formally corrects for that selection bias. DSR ≥ 0.95 is required for any tuned parameter to ship.",
      },
      {
        kind: "h",
        text: "IC — Information Coefficient",
      },
      {
        kind: "p",
        text: "Spearman rank correlation between a factor's predicted score and the realized return. ≥ 0.05 over 100+ observations is meaningful. The IcTracker watches every factor's rolling-100 IC; auto-mutes anything that falls below -0.02 over 50+ obs (it's actively predicting the wrong direction).",
      },
      {
        kind: "h",
        text: "Wilcoxon / Ljung-Box / Jarque-Bera",
      },
      {
        kind: "p",
        text: "Three non-parametric distribution sanity checks. Wilcoxon: is the median trade P&L different from zero? Ljung-Box: are wins followed by wins (autocorrelation = either real momentum or look-ahead bias)? Jarque-Bera: are returns normal, or fat-tailed/skewed (= unreliable headline Sharpe)?",
      },
      {
        kind: "callout",
        tone: "info",
        text: "Open Dashboard → PerformanceStats panel to see all of these computed against your actual trade history. Empty until you have ≥ 30 closed trades.",
      },
    ],
  },

  // 7. ───────────────────────── Compliance + tax ─────────────────────────
  {
    id: "compliance-tax",
    title: "Compliance + tax for retail traders",
    navLabel: "Compliance + tax",
    summary: "PDT-eliminated, §475(f) MTM, wash sale, audit chain retention.",
    minutes: 5,
    body: [
      {
        kind: "h",
        text: "PDT (Pattern Day Trader) — the bot enforces it",
      },
      {
        kind: "p",
        text: "FINRA SR-2025-017 (effective June 4, 2026) moves the industry toward broker-published intraday margin standards, and the bot's IntradayMarginMonitor checks the aggregate exposure ratio on every LIVE order. But the classic rule is what your BROKER enforces on your account, and getting flagged is a 90-day restriction — so the bot counts day trades and enforces the classic limit by default: on a margin account under $25,000 equity, 3 day trades per 5 rolling business days. It uses the broker's own daytrade_count when the broker reports one, adds the round trips it has already committed to today, and REFUSES an intraday entry once the headroom is gone. Multi-day entries are exempt (they are not day trades). You can turn the check off in Settings → LIVE risk caps if your broker does not apply the rule to your account — it is on by default because a missed entry is cheap and a 90-day restriction is not.",
      },
      {
        kind: "h",
        text: "§475(f) Mark-to-Market election",
      },
      {
        kind: "p",
        text: "If you qualify for Trader Tax Status (>720 trades/year, average hold < 31 days), you can file Form 3115 + statement by April 15 to elect §475(f) MTM. Effects: wash sale rule eliminated, $3k capital-loss cap removed, gains/losses become ordinary income. Roughly 30% tax efficiency improvement. Bot supports both modes via LIVE_SECTION_475F_ELECTED env flag.",
      },
      {
        kind: "h",
        text: "Wash sale rule (IRC §1091)",
      },
      {
        kind: "p",
        text: "If you sell a security at a loss + buy a 'substantially identical' one within 30 calendar days before or after, the loss is disallowed (it adjusts the cost basis of the replacement instead). Cross-account: applies across taxable + IRA + spouse accounts. Options on the same underlying count as substantially identical (Rev. Rul. 2008-5). Bot's WashSaleTracker handles this.",
      },
      {
        kind: "h",
        text: "Audit chain retention",
      },
      {
        kind: "p",
        text: "Every state-changing action writes a hash-chained audit row to data/audit/YYYY-MM.jsonl. SEC Rule 17a-4 requires 5-year retention for broker-dealer records; we apply the same to operator-side records as best practice. The audit chain integrity check (verify_chain) is in the AuditDrawer header — it should always be green.",
      },
      {
        kind: "callout",
        tone: "warn",
        text: "This isn't tax advice. Consult a CPA familiar with trader-status returns before electing §475(f) — the election is hard to reverse.",
      },
    ],
  },

  // 8. ───────────────────────── How to use this app ─────────────────────────
  {
    id: "how-to-use",
    title: "How to use this app",
    navLabel: "How to use",
    summary: "Keyboard shortcuts, drawer triggers, monthly review ritual.",
    minutes: 4,
    body: [
      {
        kind: "h",
        text: "Header buttons",
      },
      {
        kind: "table",
        headers: ["Button", "What it opens or shows", "Hotkey"],
        rows: [
          ["⚙", "Settings (credentials, mode, Header P/L, reset total P/L)", "Ctrl+Shift+S"],
          ["📊", "Strategy Lab (per-strategy detail)", "Ctrl+Shift+L"],
          ["🕒", "Time Machine (state from any past moment)", "Ctrl+Shift+T"],
          ["📄", "Reports (every generated report)", "Ctrl+Shift+O"],
          ["📋", "Audit log (hash-chained)", "Ctrl+Shift+A"],
          ["ℹ️", "Help (quick reference)", "Ctrl+Shift+H"],
          ["🎓", "Learn (this drawer — full curriculum)", "Ctrl+Shift+E"],
          ["🤖", "Support agent (ask the bot to fix or build)", "Ctrl+Shift+Q"],
          ["$", "Top-right P/L: this system's own P&L by default; Settings → Header P/L switches every P/L headline to the whole account", "—"],
        ],
      },
      {
        kind: "h",
        text: "Engine control",
      },
      {
        kind: "table",
        headers: ["Action", "Hotkey", "Effect"],
        rows: [
          ["Kill", "Ctrl+Shift+K", "Cancel all + close all + engage kill flag"],
          ["Pause", "Ctrl+Shift+P", "Stop new entries; let exits run"],
          ["Resume / refresh", "Ctrl+Shift+R", "Lift pause; refresh dashboard"],
          ["Command palette", "Ctrl+K", "Fuzzy command search"],
          ["Hotkey reference", "Shift+?", "Overlay with all bindings"],
          ["Close overlay", "Esc", "Dismiss any open drawer/modal"],
        ],
      },
      {
        kind: "h",
        text: "Mode switcher",
      },
      {
        kind: "p",
        text: "The header shows a tri-state pill: amber DEMO, info PAPER, red LIVE. Click to switch. DEMO and PAPER both work out of the box — PAPER trades the built-in shared paper account unless your own Alpaca key is saved in Settings. PAPER → LIVE requires the 6-check lock plus your own Alpaca keys (see Risk + Survival). DEMO is always available — useful for rehearsing operator workflow without any consequences.",
      },
      {
        kind: "h",
        text: "Monthly review ritual",
      },
      {
        kind: "p",
        text: "On the 1st of every month, run `python -m scripts.monthly_report`. The report shows per-strategy realized vs backtest Sharpe + cost drag + edge attribution. Decision rules:",
      },
      {
        kind: "ul",
        items: [
          "Realized Sharpe ≥ 50% of backtest: continue, no action.",
          "20–50%: monitor — investigate via failure-mode taxonomy in OPERATIONS.md.",
          "< 20% or negative for 2 consecutive months: disable + post-mortem in data/post-mortems/.",
        ],
      },
      {
        kind: "callout",
        tone: "info",
        text: "Document every intervention in data/post-mortems/YYYY-MM.md. Operator psychology is the single biggest determinant of long-run P&L; written reasoning prevents revisionism.",
      },
    ],
  },

  // 9. ───────────────────────── Recommended reading ─────────────────────────
  {
    id: "recommended-reading",
    title: "Recommended reading",
    navLabel: "Reading list",
    summary: "Public research that backs every claim in this app.",
    minutes: 3,
    body: [
      {
        kind: "p",
        text: "Every strategy + statistical test in this bot cites a specific paper. The list below collects them so you can verify any claim independently. Most are open-access on SSRN or via the journal's DOI page; books require purchase.",
      },
      {
        kind: "refs",
        items: [
          {
            title: "Advances in Financial Machine Learning",
            authors: "López de Prado, M.",
            year: 2018,
            journal: "Wiley (book)",
            url: "https://www.wiley.com/en-us/Advances+in+Financial+Machine+Learning-p-9781119482086",
            notes: "The single best reference for backtest pitfalls + DSR + walk-forward CV.",
          },
          {
            title: "The Pre-FOMC Announcement Drift",
            authors: "Lucca, D. O. & Moench, E.",
            year: 2015,
            journal: "Journal of Finance 70(1), 329–371",
            doi: "10.1111/jofi.12164",
            notes: "Foundational: S&P 500 averages +49 bps in 24h pre-FOMC.",
          },
          {
            title: "Dash for Cash: Monthly Liquidity Needs and the Cross-Section of Stock Returns",
            authors: "Etula, E., Rinne, K., Suominen, M., & Vaittinen, L.",
            year: 2020,
            journal: "Review of Financial Studies 33(1), 75–111",
            doi: "10.1093/rfs/hhz099",
            notes: "Month-end window-dressing flow; basis for the calendar overlay.",
          },
          {
            title: "Fact, Fiction and Momentum Investing",
            authors: "Asness, C. S., Frazzini, A., Israel, R., & Moskowitz, T. J.",
            year: 2014,
            journal: "Journal of Portfolio Management 40(5), 75–92",
            doi: "10.3905/jpm.2014.40.5.075",
            notes: "Cross-sectional momentum survives post-2010 decay when restricted to top-50 by ADV.",
          },
          {
            title: "A Century of Evidence on Trend-Following Investing",
            authors: "Hurst, B., Ooi, Y. H., & Pedersen, L. H.",
            year: 2017,
            journal: "Journal of Portfolio Management 44(1), 15–29",
            doi: "10.3905/jpm.2017.44.1.015",
            notes: "1880–2016 trend-following Sharpe with realistic transaction costs.",
          },
          {
            title: "Statistical Arbitrage Pairs Trading Strategies: Review and Outlook",
            authors: "Krauss, C.",
            year: 2017,
            journal: "Journal of Economic Surveys 31(2), 513–545",
            doi: "10.1111/joes.12153",
            notes: "Russell 2000 pairs Sharpe persists; mega-cap pairs decayed below cost line by 2010.",
          },
          {
            title: "Can ChatGPT Forecast Stock Price Movements? Return Predictability and Large Language Models",
            authors: "Lopez-Lira, A. & Tang, Y.",
            year: 2023,
            journal: "SSRN preprint",
            ssrn: "4412788",
            notes: "GPT-4 predicts next-day returns with Sharpe 0.5+ in S&P 1500 small/mid-cap headlines.",
          },
          {
            title: "Anticipating Uncertainty: Straddles Around Earnings Announcements",
            authors: "Gao, C., Xing, Y., & Zhang, X.",
            year: 2018,
            journal: "Journal of Financial and Quantitative Analysis 53(6), 2587–2617",
            doi: "10.1017/S0022109018000868",
            notes: "Earnings IV crush capture; Sharpe 0.85 net of slippage 1996–2014.",
          },
          {
            title: "The Deflated Sharpe Ratio",
            authors: "Bailey, D. H. & López de Prado, M.",
            year: 2014,
            journal: "Journal of Portfolio Management 40(5), 94–107",
            doi: "10.3905/jpm.2014.40.5.094",
            notes: "Adjusts Sharpe for selection bias from N independent backtests. The platform requires DSR ≥ 0.95.",
          },
          {
            title: "Returns to Buying Winners and Selling Losers",
            authors: "Jegadeesh, N. & Titman, S.",
            year: 1993,
            journal: "Journal of Finance 48(1), 65–91",
            doi: "10.1111/j.1540-6261.1993.tb04702.x",
            notes: "Foundational momentum paper.",
          },
          {
            title: "Does Academic Research Destroy Stock Return Predictability?",
            authors: "McLean, R. D. & Pontiff, J.",
            year: 2016,
            journal: "Journal of Finance 71(1), 5–32",
            doi: "10.1111/jofi.12365",
            notes: "32–58% decay post-publication. Why our Sharpe ranges sit at the lower bound of cited numbers.",
          },
          {
            title: "SEC Rule 17a-4 — Records to be preserved by certain exchange members, brokers, and dealers",
            url: "https://www.sec.gov/rules/final/34-44992.htm",
            notes: "Audit retention requirements (5 years online, 6+ accessible).",
          },
          {
            title: "IRS Topic No. 429 — Traders in Securities (Information for Form 1040 or 1040-SR Filers)",
            url: "https://www.irs.gov/taxtopics/tc429",
            notes: "§475(f) MTM election + Trader Tax Status criteria.",
          },
          {
            title: "FINRA SR-2025-017 — PDT rule elimination",
            url: "https://www.finra.org/rules-guidance/notices/26-10",
            notes: "Effective June 4, 2026; intraday margin standards replace the legacy 4-trades-in-5-days test.",
          },
        ],
      },
    ],
  },

  // 10. ───────────────────────── Glossary ─────────────────────────
  {
    id: "glossary",
    title: "Glossary",
    navLabel: "Glossary",
    summary: "A–Z of every term used in the dashboard, with one-line definitions.",
    minutes: 2,
    body: [
      {
        kind: "p",
        text: "Use the search box at the top of the glossary section to filter. Cross-references link to the section where each term is used.",
      },
    ],
  },
];


// ─────────────────────────── glossary entries ───────────────────────────


export const GLOSSARY: GlossaryEntry[] = [
  {
    term: "ADV",
    definition: "Average Daily Volume — typical shares traded per day. Used as a liquidity gate.",
    seeAlso: "day-trading-101",
  },
  {
    term: "ATR",
    definition: "Average True Range — typical daily price movement. Stops + targets are sized in ATR multiples.",
    seeAlso: "day-trading-101",
  },
  {
    term: "Audit chain",
    definition: "Hash-chained JSONL log of every state-changing action. Tamper-detectable; SEC Rule 17a-4 retention.",
    seeAlso: "compliance-tax",
  },
  {
    term: "Backtest",
    definition: "Replay of a strategy against historical bars. Susceptible to overfitting → DSR + walk-forward CV mitigate.",
    seeAlso: "statistics",
  },
  {
    term: "Bayesian bucket",
    definition: "Beta-binomial (α, β) per (regime × hour × sector × signal × score). Mean × √n becomes a multiplier.",
    seeAlso: "four-tier-learning",
  },
  {
    term: "Bracket order",
    definition: "Entry + stop-loss + take-profit submitted as one unit. Default for every bot trade.",
    seeAlso: "day-trading-101",
  },
  {
    term: "Calmar ratio",
    definition: "Annualized return ÷ abs(max drawdown). Combines reward + worst-drawdown.",
    seeAlso: "statistics",
  },
  {
    term: "Cointegration",
    definition: "Two non-stationary series with a stationary linear combination. Basis for pairs trading.",
    seeAlso: "strategies",
  },
  {
    term: "Cooldown",
    definition: "Minimum time between trades on the same symbol. Prevents over-firing on a single name.",
    seeAlso: "strategies",
  },
  {
    term: "Cost drag",
    definition: "(gross_pnl − net_pnl) ÷ |net_pnl|. > 30% means strategy isn't viable retail.",
    seeAlso: "day-trading-101",
  },
  {
    term: "Counterfactual fork",
    definition: "Parallel 'if approved' timeline opened on every Tier-4 HITL decision; collapses with verdict at TTL.",
    seeAlso: "four-tier-learning",
  },
  {
    term: "DEMO",
    definition: "Mode using a real-time market-data feed (built-in Alpaca IEX, falling back to yfinance then synthetic) with virtual fills against the in-process DemoBroker. The default mode — auto-engaged on launch, no setup needed.",
    seeAlso: "how-to-use",
  },
  {
    term: "DSR",
    definition: "Deflated Sharpe Ratio — PSR adjusted for N-trial selection bias. Threshold ≥ 0.95.",
    seeAlso: "statistics",
  },
  {
    term: "Drawdown",
    definition: "Peak-to-trough decline. Recovery is multiplicative, not additive.",
    seeAlso: "risk-survival",
  },
  {
    term: "Edge decay",
    definition: "Realized Sharpe falling below 50% of backtest. Triggers DECAY_FLAG → sleeve halve at Tier 3.",
    seeAlso: "four-tier-learning",
  },
  {
    term: "Engine state",
    definition: "Key/JSON-value persistence layer. Adaptive weights, tuned params, drawdown state, kill flag all live here.",
  },
  {
    term: "Factor IC",
    definition: "Information Coefficient — Spearman rank correlation between factor score + realized return.",
    seeAlso: "statistics",
  },
  {
    term: "Freeze window",
    definition: "Operator-declared date range during which Tier-2/4 must skip auto-tunes for a (strategy, param) scope.",
    seeAlso: "four-tier-learning",
  },
  {
    term: "HITL",
    definition: "Human-In-The-Loop. Tier-4 proposals queue here; operator approves or rejects before any change applies.",
    seeAlso: "four-tier-learning",
  },
  {
    term: "IC",
    definition: "Information Coefficient — see Factor IC.",
    seeAlso: "statistics",
  },
  {
    term: "Idempotency key",
    definition: "Per-trade unique id preventing duplicate submissions across reconciler + executor.",
  },
  {
    term: "IV-rank",
    definition: "Implied Volatility rank (0–100) — current IV's percentile vs trailing-1y IV. EarningsShortVol gates on this.",
    seeAlso: "strategies",
  },
  {
    term: "Kill switch",
    definition: "Cancel-all + close-all + engage kill flag. Always wins over learning. K hotkey or POST /api/control/kill.",
    seeAlso: "risk-survival",
  },
  {
    term: "LIVE",
    definition: "Real-money mode. Requires your own Alpaca keys (the built-in key is paper-only) + 6-check lock + 30-day paper history + operator quiz.",
    seeAlso: "how-to-use",
  },
  {
    term: "PAPER",
    definition: "Alpaca paper account mode — works out of the box via the built-in shared paper key; your own key (Settings) takes precedence. Real broker plumbing, virtual funds. Required before LIVE ramp.",
    seeAlso: "how-to-use",
  },
  {
    term: "PDT",
    definition: "Pattern Day Trader rule — eliminated June 2026 (FINRA SR-2025-017, effective June 4, 2026). Replaced by intraday margin standards.",
    seeAlso: "compliance-tax",
  },
  {
    term: "Profit factor",
    definition: "sum(wins) ÷ |sum(losses)|. > 1 = profitable. (Not a PromotionGate criterion — the LIVE gate keys on realized Sharpe ≥ 0.5, a t-stat floor, real fills, and a corroborating backtest.)",
    seeAlso: "statistics",
  },
  {
    term: "PromotionGate",
    definition: "Gate that keeps a strategy DISABLED until 30 days of paper trading clear PF/Sharpe/slippage thresholds.",
    seeAlso: "four-tier-learning",
  },
  {
    term: "PSR",
    definition: "Probabilistic Sharpe Ratio — probability the true Sharpe > 0 given observed returns + skew/kurtosis.",
    seeAlso: "statistics",
  },
  {
    term: "Regime",
    definition: "Macro classification (BULL/BEAR/CHOPPY/RISK_OFF/UNKNOWN/BACKTEST). Re-classified every 60s during RTH.",
    seeAlso: "strategies",
  },
  {
    term: "Reconciler",
    definition: "Idempotent loop diffing Alpaca state vs DB. Imports missing trades, marks externally-closed positions.",
  },
  {
    term: "RTH",
    definition: "Regular Trading Hours — Mon-Fri 09:30–16:00 ET. The bot only ENTERS trades here; time-limit exits may stamp just after the close (bookkeeping). App timestamps are shown in your computer's local time; out-of-hours items carry an 'AH' marker with a reason.",
    seeAlso: "day-trading-101",
  },
  {
    term: "Sharpe ratio",
    definition: "Mean(returns) ÷ stdev(returns) × √252. Risk-adjusted return. Above 1.0 is exceptional retail.",
    seeAlso: "statistics",
  },
  {
    term: "Sleeve",
    definition: "Per-strategy fraction of total equity. SleeveAllocator rebalances based on rolling-Sharpe.",
    seeAlso: "four-tier-learning",
  },
  {
    term: "Slippage",
    definition: "Gap between decision price and fill price. Includes spread crossing, latency, market impact.",
    seeAlso: "day-trading-101",
  },
  {
    term: "Sortino ratio",
    definition: "Sharpe but stdev only counts negative returns. Better for asymmetric strategies.",
    seeAlso: "statistics",
  },
  {
    term: "Stop-limit",
    definition: "Stop order that becomes a limit when stop hits. Protects against catastrophic gap-fills.",
    seeAlso: "day-trading-101",
  },
  {
    term: "TUNABLE_PARAMS",
    definition: "Registry of strategy parameters Tier-2 may auto-adjust. 12 entries; each carries band + min/max bounds.",
    seeAlso: "four-tier-learning",
  },
  {
    term: "Time machine",
    definition: "Slider over 365 days of 30-min snapshots. Inspect any past engine state. T hotkey or 🕰 button.",
    seeAlso: "how-to-use",
  },
  {
    term: "VWAP",
    definition: "Volume-Weighted Average Price. Institutional benchmark. Above-VWAP is one momentum signal.",
    seeAlso: "day-trading-101",
  },
  {
    term: "Vol-target",
    definition: "Position-sizing multiplier scaling per-trade $-risk to a target portfolio-vol contribution.",
    seeAlso: "strategies",
  },
  {
    term: "Walk-forward CV",
    definition: "Weekly cron that revalidates each tuned param on held-out data. Reverts failures + audits.",
    seeAlso: "four-tier-learning",
  },
  {
    term: "Wash sale",
    definition: "IRC §1091 — losses disallowed on substantially-identical re-purchases within 30 days. Cross-account.",
    seeAlso: "compliance-tax",
  },
  {
    term: "§475(f) MTM",
    definition: "Mark-to-Market election (Form 3115 by Apr 15) for trader status. Eliminates wash sale; ordinary income.",
    seeAlso: "compliance-tax",
  },
];


// Deterministic alphabetic sort so the rendered glossary is stable.
GLOSSARY.sort((a, b) => a.term.localeCompare(b.term));
