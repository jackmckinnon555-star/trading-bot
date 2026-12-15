/**
 * EquityCurveLightweight — Lightweight Charts implementation.
 *
 * Two render modes via prop union:
 *   1. Legacy single-series (`data: LwEquityPoint[]`) — one area for equity
 *      + one area for drawdown. Used by AnalyticsPage.
 *   2. Multi-series (`series: LwSeriesSpec[]`) — N line series rendered on
 *      a single price scale with a colored legend below the chart. Used by
 *      PaperTradingPage's "Bot vs SPY vs QQQ" overlay.
 *
 * Real-time append uses chart.update() which is O(1) — Recharts re-renders
 * the full SVG path on every data change.
 */
import {
  ColorType,
  LineStyle,
  createChart,
  type IChartApi,
  type ISeriesApi,
} from "lightweight-charts";
import { useEffect, useRef } from "react";
import { chartTheme } from "./chartTheme";
import { dedupeByTime } from "./chartData";

export interface LwEquityPoint {
  ts: string;     // ISO datetime string
  equity: number;
  drawdown: number;
}

export interface LwLinePoint {
  ts: string;
  value: number;
}

export interface LwSeriesSpec {
  name: string;
  color: string;
  data: LwLinePoint[];
}

export type EquityCurveLightweightProps =
  | {
      data: LwEquityPoint[];
      series?: undefined;
      height?: number;
      autoScale?: boolean;
    }
  | {
      data?: undefined;
      series: LwSeriesSpec[];
      height?: number;
      autoScale?: boolean;
    };

export function EquityCurveLightweight(props: EquityCurveLightweightProps) {
  const { height = 280, autoScale = true } = props;
  const isMultiSeries = "series" in props && props.series !== undefined;
  const containerRef = useRef<HTMLDivElement>(null);
  const chartRef = useRef<IChartApi | null>(null);
  const seriesRefsRef = useRef<ISeriesApi<"Area" | "Line">[]>([]);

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
        timeVisible: true,
        secondsVisible: false,
        borderColor: t.axis,
      },
      rightPriceScale: { borderColor: t.axis },
      crosshair: { mode: 1 },
    });

    chartRef.current = chart;
    seriesRefsRef.current = [];

    const onResize = () => {
      if (chartRef.current && containerRef.current) {
        chartRef.current.applyOptions({ width: containerRef.current.clientWidth });
      }
    };
    window.addEventListener("resize", onResize);

    // P.41.M — ResizeObserver fires on browser zoom + layout reflow +
    // DPI changes. Without this, the chart only resized on full
    // window-resize events, so at 200% browser zoom (no window
    // resize) the chart stayed at its initial clientWidth even
    // though the container had narrowed.
    let resizeObserver: ResizeObserver | null = null;
    if (typeof ResizeObserver !== "undefined") {
      resizeObserver = new ResizeObserver(() => onResize());
      resizeObserver.observe(container);
    }

    return () => {
      window.removeEventListener("resize", onResize);
      resizeObserver?.disconnect();
      chart.remove();
      chartRef.current = null;
      seriesRefsRef.current = [];
    };
  }, [height]);

  // Mode-aware data load. Recreates series when the mode flips or the
  // shape changes; idempotent within a mode.
  useEffect(() => {
    const chart = chartRef.current;
    if (!chart) return;
    // Tear down any previous series so we don't double-render across mode flips.
    for (const s of seriesRefsRef.current) chart.removeSeries(s);
    seriesRefsRef.current = [];
    const t = chartTheme();
    if (isMultiSeries) {
      const specs = (props as { series: LwSeriesSpec[] }).series;
      for (const spec of specs) {
        const line = chart.addLineSeries({
          color: spec.color,
          lineWidth: 2,
          title: spec.name,
        });
        line.setData(
          dedupeByTime(
            spec.data.map((d) => ({ time: tsToTime(d.ts), value: d.value })),
          ) as never,
        );
        seriesRefsRef.current.push(line);
      }
    } else {
      const data = (props as { data: LwEquityPoint[] }).data;
      const eq = chart.addAreaSeries({
        lineColor: t.pos,
        topColor: `${t.pos}55`,
        bottomColor: `${t.pos}00`,
        lineWidth: 2,
        title: "equity",
      });
      const dd = chart.addAreaSeries({
        lineColor: t.neg,
        topColor: `${t.neg}33`,
        bottomColor: `${t.neg}00`,
        lineWidth: 1,
        title: "drawdown",
        priceScaleId: "left",
      });
      chart.priceScale("left").applyOptions({ borderColor: t.axis });
      eq.setData(
        dedupeByTime(
          data.map((d) => ({ time: tsToTime(d.ts), value: d.equity })),
        ) as never,
      );
      dd.setData(
        dedupeByTime(
          data.map((d) => ({ time: tsToTime(d.ts), value: d.drawdown })),
        ) as never,
      );
      seriesRefsRef.current.push(eq, dd);
    }
    if (autoScale) chart.timeScale().fitContent();
  }, [isMultiSeries, autoScale, props]);

  // Inline legend (multi-series only) renders below the chart so the
  // operator can read which color is which without hovering for tooltips.
  const legend = isMultiSeries ? (
    <div
      style={{
        display: "flex",
        gap: "var(--sp-3)",
        padding: "4px var(--sp-2) 0",
        fontSize: "var(--fs-xs)",
        color: "var(--text-tertiary)",
        letterSpacing: "0.06em",
      }}
    >
      {(props as { series: LwSeriesSpec[] }).series.map((s) => (
        <span key={s.name} style={{ display: "inline-flex", alignItems: "center", gap: 4 }}>
          <span
            style={{
              display: "inline-block",
              width: 10,
              height: 2,
              background: s.color,
            }}
          />
          {s.name}
        </span>
      ))}
    </div>
  ) : null;

  return (
    <div style={{ display: "flex", flexDirection: "column" }}>
      <div ref={containerRef} style={{ width: "100%", height }} />
      {legend}
    </div>
  );
}

/** Convert "YYYY-MM-DDTHH:MM" to a Lightweight Charts UTC time. */
function tsToTime(ts: string): number {
  const d = new Date(ts);
  return Math.floor(d.getTime() / 1000);
}
