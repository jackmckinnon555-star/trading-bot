/**
 * StrategyDetail — full-page (drawer) breakdown of any strategy.
 *
 * Operator question this answers: "Should I bet money on this?"
 * Sections (collapsible-friendly): mechanism, why-retail-can-capture,
 * where-it-fails, capacity, cost-structure, risk-profile, historical
 * drawdowns, counter-arguments, operational notes, references with
 * hyperlinked DOI/SSRN. Trigger from StrategyLabDrawer rows + the
 * StrategySummaryRow recommended card.
 *
 * Uses the existing `Drawer` for visual consistency. Width 720 to fit
 * the citation tables comfortably.
 */
import { Drawer } from "../drawers/Drawer";
import { Pill } from "../primitives";
import {
  lookupStrategy,
  literatureSharpeText,
  LITERATURE_SHARPE_TOOLTIP,
  type StrategyCitation,
  type StrategyReference,
} from "../../lib/strategy_catalog";

export interface StrategyDetailProps {
  open: boolean;
  onClose: () => void;
  strategyId: string | null;
}

export function StrategyDetail({ open, onClose, strategyId }: StrategyDetailProps) {
  const strat = strategyId ? lookupStrategy(strategyId) : undefined;
  const title = strat ? strat.display : strategyId ?? "Strategy details";

  return (
    <Drawer open={open} onClose={onClose} title={title} width={720}>
      {strat ? (
        <StrategyDetailBody strat={strat} />
      ) : strategyId ? (
        <UndocumentedStrategyNote strategyId={strategyId} />
      ) : (
        <div style={{ color: "var(--text-tertiary)", fontSize: "var(--fs-xs)" }}>
          No strategy selected.
        </div>
      )}
    </Drawer>
  );
}

/**
 * P.60 readiness — honest fallback for a strategy that has no research-citation
 * entry yet (the newer daily diversifiers run in DEMO/PAPER for observation and
 * have NOT cleared the backtest-edge + 30-paper-day gate, so we deliberately do
 * not publish fabricated Sharpe/return claims for them). Replaces the misleading
 * "No strategy selected" that appeared when one of these was clicked.
 */
function UndocumentedStrategyNote({ strategyId }: { strategyId: string }) {
  return (
    <div
      style={{ display: "flex", flexDirection: "column", gap: "var(--sp-3)" }}
      data-testid="strategy-detail-undocumented"
    >
      <div style={{ display: "flex", alignItems: "center", gap: "var(--sp-2)" }}>
        <Pill variant="neutral">{strategyId}</Pill>
        <Pill variant="warn">Under observation</Pill>
      </div>
      <p
        style={{
          color: "var(--text-secondary)",
          fontSize: "var(--fs-sm)",
          lineHeight: 1.5,
          maxWidth: "60ch",
        }}
      >
        {"This strategy is running in DEMO/PAPER for observation. It has not " +
          "yet cleared the backtest-edge + 30-paper-day realized-track-record " +
          "gate required before live promotion, so a full research citation is " +
          "not published here yet — by design, we don't show performance " +
          "claims a strategy hasn't earned."}
      </p>
      <p
        style={{
          color: "var(--text-tertiary)",
          fontSize: "var(--fs-xs)",
          lineHeight: 1.5,
          maxWidth: "60ch",
        }}
      >
        Watch its live decisions in the BOT THINKING strip and the LIVE DECISIONS
        feed, and its realized record in the trade log.
      </p>
    </div>
  );
}

function StrategyDetailBody({ strat }: { strat: StrategyCitation }) {
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "var(--sp-4)" }}>
      <Header strat={strat} />

      {strat.keyEvidence ? (
        <Callout
          label="KEY EVIDENCE"
          tone="info"
          body={strat.keyEvidence}
        />
      ) : null}

      {strat.mechanism ? (
        <Section title="Mechanism" body={strat.mechanism} />
      ) : null}

      {strat.mechanismDetail ? (
        <Section title="How it actually works" body={strat.mechanismDetail} />
      ) : null}

      {strat.whyRetailCanCapture ? (
        <Section
          title="Why retail can capture this"
          body={strat.whyRetailCanCapture}
        />
      ) : null}

      {strat.whereItFails ? (
        <Section title="Where it fails" body={strat.whereItFails} />
      ) : null}

      {strat.capacity ? (
        <Section title="Capacity" body={strat.capacity} />
      ) : null}

      {strat.dataRequirements && strat.dataRequirements.length > 0 ? (
        <BulletSection title="Data requirements" items={strat.dataRequirements} />
      ) : null}

      {strat.costStructure ? (
        <Section title="Cost structure" body={strat.costStructure} />
      ) : null}

      {strat.riskProfile ? (
        <Section title="Risk profile" body={strat.riskProfile} />
      ) : null}

      {strat.historicalDrawdowns && strat.historicalDrawdowns.length > 0 ? (
        <BulletSection
          title="Historical drawdowns"
          items={strat.historicalDrawdowns}
        />
      ) : null}

      {strat.counterArguments ? (
        <Section
          title="Counter-arguments + decay risk"
          body={strat.counterArguments}
          tone="warn"
        />
      ) : null}

      {strat.operationalNotes && strat.operationalNotes.length > 0 ? (
        <BulletSection
          title="Operational notes"
          items={strat.operationalNotes}
        />
      ) : null}

      {strat.references && strat.references.length > 0 ? (
        <ReferencesSection references={strat.references} />
      ) : null}

      <Disclaimer />
    </div>
  );
}

