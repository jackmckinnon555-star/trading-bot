/**
 * cmdk command registry. Each command has:
 *   - id           : stable identifier (used in fuzzy keys)
 *   - title        : shown in the palette
 *   - subtitle?    : helper text
 *   - group        : sectioning
 *   - keywords?    : extra fuzzy match terms
 *   - run          : action to invoke
 *   - hotkey?      : KeystrokeHint string for the right edge
 *
 * P.36 — modernised after the P.19 single-page collapse: dropped the
 * dead /paper /sectors /stepper /logs /simulator nav commands (those
 * paths now redirect to `/`), added drawer-opening + mode-switch +
 * tour-replay commands, and grouped by what the operator actually
 * does day-to-day.
 */
export type CommandGroup =
  | "OVERLAY"
  | "CONTROL"
  | "MODE"
  | "OPTIMIZER"
  | "EXPORT"
  | "SEARCH"
  | "ONBOARDING"
  | "SETTINGS";

export interface Command {
  id: string;
  title: string;
  subtitle?: string;
  group: CommandGroup;
  keywords?: string[];
  hotkey?: string;
  run: () => void;
}

export interface BuildCommandsCtx {
  navigate: (path: string) => void;
  triggerKill: () => void;
  triggerPause: () => void;
  triggerResume: () => void;
  openExport: () => void;
  openHotkeyHelp: () => void;
  openSettings: () => void;
  // P.36 additions
  openDrawer: (
    // P.96 — widened to include "reports" AND the long-omitted "support"
    // (the union had drifted from AppFrame's DrawerKind).
    drawer:
      | "settings"
      | "lab"
      | "audit"
      | "help"
      | "learn"
      | "timemachine"
      | "support"
      | "reports",
  ) => void;
  switchMode: (target: "DEMO" | "PAPER" | "LIVE") => void;
  replayFirstRunTour: () => void;
  resetWelcomeCard: () => void;
  scrollToRundown: () => void;
  // P.41.C N2 — replay all milestone spotlights.
  replayMilestones?: () => void;
  // P.41.C N6 — copy a deep-link URL with the active drawer.
  copyDrawerDeepLink?: () => void;
  // P.41.C N4 — show the "what's new" modal even if dismissed.
  showWhatsNew?: () => void;
}

