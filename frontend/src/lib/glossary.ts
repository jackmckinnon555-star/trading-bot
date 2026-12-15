/**
 * P.77.C3 — plain-English glossary for the trading jargon the dashboard
 * can't avoid showing. One or two sentences per term, written for a
 * non-quant operator; rendered by the <Term> tooltip component wherever
 * a term is always-visible.
 *
 * Copy honesty: definitions describe what the number MEASURES — they never
 * promise performance.
 */

export const GLOSSARY: Record<string, string> = {
  "market hours":
    "US stocks trade 9:30am–4:00pm ET (Eastern / US market time), Mon–Fri. " +
    "Every timestamp in this app is shown in YOUR computer's local time, " +
    "so market hours land wherever your timezone puts them (e.g. " +
    "7:30am–2:00pm for Mountain time). New trades are only entered during " +
    "market hours; anything stamped outside them carries an amber 'AH' " +
    "marker with an explanation — usually a 'max hold time' exit that " +
    "settles its bookkeeping on the next engine tick just after the close. " +
    "That is normal, not a stray after-hours trade.",
  sharpe:
    "Sharpe ratio — return per unit of risk. Higher is better; near 0 means " +
    "the results are indistinguishable from noise.",
  dsr:
    "Deflated Sharpe Ratio — the probability the Sharpe is real skill and " +
    "not luck, after correcting for how many strategies were tried. " +
    "We require ≥ 0.95 before calling anything an edge.",
  psr:
    "Probabilistic Sharpe Ratio — the probability the true Sharpe is above " +
    "zero given the sample size. Low values mean 'too early to tell'.",
  expectancy:
    "Expectancy — the average dollars made (or lost) per closed trade. " +
    "Positive expectancy over enough trades is what an edge looks like.",
  "t-stat":
    "t-statistic — how many standard errors the average result is above " +
    "zero. Roughly: above ~2 is statistically meaningful, near 0 is noise.",
  ic:
    "Information Coefficient — how well a signal's predictions correlate " +
    "with what actually happened next. 0 = no predictive power.",
  "cost drag":
    "Cost drag — the share of gross profit consumed by spreads, slippage " +
    "and fees. A strategy can be 'right' and still lose after costs.",
  "edge captured":
    "Edge captured — how much of the theoretical profit opportunity " +
    "survived real execution (fills, slippage, timing).",
  sleeve:
    "Sleeve (strategy budget) — the slice of capital a strategy is allowed " +
    "to risk. Risk controls shrink it when a strategy underperforms.",
  "p-value":
    "p-value — the chance of seeing results this good if the strategy " +
    "actually had no edge. Smaller is stronger evidence.",
  drawdown:
    "Drawdown — how far the account has fallen from its peak value, in " +
    "percent. The throttle de-risks automatically as drawdown deepens.",
  "win rate":
    "Win rate — the share of closed trades that made money. High win rate " +
    "alone is not an edge: a few big losses can outweigh many small wins.",
  "profit factor":
    "Profit factor — total gains divided by total losses. Above 1.0 means " +
    "the wins have outweighed the losses so far.",
  slippage:
    "Slippage — the difference between the price the bot wanted and the " +
    "price it actually got. A real cost on every trade.",
  conviction:
    "Conviction — the gate that decides which strategies hold paper " +
    "capital. A strategy earns PROVEN with a statistically real record, " +
    "and gets LOCKED to $0 if its record turns poor.",
  "validation book":
    "Validation book — a virtual account each strategy shadow-trades so " +
    "it can prove (or disprove) an edge without risking the real account.",
};

/** Case-insensitive lookup; returns undefined for unknown terms. */
export function defineTerm(term: string): string | undefined {
  return GLOSSARY[term.toLowerCase()];
}
