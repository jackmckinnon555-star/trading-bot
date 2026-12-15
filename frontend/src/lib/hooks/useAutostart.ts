/**
 * useAutostart (P.107) — the host login behaviour this app installed.
 *
 * The installer registers two Windows Task Scheduler jobs (`TRA Trading
 * Keep-Alive` at logon and `… (2h)` every two hours), both launching the
 * exe with `--no-browser`. The 2-hourly one is an UNCONDITIONAL relaunch,
 * so a deliberate Quit is undone within two hours — while the Quit dialog
 * said the bot "will stop trading until you relaunch it".
 *
 * Grep found no reference to autostart or keep-alive anywhere in the app
 * before this: no status, no explanation, no off switch. A change to the
 * host's login behaviour has to be visible in the app that made it.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { api } from "../api";

export interface AutostartTask {
  name: string;
  /** null = the scheduler could not be read — never rendered as "off". */
  registered: boolean | null;
  next_run: string | null;
  status: string | null;
  error: string | null;
}

export interface AutostartStatus {
  status: "ok";
  platform: string;
  tasks: AutostartTask[];
  startup_shortcut: {
    present: boolean | null;
    path: string | null;
    error: string | null;
  };
  /** null = unknown (unreadable scheduler), not "disabled". */
  enabled: boolean | null;
  /**
   * True only when something relaunches the app WITHOUT a sign-in (a
   * keep-alive task). That is what makes a deliberate Quit temporary
   * within hours; a Startup shortcut alone only acts at next logon.
   */
  relaunches_while_signed_in?: boolean | null;
  note: string;
}

export const AUTOSTART_KEY = ["ops", "autostart"] as const;

export function useAutostart(opts: { enabled?: boolean } = {}) {
  return useQuery<AutostartStatus>({
    queryKey: AUTOSTART_KEY,
    queryFn: () => api.get<AutostartStatus>("/api/ops/autostart"),
    enabled: opts.enabled ?? true,
    // Shelling out to schtasks is not free and this changes ~never.
    staleTime: 60_000,
    refetchInterval: false,
    retry: 0,
  });
}

export function useDisableAutostart() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () =>
      api.post<{ ok: boolean; removed: string[]; failed: string[]; note: string }>(
        "/api/ops/autostart/disable",
        { confirm: true },
      ),
    onSettled: () => {
      void qc.invalidateQueries({ queryKey: AUTOSTART_KEY });
    },
  });
}