export function buildCommands(ctx: BuildCommandsCtx): Command[] {
  return [
    // ── Overlay (drawers + palettes) ──
    // P.41.M — every nav/control hotkey now requires Ctrl+Shift+letter.
    { id: "ov.settings", title: "Open Settings drawer", subtitle: "API keys + risk limits", group: "OVERLAY", hotkey: "Ctrl+Shift+S", keywords: ["api", "keys", "alpaca", "anthropic"], run: () => ctx.openDrawer("settings") },
    { id: "ov.lab", title: "Open Strategy Lab drawer", subtitle: "enable / mute strategies + backtests", group: "OVERLAY", hotkey: "Ctrl+Shift+L", keywords: ["strategies", "enable"], run: () => ctx.openDrawer("lab") },
    { id: "ov.audit", title: "Open Audit log drawer", subtitle: "hash-chained event log", group: "OVERLAY", hotkey: "Ctrl+Shift+A", keywords: ["log", "events", "history"], run: () => ctx.openDrawer("audit") },
    { id: "ov.help", title: "Open Help drawer", subtitle: "operator quick reference", group: "OVERLAY", hotkey: "Ctrl+Shift+H", keywords: ["docs"], run: () => ctx.openDrawer("help") },
    { id: "ov.learn", title: "Open Learn drawer", subtitle: "day-trading curriculum + glossary", group: "OVERLAY", hotkey: "Ctrl+Shift+E", keywords: ["education", "course", "glossary"], run: () => ctx.openDrawer("learn") },
    { id: "ov.timemachine", title: "Open Time Machine", subtitle: "snapshot + diff state from any past timestamp", group: "OVERLAY", hotkey: "Ctrl+Shift+T", keywords: ["snapshot", "history", "replay"], run: () => ctx.openDrawer("timemachine") },
    // P.96 A — the generated report FILES (a different thing from the
    // BASELINE analysis page on Ctrl+Shift+B).
    { id: "ov.reports", title: "Open Reports drawer", subtitle: "browse + read the generated report files (daily/weekly/monthly…)", group: "OVERLAY", hotkey: "Ctrl+Shift+O", keywords: ["reports", "files", "daily", "weekly", "monthly", "html"], run: () => ctx.openDrawer("reports") },
    // P.91 Batch 6 — the "Go LIVE" checklist is the surface an operator
    // needs at the exact moment they are wondering whether they can connect
    // real money; make it one keystroke away instead of a scroll hunt.
    { id: "ov.live-readiness", title: "Live readiness — Go LIVE checklist", subtitle: "the seven gates, the account, the limits, and what still blocks real money", group: "OVERLAY", keywords: ["live", "real money", "gates", "arm", "quiz", "kill flag", "go live"], run: () => {
      ctx.openDrawer("settings");
      window.dispatchEvent(
        new CustomEvent("tra:settings-focus", { detail: "live-readiness" }),
      );
    } },
    // P.41.H.D — Baseline weekly reports route.
    { id: "ov.baseline", title: "Open Baseline Reports", subtitle: "weekly multi-capital projection per strategy", group: "OVERLAY", hotkey: "Ctrl+Shift+B", keywords: ["baseline", "weekly", "report", "projection"], run: () => ctx.navigate("/baseline") },
    // P.96 — the reset shipped in P.65 but nothing pointed at it; the
    // operator asked for "a function to remove that" not knowing it was
    // already there. One keystroke away now.
    { id: "ov.reset-pnl", title: "Reset total P/L — start from scratch", subtitle: "rebase the total P/L to $0 from current equity; the header's this-system total counts from the reset too (confirm-gated, audited)", group: "OVERLAY", keywords: ["reset", "wipe", "pnl", "p/l", "zero", "start over", "baseline"], run: () => {
      ctx.openDrawer("settings");
      window.dispatchEvent(
        new CustomEvent("tra:settings-focus", { detail: "reset-pnl" }),
      );
    } },
    // P.98 H — what the top-right header P/L describes: this system (the
    // default) or the whole account, as before.
    { id: "ov.header-pnl-scope", title: "Header P/L — this system or whole account", subtitle: "choose what every P/L headline shows: this system (default) or the whole account", group: "OVERLAY", keywords: ["pnl", "p/l", "header", "scope", "this system", "whole account", "daily", "bars"], run: () => {
      ctx.openDrawer("settings");
      window.dispatchEvent(
        new CustomEvent("tra:settings-focus", { detail: "pnl-header-scope" }),
      );
    } },

    // ── Control ──
    { id: "ctl.kill", title: "🛑 Kill switch — close all positions", group: "CONTROL", hotkey: "Ctrl+Shift+K", keywords: ["panic", "halt", "stop"], run: ctx.triggerKill },
    { id: "ctl.pause", title: "⏸ Pause new entries", group: "CONTROL", hotkey: "Ctrl+Shift+P", keywords: ["halt"], run: ctx.triggerPause },
    { id: "ctl.resume", title: "▶ Resume engine", group: "CONTROL", hotkey: "Ctrl+Shift+R", keywords: ["unpause", "start"], run: ctx.triggerResume },

    // ── Mode ──
    { id: "mode.demo", title: "Switch mode → DEMO", subtitle: "virtual capital, real market data", group: "MODE", keywords: ["test"], run: () => ctx.switchMode("DEMO") },
    { id: "mode.paper", title: "Switch mode → PAPER", subtitle: "real Alpaca paper account", group: "MODE", keywords: ["alpaca"], run: () => ctx.switchMode("PAPER") },
    { id: "mode.live", title: "Switch mode → LIVE", subtitle: "real money — typed confirm; five gates to connect, all seven on every order", group: "MODE", keywords: ["real money"], run: () => ctx.switchMode("LIVE") },

    // P.101 C6 — the two Optimizer commands were removed: "queue manual
    // sweep" posted to an endpoint that only pretended to queue, and
    // "apply best combo" posted to one that never existed.

    // ── Export ──
    { id: "exp.menu", title: "Open export menu", group: "EXPORT", hotkey: "Ctrl+E", run: ctx.openExport },
    { id: "exp.csv.trades", title: "Export Trades — CSV", group: "EXPORT", run: () => downloadUrl("/api/export/csv?table=trades") },
    { id: "exp.csv.signals", title: "Export Signals — CSV", group: "EXPORT", run: () => downloadUrl("/api/export/csv?table=signals") },
    { id: "exp.csv.equity", title: "Export Equity Curve — CSV", group: "EXPORT", run: () => downloadUrl("/api/export/csv?table=equity") },
    { id: "exp.xlsx.month", title: "Export — XLSX (last month)", group: "EXPORT", run: () => downloadUrl("/api/export/xlsx?window=month") },
    { id: "exp.xlsx.week", title: "Export — XLSX (last week)", group: "EXPORT", run: () => downloadUrl("/api/export/xlsx?window=week") },
    { id: "exp.audit.month", title: "Export Audit Log — JSONL (current month)", group: "EXPORT", run: () => downloadUrl("/api/audit/export?format=jsonl") },

    // ── Search ──
    { id: "search.symbol", title: "Search · symbol", group: "SEARCH", hotkey: "/", run: () => focusFirst('input[aria-label="search"]') },
    { id: "search.filter", title: "Focus filter", group: "SEARCH", hotkey: "F", run: () => focusFirst('input[aria-label*="filter"]') },
    { id: "search.tradelog", title: "Focus trade log search", group: "SEARCH", run: () => focusFirst('input[aria-label="trade-log-search"]') },
    { id: "search.glossary", title: "Search Learn glossary", group: "SEARCH", subtitle: "opens Learn drawer + focuses filter", run: () => {
      ctx.openDrawer("learn");
      setTimeout(() => focusFirst('input[aria-label*="glossary"]'), 250);
    } },

    // ── Onboarding (P.36) ──
    { id: "ob.replay-tour", title: "Replay first-run tour", subtitle: "9-step walkthrough of the dashboard", group: "ONBOARDING", keywords: ["tour", "tutorial", "intro"], run: ctx.replayFirstRunTour },
    { id: "ob.reset-welcome", title: "Reset welcome card", subtitle: "un-dismiss the 3-step quick-start panel", group: "ONBOARDING", keywords: ["help", "reset"], run: ctx.resetWelcomeCard },
    { id: "ob.scroll-rundown", title: "Scroll to Quick Rundown", subtitle: "the dashboard's top-of-fold snapshot", group: "ONBOARDING", run: ctx.scrollToRundown },
    ...(ctx.replayMilestones
      ? [{ id: "ob.replay-milestones", title: "Replay milestone spotlights", subtitle: "shows PAPER / strategy-on / agent-Q hints again", group: "ONBOARDING" as const, keywords: ["tour", "milestone", "spotlight"], run: ctx.replayMilestones }]
      : []),
    ...(ctx.showWhatsNew
      ? [{ id: "ob.whats-new", title: "What's new in this release", subtitle: "show the changelog modal", group: "ONBOARDING" as const, keywords: ["release", "changelog", "version"], run: ctx.showWhatsNew }]
      : []),
    ...(ctx.copyDrawerDeepLink
      ? [{ id: "search.copy-deeplink", title: "Copy deep-link to active drawer", subtitle: "URL with ?drawer= for sharing", group: "SEARCH" as const, keywords: ["url", "share", "link"], run: ctx.copyDrawerDeepLink }]
      : []),

    // ── Settings ──
    { id: "ui.help", title: "Hotkey reference (?)", group: "SETTINGS", hotkey: "?", run: ctx.openHotkeyHelp },
    { id: "ui.settings", title: "Open Settings drawer", group: "SETTINGS", run: ctx.openSettings },
    { id: "ui.docs", title: "Open API docs", subtitle: "/api/docs (Swagger)", group: "SETTINGS", run: () => window.open("/api/docs", "_blank") },
    { id: "ui.openapi", title: "Open OpenAPI JSON", group: "SETTINGS", run: () => window.open("/api/openapi.json", "_blank") },
  ];
}

function downloadUrl(url: string) {
  const a = document.createElement("a");
  a.href = url;
  a.rel = "noopener";
  a.target = "_self";
  document.body.appendChild(a);
  a.click();
  a.remove();
}

function focusFirst(selector: string) {
  const el = document.querySelector<HTMLElement>(selector);
  el?.focus();
}
