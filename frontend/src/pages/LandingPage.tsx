/**
 * LandingPage — first-launch screen when no Alpaca creds are configured.
 *
 * Per pivot plan §T1.0.4. Three buttons:
 *   1. Try Demo (no signup)         → POST /api/mode/demo, reload
 *   2. Connect Alpaca paper         → /onboarding (existing wizard)
 *   3. Skip — explore empty dashboard → just navigate to /
 *
 * Replaces the auto-redirect-to-onboarding for fresh users.
 */
import { useNavigate } from "react-router-dom";
import { useSwitchMode } from "../lib/hooks/useMode";
import { BrandMark } from "../components/chrome/BrandMark";

export default function LandingPage() {
  const navigate = useNavigate();
  const switchMode = useSwitchMode();

  const tryDemo = async () => {
    try {
      await switchMode.mutateAsync("DEMO");
      // Hard reload so freshly-rebuilt broker stack is what the SPA sees.
      window.location.assign("/");
    } catch {
      // Fall through to error state below.
    }
  };

  const connectAlpaca = () => navigate("/onboarding");
  const skip = () => navigate("/");

  return (
    <div
      style={{
        minHeight: "100vh",
        display: "flex",
        alignItems: "center",
        justifyContent: "center",
        background: "var(--bg-app)",
        fontFamily: "var(--font-mono)",
        padding: "var(--sp-6)",
      }}
    >
      <div
        style={{
          maxWidth: 720,
          width: "100%",
          textAlign: "center",
        }}
      >
        <div
          style={{
            display: "flex",
            alignItems: "center",
            justifyContent: "center",
            gap: 10,
            color: "var(--text-tertiary)",
            fontSize: "var(--fs-xs)",
            letterSpacing: "0.20em",
            textTransform: "uppercase",
            marginBottom: "var(--sp-3)",
          }}
        >
          <BrandMark size={32} />
          TRA Trading
        </div>
        <h1
          style={{
            fontSize: "var(--fs-2xl, 32px)",
            color: "var(--text-primary)",
            margin: 0,
            marginBottom: "var(--sp-3)",
            letterSpacing: "-0.02em",
            lineHeight: 1.15,
            fontWeight: 600,
          }}
        >
          Disciplined retail trading platform.
        </h1>
        <p
          style={{
            color: "var(--text-secondary)",
            fontSize: "var(--fs-sm)",
            lineHeight: 1.6,
            margin: 0,
            marginBottom: "var(--sp-6)",
            maxWidth: 580,
            marginLeft: "auto",
            marginRight: "auto",
          }}
        >
          Multi-strategy orchestrator with cost-honest accounting,
          regime-aware sizing, and a hash-chained audit log. Choose how
          you want to start:
        </p>

        <div
          style={{
            display: "grid",
            gridTemplateColumns: "1fr 1fr 1fr",
            gap: "var(--sp-3)",
            marginBottom: "var(--sp-6)",
          }}
        >
          <Card
            badge="DEMO"
            badgeColor="var(--amber)"
            title="Try Demo"
            subtitle="Virtual fills · no signup"
            description="Same orchestrator as live, with virtual fills + virtual money. Real strategies running on real-time market data (built-in Alpaca feed). Best for getting a feel."
            cta={switchMode.isPending ? "STARTING…" : "START DEMO"}
            onClick={tryDemo}
            disabled={switchMode.isPending}
          />
          <Card
            badge="PAPER"
            badgeColor="var(--info, #4a9eff)"
            title="Connect Alpaca paper"
            subtitle="Real fills, fake money"
            description="PAPER works out of the box via the built-in shared paper key — connect your own free Alpaca paper account to trade your own. Trades execute against IEX (Basic) or full SIP (Algo Trader Plus)."
            cta="CONNECT"
            onClick={connectAlpaca}
            disabled={switchMode.isPending}
          />
          <Card
            badge="EMPTY"
            badgeColor="var(--text-tertiary)"
            title="Skip"
            subtitle="Explore the dashboard"
            description="No mode selected. Charts and tables will be empty until you connect a broker or start demo mode."
            cta="EXPLORE"
            onClick={skip}
            disabled={switchMode.isPending}
          />
        </div>

        {switchMode.isError && (
          <div
            role="alert"
            style={{
              padding: "var(--sp-2) var(--sp-3)",
              color: "var(--neg)",
              border: "1px solid var(--neg)",
              fontSize: "var(--fs-xs)",
              borderRadius: "var(--r-sm)",
              maxWidth: 580,
              marginLeft: "auto",
              marginRight: "auto",
              marginBottom: "var(--sp-3)",
              display: "flex",
              alignItems: "center",
              gap: "var(--sp-2)",
              flexWrap: "wrap",
              justifyContent: "center",
              textAlign: "left",
            }}
          >
            <span style={{ flex: 1 }}>
              Failed to start demo: {(switchMode.error as Error)?.message ||
                "backend may still be booting."}
            </span>
            {/* P.41.G G4 — explicit retry so the operator isn't stuck
                staring at the error chip. The mutation auto-resets its
                error state on the next mutateAsync call. */}
            <button
              type="button"
              onClick={tryDemo}
              disabled={switchMode.isPending}
              style={{
                padding: "4px 10px",
                background: "transparent",
                color: "var(--neg)",
                border: "1px solid var(--neg)",
                borderRadius: "var(--r-sm)",
                fontFamily: "var(--font-mono)",
                fontSize: "10px",
                fontWeight: 700,
                letterSpacing: "0.10em",
                textTransform: "uppercase",
                cursor: switchMode.isPending ? "not-allowed" : "pointer",
              }}
            >
              {switchMode.isPending ? "RETRYING…" : "RETRY"}
            </button>
          </div>
        )}

        <div
          style={{
            color: "var(--text-tertiary)",
            fontSize: "var(--fs-xs)",
            letterSpacing: "0.04em",
            lineHeight: 1.6,
          }}
        >
          For accredited investors. Past performance is not indicative of
          future results.
        </div>
      </div>
    </div>
  );
}

