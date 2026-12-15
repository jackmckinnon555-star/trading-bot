/**
 * TradeChart — Lightweight-Charts price line for one symbol with optional
 * BUY/SELL markers overlaid at the operator's trade timestamps.
 *
 * Used inline (small per-symbol cards on the dashboard) and inside the
 * TradeChartModal (full-size view when the operator clicks a trade row).
 *
 * Markers API: TradingView's `series.setMarkers([{time, position, color,
 * shape, text}])`. The chart auto-fits time scale on every data update.
 */
import {
  ColorType,
  LineStyle,
  createChart,
  type IChartApi,
  type ISeriesApi,
  type SeriesMarker,
  type Time,
} from "lightweight-charts";
import { useEffect, useRef } from "react";
import { chartTheme } from "./chartTheme";
import { dedupeByTime, sortByTime } from "./chartData";

export interface TradeChartPoint {
  ts: string;
  close: number;
}

// P.101 C4 — "SELL" is a SHORT ENTRY (was drawn as a green BUY arrow).
// The SELL_* kinds are exits, named for their reason.
export type TradeMarkerKind = "BUY" | "SELL" | "SELL_TARGET" | "SELL_STOP" | "SELL_TIME";

/** The entry marker kind for a trade's side. */
export function entryMarkerKind(side: string | null | undefined): TradeMarkerKind {
  return (side ?? "").toUpperCase() === "SELL" ? "SELL" : "BUY";
}

export interface TradeChartMarker {
  ts: string;
  kind: TradeMarkerKind;
  /** Optional short label rendered next to the marker (e.g. "+$13.50"). */
  label?: string;
}

export interface TradeChartProps {
  data: TradeChartPoint[];
  markers?: TradeChartMarker[];
  height?: number;
  /** Hide the time axis when the chart is rendered inline at small sizes. */
  compact?: boolean;
}

const KIND_STYLE: Record<
  TradeMarkerKind,
  { position: "aboveBar" | "belowBar"; color: string; shape: "arrowUp" | "arrowDown" | "circle"; defaultText: string }
> = {
  BUY: { position: "belowBar", color: "var(--pos)", shape: "arrowUp", defaultText: "BUY" },
  SELL: { position: "aboveBar", color: "var(--neg)", shape: "arrowDown", defaultText: "SELL" },
  SELL_TARGET: { position: "aboveBar", color: "var(--cyan)", shape: "arrowDown", defaultText: "TGT" },
  SELL_STOP: { position: "aboveBar", color: "var(--neg)", shape: "arrowDown", defaultText: "STOP" },
  SELL_TIME: { position: "aboveBar", color: "var(--text-tertiary)", shape: "circle", defaultText: "TIME" },
};

export function TradeChart({
  data,
  markers,
  height = 200,
  compact = false,
}: TradeChartProps) {
  const containerRef = useRef<HTMLDivElement>(null);
  const chartRef = useRef<IChartApi | null>(null);
  const seriesRef = useRef<ISeriesApi<"Line"> | null>(null);

  // Chart lifecycle.
  useEffect(() => {
    const container = containerRef.current;
    if (!container) return;
    const t = chartTheme();
    const chart = createChart(container, {
      width: container.clientWidth,
      height,
      layout: {
        background: { type: ColorType.Solid, color: t.background },
        textColor: t.axisLabel,
        fontFamily: t.fontFamily,
        fontSize: 11,
      },
      grid: {
        vertLines: { color: t.grid, style: LineStyle.Dotted },
        horzLines: { color: t.grid, style: LineStyle.Dotted },
      },
      timeScale: {
        timeVisible: !compact,
        secondsVisible: false,
        borderColor: t.axis,
      },
      rightPriceScale: { borderColor: t.axis },
      crosshair: { mode: 1 },
    });
    const line = chart.addLineSeries({
      color: t.cyan ?? "#4a9eff",
      lineWidth: 2,
      priceLineVisible: false,
      lastValueVisible: !compact,
    });
    chartRef.current = chart;
    seriesRef.current = line;
    const onResize = () => {
      if (chartRef.current && containerRef.current) {
        chartRef.current.applyOptions({ width: containerRef.current.clientWidth });
      }
    };
    window.addEventListener("resize", onResize);
    return () => {
      window.removeEventListener("resize", onResize);
      chart.remove();
      chartRef.current = null;
      seriesRef.current = null;
    };
  }, [height, compact]);

  // Data + marker updates.
  useEffect(() => {
    const series = seriesRef.current;
    const chart = chartRef.current;
    if (!series || !chart) return;
    series.setData(
      dedupeByTime(
        data.map((d) => ({ time: tsToTime(d.ts), value: d.close })),
      ) as never,
    );
    const ms: SeriesMarker<Time>[] = sortByTime(
      (markers ?? []).map((m) => {
        const style = KIND_STYLE[m.kind];
        return {
          time: tsToTime(m.ts),
          position: style.position,
          color: style.color,
          shape: style.shape,
          text: m.label ?? style.defaultText,
        };
      }),
    ) as never;
    series.setMarkers(ms);
    chart.timeScale().fitContent();
  }, [data, markers]);

  return <div ref={containerRef} style={{ width: "100%", height }} />;
}

function tsToTime(ts: string): number {
  const d = new Date(ts);
  return Math.floor(d.getTime() / 1000);
}
