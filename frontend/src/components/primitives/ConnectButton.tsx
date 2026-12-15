/**
 * ConnectButton — pill-style "Connect [service] →" CTA used by every
 * dashboard card that depends on an external API key.
 *
 * Per pivot plan §P.34 + §P.58. Click dispatches a `tra:open-drawer`
 * event with the service-specific field name so the Settings drawer
 * opens pre-focused on the right input.
 */
import type { CSSProperties } from "react";

export type ConnectService =
  | "alpaca"
  | "anthropic"
  | "finnhub"
  | "polygon_news"
  | "slack";

interface ServiceInfo {
  emoji: string;
  name: string;
  field: string;
  /** One-line "what does this unlock" pitch shown in the title attribute. */
  unlocks: string;
}

const SERVICE_INFO: Record<ConnectService, ServiceInfo> = {
  alpaca: {
    emoji: "📡",
    name: "Alpaca",
    field: "alpaca_key",
    unlocks:
      "Trade your own paper account — required for LIVE (the built-in shared key already covers PAPER)",
  },
  anthropic: {
    emoji: "🤖",
    name: "Anthropic",
    field: "anthropic_key",
    unlocks: "LLM event-driven strategy + Tier-4 self-refine + daily report",
  },
  finnhub: {
    emoji: "📰",
    name: "Finnhub",
    field: "finnhub_key",
    unlocks: "Real-time quotes + news + earnings calendar",
  },
  polygon_news: {
    emoji: "📰",
    name: "Polygon News",
    field: "polygon_news_key",
    unlocks: "Higher-quality news classification (alternative to Finnhub)",
  },
  slack: {
    emoji: "🔔",
    name: "Slack",
    field: "slack_alerts_webhook",
    unlocks: "Breaker fires + kill-switch + drift alerts routed to your channel",
  },
};

export interface ConnectButtonProps {
  service: ConnectService;
  /** Override the call-to-action text. Default: "Connect [name] →" */
  label?: string;
  /** Compact rendering (icon only) for tight grid cells. */
  compact?: boolean;
  /** Tone — "info" (default cyan) or "warn" (amber, for required-but-
   * missing creds in a card flagged as gated). */
  tone?: "info" | "warn";
}

export function ConnectButton({
  service,
  label,
  compact = false,
  tone = "info",
}: ConnectButtonProps) {
  const info = SERVICE_INFO[service];
  const text = label ?? `Connect ${info.name} →`;
  const color = tone === "warn" ? "var(--amber)" : "var(--cyan)";
  const bg =
    tone === "warn"
      ? "rgba(231,167,33,0.10)"
      : "rgba(74,214,255,0.10)";

  const style: CSSProperties = {
    display: "inline-flex",
    alignItems: "center",
    gap: compact ? 4 : 6,
    background: bg,
    border: `1px solid ${color}`,
    color,
    padding: compact ? "2px 6px" : "3px 10px",
    fontSize: "var(--fs-xs)",
    fontWeight: 600,
    letterSpacing: "0.04em",
    borderRadius: "var(--r-sm)",
    cursor: "pointer",
    whiteSpace: "nowrap",
    fontFamily: "inherit",
  };

  return (
    <button
      type="button"
      onClick={() => {
        window.dispatchEvent(
          new CustomEvent("tra:open-drawer", {
            detail: { drawer: "settings", focusField: info.field },
          }),
        );
      }}
      title={`${info.name}: ${info.unlocks} — opens Settings drawer.`}
      aria-label={`Connect ${info.name} (opens Settings drawer)`}
      style={style}
    >
      <span style={{ fontSize: compact ? 11 : 13 }}>{info.emoji}</span>
      {!compact && <span>{text}</span>}
    </button>
  );
}
