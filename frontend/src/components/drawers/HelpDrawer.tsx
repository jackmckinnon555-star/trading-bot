/**
 * HelpDrawer — fourth drawer in the AppFrame header.
 *
 * Five collapsible sections explaining the product without making the
 * operator dig through the docs:
 *   1. What is this?
 *   2. How modes work (DEMO / PAPER / LIVE)
 *   3. How to add real edge (per-strategy mini cards)
 *   4. Statistical tests (PSR / Wilcoxon / Ljung-Box / Jarque-Bera /
 *      Mann-Whitney / CAPM)
 *   5. Safety controls (KILL / PAUSE / DailyLossBreaker / the live lock)
 *
 * Sections are independently expand/collapse. State is local — closing
 * and reopening the drawer resets which sections are open.
 */
import { useState } from "react";
import { Drawer } from "./Drawer";
import { Pill } from "../primitives";
import { KILL_HELP_BODY } from "../../lib/killCopy";
import {
  STRATEGY_CATALOG,
  literatureSharpeText,
  LITERATURE_SHARPE_LABEL,
  LITERATURE_SHARPE_TOOLTIP,
} from "../../lib/strategy_catalog";

type SectionKey =
  | "what"
  | "modes"
  | "edge"
  | "stats"
  | "hotkeys"
  | "safety"
  | "troubleshooting"; // P.46.C.2 — Common Issues FAQ

