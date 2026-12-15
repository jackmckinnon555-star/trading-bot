/**
 * Barrel export for the 11 reusable primitives.
 *
 * Pages and domain components import from here. NEVER deep-import the
 * individual files — keeping a single source point makes it easy to swap an
 * implementation (e.g. DataGrid → react-aria) without updating call sites.
 */
export { Panel } from "./Panel";
export type { PanelProps } from "./Panel";

export { StatBlock } from "./StatBlock";
export type { StatBlockProps, StatTone, StatSize } from "./StatBlock";

export { KpiBar } from "./KpiBar";
export type { KpiBarProps, KpiBarItem } from "./KpiBar";

export { Tabs } from "./Tabs";
export type { TabsProps, TabItem } from "./Tabs";

export { Pill } from "./Pill";
export type { PillProps, PillVariant } from "./Pill";

export { ProgressBar } from "./ProgressBar";
export type { ProgressBarProps } from "./ProgressBar";

export { Sparkline } from "./Sparkline";
export type { SparklineProps } from "./Sparkline";

export { MiniBars } from "./MiniBars";
export type { MiniBarsProps, MiniBarDatum } from "./MiniBars";

export { HeatCell } from "./HeatCell";
export type { HeatCellProps } from "./HeatCell";

export { Marquee } from "./Marquee";
export type { MarqueeProps, MarqueeItem } from "./Marquee";

export { KeystrokeHint } from "./KeystrokeHint";
export type { KeystrokeHintProps } from "./KeystrokeHint";

export { DataGrid } from "./DataGrid";
export type { DataGridProps } from "./DataGrid";

export { EmptyPlaceholder } from "./EmptyPlaceholder";
export type { EmptyPlaceholderProps } from "./EmptyPlaceholder";

export { SkeletonRows } from "./SkeletonRows";
export type { SkeletonRowsProps } from "./SkeletonRows";

export { Term } from "./Term";
