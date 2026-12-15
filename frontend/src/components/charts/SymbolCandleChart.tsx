/**
 * SymbolCandleChart — classic stock candlestick (OHLC) chart for one symbol.
 *
 * Mirrors `TradeChart` but uses Lightweight Charts' `addCandlestickSeries`
 * so each bar shows open / high / low / close instead of just close. Used
 * by the QuickRundown panel where the operator wants a Bloomberg-style
 * snapshot of "what's the price doing right now" alongside their KPIs.
 *
 * BUY/SELL markers from `useTrades` overlay onto the candles same as
 * TradeChart so the operator can see entry/exit context in price space.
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
import type { TradeChartMarker, TradeMarkerKind } from "./TradeChart";

export interface CandlePoint {
  ts: string;
  open: number;
  high: number;
  low: number;
  close: number;
}

export interface SymbolCandleChartProps {
  data: CandlePoint[];
  markers?: TradeChartMarker[];
  height?: number;
  /** Hide the time axis when rendered inline at small sizes. */
  compact?: boolean;
}

const KIND_STYLE: Record<
  TradeMarkerKind,
  {
    position: "aboveBar" | "belowBar";
    color: string;
    shape: "arrowUp" | "arrowDown" | "circle";
    defaultText: string;
  }
> = {
  BUY: { position: "belowBar", color: "var(--pos)", shape: "arrowUp", defaultText: "BUY" },
  SELL: { position: "aboveBar", color: "var(--neg)", shape: "arrowDown", defaultText: "SELL" },
  SELL_TARGET: { position: "aboveBar", color: "var(--cyan)", shape: "arrowDown", defaultText: "TGT" },
  SELL_STOP: { position: "aboveBar", color: "var(--neg)", shape: "arrowDown", defaultText: "STOP" },
  SELL_TIME: { position: "aboveBar", color: "var(--text-tertiary)", shape: "circle", defaultText: "TIME" },
};

export function SymbolCandleChart({
  data,
  markers,
  height = 160,
  compact = true,
}: SymbolCandleChartProps) {
  const containerRef = useRef<HTMLDivElement>(null);
  const chartRef = useRef<IChartApi | null>(null);
  const seriesRef = useRef<ISeriesApi<"Candlestick"> | null>(null);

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
        fontSize: 10,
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
    const candles = chart.addCandlestickSeries({
      upColor: t.pos,
      downColor: t.neg,
      wickUpColor: t.pos,
      wickDownColor: t.neg,
      borderVisible: false,
      priceLineVisible: false,
      lastValueVisible: !compact,
    });
    chartRef.current = chart;
    seriesRef.current = candles;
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

  useEffect(() => {
    const series = seriesRef.current;
    const chart = chartRef.current;
    if (!series || !chart) return;
    series.setData(
      dedupeByTime(
        data.map((d) => ({
          time: tsToTime(d.ts),
          open: d.open,
          high: d.high,
          low: d.low,
          close: d.close,
        })),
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