function Header({ strat }: { strat: StrategyCitation }) {
  // P.98 — the "EXPECTED ANNUAL ON $50k" stat that sat next to this was a
  // fabricated projection; its catalog fields are deleted. What remains is
  // a literature figure for the strategy CLASS, rendered only when this
  // entry can source it to one of its own references.
  const sharpeText = literatureSharpeText(strat);

  const reqVariant: "info" | "warn" | "ok" =
    strat.requirement === "READY"
      ? "ok"
      : strat.requirement === "OPTIONS" || strat.requirement === "ANTHROPIC"
      ? "warn"
      : "info";
  const reqLabel = ((): string => {
    switch (strat.requirement) {
      case "READY":
        return "READY";
      case "ALPACA":
        return "NEEDS ALPACA";
      case "ANTHROPIC":
        return "NEEDS ANTHROPIC";
      case "OPTIONS":
        return "NEEDS OPTIONS APPROVAL";
    }
  })();

  const crowdingVariant: "ok" | "warn" | "err" =
    strat.crowding === "LOW" ? "ok" : strat.crowding === "MEDIUM" ? "warn" : "err";

  return (
    <div
      style={{
        borderBottom: "1px solid var(--border-subtle)",
        paddingBottom: "var(--sp-3)",
        display: "flex",
        flexDirection: "column",
        gap: 8,
      }}
    >
      <div style={{ display: "flex", flexWrap: "wrap", gap: 6, alignItems: "center" }}>
        <Pill variant={reqVariant}>{reqLabel}</Pill>
        <Pill variant={crowdingVariant}>{strat.crowding} CROWDING</Pill>
        <span
          style={{
            fontFamily: "var(--font-mono)",
            fontSize: "10px",
            color: "var(--text-tertiary)",
            letterSpacing: "0.06em",
            textTransform: "uppercase",
          }}
        >
          ID: {strat.id}
        </span>
      </div>
      <div style={{ color: "var(--text-secondary)", fontSize: "var(--fs-sm)" }}>
        {strat.description}
      </div>
      {sharpeText ? (
        <div
          style={{
            display: "grid",
            gridTemplateColumns: "1fr",
            gap: "var(--sp-3)",
            marginTop: 4,
          }}
        >
          <Stat
            label="LITERATURE SHARPE — NOT THIS BOT'S RESULT"
            value={sharpeText}
            title={LITERATURE_SHARPE_TOOLTIP}
          />
        </div>
      ) : null}
    </div>
  );
}

function Stat({
  label,
  value,
  title,
}: {
  label: string;
  value: string;
  title?: string;
}) {
  return (
    <div
      style={{ display: "flex", flexDirection: "column", gap: 2 }}
      title={title}
    >
      <span
        style={{
          color: "var(--text-tertiary)",
          fontSize: "10px",
          letterSpacing: "0.08em",
          textTransform: "uppercase",
          fontFamily: "var(--font-mono)",
        }}
      >
        {label}
      </span>
      <span
        style={{
          color: "var(--text-primary)",
          fontFamily: "var(--font-mono)",
          fontSize: "var(--fs-md)",
          fontWeight: 600,
        }}
      >
        {value}
      </span>
    </div>
  );
}

function Section({
  title,
  body,
  tone,
}: {
  title: string;
  body: string;
  tone?: "warn";
}) {
  return (
    <section style={{ display: "flex", flexDirection: "column", gap: 6 }}>
      <SectionHeader title={title} tone={tone} />
      <p
        style={{
          color: "var(--text-secondary)",
          fontSize: "var(--fs-sm)",
          lineHeight: 1.55,
          margin: 0,
        }}
      >
        {body}
      </p>
    </section>
  );
}

function BulletSection({ title, items }: { title: string; items: string[] }) {
  return (
    <section style={{ display: "flex", flexDirection: "column", gap: 6 }}>
      <SectionHeader title={title} />
      <ul
        style={{
          margin: 0,
          paddingLeft: 18,
          color: "var(--text-secondary)",
          fontSize: "var(--fs-sm)",
          lineHeight: 1.55,
        }}
      >
        {items.map((item, i) => (
          <li key={i} style={{ marginBottom: 4 }}>
            {item}
          </li>
        ))}
      </ul>
    </section>
  );
}

