/**
 * LiveTitle — keeps `document.title` synced to live P&L + mode.
 *
 * P.38 — When the operator has the tab in the background while the
 * bot trades, the tab title is the only visible status. Format:
 *   "+$340 · TRA Trading"
 *   "-$22 · TRA Trading · DEMO"
 *   "▶ TRA Trading · DEMO" (nothing to show yet)
 *
 * P.99 — the figure is the same "today" the header shows: this system's
 * result by default, the whole account's move when Settings → Header P/L is
 * set to the whole account. An unknown or zero figure shows "▶".
 *
 * Renders nothing.
 */
import { useEffect } from "react";
import { useAccount } from "../../lib/hooks/useAccount";
import { useMode } from "../../lib/hooks/useMode";
import { usePnlScope } from "../../lib/hooks/usePnlScope";
import { useSystemPnl } from "../../lib/hooks/useSystemPnl";
import { fmtMoney } from "../../lib/format";

const BASE_TITLE = "TRA Trading";

export function LiveTitle() {
  const [scope] = usePnlScope();
  return scope === "account" ? <AccountTitle /> : <SystemTitle />;
}

function SystemTitle() {
  const { today } = useSystemPnl();
  useDocumentTitle(today);
  return null;
}

function AccountTitle() {
  const { data } = useAccount();
  useDocumentTitle(data?.available === true ? data.today_pnl : null);
  return null;
}

function useDocumentTitle(value: number | null): void {
  const { data: modeData } = useMode();
  const mode = (modeData?.current ?? "").toUpperCase();

  useEffect(() => {
    const modeSuffix = mode && mode !== "PAPER" ? ` · ${mode}` : "";
    const shown =
      value !== null && Number.isFinite(value) && Math.abs(value) >= 0.005;
    // `fmtMoney` already prepends "+" / "-"; don't double-prefix. Don't reset
    // on unmount either: the title should stay current while the app runs.
    document.title = shown
      ? `${fmtMoney(value)} · ${BASE_TITLE}${modeSuffix}`
      : `▶ ${BASE_TITLE}${modeSuffix}`;
  }, [value, mode]);
}
