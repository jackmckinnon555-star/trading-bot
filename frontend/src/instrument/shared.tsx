/**
 * Shared instrument primitives (P.94).
 *
 * `useDamped` is the motion contract from the design research: a
 * frame-rate-independent exponential approach, `a + (b-a) * (1 - s^dt)`,
 * so a needle settles in the same wall-clock time on a 60 Hz and a 144 Hz
 * display. `prefers-reduced-motion` snaps instead of animating rather than
 * removing the readout entirely.
 */
import { useEffect, useRef, useState, type ReactNode } from "react";

export const REDUCED_MOTION =
  typeof window !== "undefined" &&
  typeof window.matchMedia === "function" &&
  window.matchMedia("(prefers-reduced-motion: reduce)").matches;

/** Exponentially damp `target`, frame-rate-independent. */
export function useDamped(target: number, smoothing = 0.02): number {
  const [shown, setShown] = useState(target);
  const shownRef = useRef(target);
  const targetRef = useRef(target);
  targetRef.current = Number.isFinite(target) ? target : 0;

  useEffect(() => {
    if (REDUCED_MOTION) {
      shownRef.current = targetRef.current;
      setShown(targetRef.current);
      return;
    }
    let raf = 0;
    let last = performance.now();
    const tick = (now: number) => {
      const dt = Math.min(0.2, Math.max(0.001, (now - last) / 1000));
      last = now;
      const k = 1 - Math.pow(smoothing, dt);
      const next = shownRef.current + (targetRef.current - shownRef.current) * k;
      // Stop re-rendering once we are visually settled.
      if (Math.abs(next - shownRef.current) > 1e-4) {
        shownRef.current = next;
        setShown(next);
      } else if (shownRef.current !== targetRef.current) {
        shownRef.current = targetRef.current;
        setShown(targetRef.current);
      }
      raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, [smoothing]);

  return REDUCED_MOTION ? target : shown;
}

/**
 * InstrumentCard — the frame + the twin toggle.
 *
 * Content parity is a hard requirement of this view: every instrument
 * keeps its classic list/table one click away, so nothing is reachable in
 * the classic shell that is unreachable here.
 */
export function InstrumentCard({
  title,
  twinLabel = "TABLE",
  twin,
  children,
  sectionId,
  forceTwin,
}: {
  title: ReactNode;
  twinLabel?: string;
  twin?: ReactNode;
  children: ReactNode;
  sectionId?: string;
  forceTwin?: boolean;
}) {
  const [showTwin, setShowTwin] = useState(false);
  const on = forceTwin ?? showTwin;
  return (
    <section className="ins-card" data-section-id={sectionId}>
      <h3 className="ins-h">
        {title}
        {twin ? (
          <button
            type="button"
            className="ins-twin-btn"
            aria-pressed={on}
            onClick={() => setShowTwin((v) => !v)}
            title={on ? "Back to the instrument" : "Show the data table"}
          >
            {on ? "CHART ⇆" : `${twinLabel} ⇆`}
          </button>
        ) : null}
      </h3>
      {on && twin ? twin : children}
    </section>
  );
}

/** Signed money, always carrying its sign glyph so it survives greyscale. */
export function signed(v: number | null | undefined, digits = 2): string {
  const n = typeof v === "number" && Number.isFinite(v) ? v : 0;
  const sign = n > 0.005 ? "+" : n < -0.005 ? "−" : "";
  return `${sign}$${Math.abs(n).toLocaleString("en-US", {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  })}`;
}

export function plain(v: number | null | undefined, digits = 2): string {
  const n = typeof v === "number" && Number.isFinite(v) ? v : 0;
  return `$${Math.abs(n).toLocaleString("en-US", {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  })}`;
}

export function clamp(v: number, lo: number, hi: number): number {
  return v < lo ? lo : v > hi ? hi : v;
}

/** Polar helper for the arc instruments (0deg = 12 o'clock). */
export function polar(
  cx: number,
  cy: number,
  r: number,
  deg: number,
): [number, number] {
  const rad = ((deg - 90) * Math.PI) / 180;
  return [cx + r * Math.cos(rad), cy + r * Math.sin(rad)];
}

export function arcPath(
  cx: number,
  cy: number,
  r: number,
  a0: number,
  a1: number,
): string {
  const [x0, y0] = polar(cx, cy, r, a0);
  const [x1, y1] = polar(cx, cy, r, a1);
  const large = a1 - a0 > 180 ? 1 : 0;
  return `M ${x0.toFixed(2)} ${y0.toFixed(2)} A ${r} ${r} 0 ${large} 1 ${x1.toFixed(2)} ${y1.toFixed(2)}`;
}

export function EmptyNote({ children }: { children: ReactNode }) {
  return <div className="ins-empty">{children}</div>;
}
