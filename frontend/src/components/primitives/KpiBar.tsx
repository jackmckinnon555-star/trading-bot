/**
 * KpiBar — horizontal row of StatBlocks separated by thin dividers.
 *
 * Used on AnalyticsPage (top strip with 8-10 KPIs) and PaperTradingPage
 * (the smaller WIN/LOSS/PF/SLIPPAGE row).
 */
import type { ReactNode } from "react";
import { StatBlock, type StatBlockProps } from "./StatBlock";

export interface KpiBarItem extends Omit<StatBlockProps, "size" | "align"> {
  key: string;
}

export interface KpiBarProps {
  items: KpiBarItem[];
  size?: StatBlockProps["size"];
  className?: string;
}

export function KpiBar({ items, size = "md", className }: KpiBarProps) {
  const cls = ["kpi-bar", className].filter(Boolean).join(" ");
  return (
    <div
      className={cls}
      role="list"
      style={{
        display: "grid",
        gridAutoFlow: "column",
        gridAutoColumns: "minmax(110px, 1fr)",
        gap: 0,
        background: "var(--bg-panel)",
        border: "1px solid var(--border-subtle)",
        borderRadius: "var(--r-md)",
      }}
    >
      {items.map((it, idx) => (
        <KpiCell key={it.key} item={it} size={size} divided={idx > 0} />
      ))}
    </div>
  );
}

function KpiCell({
  item,
  size,
  divided,
}: {
  item: KpiBarItem;
  size: StatBlockProps["size"];
  divided: boolean;
}): ReactNode {
  return (
    <div
      role="listitem"
      style={{
        padding: "var(--sp-3) var(--sp-4)",
        borderLeft: divided ? "1px solid var(--border-subtle)" : "none",
      }}
    >
      <StatBlock {...item} size={size} />
    </div>
  );
}