export function HelpDrawer({
  open,
  onClose,
}: {
  open: boolean;
  onClose: () => void;
}) {
  const [expanded, setExpanded] = useState<Record<SectionKey, boolean>>({
    what: true, // default to "What is this?" open on first open
    modes: false,
    edge: false,
    stats: false,
    hotkeys: false,
    safety: false,
    troubleshooting: false,
  });

  const toggle = (k: SectionKey) =>
    setExpanded((e) => ({ ...e, [k]: !e[k] }));

  return (
    <Drawer open={open} onClose={onClose} title="Help · How this works" width={640}>
      <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
        <Section
          k="what"
          title="What is this?"
          expanded={expanded.what}
          onToggle={() => toggle("what")}
        >
          <Paragraph>
            TRA Trading is a self-running algorithmic day-trading bot with a
            single-page operator dashboard. It auto-engages DEMO within
            seconds of launch — real-time market data (built-in Alpaca
            feed), virtual fills, no API keys required. PAPER also works
            out of the box: it trades a built-in shared Alpaca paper
            account (add your own key in Settings to trade your own paper
            account). The live-trading lock plus a 30-day paper
            validation gate stand between paper and real money — LIVE
            always requires your own Alpaca keys.
          </Paragraph>
          <Paragraph>
            Thirteen strategies register in DEMO (twelve in PAPER/LIVE;
            LLM_EVENT needs an Anthropic key). In PAPER/DEMO every scored
            strategy starts UNLOCKED — it trades paper capital from the start —
            and is marked PROVEN once its realized record earns a positive edge,
            or LOCKED ($0, shadow-trading the baseline only) if it performs
            poorly (a locked strategy re-unlocks by re-proving an edge).
            MOMENTUM_DEMO is a visual-only heartbeat (DEMO); HELLO_WORLD is a
            smoke test. Each strategy carries its own citations, capacity,
            failure modes, and — where a cited paper actually reports one —
            the literature Sharpe for its general class, documented in the
            "Strategies" detail view. That figure is the paper's, not this
            bot's.
          </Paragraph>
          <Paragraph>
            <strong>For a deeper curriculum</strong> — day-trading basics,
            the four-tier learning architecture, statistical tests in plain
            English, compliance, an A-Z glossary, and a curated reading list
            of public research — open the{" "}
            <button
              type="button"
              onClick={() =>
                window.dispatchEvent(
                  new CustomEvent("tra:open-drawer", { detail: "learn" }),
                )
              }
              style={{
                background: "transparent",
                border: "none",
                color: "var(--cyan, #5ec8e5)",
                cursor: "pointer",
                fontFamily: "var(--font-mono)",
                fontSize: "inherit",
                padding: 0,
                textDecoration: "underline",
              }}
            >
              📚 Learn drawer
            </button>{" "}
            (or press <kbd>E</kbd>).
          </Paragraph>
        </Section>

        <Section
          k="modes"
          title="How modes work"
          expanded={expanded.modes}
          onToggle={() => toggle("modes")}
        >
          <ModeRow
            label="DEMO"
            tone="warn"
            body="Real-time market data (built-in Alpaca IEX feed) with virtual fills against the in-process DemoBroker. Auto-engaged on launch — no setup needed. Falls back to yfinance (delayed) then synthetic if the feed is unreachable. Safe to leave running — virtual capital only."
          />
          <ModeRow
            label="PAPER"
            tone="info"
            body="Real Alpaca paper account — works out of the box via the built-in shared paper key; add your own key in the PAPER credential slot to trade your own paper account (it takes precedence). The same orchestrator that will run live runs here, and this is where the paper record that gates LIVE is built: 30 days and 30 trades per strategy."
          />
          <ModeRow
            label="LIVE"
            tone="err"
            body="Real money. Requires your own LIVE Alpaca keys in the separate LIVE credential slot (the built-in key is paper-only and can never trade live). Seven checks guard it: LIVE trading enabled, live key saved + verified, armed for today, quiz passed within 30 days, no active kill flag, the broker reporting the account usable, and the engine's kill switch not engaged. Five of them must pass to CONNECT; ALL SEVEN are re-checked server-side on EVERY real-money order, so 'armed for today' has to be set each trading day. Day one every strategy is OFF in LIVE — you enable them one at a time, and LIVE is long-only. First week caps per-trade risk at 0.25%, widening to 0.50/0.75/1.00% over four weeks if no breaker fires. Work through Settings → Go LIVE."
          />
          <Paragraph>
            Switch modes via the pill at the top-left of the header. The
            backend soft-restarts the broker stack so the same UI works
            against whichever broker is wired.
          </Paragraph>
        </Section>

        <Section
          k="edge"
          title="How to add real edge"
          expanded={expanded.edge}
          onToggle={() => toggle("edge")}
        >
          <Paragraph>
            DEMO runs on real market data, but virtual fills + the demo
            universe make it illustrative, not a live P&L promise. The
            strategies below are the ones with published research behind the
            general angle — but no strategy in this project has yet produced
            an EDGE_DETECTED verdict on real bars (every recorded verdict is
            NO_EDGE or INSUFFICIENT_SAMPLE), so enabling one buys you 30 days
            of paper evidence, not a known edge.
          </Paragraph>
          <ul style={{ margin: 0, paddingLeft: 0, listStyle: "none" }}>
            {STRATEGY_CATALOG.filter(
              (s) => s.rank < 90 && s.id !== "MOMENTUM_DEMO",
            )
              .sort((a, b) => a.rank - b.rank)
              .map((s) => (
                <li key={s.id} style={miniCard}>
                  <div
                    style={{
                      display: "flex",
                      justifyContent: "space-between",
                      alignItems: "baseline",
                      gap: 6,
                    }}
                  >
                    <span
                      style={{
                        color: "var(--text-primary)",
                        fontWeight: 700,
                        fontSize: "var(--fs-sm)",
                      }}
                    >
                      {s.display}
                    </span>
                    {/* P.98 — literature figure for the strategy class,
                        labelled as such; hidden when unsourceable. */}
                    {literatureSharpeText(s) ? (
                      <span
                        className="num"
                        style={{
                          color: "var(--text-secondary)",
                          fontFamily: "var(--font-mono)",
                          fontSize: "var(--fs-xs)",
                          textAlign: "right",
                        }}
                        title={LITERATURE_SHARPE_TOOLTIP}
                      >
                        {LITERATURE_SHARPE_LABEL} {literatureSharpeText(s)}
                      </span>
                    ) : null}
                  </div>
                  <div
                    style={{
                      color: "var(--text-secondary)",
                      fontSize: "var(--fs-xs)",
                      lineHeight: 1.5,
                      marginTop: 3,
                    }}
                  >
                    {s.description}
                  </div>
                  <div
                    style={{
                      color: "var(--text-tertiary)",
                      fontSize: "10px",
                      marginTop: 3,
                      fontStyle: "italic",
                    }}
                  >
                    {s.citation}
                  </div>
                </li>
              ))}
          </ul>
          <Paragraph>
            Click "ⓘ details" in Strategy Lab to read the full mechanism, full
            citations with DOI/SSRN links, capacity, drawdown history, and
            counter-arguments before enabling.
          </Paragraph>
        </Section>

        <Section
          k="stats"
          title="Statistical tests — what each one means"
          expanded={expanded.stats}
          onToggle={() => toggle("stats")}
        >
          <StatRow
            name="Probabilistic Sharpe Ratio (PSR)"
            citation="Bailey-de-Prado 2014"
            answers="Is the headline Sharpe credible given fat tails?"
            verdict="≥ 0.95 = real edge. < 0.50 = headline likely lying."
          />
          <StatRow
            name="Bootstrap CI on Sharpe"
            citation="Politis-Romano 1994"
            answers="What's the non-parametric 95% range of true Sharpe?"
            verdict="Lower bound > 0 = robust. Lower bound < 0 = could be noise."
          />
          <StatRow
            name="Wilcoxon signed-rank"
            answers="Is median trade P&L > 0?"
            verdict="p < 0.05 = median is positive."
          />
          <StatRow
            name="Ljung-Box"
            answers="Are wins/losses clustered (autocorrelation)?"
            verdict="p < 0.05 = clustered. Either real momentum or overfitting."
          />
          <StatRow
            name="Jarque-Bera"
            answers="Are returns normal — or fat-tailed?"
            verdict="p < 0.05 = non-normal. Headline Sharpe overstates true edge."
          />
          <StatRow
            name="Mann-Whitney U by regime"
            answers="Does the strategy work in all regimes or only BULL?"
            verdict="Reject if any regime has p < 0.05 unfavorable."
          />
          <StatRow
            name="CAPM α regression with Newey-West HAC"
            answers="Is the edge just market beta?"
            verdict="α statistically > 0 with autocorrelation-robust SEs."
          />
          <Paragraph>
            We deliberately do NOT use naive Pearson on raw P&L (no
            benchmark) or plain OLS (biased SEs on serial / non-normal data).
            Trade returns are fat-tailed and sometimes serially correlated;
            the tests above respect both.
          </Paragraph>
        </Section>

        <Section
          k="hotkeys"
          title="Keyboard shortcuts"
          expanded={expanded.hotkeys}
          onToggle={() => toggle("hotkeys")}
        >
          {/* P.41.N — every nav/control shortcut is Ctrl+Shift+letter
              (P.41.M migration); these display strings were the last
              place still showing the old bare letters. */}
          <HotkeyRow keys="?" label="Show / hide hotkey reference" />
          <HotkeyRow keys="Ctrl + K" label="Open command palette" />
          <HotkeyRow keys="Ctrl + Shift + S" label="Settings drawer" />
          <HotkeyRow keys="Ctrl + Shift + L" label="Strategy Lab drawer" />
          <HotkeyRow keys="Ctrl + Shift + A" label="Audit log drawer" />
          <HotkeyRow keys="Ctrl + Shift + H" label="Help drawer (this one)" />
          <HotkeyRow keys="Ctrl + Shift + E" label="Learn drawer (curriculum + glossary)" />
          <HotkeyRow keys="Ctrl + Shift + T" label="Time Machine drawer" />
          <HotkeyRow keys="Ctrl + Shift + K" label="Kill switch — close all + cancel all" />
          <HotkeyRow keys="Ctrl + Shift + P" label="Pause new entries" />
          <HotkeyRow keys="Ctrl + Shift + R" label="Resume engine" />
          <HotkeyRow keys="/" label="Focus the symbol search input" />
          <HotkeyRow keys="F" label="Focus the active filter input" />
          <HotkeyRow keys="Ctrl + E" label="Export menu" />
          <HotkeyRow keys="Esc" label="Close any open drawer / modal / palette" />
          <Paragraph>
            Hotkeys are suppressed while typing in inputs. Open the
            command palette (Ctrl + K) for the full action list including
            mode switches, tour replay, and per-strategy operations.
          </Paragraph>
        </Section>

        <Section
          k="safety"
          title="Safety controls"
          expanded={expanded.safety}
          onToggle={() => toggle("safety")}
        >
          <SafetyRow
            label="KILL"
            body={KILL_HELP_BODY}
          />
          <SafetyRow
            label="PAUSE"
            body="Stops opening new positions. Existing positions and exits continue to run. Hotkey Ctrl+Shift+P."
          />
          <SafetyRow
            label="DailyLossBreaker"
            /* P.95 P1e — this used to end "can't be overridden". The KILL
               tiers write a kill flag, and that flag IS operator-clearable
               via POST /api/live-trading/clear-kill-flag — the "Clear flag"
               button this drawer points at under Common Issues. Overstating
               the control taught the operator not to look for the button. */
            body="Five tiers: -2% warn → -3% pause → -5% flatten → -7% disable 24h → -10% disable 7 days. Trips automatically — no confirmation, no way to talk it out of firing. The 24h / 7-day tiers write a kill flag that blocks real-money orders until it expires; clearing it early is a deliberate operator action (Settings → Go LIVE → “Clear flag”, behind a destructive confirm) and is written to the audit log. Review what caused the loss before you clear it."
          />
          <SafetyRow
            label="Live-trading lock"
            /* P.103 (G4) — seven gates since P.100 added the engine kill
               switch (order-time only, like 'armed for today'). */
            body="Live trading requires (1) LIVE trading enabled — the in-app typed-confirm toggle or LIVE_TRADING_ENABLED=1, (2) a LIVE Alpaca key saved in the LIVE credential slot and verified against the real-money host, (3) armed for today ('Arm for today' in the Go LIVE panel; expires at the next date), (4) the live-trading quiz passed within 30 days, (5) no active kill flag, (6) the broker reporting the live account usable, (7) the engine's kill switch not engaged. Five of them (all but 'armed for today' and the engine kill switch) must pass to CONNECT; ALL SEVEN are re-checked server-side on every real-money order, and any evaluation error fails CLOSED."
          />
          <SafetyRow
            label="Hash-chained audit log"
            body="Every fill, breaker fire, kill, mode switch is recorded with a SHA-256 hash chain. Tamper-evident. Verify in the Audit drawer."
          />
          <SafetyRow
            label="PromotionGate"
            /* P.95 P1e — this used to say a strategy is "ineligible" for
               live capital. It is not a disqualification: a failing gate is
               OVERRIDABLE with `override=true` plus the exact strategy id
               typed by hand, which writes a CRITICAL LIVE_PROMOTION_OVERRIDE
               audit row (live_enable.guarded_enable). Framing matched to
               README.md + the Go LIVE readiness panel. */
            body="A paper-consistency gate, not an edge test: it passes once a strategy has 30+ days AND 30+ paper trades AND a realized Sharpe ≥ 50% of its backtest Sharpe. Until then, arming it for live capital requires an explicit override — you type the strategy id exactly to confirm, and the arming is recorded as a CRITICAL LIVE_PROMOTION_OVERRIDE audit row listing every criterion it failed. The gate is a speed bump you can choose to cross, not a lock."
          />
        </Section>

        {/* P.46.C.2 — Common Issues troubleshooting FAQ */}
        <Section
          k="troubleshooting"
          title="Common Issues + Troubleshooting"
          expanded={expanded.troubleshooting}
          onToggle={() => toggle("troubleshooting")}
        >
          <Paragraph>
            <strong>"Trades look like they happened after hours."</strong>{" "}
            Every timestamp in this app is shown in <strong>your
            computer's local time</strong>, so US market hours
            (9:30am–4:00pm ET) land wherever your timezone puts them —
            7:30am–2:00pm for Mountain time, for example. New trades are
            only entered during market hours. Anything genuinely stamped
            outside them carries a small amber <strong>AH</strong> marker
            in the trade tables; hover it for the reason — usually a{" "}
            <em>"max hold time"</em> exit settling its bookkeeping on the
            next engine tick a few minutes after the close, or a
            broker-record sync. Neither is a stray after-hours trade.
          </Paragraph>
          <Paragraph>
            <strong>"The bot isn't trading in DEMO."</strong> Open the
            Strategy Lab (<code>Ctrl+Shift+L</code>) and confirm at least one
            strategy is enabled. Check the DemoLiveStatus strip — if it
            shows <em>data degraded</em> or <em>simulated prices</em>, the
            market-data feed is briefly unreachable; wait 5 minutes for the
            grace period to recover (it falls back from Alpaca → yfinance →
            synthetic). If it still won't trade, the breaker may be paused —
            check the "BREAKER" banner above the dashboard.
          </Paragraph>
          <Paragraph>
            <strong>"The Live-trading lock won't unlock."</strong> Open
            Settings (<code>Ctrl+Shift+S</code>) → Live-trading lock panel.
            Every gate lists its exact failure reason. The most
            common gate to fail after a breaker fire is{" "}
            <code>kill_flag</code> — click the new "Clear flag" button to
            remove the persistent kill flag. In DEMO mode the breaker never
            writes this flag (P.45.AA); if you see one in DEMO, it's a
            leftover from a previous boot and will be auto-cleared on next
            launch.
          </Paragraph>
          <Paragraph>
            <strong>"yfinance keeps degrading."</strong> Free-tier Yahoo is
            ~15-minute delayed and rate-limited; intermittent degradation is
            expected, not a bug. The grace-period state machine
            (<em>live → degraded → simulated</em>) prevents flapping; a
            transient failure just keeps the previous bar visible until the
            next refresh succeeds. Hard-failure (5+ consecutive minutes)
            drops to <em>simulated</em>; the SystemStatusBadge goes amber.
          </Paragraph>
          <Paragraph>
            <strong>"How do I switch from PAPER to LIVE?"</strong> Open{" "}
            <strong>Settings → Go LIVE</strong> (or Ctrl-K → "Live
            readiness"). It lists every gate, why each is failing, and
            the one action that satisfies it — enable LIVE trading (typed
            confirm), save + verify your own LIVE Alpaca key in the LIVE
            credential slot (the built-in shared key is paper-only and can
            never trade live), arm for today, take the quiz, clear any kill
            flag. Then switch the Mode pill to LIVE. Connecting is not
            trading: day one every strategy is OFF in LIVE and you enable
            them one at a time. The bot refuses if any gate fails — by
            design.
          </Paragraph>
          <Paragraph>
            <strong>"What does the SYSTEM badge in the header mean?"</strong>{" "}
            Green = everything OK. Amber = degraded but still trading
            (breaker WARN/PAUSE, errors_1h &gt; 5, data_source simulated,
            clock skew &gt; 5min, DB &gt; 1GB, or engine paused). Red =
            action required (kill switch engaged, internet offline, clock
            skew &gt; 30min, breaker FLATTEN/KILL_24H/KILL_7D). Click for
            the per-indicator breakdown.
          </Paragraph>
          <Paragraph>
            <strong>Hidden tip: forensics via Audit diff.</strong> Open the
            Audit drawer (<code>Ctrl+Shift+A</code>). <em>Shift-click</em>
            any two rows to see the <code>engine_state</code> diff between
            those moments. The most powerful debugging tool in the bot —
            use it to track when a setting changed, why a strategy paused,
            or what the orchestrator was doing at the moment of a fill.
          </Paragraph>
        </Section>
      </div>
    </Drawer>
  );
}

function Section({
  title,
  expanded,
  onToggle,
  children,
}: {
  k: SectionKey;
  title: string;
  expanded: boolean;
  onToggle: () => void;
  children: React.ReactNode;
}) {
  return (
    <section
      style={{
        border: "1px solid var(--border-subtle)",
        borderRadius: "var(--r-sm)",
        background: "var(--bg-panel-elevated, var(--bg-panel))",
      }}
    >
      <button
        type="button"
        onClick={onToggle}
        aria-expanded={expanded}
        style={{
          width: "100%",
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
          background: "transparent",
          border: "none",
          padding: "var(--sp-2) var(--sp-3)",
          color: "var(--text-primary)",
          fontFamily: "var(--font-mono)",
          fontSize: "11px",
          letterSpacing: "0.10em",
          textTransform: "uppercase",
          fontWeight: 700,
          cursor: "pointer",
          textAlign: "left",
        }}
      >
        <span>{title}</span>
        <span style={{ color: "var(--text-tertiary)" }}>
          {expanded ? "−" : "+"}
        </span>
      </button>
      {expanded ? (
        <div
          style={{
            padding: "0 var(--sp-3) var(--sp-3) var(--sp-3)",
            display: "flex",
            flexDirection: "column",
            gap: 8,
          }}
        >
          {children}
        </div>
      ) : null}
    </section>
  );
}

function Paragraph({ children }: { children: React.ReactNode }) {
  return (
    <p
      style={{
        margin: 0,
        color: "var(--text-secondary)",
        fontSize: "var(--fs-sm)",
        lineHeight: 1.55,
      }}
    >
      {children}
    </p>
  );
}

function ModeRow({
  label,
  tone,
  body,
}: {
  label: string;
  tone: "info" | "warn" | "err";
  body: string;
}) {
  return (
    <div style={{ display: "flex", gap: 10, alignItems: "flex-start" }}>
      <Pill variant={tone}>{label}</Pill>
      <span
        style={{
          color: "var(--text-secondary)",
          fontSize: "var(--fs-sm)",
          lineHeight: 1.5,
          flex: 1,
        }}
      >
        {body}
      </span>
    </div>
  );
}

function StatRow({
  name,
  citation,
  answers,
  verdict,
}: {
  name: string;
  citation?: string;
  answers: string;
  verdict: string;
}) {
  return (
    <div
      style={{
        borderLeft: "2px solid var(--border-default)",
        paddingLeft: 10,
        display: "flex",
        flexDirection: "column",
        gap: 2,
      }}
    >
      <div
        style={{
          color: "var(--text-primary)",
          fontWeight: 600,
          fontSize: "var(--fs-sm)",
        }}
      >
        {name}{" "}
        {citation ? (
          <span
            style={{
              color: "var(--text-tertiary)",
              fontSize: "10px",
              fontStyle: "italic",
              fontWeight: 400,
            }}
          >
            ({citation})
          </span>
        ) : null}
      </div>
      <div style={{ color: "var(--text-secondary)", fontSize: "var(--fs-xs)" }}>
        {answers}
      </div>
      <div
        style={{
          color: "var(--text-tertiary)",
          fontSize: "10px",
          fontStyle: "italic",
        }}
      >
        {verdict}
      </div>
    </div>
  );
}

function SafetyRow({ label, body }: { label: string; body: string }) {
  return (
    <div
      style={{
        display: "grid",
        gridTemplateColumns: "150px 1fr",
        gap: 10,
        alignItems: "baseline",
      }}
    >
      <span
        style={{
          color: "var(--text-primary)",
          fontFamily: "var(--font-mono)",
          fontSize: "var(--fs-xs)",
          letterSpacing: "0.06em",
          textTransform: "uppercase",
          fontWeight: 700,
        }}
      >
        {label}
      </span>
      <span
        style={{
          color: "var(--text-secondary)",
          fontSize: "var(--fs-xs)",
          lineHeight: 1.5,
        }}
      >
        {body}
      </span>
    </div>
  );
}

/**
 * P.36 — HotkeyRow: keystroke + label, used in the Help drawer's
 * keyboard-shortcuts section.
 */
function HotkeyRow({ keys, label }: { keys: string; label: string }) {
  return (
    <div
      style={{
        display: "grid",
        gridTemplateColumns: "120px 1fr",
        gap: 10,
        alignItems: "baseline",
      }}
    >
      <kbd
        style={{
          display: "inline-block",
          color: "var(--cyan)",
          fontFamily: "var(--font-mono)",
          fontSize: "var(--fs-xs)",
          fontWeight: 700,
          padding: "2px 8px",
          background: "rgba(74,214,255,0.10)",
          border: "1px solid var(--cyan)",
          borderRadius: "var(--r-sm)",
          textAlign: "center",
        }}
      >
        {keys}
      </kbd>
      <span
        style={{
          color: "var(--text-secondary)",
          fontSize: "var(--fs-xs)",
          lineHeight: 1.5,
        }}
      >
        {label}
      </span>
    </div>
  );
}

const miniCard: React.CSSProperties = {
  border: "1px solid var(--border-subtle)",
  padding: "8px 10px",
  borderRadius: "var(--r-sm)",
  marginBottom: 6,
};
