/**
 * QuitAppPanel (P.78.A2) — "Quit TRA Trading" from inside the app.
 *
 * The standalone app window (P.77.A) made this necessary: closing the
 * window does NOT stop the bot — the engine keeps running in the system
 * tray — and until now the tray icon was the only quit path (a
 * discoverability gap for anyone who never notices the tray). This panel
 * states that behavior plainly and offers a real quit: a confirm-gated
 * POST /api/control/shutdown that flips the SAME shutdown lever the
 * tray's Quit item uses (audited server-side as APP_SHUTDOWN_VIA_UI).
 *
 * Mode-aware wording: quitting in PAPER/LIVE means open positions go
 * unmanaged until relaunch (bracket stop/target legs remain at the broker,
 * but max-hold and the risk loops stop) — the confirm dialog says so.
 */
import { useState } from "react";
import { useMutation } from "@tanstack/react-query";
import { api } from "../../lib/api";
import { useMode } from "../../lib/hooks/useMode";
import {
  useAutostart,
  useDisableAutostart,
} from "../../lib/hooks/useAutostart";
import { ConfirmModal } from "../chrome/ConfirmModal";

export function QuitAppPanel() {
  const { data: modeStatus } = useMode({ failFast: true });
  const mode = modeStatus?.current ?? "DEMO";
  const [confirmOpen, setConfirmOpen] = useState(false);
  // P.107 — a keep-alive task relaunches the app every 2 hours, so "quit"
  // is temporary and the dialog said the opposite. Read it, say it.
  const autostart = useAutostart();
  const disableAutostart = useDisableAutostart();
  const [confirmDisable, setConfirmDisable] = useState(false);
  const keepAlive = autostart.data?.enabled;

  const quit = useMutation({
    mutationFn: () =>
      api.post<{ status: string; ok: boolean }>("/api/control/shutdown", {
        confirm: "QUIT",
      }),
  });

  const realMoneyish = mode === "PAPER" || mode === "LIVE";

  if (quit.isSuccess) {
    // The server is draining; further API calls will start failing, so
    // replace the panel with a terminal message instead of a live control.
    return (
      <div style={panelStyle}>
        <div style={headerStyle}>Quit TRA Trading</div>
        <p role="status" style={{ ...bodyStyle, color: "var(--pos)" }}>
          ✓ TRA Trading has quit — the engine is shutting down. You can
          close this window now.
        </p>
      </div>
    );
  }

  return (
    <div style={panelStyle} data-testid="quit-app-panel">
      <div style={headerStyle}>Quit TRA Trading</div>
      <p style={bodyStyle}>
        Closing this window does <strong>not</strong> stop the bot — the
        engine keeps running in the system tray. To stop it, use the tray
        icon&apos;s Quit, or the button below.
      </p>
      <button
        type="button"
        onClick={() => setConfirmOpen(true)}
        disabled={quit.isPending}
        title="Stop the engine and quit the app (same as the tray's Quit)"
      >
        {quit.isPending ? "Quitting…" : "Quit TRA Trading"}
      </button>
      {quit.isError ? (
        <span
          role="alert"
          style={{
            marginLeft: "var(--sp-2)",
            color: "var(--neg)",
            fontSize: "var(--fs-xs)",
          }}
        >
          Quit failed — use the system-tray icon instead.
        </span>
      ) : null}

      {/* P.107 — the installer changed this PC's login behaviour and the
          app never said so. Two Windows tasks (logon + every 2 hours) plus
          a Startup shortcut relaunch the exe; the 2-hourly one undoes a
          deliberate Quit. Status + an off switch, where Quit is. */}
      <div
        data-testid="autostart-status"
        style={{
          marginTop: "var(--sp-3)",
          paddingTop: "var(--sp-2)",
          borderTop: "1px dashed var(--border-subtle)",
          fontSize: "var(--fs-xs)",
          color: "var(--text-secondary)",
          lineHeight: "var(--lh-relaxed)",
        }}
      >
        <strong style={{ color: "var(--text-primary)" }}>
          Start automatically
        </strong>
        <br />
        {autostart.isLoading ? (
          "Checking…"
        ) : autostart.isError ? (
          <span style={{ color: "var(--text-tertiary)" }}>
            Could not check — this build may not report it.
          </span>
        ) : keepAlive === null ? (
          <span style={{ color: "var(--text-tertiary)" }}>
            Could not read the Windows task scheduler, so this may be on. It
            is not safe to assume the app will stay closed.
          </span>
        ) : keepAlive ? (
          <>
            <span style={{ color: "var(--warn)" }}>ON.</span>{" "}
            {autostart.data?.note}
            {autostart.data?.tasks
              ?.filter((t) => t.registered && t.next_run)
              .map((t) => (
                <div key={t.name} style={{ color: "var(--text-tertiary)" }}>
                  {t.name} — next run {t.next_run}
                </div>
              ))}
            <div style={{ marginTop: "var(--sp-2)" }}>
              <button
                type="button"
                data-testid="autostart-disable"
                onClick={() => setConfirmDisable(true)}
                disabled={disableAutostart.isPending}
              >
                {disableAutostart.isPending
                  ? "Turning off…"
                  : "Turn off the keep-alive"}
              </button>
              {disableAutostart.data ? (
                <span
                  role="status"
                  style={{
                    marginLeft: "var(--sp-2)",
                    color: disableAutostart.data.ok
                      ? "var(--pos)"
                      : "var(--neg)",
                  }}
                >
                  {disableAutostart.data.ok ? "✓ " : "✗ "}
                  {disableAutostart.data.note}
                </span>
              ) : null}
              {disableAutostart.isError ? (
                <span
                  role="alert"
                  style={{ marginLeft: "var(--sp-2)", color: "var(--neg)" }}
                >
                  Could not remove the tasks.
                </span>
              ) : null}
            </div>
          </>
        ) : (
          <>OFF — nothing on this PC relaunches the app on its own.</>
        )}
      </div>

      <ConfirmModal
        open={confirmDisable}
        title="Turn off the keep-alive?"
        confirmLabel="Turn it off"
        body={
          <span>
            This removes the two Windows scheduled tasks that relaunch TRA
            Trading at sign-in and every two hours. After this, the app only
            runs when you start it — including after a crash or a Windows
            update reboot, when nothing will bring it back. The action is
            audited.
          </span>
        }
        onConfirm={() => {
          setConfirmDisable(false);
          disableAutostart.mutate();
        }}
        onCancel={() => setConfirmDisable(false)}
      />

      <ConfirmModal
        open={confirmOpen}
        title="Quit TRA Trading?"
        body={
          <span>
            This stops the engine and quits the whole app (same as the
            tray&apos;s Quit).{" "}
            {realMoneyish ? (
              <>
                You are in <strong>{mode}</strong> mode: any open positions
                stay at the broker with their protective stop/target orders,
                but the bot stops managing them (max-hold exits, risk
                checks) until it starts again.
              </>
            ) : (
              <>The bot will stop trading until it starts again.</>
            )}{" "}
            {/* P.107 — "until you relaunch it" was FALSE while the
                installer's keep-alive task is registered: the 2-hourly
                trigger relaunches the app on its own, so a deliberate
                quit is undone silently, and no screen in the app had ever
                mentioned that the task existed. */}
            {keepAlive === true ? (
              <strong style={{ color: "var(--warn)" }}>
                {autostart.data?.relaunches_while_signed_in
                  ? "Note: a keep-alive task on this PC will start the app again within two hours, even while you stay signed in."
                  : "Note: this PC is set to open the app at your next sign-in, so it will not stay closed past then."}{" "}
                If you want it to STAY stopped, use the kill switch — that
                persists across restarts — or turn the auto-start off just
                below.
              </strong>
            ) : keepAlive === null ? (
              <span style={{ color: "var(--text-tertiary)" }}>
                (Could not check whether a keep-alive task is registered, so
                the app may start itself again.)
              </span>
            ) : null}
          </span>
        }
        confirmLabel="Quit"
        destructive
        onConfirm={() => {
          setConfirmOpen(false);
          quit.mutate();
        }}
        onCancel={() => setConfirmOpen(false)}
      />
    </div>
  );
}

const panelStyle: React.CSSProperties = {
  marginTop: "var(--sp-3)",
  padding: "var(--sp-3)",
  border: "1px solid var(--border-subtle)",
  borderRadius: "var(--r-sm)",
  background: "var(--bg-app)",
};

const headerStyle: React.CSSProperties = {
  color: "var(--text-tertiary)",
  fontSize: "var(--fs-xs)",
  letterSpacing: "0.06em",
  textTransform: "uppercase",
  marginBottom: "var(--sp-2)",
};

const bodyStyle: React.CSSProperties = {
  color: "var(--text-tertiary)",
  fontSize: "var(--fs-xs)",
  margin: "0 0 var(--sp-2) 0",
  lineHeight: 1.5,
};
