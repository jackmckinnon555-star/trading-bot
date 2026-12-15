/**
 * Release-notes registry — drives the WhatsNewPill + WhatsNewModal.
 *
 * Each entry: phase id (for the localStorage gate), date, headline,
 * and 3–5 bullet highlights. Newest first.
 *
 * Operators dismissing the pill writes the latest version's id to
 * `localStorage["tra:last-seen-version"]`. The pill re-appears
 * after every release that adds an entry above the dismissed one.
 *
 * The CURRENT release is whatever `RELEASES[0]` is at build time.
 */

export interface ReleaseNote {
  /** Stable id; written to localStorage when dismissed. */
  version: string;
  date: string; // ISO
  headline: string;
  highlights: string[];
}

export const RELEASES: ReleaseNote[] = [
  {
    version: "p50.4",
    date: "2026-09-22",
    headline: "Going LIVE is a one-time, per-machine switch — and the app now says so, proves it, and stops pretending otherwise",
    highlights: [
      "You asked whether Go LIVE can be turned on inside the app and stay on. It already could, and this release proves it and stops three surfaces contradicting it. The switch lives in the Go LIVE panel, needs no environment variable and no file editing, and is stored for your Windows user outside the install folder — so it survives restarts, DEMO/PAPER/LIVE switches and installing a new version over the top. Nothing about whether to trade has changed: no strategy has earned real capital on this project's own promotion gate.",
      "The app used to name an environment variable as the way to enable real-money trading. The first LIVE gate was labelled \"LIVE trading enabled (LIVE_TRADING_ENABLED=1 or the in-app toggle)\", and that label is what the refusal message quotes back at you — so a mode switch told you to go set a variable you had never touched. The reason code behind it said the same thing (\"env_var_LIVE_TRADING_ENABLED_not_1\") even when no variable was involved. Both now lead with the in-app switch and say it persists; the variable is described as what it is, an escape hatch for a headless or server deployment.",
      "Two ways your saved setting could silently look like it had reverted, now both visible. If the app is pointed at a different database or data folder (a TRA_DATA_DIR or DATABASE_URL set outside the app), a packaged build used to accept that in silence and then show you empty gates as if you had never enabled anything — the panel and the status summary now say so, and the boot records it. And if the saved switch cannot be READ — a database hiccup — the gate still refuses real-money orders, which is correct, but it used to look identical to \"you never turned it on\". That case is now a red ERROR that says your setting has not been changed, and it is recorded in LIVE DECISIONS.",
      "The Go LIVE panel no longer disappears when one poll fails. A single failed readiness request replaced the whole checklist — and therefore the Enable button — with one red line for up to 15 seconds. It now retries quickly, and a later failure keeps the last known answer on screen with a note that it is stale. The engine-kill gate also gained the one thing it was missing: a Start action, behind a confirm. Until now, if a daily-loss flatten or the KILL button engaged it, you got a red row with nothing to click.",
      "This update also carries p50.3, which you installed without release notes. It stops the app losing hours to a sleeping computer: while the engine is running during market hours it now asks Windows to stay awake, and the status summary reports both what it asked for and whether Windows granted it. Opening a second copy of the app no longer starts a second trading engine or reports the first one as crashed — it stands down and says so. A dead price feed in PAPER during market hours now raises the alarm it only raised in LIVE before. And Settings gained a dead-man's switch: point it at a free external monitor and that monitor pages you if this app stops pinging — the only alert that can survive this machine being off, since every other channel is sent by the app itself.",
    ],
  },
  {
    version: "p50.2",
    date: "2026-09-22",
    headline: "The price and fill streams connect for the first time, and the app is ready to connect a real account — still with no strategy that has earned real capital",
    highlights: [
      "Your installed app is p50.0; p50.1 was never installed, so this update brings p50.1 too (its notes follow this one). The honest bottom line has not changed: no strategy passes this project's own promotion gate. RSI2_REVERSION, the one you chose to arm, has a NO_EDGE backtest and 7 paper trades, so arming it in LIVE takes the typed override, which is recorded as a critical event and expires after 7 days. This release makes connecting safe; it is not evidence that RSI2 will make money.",
      "The live price and fill streams had never connected in any release: the code built the stream loop and never ran it. Fills were booked anyway, every 30 seconds, by the reconciler. Prices were not: the core symbols (SPY, QQQ and the large caps) got intraday bars only from the start-up backfill, so after it they stopped updating. On your machine they have been frozen since Friday Sep 18, and PAIRS read a z-score of zero all Monday. Both streams now run under a supervisor that reconnects, and /api/health reports each one (connected, reconnects, the broker's connection-limit refusals, bars delivered). Their first run against Alpaca's real endpoints happens on your machine after this install; check it during the next market session before you connect the live key.",
      "A stopped price stream now raises an alarm instead of looking healthy. When no core symbol has had a bar from the stream for 10 minutes in market hours, the status badge turns amber and names it (during a LIVE session it also pages your alert channel), LIVE DECISIONS records one DATA_FEED_DEGRADED for the outage and one DATA_FEED_RECOVERED when the stream delivers again, and the small-cap poll refills the core symbols from Alpaca's REST API in the meantime so the strategies keep a price. A Restart or mode switch no longer resets that alarm, and outside market hours the stream is not judged — the feed row says which it is, so a genuine recovery in the opening minutes is not filed as \"not judged\".",
      "A switch from PAPER to LIVE would have closed your paper trades in the app's books. The reconciler read every open trade whatever its mode, so its first LIVE pass would have found your open paper SPY position missing from the real account and booked it closed at a made-up price, while it stayed open at the paper broker. It now reconciles only the running mode's trades.",
      "Other web sites could send requests to this app's controls. With no dashboard password (the desktop default), any page you had open in a browser could send KILL, arm the day or switch the mode on 127.0.0.1:8765, and a page could show the dashboard in a hidden frame to steer your click onto KILL. Those requests are now refused, no other site can frame the app, and the installed app no longer trusts the development server's address; the app's own window is unaffected.",
      "The Go LIVE panel's quiz showed five blank questions, so it could not be passed in the app; it now shows them. \"Test all connections\" now tests the ntfy phone push too. The KILL dialog and the Help drawer now say what KILL really does: it cancels the orders this app placed and closes the positions this app holds in the current mode (each close sized to this app's own shares), and if a close is refused, or one of this app's stop or target orders can't be cancelled, it also cancels every other open order on that symbol, a manual one included, so the position can close. After connecting LIVE, the app now points you to Strategy Lab to arm a strategy and to \"Arm for today\" for each trading day.",
      "The kill switch, reviewed again: failing cancels of entry orders (including this install's leftover unfilled ones) can no longer open the broker's circuit breaker before a failed close is re-sent, which would have left a position with no stop; an unreadable order list no longer leaves an orphan entry order working after the kill; and a close the broker accepted but never filled is no longer reported as closed by the kill. Also: the drawdown throttle no longer applies a recovery to the old engine during a Restart or mode switch, and a mode switch can no longer mix two accounts in the daily-loss breaker or the equity history. A failed switch back to your old mode now raises a critical alarm that says what it means: nothing is trading, KILL and the daily-loss breaker are down, open positions keep only the stop and target orders already at the broker (an intraday position's expire at the close) and a resting entry order can fill, so relaunch the app at once. KILL now also works from a restarted engine's first tick, and it tells you why it is busy instead of reporting no engine. When a kill has no position left to close — every trade already closed, or the book unreadable — one cancel failing no longer holds the others back: every unfilled entry order this app placed still gets its cancel while the kill is running. A KILL that could not confirm every close (or that landed while an earlier one was still running) no longer reads as \"flat-all complete\" in LIVE DECISIONS, and a Restart that fails to rebuild the engine now reports the failure instead of answering OK.",
      "Background loops that stopped, or kept running while failing, used to do it silently. Every loop now reports its last failure, a dead real-money safety loop (the daily-loss breaker, the drawdown throttle, the reconciler, the override-expiry check or the equity writer) raises a critical alarm, and the TASKS pill tells a loop that is just starting from one that is dead. Kill and daily-loss-breaker toasts now actually appear. DEMO's daily bars were 5-minute bars (every daily strategy read them as trading days); DEMO now uses real daily bars.",
    ],
  },
  {
    version: "p50.1",
    date: "2026-09-13",
    headline: "Ready to connect a real account — with the honest caveat that nothing here says it should trade",
    highlights: [
      "You asked to add the money key and start making real trades. This release makes the app safe to CONNECT a real account, and it is not evidence that it should trade. Eleven of eleven scored strategies fail this project's own promotion gate today, no strategy has ever cleared the edge bar on real market bars, the paper book is −$2,075 over 38 closed trades at a 34% win rate, and the one backtest that looks like an edge is computed from a seeded random-number fixture — which this release now labels as such. Day one in LIVE is connect only: every strategy registers OFF.",
      "An emergency flatten can no longer strand your positions. The Alpaca library passes no HTTP timeout, so a hung close could block forever — and the kill switch used to cancel EVERY position's stop and target first, then close positions one at a time, so a hang on the first one left the rest naked after the app had already removed their protection. Every close and cancel is now bounded three ways, the flatten works one symbol at a time (cancel its legs, close it, move on), the kill engages locally before it touches the broker, and a partial flatten reports itself as partial with a critical alert instead of a spinner or a false all-clear. A timed-out close is not re-sent blindly, because re-sending it on a position that did close would open a short: it is held back for at least 90 seconds and sent again only if the broker's recent order list shows no matching close.",
      "The kill switch could have closed the wrong book's positions. It read open positions with no mode filter, so in LIVE it would have submitted closes for the two stale PAPER rows on this install (27 IWM, 1 SPY) — liquidating real holdings your LIVE book never owned. It is now scoped to the running mode everywhere it is built. As you chose, those two PAPER positions stay open; after this fix a LIVE kill cannot see them.",
      "The screen where you commit real capital was lying. A strategy failing five of its criteria rendered a checklist of green ticks beside the not-met banner, because the browser was parsing the backend's reasons on a bracket the backend stopped using. It now shows all seven criteria resolved by the server (it described four), with a third state — not evaluated — for the criteria that honestly abstain rather than a tick they have not earned.",
      "Three more real-money controls that were advisory are now real: the four-week LIVE ramp is a hard ceiling instead of a base the volatility multiplier could lift above (week one's 0.25% could reach 0.50%), fixed-quantity orders respect it too, and the daily risk counter is priced on the worst price the broker can pay then trued up to the real fill. A −5% flatten now writes a short-dated kill flag and a seventh lock gate reads the in-memory kill state live, so a restart or one press of Start can no longer clear a kill while every gate still reads green. Daily caps fail closed on a database error instead of granting a second full allowance.",
      "Alerts can reach your phone. Added ntfy as a third channel beside Slack and email — free, no account, no sign-up: press Generate in Settings → Alerts for a private topic, subscribe to it in the phone app, press Test. Honest limits, stated in the app: alerts are pushed by this process, so a sleeping, offline or closed app sends nothing on any channel; and on the public server anyone who learns your topic can read your alerts and send you convincing fakes, which is why the topic is long, random, never previewed, never logged, and scrubbed from error messages.",
      "A typed override of the promotion gate now expires after 7 days — checked while the app runs, not just at the next boot. A strategy armed on a lapsed override is stood down with a critical alert unless its gate now passes, and a boot that re-arms one on a still-valid override is recorded at critical. It used to re-arm real-money trading on every later boot with nothing written down. Found while building this: the entry-gate checks had been silently disabled for every ATR-only bracket by a missing field swallowed in a catch-all, and an error while evaluating those gates used to let the order through. Both fixed; in LIVE a gate error now refuses the trade.",
      "Before shipping, an adversarial review of this release's own changes confirmed more defects, all fixed with tests that fail on the old code. An order that reached the broker but lost its answer is now treated as 'outcome unknown': it is looked up by its client order id, never re-submitted, counted against today's LIVE caps and alerted at critical. A close that lost its answer is alerted at critical and held back; it is sent again only if, after 90 seconds, the broker's order list shows no matching close. A LIVE kill can only be lifted from LIVE, survives a mode switch, and is re-applied before a restarted engine starts. A new next-morning lockout can no longer shorten a 7-day one. A LIVE entry with no fresh quote, or whose price ran away from the plan, is refused instead of going out unbounded. Pressing KILL again (or RETRY FLATTEN on the status card) now retries an incomplete flatten without re-sending a close that timed out; a second press while one is running no longer raises a false alarm; unfilled entry orders are cancelled even when the trade record can't be read; and the flatten waits out the broker's circuit breaker when it has time. A failed phone push no longer silences its repeats, the audit log no longer shows the last four characters of your ntfy topic, the per-trade risk cap is no longer lost when you edit another limit, and the restart button works again.",
      "One defect found and deliberately left for its own release: the live price and fill streams have never actually run (the code starts them without awaiting them). Fills do not need them — the 30-second reconciler books them, as it always has. (Corrected later: prices did. The core symbols' intraday bars come from the price stream, so after the start-up backfill they stopped updating; p50.2 turns the streams on.) Turning the streams on is a new path on the real-money client that needs a paper-account soak first.",
      "You asked whether seven ChatGPT-style trading prompts could improve the bot. Four could, as computed tools that describe your book and the market — none of them can place, size or refuse a trade. The other three couldn't: an AI list of 'high-probability setups', a buy/hold/sell rating or an 'expected move' would be trade signals nobody has validated, and an AI 'backtest' would make up its numbers.",
      "Before the open: a checklist card and one 08:30 ET push to your alert channel — health, LIVE readiness, day trades left (the order gate's own arithmetic), anything expiring within 24 hours, open positions, earnings for names you hold, regime and VIX, and today's timeline of strategy entry windows and platform events. It is never sent twice, skipped on market holidays, and 'Mark reviewed' records that you read it.",
      "Portfolio risk & stress, journal review and technical context. Stress: each held name's beta to SPY with its day count, what a 10/20/30% fall is estimated to cost, the breaker tier that would reach, correlation between holdings and weight against the position cap — positions without enough history are listed as not covered, never guessed. Journal review: patterns in your last 20–200 closed trades with every count shown and anything under five trades suppressed, headed as hypotheses to test, not rules. Technical context sits under each trade chart: trend, RSI, ATR, range, 52-week high, relative volume and VWAP, with no rating or target.",
      "Found while building them, and fixed (all but the correlation fix only refuse or shrink; that one re-measures, so it can also lift a cut the old pairing made): the lifecycle manager could halve a strategy's capital on a correlation that didn't exist — it paired trades by list position, not date, across modes; LLM_EVENT and the why-P&L paragraph didn't check their own spend caps and one write wiped the day's spend record; a trade approved after a switch from PAPER to LIVE would have gone to the live account; and fixture backtests (PAIRS' 34.9 Sharpe included) could claim an edge — new runs now read NO_EDGE, though a result file already on disk keeps its old verdict until it is re-run. Also: the backtest viewer couldn't find current results and showed invented runs, beta in Performance stats mixed modes and zero-filled market days (its numbers change), SPY/QQQ closes were never recorded, the News feed was always empty, the simulator substituted random trades, and short entries were drawn as buys.",
      "A last review before shipping found 25 more problems and fixed them all. The ones that matter most: a strategy you (or an automatic cut) stood down while the app was re-checking its arming could be written back as armed, so a restart would have re-armed it; the morning brief recorded 'sent' even when nothing reached your phone (it now says delivered, not pushed, refused or not confirmed); portfolio risk showed $0 when nothing could be measured; and the new own-positions figure in the brief and portfolio-risk data (not shown on any panel yet) priced open P/L from the whole shared account's entry price instead of yours.",
      "Final checks on the real-money path: the daily risk counter is now trued up from the reconciler's fills (it stayed at the worst case all day, because only the streams — which don't run — could true it up), LIVE refusals now say which problem it was, concurrent edits can no longer lose a strategy's stand-down, and the per-trade risk cap is editable with the other LIVE limits.",
    ],
  },
  {
    version: "p50.0",
    date: "2026-09-11",
    headline: "Every P&L headline now shows this system, and installing actually puts it on your screen",
    highlights: [
      "Your installed app is p49.6. p49.7, p49.8 and p49.9 were never installed, so this update brings all of them. You never saw p49.9's new top-right P&L because setup stopped the app but not its dashboard window, which kept running the old page. Setup now closes that window (only that one: the Edge or Chrome app window running TRA's own browser profile) and reopens the new version when it finishes, and the page can no longer come from an old cache. The version chip in the header can now also tell you when a newer installer is waiting in the folder you installed from.",
      "As you asked, P&L is this system's everywhere: the top-right header, the hero card, the Quick Rundown's today tile, the browser tab title and the instrument view. Settings → Header P/L switches all of them to the whole account together. Anything that still describes the whole shared account now says so, and a number the app can't vouch for shows a dash instead of $0.00.",
      "The daily bars read better after a reset: days before your P/L baseline are greyed out and no longer squash the scale, past bars say they count closed trades only, and today's bar says when it includes open positions.",
      "Closes on your paper account are more reliable. The Sep 10 failures had three causes: after a restart, a re-adopted position couldn't release its own stop and target orders; cancelling an entry that hadn't filled could leave an orphan; and one refused close tripped the broker connection's safety breaker. All three are fixed. A refused close now warns first and raises an incident only if the next sweep is refused too. Incidents whose problem has gone away now resolve themselves, and a Resolve button (with a note) handles the rest.",
      "Orderly Windows shutdowns and restarts are now warnings instead of red critical alarms; a power loss or a crash still alarms, now with its likely cause. A disclosure: on Sep 10 our own review tooling wrote three test boots' rows into your September audit log, which breaks that file's hash chain at line 146. We are not rewriting the log. The app now refuses to let a test run touch your data folder, and records any other writer it detects.",
    ],
  },
  {
    version: "p49.9",
    date: "2026-09-10",
    headline: "The bot was oversizing what it traded and discarding what it couldn't — both fixed",
    highlights: [
      "You asked me to refine how the app operates to maximize profit. The research says the recoverable money isn't in a new strategy. Over the same window the same four strategies made +$456.74 in the $10k validation books and lost $2,046.80 in your real paper book — same signals, roughly 19x the average position size, with four real positions opened at about 100% of your account's equity. Four trades lost $3,503 between them; the other 27 real trades on those strategies made +$1,456. Three of the four were old-build defects already fixed.",
      "The P&L in the top-right corner now shows this system only: this app's own total, one bar per trading day for the last 20 sessions (hover a bar for its date and amount; today's bar is live), and its result today. Trades from other installs on the shared key aren't counted, and anything the app couldn't price is disclosed rather than guessed. To go back to the whole-account view exactly as it was, choose Settings → Header P/L → Whole account.",
      "Position caps now TRIM an oversized order instead of rejecting it. The executor's ceiling was refusing over-cap orders outright, so the biggest category of skipped trades every window was an unexplained 'executor returned none' — the bot was oversizing what it did trade and throwing away what it could have traded at a sane size. Caps moved inside the sizer, and every refusal now records its actual reason.",
      "A strategy's own designed risk is honored. One designed at 0.5% per trade was being sized at the sizer's 1% base. It can now only shrink toward its design, never grow past the base. The dormant quarter-Kelly ceiling is also wired to the real record, and it can only make positions smaller.",
      "Multi-day strategies keep their designed holding period (up to 35 days) instead of a flat 7-day cap that was forcing QUALITY, CROSS_ASSET and PAIRS into a weekly round-trip — roughly 4x their intended turnover, paid in real costs. Positions already open keep the horizon they were opened with, and the open-positions panel now shows the remaining hold. You can turn this off yourself in Settings → Hold policy: the change applies to the live engine and the validation book together, takes effect without a restart, and survives one.",
      "An adversarial review of this release caught two serious problems before it shipped, both fixed: a hold longer than 7 days would have lost sight of its own stop/target fill (the bot only read the last week of broker orders, so a real exit would have been recorded at an estimated price), and the multi-day hold setting silently switched itself back ON at every restart. Long holds now stay tracked for their full length, and your hold setting is restored before the engine starts. A second review, of those fixes, found more, also fixed: a close could be refused because the quote read to measure its slippage tripped the broker connection's safety breaker; the measure-only regime could still nudge position size through the learner; a regime reading could keep reporting long after it stopped being measured; and turning the hold setting off could cut an already-open validation-book position at the next restart. \"CAPPED\" now appears only when the platform shortened a hold, not when a strategy (like PAIRS) chose a shorter one. A third review, of the finished release, found and fixed more: one failed close could block its own retries (the broker connection counted refusals to cancel an already-filled order as outages and tripped its safety breaker), a trimmed order could still be refused after a few dollars of equity movement, and closes on your paper account now record the broker's actual fill price when it's reported instead of a pre-close quote. The header P&L's tooltip no longer claims a baseline date it can't vouch for, and an unknown 'today' shows a dash rather than $0.00.",
      "Research, recorded as it came out: R-006 (the quality tilt with a buy/hold band) is the FIRST candidate in this project's history to clear the statistical-significance bar (DSR 0.982 against a 0.95 floor) — and the verdict is still NO_EDGE, because its performance halves across the sample (regime variance 2.00 against a 0.50 ceiling). No bar was moved to let it through, it was not adopted, and your live QUALITY probe is untouched.",
      "The bot stopped measuring itself with constants: costs used a hardcoded spread and a fake liquidity number (which is why every trade recorded exactly 12.0 bps of cost drag), the regime detector had never actually run, and realized slippage was never stored. All three now use real measurements — and where there's no honest measurement, the field stays empty rather than being filled with a plausible number. The regime is measured only; its trading gates stay off until you turn them on.",
    ],
  },
  {
    version: "p49.8",
    date: "2026-09-08",
    headline: "Follow-up review of p49.7's own fixes: three more defects and one wrong claim, corrected",
    highlights: [
      "A third review pass over the p49.7 fixes confirmed three more defects and one false claim. All fixed in this build, each pinned by a test; several existing tests that turned out to prove nothing were rewritten so they actually would fail if the fix regressed.",
      "PAIRS treated a failed database read as an empty book: it could re-arm on a pair whose leg the book still held and step its hedge under a live position (no order was placed — the proposal was dropped later — but its internal state was wrong until the position ran off). It now stands aside for that tick and scores the bar once the read recovers.",
      "Honesty correction: the last release said QUALITY_LARGECAP_TILT runs under a 'CRASH' regime filter. That filter cannot fire — the regime detector never produces that label — so the probe currently has no effective regime filter. The docs now say so; whether to map it to the label the detector does emit (RISK_OFF) is your call, not one I make silently.",
      "Validation book: a strategy dropped from the roster no longer has its book closed at boot while a position restore is still pending (the restore could land in a just-closed book).",
    ],
  },
  {
    version: "p49.7",
    date: "2026-09-08",
    headline: "Every defect the exhaustive review of p49.6 found is fixed",
    highlights: [
      "You asked for any remaining issues to be fixed. An exhaustive adversarial review of everything p49.6 changed (10 dimensions, 47 findings, each checked against the code) confirmed 35 real defects. A second adversarial pass over those fixes themselves found 20 more (15 in code — including one that would have silently swallowed an approved trade if the database was busy at that instant, and one that made the reallocator's new 'give a cut back' path work only after a restart — and 5 in the docs). All are fixed in this build and every fix is pinned by a test. No entry threshold or pre-registered gate moved.",
      "Capital allocation was still misbehaving in three ways: a mode switch could silently undo your sleeve lock; the weekly reallocator cut EVERY strategy on a large roster with no evidence at all (each got a 1/12 share of the budget regardless of how it traded) and could never give a cut back; and unlocking a sleeve left it at the cut value forever. Locks now survive everything, the reallocator only cuts genuine under-performers (and restores its own cuts when a strategy recovers, while never overriding a drawdown throttle or another controller's cut), and unlock puts the sleeve back where it was when you locked it. The strategy list now shows the sleeve actually in force.",
      "VOL_MANAGED_SPY was churning daily on the shared paper account: its fill notification never arrives there, so it closed each new position a tick after opening it. It now recognizes its own position when it sees it, sizes from its design sleeve (it was being cut twice), and runs in your real book only — the validation engine cannot express its resize logic.",
      "Validation-book fixes: restored positions no longer close at their entry price with a fabricated ~$0 result before a real price arrives; a strategy can no longer stack two positions in one symbol; a failed database read now blocks entries instead of trading against an empty view; a strategy swap warms the new instances before they go live; the 7-day hold cap applies to virtual trades too; QUALITY no longer loses a whole month to a cold data cache; PAIRS won't re-enter a pair whose leg the book still holds.",
      "Honesty corrections to last release's notes: PAIRS' +$769.86 record is its VALIDATION-book record (zero real trades since the July-9 cutover); the validation-book reset is a one-time manual step run after install, it does not fire by itself; and EARNINGS_SHORT_VOL cannot be unblocked by a Finnhub key — it needs options routing this platform does not have.",
    ],
  },
  {
    version: "p49.6",
    date: "2026-09-02",
    headline: "The quiet strategies weren't weak — they were broken. Fixed, plus capital now follows evidence",
    highlights: [
      "You asked why most strategies still hadn't traded. The honest answer: bugs, not thresholds. PAIRS — your best VALIDATION-book record (it has placed zero real trades since the July-9 cutover) — had a live z-score mathematically pinned at 0.00 since July 6 (it could never enter again); ORB went blind after every restart because its opening range lived only in memory; CALENDAR required the app to be running within 30 SECONDS of an event; and TURN_OF_MONTH's monthly budget was being silently burned by the validation engine before the real book could use it. All four are fixed — without touching a single entry threshold or pre-registered gate.",
      "Multi-day positions now survive restarts. Before this build, every restart destroyed every open validation-book position (TURN_OF_MONTH had 4 canceled and 0 completed trades — ever) and nearly half of PAIRS' multi-day evidence died the same way. Open virtual positions are now persisted and restored, and only genuinely unrecoverable rows are cleaned up.",
      "Also: no momentum strategy has been running since July. The 'momentum is unprofitable' reading came from three DEAD momentum books' May–June history still shown in the all-time totals; the one-time validation-book reset run right after install (POST /api/baseline/reset — it does not fire by itself) clears them so the scoreboard shows the roster you actually have.",
      "Capital now follows evidence, as you chose: the sleeve reallocator actually runs (weekly), it can never take a strategy above its design allocation (p49.7 lets it restore its own earlier cuts when evidence recovers), it skips anything with thin evidence, never fights an active drawdown throttle, and your sleeve locks now genuinely change position sizing (they were display-only before).",
      "Your two chosen research probes are live: QUALITY_LARGECAP_TILT and VOL_MANAGED_SPY — the two closest misses this project has ever recorded (DSR 0.9265 / 0.9209). Both recorded verdicts remain NO_EDGE; adopting them is your explicit recorded choice, not an edge claim. They start unlocked at small sleeves and the demote machinery judges them like everything else. R-005 (time-series momentum) was also run once as pre-registered: NO_EDGE, rejected.",
      "A new operator dossier (docs/operator/strategy-review-2026-09.md) attributes the recent losses honestly: the two biggest were old-build defects, the third was restart damage, and the one genuine strategy bleed had already been locked to $0 by the machinery. The uptime recommendation is in there too — the PC-off pattern costs real money.",
    ],
  },
  {
    version: "p49.4",
    date: "2026-08-31",
    headline: "The reports now describe YOUR account — and every P&L number says which book it is",
    highlights: [
      "You were right: the reports were broken. Five of the six report cadences showed only the virtual $10k validation book under a title that read like your account — so you could be down thousands while the weekly said −$4. Every periodic report now LEADS with your real trades and P&L for the period, and the validation book follows, clearly labelled as virtual money.",
      "Every report carries a reconciliation section whose lines add up to your account's actual move: what this bot realized, what its open positions did, and an explicitly labelled 'unattributed' remainder for activity on the shared paper account this bot did not place. We never invent a number for money we cannot attribute. All your existing report files were regenerated through the fix (originals backed up).",
      "The header's 'Bot · today' line now measures only THIS install's own positions — it no longer charges you for other installs' losses on the shared paper key. The whole-account figure stays visible as a clearly-marked secondary line. Your total P/L was reset to $0.00 from today's equity as requested, and 'Reset total P/L' is one keystroke away (Ctrl+K).",
      "The real-money option was never broken — it was locked, and the app never said so. The LIVE row now explains itself: click it and it names exactly which gates are unmet and opens the Go LIVE panel with a fix action for each. No safety gate was weakened; LIVE still refuses to connect until every gate passes.",
      "Reports are one click away: a new 📄 button in the header (Ctrl+Shift+O) opens a drawer that lists all six cadences, shows any report in-app, and can open the reports folder in Explorer.",
    ],
  },
  {
    version: "p49.3",
    date: "2026-08-26",
    headline: "Getting ready for real money — and being straight about what is not ready",
    highlights: [
      "A stop-ship bug is fixed: the first real-money order that cleared every safety gate would have deadlocked the order path — and taken the exit machinery down with it, meaning no max-hold sweep and no 15:55 flatten for the rest of the session, with every health indicator still showing green. It could never happen in DEMO or PAPER, which is exactly why 2,589 passing tests never caught it.",
      "The trading loop can now be seen. Every background loop in the app was supervised except the one that actually trades; it now reports its own heartbeat, so 'the engine has stopped' is noticed within ten minutes instead of never. A strategy that hangs is isolated and reported rather than freezing the whole tick.",
      "The daily risk cap was being measured against the wrong stop price — up to 25x smaller than the risk the broker actually held — and the trade log recorded a stop that did not exist at the broker. Both now carry what the broker really has.",
      "You will be told when things go wrong: an unverified alert channel and a stale trading loop now show on the health badge, a dead market feed pages you during a live session, a crash is reported on the next start-up (it used to relaunch and resume trading silently), and a failing backup no longer reports itself as healthy.",
      "Honesty fixes in what ships to other people: the README carried invented Sharpe figures and a projected annual return, and the app defaulted to emailing reports and kill-switch alerts to two personal addresses. Both are gone. Settings no longer calls alerts 'optional' when they are required for live trading.",
      "The straight answer on the strategies: none of them has demonstrated an edge. Every backtest run on real market data says NO_EDGE, and all twelve fail the app's own promotion gate. This release makes connecting a real account SAFE. It does not make it advisable yet, and the app will keep saying so.",
    ],
  },
  {
    version: "p49.2",
    date: "2026-08-26",
    headline: "A second way to look at the dashboard — and reports worth reading",
    highlights: [
      "The dashboard now has an optional instrument view, in five visual worlds (Swiss light, Night cockpit, Phosphor, Print ledger, Soft daylight). Pick one from the header. Classic stays the default and is completely unchanged — nothing about the view you already use has moved.",
      "In the instrument view the headline surfaces are drawn as instruments: today's P&L as one large numeral with its equity trace inside, the daily-loss limit as a real gauge with its WARN/PAUSE/FLATTEN/KILL zones marked, the trading day as a track with every decision plotted on it, positions as chips on a profit-and-loss axis, and the strategies as a breaker board. Every one keeps its classic table one click away.",
      "Reports now show what the pipeline was already working out and throwing away: day-by-day P&L, where the money went between gross and net after costs, the drawdown from peak, how long trades were held, whether the strategies actually diversify, and — for the first time — what BROKE during the period, from the incident and risk-breach ledgers.",
      "Nine new chart types, and a print-first restyle so a report reads properly on paper as well as on screen. All 73 of your existing report files have been regenerated in the new format (the originals are backed up beside them).",
      "Fixed: report equity curves were read without scoping to a mode, so one database serving DEMO, PAPER and LIVE could splice two of them into a single curve and show a profit that never happened.",
    ],
  },
  {
    version: "p49.1",
    date: "2026-08-20",
    headline: "The app now checks its own wiring — and remembers its own failures",
    highlights: [
      "Every safety-critical handoff (breaker, kill switch, live lock, limits, watchdogs…) is now verified by identity at boot, after every restart, and every 10 minutes. A control that isn't actually attached turns the health badge amber — red if it guards real money in LIVE — instead of silently not existing. This targets the single most recurring bug class in this app's history.",
      "A persistent incident ledger: every critical event is remembered across restarts with a recurrence count, auto-resolves when its recovery event fires, and can be resolved by you with a note. The open count sits in the health badge; the app no longer boots amnesiac about what went wrong yesterday.",
      "Recurring problems draft a repair ticket automatically — which module is implicated, how often it happened, and the failure's own reasons — with no AI key needed. Nothing is ever auto-fixed: patches stay behind your approval, always.",
      "Two known deferred gaps are listed as 'acknowledged' on the health badge rather than hidden — honesty over a clean-looking dashboard.",
    ],
  },
  {
    version: "p49.0",
    date: "2026-08-18",
    headline: "Ready to connect a real account — and the gates that guard it are real now",
    highlights: [
      "Your LIVE keys get their own credential slot, and the venue is derived from the MODE. Before this release a single stored flag decided paper-vs-live: with it off, PAPER mode sent REAL orders through the paper code path. That is now structurally impossible, and the built-in shared key is paper-only and can never trade live.",
      "The six-gate live lock actually runs. It was dead code (the mode endpoint read a field nothing ever set). Now one evaluator answers in three places: five gates must pass to CONNECT a real account, and ALL SIX are re-checked on EVERY real-money order — so you re-arm each trading day, and any evaluation error blocks the order rather than letting it through.",
      "Connecting is not trading: day one in LIVE every strategy is OFF. Enabling one runs a paper-consistency gate on your REAL paper record (30 days, 30 trades, realized Sharpe at least half its backtest) and needs an explicit confirm — an override needs the typed strategy id and is audited as CRITICAL. That gate is a consistency check, NOT a claim that a strategy has an edge.",
      "Real-money limits are equity-relative, editable and enforced: 5% max position, 1% max daily risk, 3 concurrent, 10 trades/day (Settings -> LIVE risk caps). They used to be fixed dollars tuned for a $100k paper account — and the executor was built without them, so they did nothing. LIVE is long-only, options routing is refused in every mode, and per-trade risk starts at 0.25% of equity.",
      "The pattern-day-trader rule is counted and enforced: on a margin account under $25k the bot tracks day trades (broker count plus the round trips it has already committed to today) and refuses an intraday entry once the 3-per-5-business-days headroom is gone.",
      "Connecting YOUR account no longer absorbs your history: the reconciler watermarks its first sync instead of importing your manual orders as bot trades, the P/L baseline is seeded from your real equity, and the kill switch cancels only orders it can prove are its own — never your manual resting order.",
      "New: Settings -> Go LIVE (Ctrl-K -> 'Live readiness') shows every gate, why it is failing, and the one action that fixes it — plus the broker account, your limits in dollars, PDT headroom, and each strategy's verdict with its sample size. It never shows readiness it could not prove.",
    ],
  },
  {
    version: "p48.3",
    date: "2026-08-14",
    headline: "The bot now trades the strategies as designed — and protects them overnight",
    highlights: [
      "Multi-day strategies finally HOLD multi-day: the sizer no longer silently truncated every position to a ~2-hour scalp with ~1% intraday stops. Designed horizons and stop/target levels now flow through, capped at 7 calendar days. Multi-day positions get GTC bracket legs that survive nights and weekends; intraday strategies are force-flattened at 15:55 ET — no more positions sitting naked at the broker after the close.",
      "Shared-account safety: the daily-loss breaker, kill switch, and drawdown math now read ONLY this install's own positions. Another install's losses on the shared paper account can never again trigger YOUR 7-day lockout (that really happened on June 24), and a kill can never flatten someone else's positions.",
      "A killed or paused bot STAYS killed across restarts (the 2-hourly keep-alive relaunch used to quietly resurrect it), and one risk check runs immediately at boot instead of after a 5-minute blind window.",
      "Real alerting: critical events (failed closes, kill switch, breaker lockouts, a degraded reconciler) now send an EMAIL and a tray notification — not just a dashboard badge you have to be looking at. The system badge goes red on the same events, amber when the data feed degrades or every strategy is locked.",
      "You can now SEE what build you're running: the header shows the app version and an 'update available' chip when a newer installer exists on this machine. Database backups now capture the full state (the old copies silently missed the write-ahead log — roughly half the data), and logs retain ~30 days instead of ~3.",
      "Housekeeping: entry gates (per-symbol cooldown + max-5 concurrent) on real-money paths, partial fills book their REAL filled quantity, external account rows are filterable in the trade log, and the validation book is labeled 'since <date>' so its lifetime figure is honest.",
    ],
  },
  {
    version: "p48.2",
    date: "2026-08-13",
    headline: "Fixed: a 'closed' trade could secretly stay open at the broker",
    highlights: [
      "Root cause of the −$2,285 morning: two positions the bot recorded as closed weeks ago were never actually sold at the broker — the close order failed silently, the book said 'closed', and the positions sat unprotected until one gapped −14% overnight. A close that the broker refuses now keeps the trade OPEN, retries loudly, and shows a red 'Close FAILED' row in Live Decisions.",
      "Max-hold time limits now survive app restarts: every open trade in the database is checked every tick, not just the ones the current process remembers — a QQQ trade had sat 3 days past its 2h20m limit because a restart wiped the in-memory list.",
      "The reconciler now detects the reverse mismatch too: a position the broker still holds behind a 'closed' book row gets re-adopted (row re-opened, amber warning in Live Decisions) so the bot resumes managing it.",
      "Every order this install places is now stamped with a per-system ID, and external activity on the shared paper account shows WHICH system placed it — 'placed by TRA-ab12cd34' instead of a mystery.",
    ],
  },
  {
    version: "p48.1",
    date: "2026-08-10",
    headline: "Old reports rewritten in the new format + read every report in-app",
    highlights: [
      "Every previously generated report file — all 61 of them, back to the oldest daily — was regenerated through the current pipeline: local-time labels, the trend strip, risk & drawdown, and the full attribution sections. Your report folder is now consistent front to back.",
      "The Reports card (the sidebar's Reports entry) gains a 'Browse reports' button: a per-cadence list of every generated report, each opening right in the app in a new tab — no more digging through the folder.",
      "'Open folder' and email delivery are unchanged; the browser is an addition, not a replacement.",
    ],
  },
  {
    version: "p48.0",
    date: "2026-08-10",
    headline: "Trade times now match YOUR clock — with reasons on anything after-hours",
    highlights: [
      "Every trade listing, the live decisions feed, trade details, and report charts now show times in your computer's local timezone (with the zone labeled) instead of ET — so what you see matches your wall clock, no mental conversion needed.",
      "Anything genuinely stamped outside market hours now carries a small amber 'AH' marker right on the row. Hover it for the specific reason — a 'max hold time' exit settling its bookkeeping just after the close, or a broker-record sync — so an odd-looking time always explains itself.",
      "Market hours themselves are unchanged (9:30am–4:00pm ET; entries only inside them) — the glossary, Help drawer, and Learn section now describe where those hours land on YOUR clock.",
    ],
  },
  {
    version: "p47.9",
    date: "2026-08-10",
    headline: "Your trades were always in market hours — the clock was wrong",
    highlights: [
      "Investigated 'trades outside trading hours': the database shows virtually every trade was inside 9:30–16:00 ET — but the app displayed raw UTC times with no label, so a 3:55pm ET close read as '19:55'. Every timestamp now renders in ET (US market time), explicitly labeled, across the trade tables, live feed, trade details, and report charts.",
      "The investigation unmasked one real (small) gap it also fixed: the virtual validation book could open a handful of pre-market entries (4 in 21 days) because it bypassed the market-hours gate the real book uses. New entries are now RTH-only on both books.",
      "Why you may still see a time just after 4:00pm: a 'max hold time' exit settles its bookkeeping on the next engine tick — that's the virtual book closing its ledger, not an after-hours trade. This is now explained in the glossary, the Help drawer's Common Issues, and the Learn section.",
    ],
  },
  {
    version: "p47.8",
    date: "2026-08-10",
    headline: "Reports now show the trajectory, the risk, and four new cuts",
    highlights: [
      "Every report opens with a Recent Trend strip — the last periods side by side with a sparkline — and the narrative says it plainly: 'up $X versus the prior week; this is the 3rd consecutive profitable weekly period.' The turnaround that used to be invisible in single-period reports is now the first thing you read.",
      "A new Risk & Drawdown section in every report: max account drawdown within the period, best and worst single day, daily P&L volatility, and your longest losing streak — not just what was made, but what it cost to make it.",
      "Three new attribution views cut the same trades more ways: P&L by symbol (top contributors), by weekday, and by hold time (scalps vs multi-day holds, with average and median hold).",
      "All of it verified against your real trading history before shipping — the weekly report correctly reads the June bleed → July recovery arc from your own book, and every report stays a single self-contained file.",
    ],
  },
  {
    version: "p47.7",
    date: "2026-07-21",
    headline: "Profitability rework: cut what never earned, keep what did",
    highlights: [
      "The honest picture first: the heavy losses were June — the old momentum roster on broken measurement. Since the late-June fixes the book has been positive six straight weeks (+$1,037), led by the small-cap runner (+$417 real capital and +$660 in the validation book at a 72% win rate). The big negative headline number is old wreckage plus the shared-account pollution; use Settings → Reset total P/L after installing so the dashboard finally measures the current system.",
      "Two strategies with no evidence were retired: MOMENTUM_V2 (its own pre-registered rule said prove out or be cut — it never traded once in six weeks) and the daily 52-week-high strategy (no edge on every honest backtest and a slightly negative real record). Removing them concentrates capital in the strategies that actually earned it — nothing else was touched, no parameter tuned.",
      "A standing weekly research routine now exists: one new low-cost strategy candidate per week, its rules written down BEFORE any test, one honest backtest, verdict recorded whatever it says. Four candidates are already registered. This is how the profitable pool grows — evidence, never hope.",
      "Reminder: install this build and add your own Alpaca paper key — the running app is several releases behind and still exposed to the July fill-recording bug.",
    ],
  },
  {
    version: "p47.6",
    date: "2026-07-20",
    headline: "Reports fixed and rebuilt in full depth",
    highlights: [
      "Why your recent reports looked broken: test instances with empty databases were silently overwriting your real report files — the reports folder was the one path the test isolation never covered. That's now impossible, and your clobbered reports were already regenerated from your real data.",
      "Every report is now genuinely in-depth: an equity-curve chart, P&L broken down by strategy, market regime, exit reason and hour, your biggest winners and losers each with a plain-English explanation of why, a realized-vs-backtest honesty table, conviction status changes, slippage, and (on monthly and longer) a statistical is-it-luck battery.",
      "Every report opens with a written narrative built from your actual numbers — no AI key needed. The permanent 'No narrative generated' line is gone.",
      "Reports can no longer fail silently: a failed report now shows as a warning row in LIVE DECISIONS and on the health panel, the daily report runs even if the baseline subsystem is off, and a new Regenerate action rebuilds any report from scratch within a minute.",
    ],
  },
  {
    version: "p47.5",
    date: "2026-07-20",
    headline: "The strategy scoreboard was mis-calibrated — now fixed",
    highlights: [
      "The cost model charged every symbol the same flat friction. Measured against live quotes, that overstated SPY-class costs ~4-5x and understated small-caps ~3x — so backtest verdicts were distorted in both directions. The model is now calibrated to measured spreads and liquidity, with every number sourced (nothing tuned to results).",
      "Re-measured under the corrected model (originals archived, gates unchanged): every verdict stays NO_EDGE, but the picture changes — the 52-week-high strategy's 'negative edge' turns out to have been measured on a silently-truncated 1-year sample; on its full 5.5-year window it is the roster's best net result. Cross-asset momentum, given 15 years of data, resolves its too-small-sample problem with the strongest statistical score on record — still below the promotion bar.",
      "A literature-faithful monthly version of the 52-week-high strategy was built and tested once under a pre-registered spec: its huge headline Sharpe failed the regime-fragility honesty gate (it's concentrated tech-bull beta, not an all-weather edge) — so per its own pre-registered rule it does NOT join the roster.",
      "The bot now records its own realized slippage (intended price vs actual broker fill) whenever it recovers a fill from the broker's order record — so the cost model can keep being checked against reality instead of assumptions.",
    ],
  },
  {
    version: "p47.4",
    date: "2026-07-20",
    headline: "Full strategy review + a new turn-of-month strategy",
    highlights: [
      "Every strategy got an honest written verdict from its real record and its pre-registered backtest — see the Strategy Review doc. The headline: 98% of the account deficit is shared-account pollution and pre-fix accounting, NOT strategy quality; the bot's own trading since honest measurement began is +$525.",
      "New strategy: TURN_OF_MONTH — the documented month-boundary equity effect on SPY/QQQ, one round-trip per month. Its one-shot 5-year backtest found the anomaly real (59% win rate gross) but too small to survive costs (NO_EDGE recorded as-is, no tuning) — it starts unlocked per your posture and must earn its capital on the real record.",
      "No parameters were tuned to recent trades and nothing was locked — your 'start unlocked, lock the losers' rule stands, with the demote machinery as the judge.",
      "Reminder: this build also carries the July-17 fill fixes — install it, and add your OWN Alpaca paper key to stop other installs from moving your account.",
    ],
  },
  {
    version: "p47.3",
    date: "2026-07-17",
    headline: "Your trades can never be silently erased again",
    highlights: [
      "Five real round-trips (net +$525) were wiped from your books over July 15-17: the fill stream delivers nothing on the shared paper account, so entries looked 'never filled' and a cleanup stamp erased their P&L. The books have been repaired from the broker's own order history, and the eraser is gone — a trade can only be marked never-filled when the broker confirms it never filled.",
      "The bot no longer depends on the fill stream at all: every 30 seconds it reads the broker's order record directly, confirms entry fills, and books stop/target exits with the REAL fill prices.",
      "LIVE DECISIONS now shows every book change: recovered fills, recovered closes with their P&L, and — new — activity on the shared paper account that is NOT this bot (other installs' trades have been silently moving your equity; now they're labeled 'External account activity').",
      "A one-character-class bug (enum vs string) had silently disabled the reconciler's order-status checks since day one — fixed, with regression tests pinning the real broker SDK's behavior.",
      "Recommended: add your OWN Alpaca paper key in Settings → Credentials. It stops other installs' trades from moving your account and gives you live fill events again.",
    ],
  },
  {
    version: "p47.2",
    date: "2026-07-15",
    headline: "Deep audit fixes: real-money risk controls + honest analytics",
    highlights: [
      "The book-level drawdown control now works on your real paper account — it was silently doing nothing whenever the account traded below a fixed $100k anchor, so a genuine drawdown could pass unthrottled. It now measures the real account's own peak-to-trough.",
      "The Analytics page tells the whole truth: the P&L distribution no longer drops your single biggest trade off the chart, the per-strategy and market-regime panels finally get real data, the KPI strip is labelled 'today', and the 30-day panels say when they're showing the most-recent 1,000 trades.",
      "Real-time updates flow again — the dashboard had been surviving on polling because it subscribed to zero live-data channels; it now receives live positions, equity, and trades.",
      "Honesty guards on the strategy engine: a strategy that's bleeding recently can no longer flip back and forth between 'locked' and 'proven' every few hours, and a synthetic-assumption backtest number can never be shown or promoted as a real one.",
      "Truer docs + copy: the app is single-instance (a second launch opens the running window, it does not pick a new port), every scored strategy starts unlocked and holds paper capital, and the quickstart hotkeys are the current Ctrl+Shift+letter set.",
    ],
  },
  {
    version: "p47.1",
    date: "2026-07-14",
    headline: "Quit from the app, real analytics, honest labels",
    highlights: [
      "New Settings → Quit TRA Trading: closing the window never stopped the bot (it lives in the system tray) — now the app says so, and you can quit right from the dashboard.",
      "The Analytics page now shows YOUR real trades — every chart (P&L distribution, per-strategy performance, regime, hourly, equity curve) is computed from actual closed trades; the placeholder sample data is gone.",
      "The header connection chips finally work: live ALPACA / ANTHROPIC / FINNHUB / FLEXIS status plus a DATA chip (they were stuck on 'not loaded' since they shipped).",
      "One honest strategy count everywhere — 'armed' now means enabled AND scored on every surface (the hero, the status badge, and the strip used to disagree 10 vs 11).",
      "A conviction display fix: a strategy's PROVEN badge now always comes from the evaluator's own verdict — a record a hair under the 90-day low-cadence floor can no longer round up to PROVEN early.",
    ],
  },
  {
    version: "p47.0",
    date: "2026-07-13",
    headline: "A true app window + a simpler dashboard",
    highlights: [
      "TRA Trading now opens as its own standalone window with its own taskbar icon — no more living in a browser tab (add --browser to keep the old tab behavior).",
      "The dashboard starts in a clean SIMPLE view: your money answer first (up or down today, is the bot OK), with every advanced panel one click away on the new header toggle.",
      "Strategies that need a missing API key now show as BLOCKED with the exact key to add, instead of silently doing nothing.",
      "Low-frequency daily strategies can finally earn PROVEN on a fair bar: a longer record (90+ days) with strictly higher per-trade evidence, pre-registered before any results were seen.",
      "Honest backtests recorded: the corrected 11-year RSI-2 run shows NO edge (the earlier eye-catching number was a truncated-data artifact) — nothing was promoted on it.",
    ],
  },
  {
    version: "p41c",
    date: "2026-05-06",
    headline: "Navigation + intuitiveness pass",
    highlights: [
      "Footer kbd hints are now clickable — tap K to KILL, S for Settings, Q for the agent.",
      "Milestone spotlights: PAPER unlock, first strategy enabled, first Q press each get a one-time hint.",
      "Empty panels now tell you what to press to populate them.",
      "Header collapses to overflow menu on phones; drawers go full-width.",
      "Sticky section TOC on desktop ≥1280px lets you jump between dashboard panels.",
    ],
  },
  {
    version: "p41b",
    date: "2026-05-06",
    headline: "Real agent tools + trust gradient",
    highlights: [
      "Support agent can now run pytest, tsc, vitest, and rebuild the installer (DEMO/PAPER only).",
      "LIVE mode refuses every mutating tool — agent can read but not write.",
      "soft_reload tool fires a signal that invalidates frontend query caches without restart.",
      "build_installer is rate-limited to 1/hour globally.",
    ],
  },
  {
    version: "p41a3",
    date: "2026-05-04",
    headline: "Auto-detect + frontend session integration",
    highlights: [
      "Backend 5xx and 404 errors auto-create agent inbox rows.",
      "Click 🤖 Fix on an inbox row to spawn a session targeting that endpoint.",
      "SessionTimeline UI shows live tool calls + results as the agent works.",
      "Single canonical TraTrading-Setup.exe — no more dated filename clutter.",
    ],
  },
  {
    version: "p40",
    date: "2026-05-01",
    headline: "In-app support agent shipped",
    highlights: [
      "Press Q anytime to ask Claude to diagnose, propose patches, or build features.",
      "DIAGNOSE: read-only, conversational; PROPOSE_PATCH/FEATURE: HITL via pending_review.",
      "Hash-chained audit log of every tool call.",
      "Per-feature LLM cap: $30/30d default for support_agent.",
    ],
  },
];

/** Latest-released version id. */
export const CURRENT_VERSION = RELEASES[0]?.version ?? "unknown";

const STORAGE_KEY = "tra:last-seen-version";

/** True if the operator has not yet dismissed the latest release. */
export function hasUnseenRelease(): boolean {
  if (typeof window === "undefined") return false;
  try {
    const seen = localStorage.getItem(STORAGE_KEY);
    return seen !== CURRENT_VERSION;
  } catch {
    return false;
  }
}

/** Mark the latest release as dismissed. */
export function markReleaseSeen(): void {
  if (typeof window === "undefined") return;
  try {
    localStorage.setItem(STORAGE_KEY, CURRENT_VERSION);
  } catch {
    /* ignore */
  }
}

/** Reset — used by the cmdk "show what's new" command. */
export function resetReleaseSeen(): void {
  if (typeof window === "undefined") return;
  try {
    localStorage.removeItem(STORAGE_KEY);
  } catch {
    /* ignore */
  }
}
