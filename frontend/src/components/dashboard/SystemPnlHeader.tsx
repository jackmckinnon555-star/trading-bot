/**
 * SystemPnlHeader (P.98 H, P.99) — the top-right P&L for THIS system (the
 * default).
 *
 * The big number is this app's own P&L since the account's P/L baseline
 * anchor, captioned with what it counts from ("This system · since Sep 3",
 * or "all time"). Under it: one bar per trading day (days before the
 * baseline drawn faint) and today's result. There is no whole-account line
 * here; that view is one setting away (Settings → Header P/L → Whole
 * account) and is unchanged. The validation-book line stays, labelled
 * VIRTUAL, exactly as in that view.
 *
 * Dates follow this PC's clock (P.87); every figure's tooltip says what it
 * counts and what it leaves out, and an unknown figure reads "—", not $0.
 */
import { useHeadlinePnl } from "../../lib/hooks/useHeadlinePnl";
import {
  describeSystemToday,
  describeSystemTotal,
  systemSinceCaption,
  useSystemPnl,
  type SystemPnl,
} from "../../lib/hooks/useSystemPnl";
import { fmtMoney, signClass } from "../../lib/format";
import { MiniBars } from "../primitives";

function caption(s: SystemPnl): string {
  if (s.unsupported) return "This system · restart to update";
  if (s.loading) return "This system · loading…";
  const base = `This system · ${systemSinceCaption(s)}`;
  if (!s.error) return base;
  return `${base} · last known${s.lastReadLabel ? ` ${s.lastReadLabel}` : ""}`;
}

function todayTitle(s: SystemPnl): string {
  const parts = [describeSystemToday(s)];
  const hasTodayBar = s.bars.some((b) => b.highlight);
  if (hasTodayBar && s.todaySource === "live" && !s.todayBarLive) {
    parts.push(
      "The market is closed, so today's bar above shows closed trades only, like the other days.",
    );
  }
  if (s.bars.length > 1) {
    parts.push(
      "Each bar above is one trading day; hover a bar for its date and amount.",
    );
  }
  if (s.bars.some((b) => b.muted)) {
    parts.push(
      "Faint bars are days before your P/L baseline; they aren't in the total.",
    );
  }
  return parts.join(" ");
}

export function SystemPnlHeader() {
  const s = useSystemPnl();
  const { accountLive, hasBaseline, baselineToday, baselineTotal, baselineSinceLabel } =
    useHeadlinePnl();
  const lineStyle = {
    fontSize: "var(--fs-xs)",
    color: "var(--text-tertiary)",
    letterSpacing: "0.08em",
    textTransform: "uppercase",
  } as const;
  const dimTotal = s.total === null || s.partial || s.stale || s.error;
  const totalTitle = describeSystemTotal(s);

  return (
    <div
      data-testid="pnl-header-system"
      style={{
        display: "flex",
        flexDirection: "column",
        alignItems: "flex-end",
        gap: 0,
      }}
    >
      <span
        className={`num ${s.total === null ? "" : signClass(s.total)}`}
        title={totalTitle}
        style={{
          fontFamily: "var(--font-mono)",
          fontSize: "var(--fs-2xl)",
          fontWeight: 700,
          letterSpacing: "-0.01em",
          lineHeight: 1.05,
          opacity: dimTotal ? 0.5 : 1,
        }}
      >
        {s.total === null ? "—" : fmtMoney(s.total)}
      </span>
      <span
        data-testid="pnl-header-system-caption"
        title={totalTitle}
        style={
          s.error || s.unsupported
            ? { ...lineStyle, color: "var(--amber)" }
            : lineStyle
        }
      >
        {caption(s)}
      </span>
      {/* P.106 — the day bars and today's figure share one line. They were
          stacked, which made this block 92px tall and pushed the whole
          header onto a second row. */}
      <span
        style={{
          display: "inline-flex",
          alignItems: "center",
          gap: "var(--sp-2)",
        }}
      >
        {s.bars.length > 1 ? (
          <MiniBars
            data={s.bars}
            width={84}
            height={16}
            ariaLabel={`This system's P&L by trading day: ${s.barsSummary}`}
          />
        ) : null}
        <span title={todayTitle(s)} style={lineStyle}>
          Today ·{" "}
          <span
            className={s.today === null ? "" : signClass(s.today)}
            style={{ opacity: s.todaySource === "live" ? 1 : 0.6 }}
          >
            {s.today === null ? "—" : fmtMoney(s.today)}
          </span>
          {s.stale ? (
            <span style={{ color: "var(--amber)" }}> · reconnecting…</span>
          ) : null}
        </span>
      </span>
      {accountLive && hasBaseline ? (
        <span
          title={`Validation book (VIRTUAL — $0 real risk): realized P&L from the shadow-book strategies closed today. Lifetime${
            baselineSinceLabel ? ` since ${baselineSinceLabel} (the real-price cutover — earlier synthetic-price rows are excluded)` : ""
          }: ${fmtMoney(
            baselineTotal,
          )}. Every strategy shadow-trades this book — it's the record the conviction gate uses to mark a strategy PROVEN or LOCKED — separate from your paper account.`}
          style={lineStyle}
        >
          {/* P.106 — "(virtual · since …)" was repeated inline AND in the
              tooltip above, and it alone made this block 359px wide. The
              VIRTUAL label stays (it must — this is not real money); the
              duplicated detail is now only in the tooltip. */}
          Virtual ·{" "}
          <span className={signClass(baselineToday)}>
            {fmtMoney(baselineToday)} today
          </span>
        </span>
      ) : null}
    </div>
  );
}
