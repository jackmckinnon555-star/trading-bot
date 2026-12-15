/**
 * ScannerFeed — Marquee of streaming SCANNER topic events.
 *
 * Bound to Zustand `scanner` slice (capped at 50). Most recent at top,
 * fade-in animation on the newest entry, score-colored left border.
 */
import { useMemo } from "react";
import { Marquee, type MarqueeItem } from "../primitives";
import { useStore, selectScanner } from "../../lib/store";
import { signOf } from "../../lib/colors";

export function ScannerFeed({ cap = 50 }: { cap?: number }) {
  const scanner = useStore(selectScanner);

  const items = useMemo<MarqueeItem[]>(
    () =>
      scanner.map((ev, i) => {
        const sign = signOf(ev.score);
        return {
          id: `${ev.symbol}-${ev.ts}-${i}`,
          tone:
            sign === "pos" ? "pos" : sign === "neg" ? "neg" : "neutral",
          content: (
            <span style={{ display: "flex", gap: 8, alignItems: "baseline" }}>
              <span style={{ color: "var(--text-tertiary)", fontSize: 10 }}>
                {ev.ts.slice(11, 19)}
              </span>
              <strong style={{ minWidth: 56 }}>{ev.symbol}</strong>
              <span
                className="num"
                style={{
                  color:
                    sign === "pos"
                      ? "var(--pos)"
                      : sign === "neg"
                      ? "var(--neg)"
                      : "var(--text-secondary)",
                  fontWeight: 700,
                }}
              >
                {ev.score.toFixed(2)}
              </span>
              <span
                style={{
                  color: "var(--text-tertiary)",
                  fontSize: 10,
                  letterSpacing: "0.04em",
                  whiteSpace: "nowrap",
                  overflow: "hidden",
                  textOverflow: "ellipsis",
                }}
              >
                {ev.tags.slice(0, 2).join(" · ")}
              </span>
            </span>
          ),
        };
      }),
    [scanner],
  );

  return <Marquee items={items} cap={cap} ariaLabel="scanner feed" />;
}
