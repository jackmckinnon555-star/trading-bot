/**
 * SessionChecklistCard (P.101 H) — the pre-session checklist: what needs the
 * operator's eyes first, then health, LIVE readiness, day-trade room, things
 * expiring within 24h, open positions, earnings for held names, the market
 * read and today's timeline (platform events + strategy entry windows).
 *
 * Every block is `{ok, data, error}`: a block that couldn't be read says so
 * in its own section instead of hiding the rest. Reading only — the two
 * buttons rebuild the brief and stamp it as reviewed.
 */
import type { CSSProperties, ReactNode } from "react";

import { Panel, Pill } from "../primitives";
import type { PillVariant } from "../primitives";
import {
  useAcknowledgeSessionBrief,
  useRefreshSessionBrief,
  useSessionBrief,
} from "../../lib/hooks/useP101";
import { fmtAmount, fmtDuration, fmtRegime } from "../../lib/format";
import type {
  BriefBlock,
  BriefStrategyWindow,
  SessionBrief,
} from "../../types/p101";

const DASH = "—";

function localTime(iso: string | null | undefined): string {
  if (!iso) return DASH;
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return DASH;
  return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

/** Time only when the moment is today; weekday + date otherwise (a 7-day
 *  kill flag used to read "expires at 16:00" as if it were today). */
function localWhen(iso: string | null | undefined): string {
  if (!iso) return DASH;
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return DASH;
  const t = d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  if (d.toDateString() === new Date().toDateString()) return t;
  return `${d.toLocaleDateString([], { weekday: "short", month: "short", day: "numeric" })} ${t}`;
}

/** P.101 review S1 — the push watermark records what actually happened. */
export function pushStateText(state: string): string {
  switch (state) {
    case "sent":
      return "delivered";
    case "no_channel":
      return "not pushed (no alert channel set up)";
    case "send_failed":
      return "push refused — will retry";
    case "send_unconfirmed":
      return "push not confirmed";
    case "sending":
      return "interrupted while sending";
    default:
      return state;
  }
}

function yesNo(v: boolean | null | undefined): string {
  if (v === true) return "yes";
  if (v === false) return "no";
  return DASH;
}

function numOrDash(v: number | null | undefined): string {
  return typeof v === "number" && Number.isFinite(v) ? String(v) : DASH;
}

const dim: CSSProperties = { color: "var(--text-tertiary)" };
const mono: CSSProperties = {
  fontFamily: "var(--font-mono)",
  fontSize: "var(--fs-xs)",
};
const listStyle: CSSProperties = {
  margin: 0,
  paddingLeft: "1.2em",
  fontSize: "var(--fs-xs)",
};

const buttonStyle: CSSProperties = {
  font: "inherit",
  fontSize: "var(--fs-xs)",
  padding: "2px 8px",
  borderRadius: "var(--r-sm)",
  border: "1px solid var(--border-subtle)",
  background: "var(--bg-panel-elevated)",
  color: "var(--text-secondary)",
  cursor: "pointer",
};

function Section<T>({
  title,
  block,
  children,
}: {
  title: string;
  block: BriefBlock<T> | undefined;
  children: (data: T) => ReactNode;
}) {
  return (
    <div
      style={{
        paddingTop: "var(--sp-2)",
        marginTop: "var(--sp-2)",
        borderTop: "1px solid var(--border-subtle)",
      }}
    >
      <div
        style={{
          fontSize: "var(--fs-xs)",
          color: "var(--text-tertiary)",
          textTransform: "uppercase",
          letterSpacing: "0.04em",
          marginBottom: 2,
        }}
      >
        {title}
      </div>
      {block?.data != null && children(block.data)}
      {block?.error && (
        <div style={{ fontSize: "var(--fs-xs)", color: "var(--amber)" }}>
          Couldn't read: {block.error}
        </div>
      )}
      {!block && <div style={{ ...mono, ...dim }}>{DASH} not reported</div>}
    </div>
  );
}

function healthVariant(overall: string | null | undefined): PillVariant {
  const o = (overall ?? "").toLowerCase();
  if (o === "green" || o === "ok") return "ok";
  if (o === "red" || o === "err" || o === "error") return "err";
  if (o === "amber" || o === "yellow" || o === "warn") return "warn";
  return "neutral";
}

function windowText(w: BriefStrategyWindow): string {
  if (w.kind === "event_driven") {
    return w.end_et ? `event-driven, flat by ${w.end_et} ET` : "event-driven";
  }
  if (w.kind === "undeclared") return "undeclared";
  return `${w.start_et ?? DASH}–${w.end_et ?? DASH} ET`;
}

function Body({ brief }: { brief: SessionBrief }) {
  const b = brief.blocks;
  return (
    <>
      <div data-testid="session-attention">
        {brief.attention.length === 0 ? (
          <div style={{ color: "var(--pos)" }}>Nothing needs attention.</div>
        ) : (
          <ul style={{ ...listStyle, fontSize: "var(--fs-sm)", color: "var(--amber)" }}>
            {brief.attention.map((a) => (
              <li key={a}>{a}</li>
            ))}
          </ul>
        )}
      </div>

      <Section title="Health" block={b.health}>
        {(h) => (
          <div style={{ fontSize: "var(--fs-xs)" }}>
            <div style={{ display: "flex", gap: "var(--sp-2)", flexWrap: "wrap", alignItems: "center" }}>
              <Pill variant={healthVariant(h.overall)}>{h.overall ?? DASH}</Pill>
              <span style={mono}>
                engine running {yesNo(h.engine_running)} · paused{" "}
                {yesNo(h.paused)} · kill switch {yesNo(h.kill_switch_engaged)}
                {h.breaker_tier ? ` · breaker ${h.breaker_tier}` : ""}
              </span>
            </div>
            {h.reasons && h.reasons.length > 0 && (
              <ul style={listStyle}>
                {h.reasons.map((r) => (
                  <li key={r}>{r}</li>
                ))}
              </ul>
            )}
            <div style={{ ...mono, ...dim }}>
              data {h.data_source ?? DASH}
              {h.feed_degraded ? " (degraded)" : ""} · strategies armed{" "}
              {numOrDash(h.strategies_armed)} · open incidents{" "}
              {numOrDash(h.open_incidents)}
            </div>
            {h.kill_switch_engaged && h.kill_reason_decoded && (
              <div>{h.kill_reason_decoded}</div>
            )}
            {h.idle_detail && <div style={dim}>{h.idle_detail}</div>}
          </div>
        )}
      </Section>

      <Section title="LIVE readiness" block={b.readiness}>
        {(r) =>
          r.applies ? (
            <div style={{ fontSize: "var(--fs-xs)" }}>
              <div style={mono}>
                connect ready {yesNo(r.connect_ready)} · orders ready{" "}
                {yesNo(r.orders_ready)} · LIVE strategies enabled{" "}
                {numOrDash(r.enabled_live_count)} · alerts verified{" "}
                {yesNo(r.alerts_ok)}
              </div>
              {r.blockers && r.blockers.length > 0 && (
                <ul style={listStyle}>
                  {r.blockers.map((x) => (
                    <li key={x}>{x}</li>
                  ))}
                </ul>
              )}
            </div>
          ) : (
            <div style={{ fontSize: "var(--fs-xs)", ...dim }}>
              {r.note ?? "Doesn't apply in this mode."}
            </div>
          )
        }
      </Section>

      <Section title="Day trades" block={b.pdt}>
        {(p) =>
          p.applies ? (
            <div style={{ fontSize: "var(--fs-xs)" }}>
              <div style={mono}>
                headroom {numOrDash(p.headroom)} of {numOrDash(p.max_day_trades)}{" "}
                · count {numOrDash(p.count)}
                {p.count_source ? ` (${p.count_source})` : ""} · pending{" "}
                {numOrDash(p.pending)}
                {p.window ? ` · ${p.window}` : ""}
              </div>
              {p.block_reason && <div style={{ color: "var(--amber)" }}>{p.block_reason}</div>}
            </div>
          ) : (
            <div style={{ fontSize: "var(--fs-xs)", ...dim }}>
              {p.note ??
                (p.rule_active === false
                  ? "The day-trade rule is turned off in config."
                  : "The day-trade rule doesn't apply to this account right now.")}
            </div>
          )
        }
      </Section>

      <Section title="Expiring soon / active locks" block={b.expiring}>
        {(e) =>
          e.items.length === 0 ? (
            <div style={{ fontSize: "var(--fs-xs)", ...dim }}>
              Nothing expires in the next 24 hours.
            </div>
          ) : (
            <ul style={listStyle}>
              {e.items.map((it) => (
                <li key={it.key}>
                  {it.label}{" "}
                  {it.key === "kill_flag" && !it.expired
                    ? "active until"
                    : it.expired
                      ? "expired"
                      : "expires"}{" "}
                  {localWhen(it.expires_at)}
                  {it.note ? <span style={dim}> · {it.note}</span> : null}
                </li>
              ))}
            </ul>
          )
        }
      </Section>

      <Section title="Open positions" block={b.positions}>
        {(p) => (
          <div style={{ fontSize: "var(--fs-xs)" }}>
            <div style={mono}>
              {p.n_priced + p.n_unpriced} open · {p.n_unpriced} without a broker
              price · gross exposure {fmtAmount(p.gross_exposure)}
            </div>
            {p.positions.length > 0 && (
              <div style={{ ...mono, ...dim }}>
                {p.positions.map((x) => x.symbol).join(", ")}
              </div>
            )}
            {!p.broker_read_ok && (
              <div style={{ color: "var(--amber)" }}>
                Broker read failed{p.error ? `: ${p.error}` : ""}.
              </div>
            )}
          </div>
        )}
      </Section>

      <Section
        title={
          typeof b.earnings?.data?.lookahead_days === "number"
            ? `Earnings in the next ${b.earnings.data.lookahead_days} days`
            : "Earnings"
        }
        block={b.earnings}
      >
        {(e) => (
          <div style={{ fontSize: "var(--fs-xs)" }}>
            {e.items.length === 0 ? (
              <div style={dim}>{e.note ?? "None found for held names."}</div>
            ) : (
              <ul style={listStyle}>
                {e.items.map((it) => (
                  <li key={`${it.symbol}-${it.date}`}>
                    {it.symbol} {it.date} ({it.hour || "time unknown"})
                  </li>
                ))}
              </ul>
            )}
            {e.source && <div style={dim}>Source: {e.source}</div>}
          </div>
        )}
      </Section>

      <Section title="Market" block={b.market}>
        {(m) => {
          const reg = fmtRegime(m.regime);
          return (
            <div style={mono}>
              regime <span title={reg.title}>{reg.label}</span> · VIX{" "}
              {m.vix
                ? `${m.vix.value.toFixed(2)} (read ${fmtDuration(m.vix.age_s)} ago)`
                : `${DASH} not read yet`}
            </div>
          );
        }}
      </Section>

      <Section title="Today's timeline" block={b.schedule}>
        {(s) => (
          <div style={{ fontSize: "var(--fs-xs)" }}>
            <div style={mono}>
              Market {s.clock.is_open ? "open" : "closed"} · clock from{" "}
              {s.clock.source === "broker" ? "the broker" : "the wall clock"}
              {s.clock.next_open ? ` · next open ${localTime(s.clock.next_open)}` : ""}
              {s.clock.next_close ? ` · next close ${localTime(s.clock.next_close)}` : ""}
            </div>
            {s.clock.source === "wall_clock" && s.clock.caveat && (
              <div style={{ color: "var(--amber)" }}>{s.clock.caveat}</div>
            )}
            {s.events.length > 0 && (
              <ul style={{ ...listStyle, ...mono }}>
                {s.events.map((ev) => (
                  <li key={`${ev.event}-${ev.at}`}>
                    {localTime(ev.at)} {ev.label}
                  </li>
                ))}
              </ul>
            )}
            {s.strategies.length > 0 && (
              <>
                <div style={{ ...dim, marginTop: 4 }}>Strategy entry windows</div>
                <ul style={{ ...listStyle, ...mono }}>
                  {s.strategies.map((w) => (
                    <li
                      key={w.strategy_id}
                      style={w.enabled ? undefined : { opacity: 0.5 }}
                    >
                      {w.strategy_id} {windowText(w)}
                      {w.enabled ? "" : " (disabled)"}
                      {w.note ? <span style={dim}> · {w.note}</span> : null}
                    </li>
                  ))}
                </ul>
              </>
            )}
          </div>
        )}
      </Section>
    </>
  );
}

export function SessionChecklistCard() {
  const { data, error, isLoading } = useSessionBrief();
  const refresh = useRefreshSessionBrief();
  const ack = useAcknowledgeSessionBrief();

  let body: ReactNode;
  if (isLoading && !data) {
    body = <span style={dim}>Loading…</span>;
  } else if (error && !data) {
    body = <span style={dim}>Waiting for backend…</span>;
  } else if (!data) {
    body = null;
  } else {
    const lastPush = data.push.last;
    body = (
      <>
        <Body brief={data} />
        <div
          style={{
            marginTop: "var(--sp-3)",
            paddingTop: "var(--sp-2)",
            borderTop: "1px solid var(--border-subtle)",
            display: "flex",
            gap: "var(--sp-2)",
            flexWrap: "wrap",
            alignItems: "center",
            fontSize: "var(--fs-xs)",
          }}
        >
          <span style={dim}>
            Push: {data.push.enabled ? `daily at ${data.push.at_et} ET` : "off"}
            {lastPush
              ? ` · ${lastPush.date}: ${pushStateText(lastPush.state)} at ${localTime(lastPush.at)}`
              : " · none sent yet"}
          </span>
          <span style={{ ...dim }}>
            Built {localTime(data.generated_at)}
            {data.mode ? ` · ${data.mode}` : ""}
          </span>
          <span style={{ marginLeft: "auto", display: "inline-flex", gap: "var(--sp-2)", alignItems: "center" }}>
            <button
              type="button"
              style={buttonStyle}
              disabled={refresh.isPending}
              onClick={() => refresh.mutate()}
            >
              {refresh.isPending ? "Refreshing…" : "Refresh"}
            </button>
            {data.acknowledged ? (
              <span style={{ color: "var(--pos)" }}>
                Reviewed at {localTime(data.acknowledged.at)}
              </span>
            ) : (
              <button
                type="button"
                style={buttonStyle}
                disabled={ack.isPending}
                onClick={() => ack.mutate(data.session_date)}
              >
                Mark reviewed
              </button>
            )}
          </span>
        </div>
        {refresh.error && (
          <div style={{ fontSize: "var(--fs-xs)", color: "var(--amber)" }}>
            {(refresh.error as Error).message}
          </div>
        )}
        {ack.error && (
          <div style={{ fontSize: "var(--fs-xs)", color: "var(--amber)" }}>
            {(ack.error as Error).message}
          </div>
        )}
      </>
    );
  }

  return (
    <Panel
      title={
        data?.session_date
          ? `BEFORE THE OPEN · ${data.session_date}`
          : "BEFORE THE OPEN"
      }
    >
      <div
        data-testid="session-checklist-card"
        style={{
          padding: "var(--sp-2) var(--sp-3)",
          fontSize: "var(--fs-sm)",
          lineHeight: 1.5,
          color: "var(--text-secondary)",
        }}
      >
        {body}
      </div>
    </Panel>
  );
}
