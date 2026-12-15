/**
 * AppFrame — top-level shell wrapping the Dashboard (P.19).
 *
 * Owns:
 *   - WS connection
 *   - Header: logo + ModeSwitcher + PnlHeader + drawer triggers
 *   - Three drawers: Settings · Strategy Lab · Audit
 *   - Hotkey + cmdk overlay
 *
 * No more 8-page nav — this is a single-screen tool now.
 */
import {
  Suspense,
  lazy,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { Outlet, useNavigate, useSearchParams } from "react-router-dom";
import { CONFIRM_LIVE_SWITCH_EVENT, ModeSwitcher } from "../dashboard/ModeSwitcher";
import { BrandMark } from "./BrandMark";
import { LiveTitle } from "./LiveTitle";
import { SystemStatusBadge } from "./SystemStatusBadge";
import { MarketSessionPill } from "./MarketSessionPill";
import { PnlHeader } from "../dashboard/PnlHeader";
import { ConnectionChips } from "./ConnectionChips";
import { VersionChip } from "./VersionChip";
import { ErrorBoundary } from "./ErrorBoundary";
import { CommandPalette } from "./CommandPalette";
import { HotkeyHelp } from "./HotkeyHelp";
import { ConfirmModal } from "./ConfirmModal";
import { SettingsDrawer } from "../drawers/SettingsDrawer";
import { StrategyLabDrawer } from "../drawers/StrategyLabDrawer";
import { AuditDrawer } from "../drawers/AuditDrawer";
import { HelpDrawer } from "../drawers/HelpDrawer";
import { KILL_CONFIRM_BODY } from "../../lib/killCopy";
import { TimeMachineDrawer } from "../drawers/TimeMachineDrawer";
// P.50.C3 — LearnDrawer (and its ~47KB learn_content module) is the
// only consumer of the Learn curriculum and is opened rarely; lazy-
// loading it drops that weight from the main chunk. It MUST be
// conditionally mounted below (not just `open={false}`) or the chunk
// would load eagerly at first render anyway.
const LearnDrawerLazy = lazy(() =>
  import("../drawers/LearnDrawer").then((m) => ({ default: m.LearnDrawer })),
);
import { SupportDrawer } from "../drawers/SupportDrawer";
import { ReportsDrawer } from "../drawers/ReportsDrawer";
import { ToastSystem } from "./ToastSystem";
import { MilestoneTour } from "./MilestoneTour";
import { WhatsNewPill } from "./WhatsNew";
import { useWsConnection } from "../../lib/hooks/useWsConnection";
import { useHeaderPnlWiring } from "../../lib/hooks/useHeaderPnlWiring";
import { useCriticalToastWiring } from "../../lib/hooks/useCriticalToastWiring";
import { useReloadOnVersionChange } from "../../lib/hooks/useReloadOnVersionChange";
import { TOPICS, type Topic } from "../../types/ws";
import { setHotkeys, type Hotkey } from "../../lib/hotkeys";
import { buildCommands } from "../../lib/commands";
import { useQueryClient } from "@tanstack/react-query";

import { api } from "../../lib/api";
import { fireMilestone, resetAllMilestones } from "../../lib/milestones";
import { resetReleaseSeen } from "../../lib/release_notes";
import { toast } from "../../lib/toast";
import { postKill } from "../../lib/killResult";
import { useViewMode } from "../../lib/hooks/useViewMode";
import { AppearanceSwitcher } from "./AppearanceSwitcher";

type DrawerKind =
  | "settings"
  | "lab"
  | "audit"
  | "help"
  | "timemachine"
  | "learn"
  | "support"
  | "reports"
  | null;

// P.79 F-WS — subscribe the singleton WS to EVERY topic the store dispatch
// handles. The backup broadcaster fans out per-subscription, so passing no
// topics (the old `useWsConnection()`) subscribed to nothing → the client
// received ZERO frames and the whole real-time push layer (live positions/
// equity/trades/toasts) was dead, the app surviving only on REST polling.
// Module-level const = a stable reference across renders (the hook requires it).
const ALL_WS_TOPICS: Topic[] = [...TOPICS];

export function AppFrame() {
  useWsConnection(ALL_WS_TOPICS);
  // P.99 — every P&L headline (header, hero card, rundown, tab title,
  // instrument view) refreshes on TRADES / EQUITY frames, on every route
  // and in both dashboard shells.
  useHeaderPnlWiring();
  // Kill-switch and daily-loss-breaker toasts, on every route.
  useCriticalToastWiring();
  // P.99 — when the backend comes back on a new release, reload once so an
  // already-open window runs the new UI (never while a dialog is open).
  useReloadOnVersionChange();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  // P.45.V — the header now wraps (P.45.H), so on a mid-width viewport
  // it is two rows / taller than the fixed `--frame-header-h` token.
  // The SectionTOC is `position: fixed` and offsets itself by that
  // token, so a wrapped header would overlap it. Measure the real
  // header height and publish it as `--header-actual-h`; the TOC's
  // `top` / `max-height` consume it (falling back to the token).
  const headerRef = useRef<HTMLElement>(null);

  const [paletteOpen, setPaletteOpen] = useState(false);
  const [helpOpen, setHelpOpen] = useState(false);
  const [drawer, setDrawer] = useState<DrawerKind>(null);
  const [confirm, setConfirm] = useState<null | {
    kind: "kill" | "pause" | "resume";
  }>(null);
  // P.41.C N9 — first-paint pulse on the Support 🤖 button.
  const [showAgentPulse, setShowAgentPulse] = useState<boolean>(() => {
    try {
      return localStorage.getItem("tra:support-agent-seen") !== "1";
    } catch {
      return false;
    }
  });
  // P.41.C N4 — operator-driven WhatsNew open via cmdk.
  const [forceWhatsNew, setForceWhatsNew] = useState(false);
  // P.41.C N6 — deep-link drawer state via ?drawer=... query param.
  const [searchParams, setSearchParams] = useSearchParams();

  const triggerKill = useCallback(() => setConfirm({ kind: "kill" }), []);
  const triggerPause = useCallback(() => setConfirm({ kind: "pause" }), []);
  const triggerResume = useCallback(() => setConfirm({ kind: "resume" }), []);

  const runConfirm = useCallback(async () => {
    if (!confirm) return;
    try {
      // P.100 verification V19 — read the kill response (incomplete flatten).
      if (confirm.kind === "kill") await postKill();
      if (confirm.kind === "pause") await api.post("/api/control/pause");
      if (confirm.kind === "resume") await api.post("/api/control/resume");
    } catch {
      /* engine endpoint may 404 in dev — swallow */
    }
    setConfirm(null);
  }, [confirm]);

  const commands = useMemo(
    () =>
      buildCommands({
        navigate,
        triggerKill,
        triggerPause,
        triggerResume,
        openExport: () => downloadUrl("/api/export/xlsx?window=month"),
        openHotkeyHelp: () => setHelpOpen(true),
        openSettings: () => setDrawer("settings"),
        // P.36 — drawer + mode + onboarding command wiring.
        openDrawer: (drawer) => setDrawer(drawer),
        switchMode: (target) => {
          // P.91 — LIVE never switches from a bare command: route through
          // the ModeSwitcher's typed-confirm modal ("LIVE") + its can_live
          // gate. DEMO/PAPER post directly but surface a failure as a toast
          // instead of swallowing it.
          if (target === "LIVE") {
            window.dispatchEvent(new CustomEvent(CONFIRM_LIVE_SWITCH_EVENT));
            return;
          }
          api
            .post(`/api/mode/${target.toLowerCase()}`)
            .then(() => queryClient.invalidateQueries())
            .catch((e: unknown) => {
              toast.error(
                `Mode switch to ${target} failed: ${(e as Error)?.message ?? "see /api/mode"}`,
              );
            });
        },
        replayFirstRunTour: () => {
          try {
            localStorage.removeItem("tra:first_run_tour_done");
          } catch {
            /* ignore */
          }
          // Hard reload so the FirstRunTour effect re-evaluates the
          // localStorage flag from scratch on next mount.
          window.location.reload();
        },
        resetWelcomeCard: () => {
          try {
            localStorage.removeItem("tra.welcome_dismissed_v1");
            localStorage.removeItem("tra.welcome_all_done_at");
          } catch {
            /* ignore */
          }
          window.location.reload();
        },
        scrollToRundown: () => {
          const el = document.querySelector(
            '[data-tour="quick-rundown"]',
          ) as HTMLElement | null;
          if (el) {
            el.scrollIntoView({ block: "start", behavior: "smooth" });
          }
        },
        // P.41.C N2 — replay every milestone on demand.
        replayMilestones: () => {
          resetAllMilestones();
          toast.info(
            "Milestones reset — they'll re-fire next time you unlock PAPER, enable a strategy, or open the support agent.",
          );
        },
        // P.41.C N4 — open WhatsNew modal.
        showWhatsNew: () => {
          resetReleaseSeen();
          setForceWhatsNew(true);
        },
        // P.41.C N6 — copy deep-link to active drawer.
        copyDrawerDeepLink: () => {
          if (!drawer) {
            toast.warn("No drawer is open. Open one (S/L/A/H/T/E/O/Q) first.");
            return;
          }
          const url = `${window.location.origin}${window.location.pathname}?drawer=${drawer}`;
          navigator.clipboard?.writeText(url).then(
            () => toast.success(`Deep-link copied: ${url}`),
            () => toast.warn("Couldn't access clipboard; URL: " + url),
          );
        },
      }),
    [navigate, triggerKill, triggerPause, triggerResume, drawer, queryClient],
  );

  // P.21.F6 — listen for cross-component drawer-open requests so cards
  // rendered inside <Outlet/> (e.g. WelcomeCard) can drive the drawer
  // state owned here.
  useEffect(() => {
    function handler(e: Event) {
      const raw = (e as CustomEvent<unknown>).detail;
      // P.34 — accept either:
      //   - a string drawer name (legacy callers; "settings" / "lab" / …)
      //   - an object { drawer, focusField? } from ConnectButton so the
      //     drawer can pre-focus a specific input on open.
      let detail: DrawerKind = null;
      let focusField: string | null = null;
      if (typeof raw === "string") {
        detail = raw as DrawerKind;
      } else if (raw && typeof raw === "object" && "drawer" in raw) {
        const o = raw as { drawer: DrawerKind; focusField?: string };
        detail = o.drawer ?? null;
        focusField = o.focusField ?? null;
      }
      if (
        detail === "settings" ||
        detail === "lab" ||
        detail === "audit" ||
        detail === "help" ||
        detail === "timemachine" ||
        detail === "learn" ||
        detail === "support" ||
        detail === "reports"
      ) {
        setDrawer(detail);
        if (focusField) {
          // Re-broadcast a short-lived focus event the matching drawer
          // can listen for. Settings drawer subscribes; others ignore.
          window.dispatchEvent(
            new CustomEvent("tra:settings-focus", { detail: focusField }),
          );
        }
      }
    }
    window.addEventListener("tra:open-drawer", handler);
    return () => window.removeEventListener("tra:open-drawer", handler);
  }, []);

  // P.41.C N2 — fire milestones when feature unlocks happen.
  useEffect(() => {
    if (drawer === "support") {
      // Slight delay so the drawer button is still visible when the
      // tour anchors to it.
      const t = window.setTimeout(() => fireMilestone("agent-q"), 400);
      return () => window.clearTimeout(t);
    }
  }, [drawer]);

  // P.41.C N9 — auto-dismiss the Q pulse after 6s if the user
  // hasn't pressed Q yet. The visual stays out of the way then.
  useEffect(() => {
    if (!showAgentPulse) return;
    const t = window.setTimeout(() => setShowAgentPulse(false), 6000);
    return () => window.clearTimeout(t);
  }, [showAgentPulse]);

  // P.45.V — keep `--header-actual-h` synced to the real header height
  // (the header wraps to a 2nd row on mid-width viewports). Consumers:
  // the fixed-position SectionTOC `top` + `max-height`.
  useEffect(() => {
    const el = headerRef.current;
    if (!el) return;
    const apply = () => {
      const h = Math.round(el.getBoundingClientRect().height);
      if (h > 0) {
        document.documentElement.style.setProperty(
          "--header-actual-h",
          `${h}px`,
        );
      }
    };
    apply();
    if (typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver(apply);
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  // P.41.C N6 — initial deep-link: read ?drawer=... once on mount.
  useEffect(() => {
    const want = searchParams.get("drawer");
    const valid: DrawerKind[] = [
      "settings",
      "lab",
      "audit",
      "help",
      "timemachine",
      "learn",
      "support",
      "reports",
    ];
    if (want && valid.includes(want as DrawerKind)) {
      setDrawer(want as DrawerKind);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // Sync URL when drawer changes (don't push history; replace).
  useEffect(() => {
    const want = searchParams.get("drawer");
    if (drawer && drawer !== want) {
      setSearchParams({ drawer }, { replace: true });
    } else if (!drawer && want) {
      const next = new URLSearchParams(searchParams);
      next.delete("drawer");
      setSearchParams(next, { replace: true });
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [drawer]);

  useEffect(() => {
    // P.41.M — every nav/control hotkey now requires Ctrl+Shift+letter.
    // Bare-letter shortcuts triggered too easily — operators typing in
    // the document body would accidentally open drawers or kill all
    // trades. Ctrl-only would conflict with 8 browser shortcuts
    // (Ctrl+S = Save, Ctrl+R = Reload, Ctrl+P = Print, etc.), so we
    // adopt Ctrl+Shift+ uniformly. The only exceptions: Ctrl+K
    // (command palette — established), Shift+? (help — established),
    // Escape (close overlay — fires inside inputs too).
    const hotkeys: Hotkey[] = [
      { key: "k", ctrl: true, shift: true, group: "CONTROL", label: "Kill switch", handler: triggerKill },
      { key: "p", ctrl: true, shift: true, group: "CONTROL", label: "Pause", handler: triggerPause },
      { key: "r", ctrl: true, shift: true, group: "CONTROL", label: "Resume / refresh", handler: triggerResume },
      { key: "s", ctrl: true, shift: true, group: "OVERLAY", label: "Settings drawer", handler: () => setDrawer("settings") },
      { key: "l", ctrl: true, shift: true, group: "OVERLAY", label: "Strategy Lab", handler: () => setDrawer("lab") },
      { key: "a", ctrl: true, shift: true, group: "OVERLAY", label: "Audit log", handler: () => setDrawer("audit") },
      { key: "h", ctrl: true, shift: true, group: "OVERLAY", label: "Help drawer", handler: () => setDrawer("help") },
      { key: "t", ctrl: true, shift: true, group: "OVERLAY", label: "Time machine drawer", handler: () => setDrawer("timemachine") },
      { key: "e", ctrl: true, shift: true, group: "OVERLAY", label: "Learn drawer", handler: () => setDrawer("learn") },
      // P.96 A — Reports drawer ("rep-O-rts": R is Resume, B is Baseline).
      { key: "o", ctrl: true, shift: true, group: "OVERLAY", label: "Reports drawer", handler: () => setDrawer("reports") },
      { key: "q", ctrl: true, shift: true, group: "OVERLAY", label: "Support agent", handler: () => {
          setDrawer("support");
          // P.41.C N9 — first Q press dismisses the pulse.
          try { localStorage.setItem("tra:support-agent-seen", "1"); } catch { /* ignore */ }
        }
      },
      // P.41.H.D — Ctrl+Shift+B opens the BASELINE weekly-reports page.
      { key: "b", ctrl: true, shift: true, group: "OVERLAY", label: "Baseline reports", handler: () => navigate("/baseline") },
      { key: "k", ctrl: true, group: "OVERLAY", label: "Command palette", handler: () => setPaletteOpen((v) => !v) },
      { key: "?", shift: true, group: "OVERLAY", label: "Hotkey reference", handler: () => setHelpOpen(true) },
      // P.41.C N10 — Escape MUST fire even from a focused <input>
      // so the operator can type in a drawer textarea + hit Esc to
      // close it (the prior default suppressed Esc inside inputs).
      { key: "Escape", group: "OVERLAY", label: "Close overlay", suppressInInputs: false, handler: () => {
          setPaletteOpen(false);
          setHelpOpen(false);
          setDrawer(null);
          setConfirm(null);
        }
      },
    ];
    setHotkeys(hotkeys);
  }, [triggerKill, triggerPause, triggerResume, navigate]);

  return (
    <div className="app-shell">
      <header
        ref={headerRef}
        style={{
          display: "flex",
          alignItems: "center",
          // P.45.H — column gap between items; a small row gap so a
          // wrapped second row isn't cramped against the first.
          columnGap: "var(--sp-4)",
          rowGap: "var(--sp-1)",
          padding: "var(--sp-1) var(--sp-4)",
          background: "var(--bg-panel)",
          borderBottom: "1px solid var(--border-subtle)",
          fontSize: "var(--fs-sm)",
          // P.45.H — `minHeight`, not a fixed `height`. The header
          // WRAPS (see flexWrap below); when its content flows onto a
          // second row the header must grow. The `.app-shell` grid row
          // is `minmax(--frame-header-h, auto)` to match. 36px is the
          // single-row height (also the first-paint fallback).
          minHeight: "var(--frame-header-h, 36px)",
          boxSizing: "border-box",
          // P.45.H — the header now WRAPS instead of clipping. The old
          // `nowrap` kept everything on one 36px row, so on any
          // viewport from ~900px to ~1627px (every common laptop
          // width) the right-side cluster — P&L + all 7 drawer
          // buttons — was pushed off-screen and clipped. Wrapping +
          // the auto grid row lets the header expand to a second row
          // and stay 100% visible at every width and zoom.
          //
          // IMPORTANT: do NOT set `overflow: hidden` here — the
          // ModeSwitcher dropdown, MarketSessionPill tooltip, and
          // WhatsNewPill popover all extend below the header via
          // position:absolute children; clipping hides them.
          flexWrap: "wrap",
          minWidth: 0,
        }}
      >
        <span
          style={{
            display: "inline-flex",
            alignItems: "center",
            gap: 8,
            flexShrink: 0,
          }}
        >
          <BrandMark size={20} />
          <strong
            style={{
              color: "var(--text-primary)",
              letterSpacing: "0.12em",
              fontSize: "var(--fs-sm)",
            }}
          >
            TRA TRADING
          </strong>
        </span>

        <ModeSwitcher />
        <SystemStatusBadge />
        <MarketSessionPill />
        <ViewModeToggle />
        <AppearanceSwitcher />
        {/* P.78.C7 — document.title sync lives in the frame (not the
            Dashboard page) so the standalone app window's taskbar title
            stays live on every route. Renders nothing. P.99 — it shows the
            same "today" as the header (this system by default), from the
            account / daily-bar / mode queries the header and mode switcher
            already poll, so React Query dedupes the fetches. */}
        <LiveTitle />

        <div
          // P.99 TR-7 — globals.css lets this cluster wrap on a phone so
          // all eight drawer buttons stay visible.
          className="app-header-right"
          style={{
            marginLeft: "auto",
            display: "inline-flex",
            alignItems: "center",
            gap: "var(--sp-4)",
            // P.41.L — let the right-side cluster shrink under
            // pressure (the secondary chips already drop at 900px;
            // PnlHeader + drawer buttons compress before the
            // ModeSwitcher does).
            minWidth: 0,
            flexShrink: 1,
          }}
        >
          <span className="app-header-secondary" style={{ display: "inline-flex", gap: "var(--sp-2)", alignItems: "center" }}>
            <ConnectionChips />
            {/* P.90 B8 — running-version identity + update-available. */}
            <VersionChip />
            {/* P.41.C N4 — show "what's new" pill on first paint after install. */}
            <WhatsNewPill
              forceOpen={forceWhatsNew}
              onForceConsumed={() => setForceWhatsNew(false)}
            />
          </span>
          <PnlHeader />
          {/* P.32 — emoticon refresh. Drawer icons rebalanced for
              clearer recognition: Strategy Lab → 📊 (charts/data
              view, not "lab experiment"), Audit → 📋 (clipboard, not
              archaic scroll), Help → ℹ️ (info icon, the standard
              quick-reference affordance), Learn → 🎓 (graduation
              cap; clearly distinct from Help's ℹ️). */}
          <div className="header-drawer-buttons" style={{ display: "inline-flex", gap: "var(--sp-1)" }}>
            {/* P.41.N — tooltips show the migrated Ctrl+Shift+letter
                bindings (P.41.M). */}
            <DrawerBtn label="⚙" tip="Settings (Ctrl+Shift+S)" tourId="drawer-settings" onClick={() => setDrawer("settings")} />
            <DrawerBtn label="📊" tip="Strategy Lab (Ctrl+Shift+L)" tourId="drawer-lab" onClick={() => setDrawer("lab")} />
            <DrawerBtn label="🕒" tip="Time Machine (Ctrl+Shift+T)" tourId="drawer-timemachine" onClick={() => setDrawer("timemachine")} />
            {/* P.96 A — reports one click from the header (operator ask). */}
            <DrawerBtn label="📄" tip="Reports (Ctrl+Shift+O)" tourId="drawer-reports" onClick={() => setDrawer("reports")} />
            <DrawerBtn label="📋" tip="Audit log (Ctrl+Shift+A)" tourId="drawer-audit" onClick={() => setDrawer("audit")} />
            <DrawerBtn label="ℹ️" tip="Help (Ctrl+Shift+H)" tourId="drawer-help" onClick={() => setDrawer("help")} />
            <DrawerBtn label="🎓" tip="Learn (Ctrl+Shift+E)" tourId="drawer-learn" onClick={() => setDrawer("learn")} />
            <DrawerBtn
              label="🤖"
              tip="Support agent (Ctrl+Shift+Q) — ask the bot to fix or build"
              tourId="drawer-support"
              pulse={showAgentPulse}
              onClick={() => {
                setDrawer("support");
                setShowAgentPulse(false);
                try { localStorage.setItem("tra:support-agent-seen", "1"); } catch { /* ignore */ }
              }}
            />
          </div>
        </div>
      </header>

      <main className="app-main">
        <ErrorBoundary>
          <Outlet />
        </ErrorBoundary>
      </main>

      <SettingsDrawer open={drawer === "settings"} onClose={() => setDrawer(null)} />
      <StrategyLabDrawer open={drawer === "lab"} onClose={() => setDrawer(null)} />
      <AuditDrawer open={drawer === "audit"} onClose={() => setDrawer(null)} />
      <HelpDrawer open={drawer === "help"} onClose={() => setDrawer(null)} />
      <TimeMachineDrawer open={drawer === "timemachine"} onClose={() => setDrawer(null)} />
      {drawer === "learn" ? (
        <Suspense fallback={null}>
          <LearnDrawerLazy open onClose={() => setDrawer(null)} />
        </Suspense>
      ) : null}
      <SupportDrawer open={drawer === "support"} onClose={() => setDrawer(null)} />
      <ReportsDrawer open={drawer === "reports"} onClose={() => setDrawer(null)} />

      <CommandPalette
        open={paletteOpen}
        onClose={() => setPaletteOpen(false)}
        commands={commands}
      />
      <HotkeyHelp open={helpOpen} onClose={() => setHelpOpen(false)} />
      {/* P.37 §B1 — toast notification stack (bottom-right). Empty
          when no toasts; subscribed components push via lib/toast. */}
      <ToastSystem />
      {/* P.41.C N2 — single-step milestone spotlights triggered by
          fireMilestone() from anywhere in the app. */}
      <MilestoneTour />
      <ConfirmModal
        open={confirm !== null}
        title={
          confirm?.kind === "kill"
            ? "Engage kill switch?"
            : confirm?.kind === "pause"
            ? "Pause new entries?"
            : "Resume engine?"
        }
        body={
          confirm?.kind === "kill"
            ? KILL_CONFIRM_BODY
            : confirm?.kind === "pause"
            ? "Stop opening new positions. Existing positions and exits continue to run."
            : "Resume scoring + entry submission."
        }
        destructive={confirm?.kind === "kill"}
        confirmLabel={
          confirm?.kind === "kill"
            ? "KILL EVERYTHING"
            : confirm?.kind === "pause"
            ? "PAUSE"
            : "RESUME"
        }
        onConfirm={runConfirm}
        onCancel={() => setConfirm(null)}
      />
    </div>
  );
}

function DrawerBtn({
  label,
  tip,
  tourId,
  pulse,
  onClick,
}: {
  label: string;
  tip: string;
  tourId?: string;
  pulse?: boolean;
  onClick: () => void;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      title={tip}
      aria-label={tip}
      data-tour={tourId}
      className={pulse ? "drawer-btn-pulse" : undefined}
      style={{
        background: "transparent",
        border: "1px solid var(--border-default)",
        color: "var(--text-secondary)",
        padding: "4px 8px",
        fontSize: "var(--fs-sm)",
        borderRadius: "var(--r-sm)",
        cursor: "pointer",
        position: "relative",
      }}
    >
      {label}
    </button>
  );
}

function downloadUrl(url: string) {
  const a = document.createElement("a");
  a.href = url;
  a.rel = "noopener";
  document.body.appendChild(a);
  a.click();
  a.remove();
}

/**
 * ViewModeToggle (P.77.C2) — the header Simple/Advanced switch. Simple
 * (the default) shows the money-first core dashboard; Advanced adds the
 * statistics/internals panels. Persisted + synced via useViewMode.
 */
function ViewModeToggle() {
  const [mode, setMode] = useViewMode();
  const advanced = mode === "advanced";
  return (
    <button
      type="button"
      data-testid="view-mode-toggle"
      data-tour="view-toggle"
      onClick={() => setMode(advanced ? "simple" : "advanced")}
      title={
        advanced
          ? "Advanced view — showing every panel. Click for the clean Simple view."
          : "Simple view — the essentials. Click to show all advanced panels (statistics, bot thinking, attribution…)."
      }
      aria-pressed={advanced}
      style={{
        background: "transparent",
        border: "1px solid var(--border-default)",
        color: advanced ? "var(--cyan)" : "var(--text-secondary)",
        padding: "2px 8px",
        fontSize: "var(--fs-xs)",
        letterSpacing: "0.06em",
        textTransform: "uppercase",
        borderRadius: "999px",
        cursor: "pointer",
        flexShrink: 0,
      }}
    >
      {advanced ? "Advanced" : "Simple"}
    </button>
  );
}