function Card({
  badge,
  badgeColor,
  title,
  subtitle,
  description,
  cta,
  onClick,
  disabled,
}: {
  badge: string;
  badgeColor: string;
  title: string;
  subtitle: string;
  description: string;
  cta: string;
  onClick: () => void;
  disabled?: boolean;
}) {
  return (
    <div
      style={{
        background: "var(--bg-panel)",
        border: "1px solid var(--border-default)",
        borderRadius: "var(--r-md)",
        padding: "var(--sp-4)",
        textAlign: "left",
        display: "flex",
        flexDirection: "column",
        gap: "var(--sp-2)",
      }}
    >
      <div
        style={{
          color: badgeColor,
          fontSize: "var(--fs-xs)",
          letterSpacing: "0.16em",
          fontWeight: 600,
        }}
      >
        {badge}
      </div>
      <div
        style={{
          color: "var(--text-primary)",
          fontSize: "var(--fs-md, 18px)",
          fontWeight: 600,
        }}
      >
        {title}
      </div>
      <div
        style={{
          color: "var(--text-tertiary)",
          fontSize: "var(--fs-xs)",
          letterSpacing: "0.04em",
        }}
      >
        {subtitle}
      </div>
      <div
        style={{
          color: "var(--text-secondary)",
          fontSize: "var(--fs-xs)",
          lineHeight: 1.55,
          flexGrow: 1,
        }}
      >
        {description}
      </div>
      <button
        type="button"
        onClick={onClick}
        disabled={disabled}
        style={{
          marginTop: "var(--sp-2)",
          padding: "8px 14px",
          background: badgeColor,
          color: "var(--bg-app)",
          border: "none",
          borderRadius: "var(--r-sm)",
          fontFamily: "var(--font-mono)",
          fontSize: "var(--fs-xs)",
          fontWeight: 600,
          letterSpacing: "0.10em",
          cursor: disabled ? "not-allowed" : "pointer",
          opacity: disabled ? 0.55 : 1,
        }}
      >
        {cta}
      </button>
    </div>
  );
}