function SectionHeader({ title, tone }: { title: string; tone?: "warn" }) {
  return (
    <h3
      style={{
        margin: 0,
        fontFamily: "var(--font-mono)",
        fontSize: "11px",
        letterSpacing: "0.10em",
        textTransform: "uppercase",
        color: tone === "warn" ? "var(--amber)" : "var(--text-primary)",
        fontWeight: 700,
      }}
    >
      {title}
    </h3>
  );
}

function Callout({
  label,
  body,
  tone,
}: {
  label: string;
  body: string;
  tone: "info" | "warn";
}) {
  const accent =
    tone === "warn" ? "var(--amber)" : "var(--accent, #3b82f6)";
  return (
    <div
      style={{
        borderLeft: `3px solid ${accent}`,
        padding: "8px 12px",
        background: "rgba(59,130,246,0.06)",
        display: "flex",
        flexDirection: "column",
        gap: 4,
      }}
    >
      <span
        style={{
          fontFamily: "var(--font-mono)",
          fontSize: "10px",
          letterSpacing: "0.08em",
          color: accent,
          textTransform: "uppercase",
          fontWeight: 700,
        }}
      >
        {label}
      </span>
      <span style={{ color: "var(--text-secondary)", fontSize: "var(--fs-sm)" }}>
        {body}
      </span>
    </div>
  );
}

function ReferencesSection({ references }: { references: StrategyReference[] }) {
  return (
    <section style={{ display: "flex", flexDirection: "column", gap: 8 }}>
      <SectionHeader title="References" />
      <ol
        style={{
          margin: 0,
          paddingLeft: 18,
          color: "var(--text-secondary)",
          fontSize: "var(--fs-xs)",
          lineHeight: 1.55,
          display: "flex",
          flexDirection: "column",
          gap: 8,
        }}
      >
        {references.map((r, i) => (
          <li key={i}>
            <ReferenceItem reference={r} />
          </li>
        ))}
      </ol>
    </section>
  );
}

function ReferenceItem({ reference }: { reference: StrategyReference }) {
  const meta: string[] = [];
  if (reference.journal) meta.push(reference.journal);
  if (reference.volume) {
    meta.push(
      reference.issue
        ? `${reference.volume}(${reference.issue})`
        : `vol. ${reference.volume}`,
    );
  }
  if (reference.pages) meta.push(reference.pages);
  const metaText = meta.join(", ");

  const linkHref =
    reference.url ??
    (reference.doi ? `https://doi.org/${reference.doi}` : undefined) ??
    (reference.ssrn ? `https://ssrn.com/abstract=${reference.ssrn}` : undefined);
  const linkLabel = reference.doi
    ? `DOI: ${reference.doi}`
    : reference.ssrn
    ? `SSRN: ${reference.ssrn}`
    : reference.url;

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 2 }}>
      <span style={{ color: "var(--text-primary)", fontWeight: 600 }}>
        {reference.authors} ({reference.year}). {reference.title}
        {metaText ? "." : ""}
      </span>
      {metaText ? (
        <span style={{ color: "var(--text-tertiary)" }}>{metaText}.</span>
      ) : null}
      {linkHref && linkLabel ? (
        <a
          href={linkHref}
          target="_blank"
          rel="noopener noreferrer"
          style={{
            color: "var(--accent, #60a5fa)",
            fontFamily: "var(--font-mono)",
            textDecoration: "none",
            wordBreak: "break-all",
          }}
        >
          {linkLabel}
        </a>
      ) : null}
      {reference.keyFinding ? (
        <span
          style={{
            color: "var(--text-secondary)",
            fontFamily: "var(--font-sans)",
            fontStyle: "italic",
            marginTop: 2,
          }}
        >
          {reference.keyFinding}
        </span>
      ) : null}
    </div>
  );
}

function Disclaimer() {
  return (
    <div
      style={{
        borderTop: "1px solid var(--border-subtle)",
        paddingTop: "var(--sp-3)",
        color: "var(--text-tertiary)",
        fontSize: "10px",
        lineHeight: 1.5,
        fontFamily: "var(--font-sans)",
        fontStyle: "italic",
      }}
    >
      Past performance is not indicative of future results. Any Sharpe shown
      above is a figure from the cited literature for the general strategy
      class on its published horizon — it is not a measurement of this
      implementation and not a forecast for it. No strategy in this project
      has produced an EDGE_DETECTED verdict on real bars; every recorded
      verdict is NO_EDGE or INSUFFICIENT_SAMPLE (docs/RESEARCH_LOG.md).
      Strategies must clear the PromotionGate (≥ 30 days paper, ≥ 50% of
      backtest Sharpe realized) before live capital is deployed — that is a
      paper-consistency check, not proof of edge.
    </div>
  );
}
