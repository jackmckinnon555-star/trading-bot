/**
 * Chart theme — single source of truth for Recharts/Lightweight Charts
 * styling. Resolves CSS variables to actual color values at runtime so
 * charts can be rendered into <canvas> contexts that don't read CSS vars.
 */

function readVar(name: string, fallback: string): string {
  if (typeof window === "undefined") return fallback;
  const v = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  return v || fallback;
}

export interface ChartTheme {
  background: string;
  grid: string;
  axis: string;
  axisLabel: string;
  pos: string;
  posStrong: string;
  neg: string;
  negStrong: string;
  cyan: string;
  amber: string;
  magenta: string;
  fontFamily: string;
}

export function chartTheme(): ChartTheme {
  return {
    background: readVar("--bg-panel", "#0e0f12"),
    grid: readVar("--border-subtle", "#1f2229"),
    axis: readVar("--border-default", "#2a2e37"),
    axisLabel: readVar("--text-tertiary", "#6b6f78"),
    pos: readVar("--pos", "#1ea556"),
    posStrong: readVar("--pos-strong", "#2ecc71"),
    neg: readVar("--neg", "#d34c4c"),
    negStrong: readVar("--neg-strong", "#ff4d4d"),
    cyan: readVar("--cyan", "#4ad6ff"),
    amber: readVar("--amber", "#f5a623"),
    magenta: readVar("--magenta", "#d34cff"),
    fontFamily: readVar("--font-mono", "ui-monospace, monospace"),
  };
}
