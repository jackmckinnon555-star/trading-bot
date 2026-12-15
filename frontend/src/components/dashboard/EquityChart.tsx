/**
 * EquityChart — the dashboard's equity curve.
 *
 * P.56 — primary source is the REAL account-equity curve (account
 * equity − baseline over time, from persisted snapshots via
 * `/api/analytics/equity-curve?series=account`). This reflects the
 * actual broker account and never goes blank after the close. When no
 * account curve is available yet (cold boot / no broker), it falls
 * back to the legacy today-only trade reconstruction from
 * `/api/trades` so something still renders.
 *
 * Uses the existing `EquityCurveLightweight` chart in single-series mode
 * (legacy `data: LwEquityPoint[]`) so we keep the same library + theme.
 */
import { useMemo } from "react";
import { Panel, Pill } from "../primitives";
import { EmptyHint } from "../primitives/EmptyHint";
import { RefetchHint } from "../primitives/RefetchHint";
import { EquityCurveLightweight } from "../charts/EquityCurveLightweight";
import type { LwEquityPoint } from "../charts/EquityCurveLightweight";
import { useTrades } from "../../lib/hooks/useTrades";
import { useEquityCurve } from "../../lib/hooks/useEquityCurve";
import { useAccount } from "../../lib/hooks/useAccount";
import { fmtMoney, signClass } from "../../lib/format";

export function EquityChart() {
  const { data, error, isLoading, isFetching, refetch } = useTrades(
    { limit: 500 },
    { refetchIntervalMs: 4000 },
  );
  // P.56 — the real account-equity curve (total P&L over time).
  const { data: accountCurve } = useEquityCurve("all", "account");
  // P.99 — every P&L headline now shows this system by default; this curve
  // is the whole broker account's, so its title says so (and says when
  // other installs share the key).
  const { data: acct } = useAccount();

  const account = useMemo(() => {
    const pts = accountCurve ?? [];
    let pk = -Infinity;
    let tr = Infinity;
    const out: LwEquityPoint[] = [];
    for (const p of pts) {
      pk = Math.max(pk, p.bot);
      tr = Math.min(tr, p.bot);
      out.push({
        ts: p.ts,
        equity: p.bot,
        drawdown: Math.round(Math.min(0, p.bot - pk) * 100) / 100,
      });
    }
    const last = out.length ? out[out.length - 1] : undefined;
    return {
      series: out,
      totalPnl: last ? last.equity : 0,
      peak: out.length ? pk : 0,
      trough: out.length ? tr : 0,
    };
  }, [accountCurve]);

  const trade = useMemo(() => {
    const trades = data ?? [];
    const events: { ts: string; pnl: number }[] = [];
    for (const t of trades) {
      // Closed trade — realized P&L at exit_time.
      if (
        t.status === "CLOSED"
        && t.exit_time
        && typeof t.pnl === "number"
        && Number.isFinite(t.pnl)
      ) {
        events.push({ ts: t.exit_time, pnl: t.pnl });
      }
    }
    // Today only — filter to events at-or-after midnight local.
    const startOfDay = new Date(
      new Date().getFullYear(),
      new Date().getMonth(),
      new Date().getDate(),
    ).getTime();
    const todays = events.filter(
      (e) => new Date(e.ts).getTime() >= startOfDay,
    );
    todays.sort((a, b) => new Date(a.ts).getTime() - new Date(b.ts).getTime());

    let cum = 0;
    let pk = 0;
    let tr = 0;
    const out: LwEquityPoint[] = [{
      ts: new Date(startOfDay).toISOString(),
      equity: 0,
      drawdown: 0,
    }];
    for (const e of todays) {
      cum += e.pnl;
      pk = Math.max(pk, cum);
      tr = Math.min(tr, cum);
      out.push({
        ts: e.ts,
        equity: Math.round(cum * 100) / 100,
        drawdown: Math.round(Math.min(0, cum - pk) * 100) / 100,
      });
    }
    return { series: out, totalPnl: cum, peak: pk, trough: tr };
  }, [data]);

  // Prefer the real account curve; fall back to today's trade curve.
  const useAccountCurve = account.series.length >= 2;
  const { series, totalPnl, peak, trough } = useAccountCurve
    ? account
    : trade;
  const tone = totalPnl >= 0 ? "ok" : "err";

  return (
    <Panel
      title={
        useAccountCurve
          ? `EQUITY CURVE — WHOLE ACCOUNT${acct?.shared_key ? " (SHARED)" : ""}`
          : "EQUITY CURVE — TODAY"
      }
      meta={
        <span style={{ display: "inline-flex", gap: 6, alignItems: "baseline" }}>
          <Pill variant={error ? "err" : tone} dot>
            {/* P.46.C.4 — replace opaque "…" with descriptive labels. */}
            {error
              ? "OFFLINE"
              : isLoading
              ? "loading…"
              : isFetching
              ? "refreshing…"
              : `${series.length - 1} trades`}
          </Pill>
          <span
            className={`num ${signClass(totalPnl)}`}
            style={{
              fontFamily: "var(--font-mono)",
              fontSize: "var(--fs-sm)",
              fontWeight: 700,
            }}
          >
            {fmtMoney(totalPnl)}
          </span>
        </span>
      }
    >
      {series.length <= 1 ? (
        error ? (
          <RefetchHint
            message="Waiting for backend… (auto-retries every 4s)"
            onRetry={() => refetch()}
            pending={isFetching}
          />
        ) : (
          <EmptyHint
            summary="No closed trades yet today. Curve draws as positions close."
            ctaKey="l"
            ctaLabel="Strategy Lab"
            trailing="— enable a strategy to start the day's first fills."
          />
        )
      ) : (
        <div data-equity-chart style={{ height: 200 }}>
          <EquityCurveLightweight data={series} height={200} />
          <div
            style={{
              display: "flex",
              gap: "var(--sp-3)",
              marginTop: 4,
              fontFamily: "var(--font-mono)",
              fontSize: "var(--fs-xs)",
              color: "var(--text-tertiary)",
            }}
          >
            <span>
              PEAK <span className="num num-pos">{fmtMoney(peak)}</span>
            </span>
            <span>
              TROUGH <span className="num num-neg">{fmtMoney(trough)}</span>
            </span>
            <span>
              SPAN{" "}
              <span className="num">
                {fmtMoney(peak - trough)}
              </span>
            </span>
          </div>
        </div>
      )}
    </Panel>
  );
}

