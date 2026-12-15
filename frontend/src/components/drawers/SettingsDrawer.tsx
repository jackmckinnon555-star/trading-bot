/**
 * SettingsDrawer — connect Alpaca paper / live + Anthropic + Finnhub +
 * Polygon News + Slack alerts.
 *
 * P.34 — re-grouped into 4 sections (Broker, LLM, News+Events, Alerts)
 * with per-section status indicators + Test-connection buttons that
 * call /api/settings/credentials/test/{service}. ConnectButton in
 * dashboard cards dispatches `tra:open-drawer` with a focusField; the
 * drawer auto-scrolls + temporarily highlights that input.
 *
 * Reuses `/api/settings/credentials` (POST stores in OS keychain). The
 * keys never round-trip back to the UI — we only show "set" / "not set"
 * + the last 4 chars when stored.
 */
import { useEffect, useRef, useState } from "react";
import { Drawer } from "./Drawer";
import { Pill } from "../primitives";
import { BaselineSettingsPanel } from "./BaselineSettingsPanel";
import { EmailRecipientsPanel } from "./EmailRecipientsPanel";
import { PnlHeaderScopePanel } from "./PnlHeaderScopePanel";
import { LiveReadinessPanel } from "./LiveReadinessPanel";
import { DiagnosticBundleSection } from "./DiagnosticBundleSection";
import { FederationPanel } from "./FederationPanel";
import { FreezeWindowsPanel } from "./FreezeWindowsPanel";
import { PreflightStatusPanel } from "./PreflightStatusPanel";
import { QuitAppPanel } from "./QuitAppPanel";
import { ResetPnlPanel } from "./ResetPnlPanel";
import { TaskHealthPanel } from "./TaskHealthPanel";
import { RiskLimits } from "./RiskLimits";
import {
  useCredentials,
  useStoreCredentials,
  useDeleteCredential,
  useSoftRestart,
} from "../../lib/hooks/useSettings";
import {
  useCredentialTest,
  type CredentialService,
  type CredentialTestResult,
} from "../../lib/hooks/useCredentialTest";
import { useOnboarding } from "../../lib/hooks/useSettings";
import { toast } from "../../lib/toast";
import { useHealthSummary } from "../../lib/hooks/useHealthSummary";
import { useLiveReadiness } from "../../lib/hooks/useLiveReadiness";
import { useSendTestReportEmail } from "../../lib/hooks/useReports";
import { useRiskFlags, useSetRiskFlags } from "../../lib/hooks/useRiskFlags";

type FieldKey =
  | "alpaca_key"
  | "alpaca_secret"
  | "alpaca_live_key"
  | "alpaca_live_secret"
  | "alpaca_data_plan"
  | "anthropic_key"
  | "finnhub_key"
  | "polygon_news_key"
  | "slack_alerts_webhook"
  | "email_alerts_to"
  | "smtp_user"
  | "smtp_password"
  | "ntfy_topic"
  | "ntfy_server"
  | "ntfy_token"
  // P.104 — external dead-man's-switch ping URL.
  | "external_heartbeat_url";

interface FieldDef {
  key: FieldKey;
  label: string;
  hint: string;
  paste?: boolean;
  /** P.100 — render a "Generate" button that fills a long random value
   *  client-side (the ntfy topic; nothing to sign up for, and a guessable
   *  topic is the whole risk on a public server). */
  generate?: "ntfy_topic";
  /** Plain text rather than a password input (non-secret, e.g. the ntfy
   *  server URL). */
  plain?: boolean;
  /** P.91 — a non-secret choice rendered as a <select> instead of a
   *  password input (e.g. the Alpaca data plan). */
  options?: Array<{ value: string; label: string }>;
}

interface Section {
  emoji: string;
  title: string;
  description: string;
  /** Service name for the Test-connection branch on the backend. Null
   *  = no test endpoint applies (e.g. email-alerts-to is a destination
   *  config, not a credential). */
  testService: CredentialService | null;
  fields: FieldDef[];
  /** P.91 — real-money slot: rendered with a red frame + the account
   *  profile card after a successful test. */
  danger?: boolean;
  /** P.107 — saving a key in this card REBUILDS the trading engine
   *  (streams torn down, strategies re-registered). Which saves do that
   *  and which apply instantly was invisible until after the save. */
  rebuildsEngine?: boolean;
  /**
   * P.107 — this card's verification action is "Send test email", not the
   * generic credential test. It used to live only on the dashboard's
   * Reports card, so the copy here sent the operator hunting for the ONE
   * action that marks the email channel verified for LIVE arming.
   */
  emailTest?: boolean;
  /**
   * P.107 — render the live dead-man's-switch status. There is no
   * "Test connection" for it on purpose: a one-off successful ping proves
   * nothing, because the thing it detects is the pings STOPPING.
   */
  heartbeatStatus?: boolean;
}

const SECTIONS: Section[] = [
  {
    emoji: "📡",
    title: "Paper account · OPTIONAL — PAPER works out of the box",
    description:
      "DEMO and PAPER work with zero keys — a built-in shared Alpaca PAPER key is already connected to the app. Add your OWN paper key (free at alpaca.markets → Paper Trading → API keys) to trade YOUR paper account instead: your key takes precedence, you get your own data quota, and the shared-account noise disappears. This slot is paper-only by construction — the app never points it at the real-money host. Stored in the OS keychain.",
    testService: "alpaca",
    rebuildsEngine: true,
    fields: [
      {
        key: "alpaca_key",
        label: "ALPACA_KEY (paper)",
        hint: "PAPER key from alpaca.markets → Paper Trading → API keys. Optional — the built-in shared paper key covers PAPER until you add one.",
      },
      {
        key: "alpaca_secret",
        label: "ALPACA_SECRET (paper)",
        hint: "Paired secret. Stored in the OS keychain — never in plain text on disk.",
      },
      {
        key: "alpaca_data_plan",
        label: "ALPACA_DATA_PLAN",
        hint: "BASIC (free, IEX-only quotes) unless you pay for Algo Trader Plus / Elite (SIP consolidated tape). Affects PAPER and LIVE data alike.",
        options: [
          { value: "BASIC", label: "BASIC — free, IEX quotes" },
          { value: "ALGO_TRADER_PLUS", label: "ALGO_TRADER_PLUS — SIP (paid)" },
          { value: "ELITE", label: "ELITE — SIP (paid)" },
        ],
      },
    ],
  },
  {
    emoji: "💵",
    title: "LIVE account · REAL MONEY — required only for LIVE mode",
    description:
      "The key pair Alpaca issued for your LIVE (real-money) account — a different pair from your paper keys. The app uses this slot ONLY in LIVE mode and ONLY on the real-money host, so a paper key can never trade live and a live key can never be routed through the paper path. Saving it does NOT start trading: LIVE mode stays behind every safety gate (see 'Go LIVE' below), and every strategy starts OFF in LIVE until you enable it. 'Test connection' verifies the key against the live host (read-only) and records the account profile the gates need.",
    testService: "alpaca_live",
    rebuildsEngine: true,
    danger: true,
    fields: [
      {
        key: "alpaca_live_key",
        label: "ALPACA_LIVE_KEY (real money)",
        hint: "LIVE key from alpaca.markets → Live Trading → API keys. Never the paper pair.",
      },
      {
        key: "alpaca_live_secret",
        label: "ALPACA_LIVE_SECRET (real money)",
        hint: "Paired live secret. Stored in the OS keychain — never logged, never echoed.",
      },
    ],
  },
  {
    emoji: "🤖",
    title: "LLM · OPTIONAL — unlocks LLM_EVENT + Tier-4 self-refine",
    description:
      "Anthropic Haiku 4.5 pay-as-you-go (~$0.17/mo for daily reports; LLM_EVENT usage is metered, hard-capped at $250 / 30 days). Without this key, the LLM event strategy is silent and the daily report falls back to numeric-only.",
    testService: "anthropic",
    rebuildsEngine: true,
    fields: [
      {
        key: "anthropic_key",
        label: "ANTHROPIC_KEY",
        hint:
          "Get one at console.anthropic.com → API Keys. Pay-as-you-go, no monthly minimum.",
      },
    ],
  },
  {
    emoji: "📰",
    title: "News + Events · OPTIONAL — feeds the LLM strategy",
    description:
      "Pick ONE: Finnhub Personal Plus ($9/mo) or Polygon News Starter ($49/mo). Polygon has higher-quality news classification; Finnhub is cheaper. Without one, LlmEventStrategy reads SEC 8-K filings only (still useful, just narrower).",
    testService: "finnhub",
    rebuildsEngine: true,
    fields: [
      {
        key: "finnhub_key",
        label: "FINNHUB_KEY",
        hint: "finnhub.io → Personal Plus → copy the API token.",
      },
      {
        key: "polygon_news_key",
        label: "POLYGON_NEWS_KEY",
        hint: "polygon.io → News → Starter → copy the API token.",
      },
    ],
  },
  {
    emoji: "🔔",
    // P.95 P1e — this used to read "OPTIONAL". It is not: `guarded_enable`
    // (backend/app/modules/strategies/live_enable.py, gate 3) REFUSES to arm
    // any strategy in LIVE unless an alert channel was verified within the
    // last 7 days AND is still configured. An operator connecting a real
    // brokerage account has to learn that here, not by hitting the refusal.
    title: "Alerts · PICK ONE, REQUIRED FOR LIVE — Slack or email",
    description:
      "ONE verified alert channel is required to arm any strategy in LIVE — Slack, email OR the phone push below. You only need one of the three; whichever you verify LAST is the one that counts, and it expires after 7 days. This card routes critical events (kill switch, daily-loss breaker, drift alerts) to a Slack channel and/or email. real-money arming is refused unless one channel here has been test-verified within the last 7 days and is still configured — no operator override gets around it. Optional in DEMO / PAPER, where alerts still write to the audit log + dashboard — just not to your phone.",
    testService: "slack",
    fields: [
      {
        key: "slack_alerts_webhook",
        label: "SLACK_ALERTS_WEBHOOK",
        hint:
          "Incoming-webhook URL from api.slack.com/apps → your app → Incoming Webhooks → Add New Webhook to Workspace. The “Test” button below verifies the SLACK channel.",
      },
      {
        key: "email_alerts_to",
        label: "EMAIL_ALERTS_TO",
        // P.107 — a destination ADDRESS, not a secret. Masked as a
        // password a typo was invisible, and the 4-char readback ("….com")
        // could not confirm it either.
        plain: true,
        hint:
          "Comma-separated address list for CRITICAL alerts. The SENDING account lives in “Email reports” just below — a Gmail address plus a 16-character Gmail App Password (NOT your account password); host/port default to smtp.gmail.com:587, so there is nothing to configure outside this drawer. The “Test” button on THIS card checks Slack only — the one action that marks the EMAIL channel verified for LIVE is “Send test email” on the Reports card.",
      },
    ],
  },
  {
    emoji: "📱",
    title: "Phone alerts (ntfy) · PICK ONE — free, no account",
    description:
      "The easiest of the three alert channels — you only need ONE verified (this, Slack or email). Pushes critical events straight to your phone. IN THIS ORDER: 1) install the free ntfy app (ntfy.sh, iOS + Android); 2) press Generate below; 3) press Copy; 4) press SAVE at the bottom of this drawer; 5) subscribe to that exact topic IN THE PHONE APP; 6) press Test — the push only counts if it actually arrives. Saving before you subscribe is fine; testing before you SAVE is not, because the test reads the saved topic. Like Slack and email, a successful test satisfies the alert-channel gate that LIVE arming requires (re-test within 7 days). HONEST LIMITS: alerts are pushed BY THIS PROCESS, so if the machine is asleep, offline, or the app is not running, no alert of any kind is sent — on any channel. On the public ntfy.sh server the TOPIC is the only secret: anyone who learns it can read your alerts AND send you convincing fakes, so keep the generated random topic, add an access token, or self-host. Verifying a channel makes it THE verified channel — the stamp holds one.",
    testService: "ntfy",
    fields: [
      {
        key: "ntfy_topic",
        label: "NTFY_TOPIC (secret)",
        hint:
          "Press Generate for a long random topic, copy it, and subscribe to it in the ntfy app BEFORE pressing Test. Never previewed back to you — a four-character tail would narrow a guess.",
        generate: "ntfy_topic",
      },
      {
        key: "ntfy_server",
        label: "NTFY_SERVER (optional)",
        hint:
          "Leave blank for https://ntfy.sh. Set this to your own server if you self-host (the only way the topic stays private).",
        plain: true,
      },
      {
        key: "ntfy_token",
        label: "NTFY_TOKEN (optional)",
        hint:
          "Access token for a server that requires auth. Not needed on public ntfy.sh.",
      },
    ],
  },
  {
    emoji: "💀",
    // No "Test connection": the ping is not a credential to validate, and a
    // one-off success would prove nothing. What proves it works is the
    // external service going red after you quit the app.
    testService: null,
    heartbeatStatus: true,
    title: "Dead-man's switch · the only alert that survives this machine",
    description:
      "Every other channel here — ntfy, Slack, email, tray — is sent BY THIS PROCESS, so the one event they can never report is the app or the PC dying. On this machine over 32 days that was 6 Windows crashes (6 of them mid-session) and 185.9 hours of sleep, and not one of them reached anyone. This closes that hole by inverting it: while the app is alive it pings a URL you own every 60 seconds, and when the pings STOP, that external service alerts you. Create a free check at healthchecks.io (or any service that gives you a ping URL), set the period to 5 minutes with a 10-minute grace, and paste the ping URL below. Leave blank to disable — that is the default and costs nothing.",
    fields: [
      {
        key: "external_heartbeat_url",
        label: "EXTERNAL_HEARTBEAT_URL (optional)",
        hint:
          "A healthchecks.io-style ping URL, e.g. https://hc-ping.com/<uuid>. Treated as a secret: anyone holding it could keep your check green and mask a real outage.",
      },
    ],
  },
  {
    emoji: "📧",
    title: "Email reports · enables emailing your end-of-day reports",
    description:
      "The daily / weekly / monthly / quarterly / seasonal / annual reports are emailed to your recipients automatically once you set a SENDING Gmail + a Gmail APP PASSWORD here. Gmail blocks your normal password for sending — create an App Password at myaccount.google.com → Security → 2-Step Verification → App passwords. Both values are stored in the OS keychain, never logged. SAVE first, then press “Send test email” below — a successful send is also what marks EMAIL as your verified alert channel for LIVE arming.",
    testService: null,
    emailTest: true,
    fields: [
      {
        key: "smtp_user",
        // P.107 — the SENDING address; not a secret (the App Password is).
        plain: true,
        label: "SMTP_USER (sending Gmail)",
        hint:
          "The Gmail address the reports are sent FROM, e.g. contact1@example.com.",
      },
      {
        key: "smtp_password",
        label: "SMTP_PASSWORD (Gmail App Password)",
        hint:
          "16-character Gmail App Password (NOT your normal password). Stored in the OS keychain.",
      },
    ],
  },
];

/** P.37 §B6 / P.91 / P.103 — what "Test all connections" runs. */
const TEST_ALL_SERVICES: CredentialService[] = [
  "alpaca",
  "alpaca_live",
  "anthropic",
  "finnhub",
  "polygon_news",
  "slack",
  "ntfy",
];

export function SettingsDrawer({
  open,
  onClose,
}: {
  open: boolean;
  onClose: () => void;
}) {
  const creds = useCredentials();
  const store = useStoreCredentials();
  const del = useDeleteCredential();
  const restart = useSoftRestart();
  const test = useCredentialTest();
  // P.91 — one-time credential-slot migration note (retired alpaca_paper).
  const onboarding = useOnboarding();
  const migrationNote = onboarding.data?.credential_migration_note ?? null;

  const [draft, setDraft] = useState<Record<string, string>>({});
  const [highlightField, setHighlightField] = useState<string | null>(null);
  const [testResults, setTestResults] = useState<
    Record<string, CredentialTestResult>
  >({});
  const containerRef = useRef<HTMLDivElement | null>(null);

  // P.77.C4 — persisted basic/advanced accordion (default CLOSED).
  // Declared before the focus listener below, which can open it (P.99 TR-8).
  const [advancedOpen, setAdvancedOpen] = useState<boolean>(() => {
    try {
      return window.localStorage.getItem("tra:settings-advanced-open") === "1";
    } catch {
      return false;
    }
  });
  // P.99 TR-8 — a focus request that had to open the advanced section first.
  const [pendingFocus, setPendingFocus] = useState<string | null>(null);
  const toggleAdvanced = () => {
    setAdvancedOpen((v) => {
      const next = !v;
      try {
        window.localStorage.setItem(
          "tra:settings-advanced-open",
          next ? "1" : "0",
        );
      } catch {
        /* private mode etc. — non-persisted toggle still works */
      }
      return next;
    });
  };

  // P.34 — listen for `tra:settings-focus` events from ConnectButton
  // clicks elsewhere in the app. Scrolls the named field into view +
  // sets a temporary highlight ring.
  useEffect(() => {
    function onFocus(e: Event) {
      const fieldName = (e as CustomEvent<string>).detail;
      if (typeof fieldName !== "string") return;
      setHighlightField(fieldName);
      // Defer scroll to next tick so drawer animation has applied.
      setTimeout(() => {
        const land = (): boolean => {
          const el = document.getElementById(`fld-${fieldName}`);
          if (el && containerRef.current) {
            el.scrollIntoView({ block: "center", behavior: "smooth" });
            el.focus();
          }
          return el !== null;
        };
        if (land()) return;
        // P.99 TR-8 — the target lives inside the closed advanced section
        // (e.g. the palette's "Reset total P/L"): open it; the effect below
        // lands on the field once that section has rendered.
        setAdvancedOpen(true);
        try {
          window.localStorage.setItem("tra:settings-advanced-open", "1");
        } catch {
          /* private mode etc. — it still opens for this session */
        }
        setPendingFocus(fieldName);
      }, 250);
      // Clear highlight after 3s.
      const t = window.setTimeout(() => setHighlightField(null), 3000);
      return () => window.clearTimeout(t);
    }
    window.addEventListener("tra:settings-focus", onFocus);
    return () => window.removeEventListener("tra:settings-focus", onFocus);
  }, []);

  // P.99 TR-8 — land a focus request that had to open the advanced section
  // first. An effect runs after that section has rendered, so there is no
  // timer racing the re-render.
  useEffect(() => {
    if (pendingFocus === null || !advancedOpen) return;
    const el = document.getElementById(`fld-${pendingFocus}`);
    if (el && containerRef.current) {
      el.scrollIntoView({ block: "center", behavior: "smooth" });
      el.focus();
    }
    setPendingFocus(null);
  }, [pendingFocus, advancedOpen]);

  const credByName = (creds.data?.credentials ?? []).reduce(
    (acc, c) => {
      acc[c.name] = { is_set: c.is_set, preview: c.preview };
      return acc;
    },
    {} as Record<string, { is_set: boolean; preview: string | null }>,
  );

  // P.54 — saving an Anthropic key auto-rebuilds the engine so the
  // LLM event strategy registers; surface the backend's note instead
  // of finishing silently.
  const [saveNote, setSaveNote] = useState<string | null>(null);

  // P.107 — a failed save used to be COMPLETELY silent: no try/catch, and
  // `store.isError` was rendered nowhere. A 503 (OS keychain unavailable)
  // or a 400 left the operator believing a real-money key was stored when
  // it was not.
  const [saveError, setSaveError] = useState<string | null>(null);
  // P.107 — the backend now reports when the engine did NOT come back up
  // after an auto-rebuild, and when a save revoked the LIVE alert-channel
  // verification. Both were previously invisible behind a green tick.
  const [saveAlarm, setSaveAlarm] = useState<string | null>(null);

  const onSave = async () => {
    const filled = Object.entries(draft).filter(([_, v]) => v.trim().length > 0);
    if (!filled.length) return false;
    const items = filled.map(([name, value]) => ({
      name: name as never,
      value,
    }));
    setSaveNote(null);
    setSaveError(null);
    setSaveAlarm(null);
    try {
      const resp = await store.mutateAsync(items);
      setSaveNote(resp?.note ?? "Saved.");
      const alarms: string[] = [];
      if (resp?.engine_rebuild_failed) {
        alarms.push(
          `The trading engine did NOT restart (${resp.engine_rebuild_error ?? "unknown error"}). Nothing is trading — press RESTART ENGINE now.`,
        );
      }
      if (resp?.live_key_changed_while_live) {
        alarms.push(
          "The engine is still connected to your PREVIOUS live account. Press RESTART ENGINE before placing any more real-money orders.",
        );
      }
      if (resp?.alert_channel_unverified) {
        alarms.push(
          "Your LIVE alert-channel verification was cleared — press Test on the channel you want to count, or you cannot arm a strategy in LIVE.",
        );
      }
      setSaveAlarm(alarms.length ? alarms.join(" ") : null);
      setDraft({});
      creds.refetch();
      return true;
    } catch (e) {
      const msg = e instanceof Error ? e.message : String(e);
      setSaveError(msg);
      toast.error(`Save failed — nothing was stored. ${msg}`);
      return false;
    }
  };

  const onClear = async (key: string) => {
    if (!window.confirm(`Delete stored ${key}?`)) return;
    try {
      await del.mutateAsync(key as never);
      creds.refetch();
    } catch (e) {
      const msg = e instanceof Error ? e.message : String(e);
      setSaveError(msg);
      toast.error(`Could not delete ${key}. ${msg}`);
    }
  };

  const onTest = async (service: CredentialService) => {
    try {
      const result = await test.mutateAsync(service);
      setTestResults((s) => ({ ...s, [service]: result }));
    } catch (e) {
      setTestResults((s) => ({
        ...s,
        [service]: {
          ok: false,
          status: "ERROR",
          detail: e instanceof Error ? e.message : String(e),
          latency_ms: 0,
        },
      }));
    }
  };

  // P.37 §B6 — "Test all connections" runs every service test in
  // parallel and returns a summary. Useful when the operator just
  // pasted a stack of keys and wants one-click validation.
  // P.91 — `alpaca_live` joins the list (LIVE-slot key, real-money host).
  // P.103 (G4) — and `ntfy` (the phone push; its test sends a real push),
  // the alert channel the LIVE arming gate is most often verified with.
  const [testingAll, setTestingAll] = useState(false);
  const onTestAll = async () => {
    setTestingAll(true);
    try {
      const results = await Promise.all(
        TEST_ALL_SERVICES.map(async (svc) => {
          try {
            return [svc, await test.mutateAsync(svc)] as const;
          } catch (e) {
            return [
              svc,
              {
                ok: false,
                status: "ERROR" as const,
                detail: e instanceof Error ? e.message : String(e),
                latency_ms: 0,
              },
            ] as const;
          }
        }),
      );
      const merged: typeof testResults = { ...testResults };
      for (const [svc, r] of results) {
        merged[svc] = r;
      }
      setTestResults(merged);
    } finally {
      setTestingAll(false);
    }
  };
  // P.107 — "✗ 7 FAILED" on a fresh install read as a broken app. An
  // unset optional key is not a failure; it is a configuration fact.
  const summaryOk = Object.values(testResults).filter((r) => r.ok).length;
  const summaryUnset = Object.values(testResults).filter(
    (r) => !r.ok && r.status === "NOT_CONFIGURED",
  ).length;
  const summaryFail = Object.values(testResults).filter(
    (r) => !r.ok && r.status !== "NOT_CONFIGURED",
  ).length;

  // Per-section status indicator (🟢 / 🟡 / 🔴) based on stored creds +
  // last test result.
  // P.107 — a key that was PASTED but never tested used to show a green
  // "CONNECTED" pill, on the red real-money card, while the LIVE lock
  // still refused it. Saved-but-untested is its own state and says so.
  const sectionStatus = (
    section: Section,
  ): "ok" | "neutral" | "warn" | "err" => {
    const someSet = section.fields.some((f) => credByName[f.key]?.is_set);
    if (!someSet) return "neutral";
    if (section.testService) {
      const r = testResults[section.testService];
      if (r) return r.ok ? "ok" : "err";
      return "warn"; // saved, never tested
    }
    return "ok";
  };

  return (
    <Drawer open={open} onClose={onClose} title="Settings · API Keys">
      <div
        ref={containerRef}
        style={{ display: "flex", flexDirection: "column", gap: "var(--sp-4)" }}
      >
        <p
          style={{
            color: "var(--text-secondary)",
            fontSize: "var(--fs-xs)",
            lineHeight: "var(--lh-relaxed)",
            margin: 0,
          }}
        >
          Connect any combination of services. The bot runs in{" "}
          <strong style={{ color: "var(--amber)" }}>DEMO</strong> with
          live market data and zero keys. Each section explains what its
          key unlocks. Alpaca keys live in TWO slots — paper and LIVE —
          and the mode you are in decides which one is used, so a paper
          key can never trade real money and a live key can never be
          routed through the paper path.
        </p>

        {/* P.107 — this drawer is 9 cards deep with no stated order. A
            non-developer opening it has no way to know that the paper key
            comes before alerts, that alerts are a hard requirement for
            real money, or that the dead-man's switch is the only alert
            that survives this machine. This block states the order once,
            at the top, and marks off what is already done. */}
        <SetupChecklist credByName={credByName} open={open} />

        {migrationNote ? (
          <div
            role="status"
            data-testid="credential-migration-note"
            style={{
              border: "1px solid var(--amber)",
              borderRadius: "var(--r-sm)",
              padding: "var(--sp-2) var(--sp-3)",
              fontSize: "var(--fs-xs)",
              color: "var(--text-primary)",
              background: "color-mix(in srgb, var(--amber) 8%, transparent)",
              lineHeight: "var(--lh-relaxed)",
            }}
          >
            <strong style={{ color: "var(--amber)" }}>Credential slots updated.</strong>{" "}
            {migrationNote}
          </div>
        ) : null}

        {/* P.37 §B6 — top-level Test-all button. Fires every service
            test in parallel; per-section results populate too. */}
        <div
          style={{
            display: "flex",
            alignItems: "center",
            gap: "var(--sp-2)",
            flexWrap: "wrap",
            paddingBottom: "var(--sp-2)",
            borderBottom: "1px dashed var(--border-subtle)",
          }}
        >
          <button
            type="button"
            onClick={onTestAll}
            disabled={testingAll}
            data-testid="test-all-btn"
            style={{
              padding: "6px 14px",
              background: testingAll
                ? "transparent"
                : "var(--cyan)",
              color: testingAll ? "var(--cyan)" : "var(--bg-app)",
              border: "1px solid var(--cyan)",
              fontSize: "var(--fs-xs)",
              fontFamily: "var(--font-mono)",
              fontWeight: 700,
              letterSpacing: "0.06em",
              textTransform: "uppercase",
              borderRadius: "var(--r-sm)",
              cursor: testingAll ? "wait" : "pointer",
            }}
          >
            {testingAll
              ? `Testing ${TEST_ALL_SERVICES.length} services…`
              : "Test all connections"}
          </button>
          {summaryOk + summaryFail + summaryUnset > 0 && !testingAll ? (
            <span
              data-testid="test-all-summary"
              style={{
                fontSize: "var(--fs-xs)",
                fontFamily: "var(--font-mono)",
                color: "var(--text-secondary)",
              }}
            >
              <span style={{ color: "var(--pos)" }}>✓ {summaryOk} connected</span>
              {summaryUnset > 0 ? (
                <>
                  {" · "}
                  <span style={{ color: "var(--text-tertiary)" }}>
                    {summaryUnset} not set up yet
                  </span>
                </>
              ) : null}
              {summaryFail > 0 ? (
                <>
                  {" · "}
                  <span style={{ color: "var(--neg)" }}>
                    ✗ {summaryFail} failed
                  </span>
                </>
              ) : null}
              {summaryFail === 0 && summaryUnset > 0 ? (
                <span style={{ color: "var(--text-tertiary)" }}>
                  {" "}
                  — nothing is broken, those keys just are not set.
                </span>
              ) : null}
            </span>
          ) : null}
        </div>
        {/* P.107 — this button has real side effects and never said so. */}
        <p
          style={{
            margin: "-6px 0 0",
            color: "var(--text-tertiary)",
            fontSize: "var(--fs-xs)",
          }}
        >
          Testing sends a real phone push and a real Slack message to whichever
          channels are set up, and makes one small paid Anthropic call.
        </p>

        {SECTIONS.map((section) => {
          const status = sectionStatus(section);
          const result = section.testService
            ? testResults[section.testService]
            : undefined;
          return (
            <SectionCard
              key={section.title}
              section={section}
              status={status}
              draft={draft}
              setDraft={setDraft}
              credByName={credByName}
              highlightField={highlightField}
              onClear={onClear}
              onTest={onTest}
              onSave={onSave}
              credsState={
                creds.isLoading ? "loading" : creds.isError ? "error" : "ok"
              }
              testInFlight={test.isPending}
              testResult={result}
            />
          );
        })}

        <div style={{ display: "flex", gap: "var(--sp-2)" }}>
          <button
            type="button"
            onClick={onSave}
            disabled={store.isPending || Object.keys(draft).length === 0}
            style={primaryBtn}
          >
            {store.isPending ? "SAVING…" : "SAVE"}
          </button>
          <button
            type="button"
            // P.107 — the result used to be DISCARDED and `restart.isError`
            // rendered nowhere, while the backend deliberately 503s on a
            // failed rebuild. A failure leaves NOTHING trading, so it can
            // never be silent.
            onClick={() =>
              restart.mutate(undefined, {
                onError: (e: unknown) =>
                  toast.error(
                    `Restart failed — the trading engine is stopped. ${
                      e instanceof Error ? e.message : String(e)
                    } Press RESTART ENGINE again, or quit and relaunch.`,
                  ),
                onSuccess: () => {
                  setSaveAlarm(null);
                  toast.success("Engine rebuilt — it is using the saved keys.");
                },
              })
            }
            disabled={restart.isPending}
            style={secondaryBtn}
            title="Rebuilds the trading engine so newly saved keys take effect"
          >
            {restart.isPending ? "RESTARTING…" : "RESTART ENGINE"}
          </button>
        </div>
        {saveError ? (
          <div
            role="alert"
            data-testid="settings-save-error"
            style={{
              marginTop: "var(--sp-2)",
              fontSize: "var(--fs-xs)",
              color: "var(--neg)",
              fontFamily: "var(--font-mono)",
            }}
          >
            ✗ Nothing was saved — {saveError}
          </div>
        ) : null}
        {saveAlarm ? (
          <div
            role="alert"
            data-testid="settings-save-alarm"
            style={{
              marginTop: "var(--sp-2)",
              padding: "var(--sp-2)",
              border: "1px solid var(--neg)",
              borderRadius: "var(--r-sm)",
              fontSize: "var(--fs-xs)",
              color: "var(--neg)",
            }}
          >
            ⚠ {saveAlarm}
          </div>
        ) : null}
        {saveNote ? (
          <div
            role="status"
            data-testid="settings-save-note"
            style={{
              marginTop: "var(--sp-2)",
              fontSize: "var(--fs-xs)",
              // P.107 — a note that asks for a RESTART is not a success:
              // until the operator presses it, the engine is on the OLD
              // credentials. It used to render green with a ✓.
              color: /RESTART ENGINE/.test(saveNote)
                ? "var(--amber)"
                : "var(--pos)",
              fontFamily: "var(--font-mono)",
            }}
          >
            {/RESTART ENGINE/.test(saveNote) ? "⚠" : "✓"} {saveNote}
          </div>
        ) : null}

        <p
          style={{
            color: "var(--text-tertiary)",
            fontSize: "var(--fs-xs)",
            margin: 0,
          }}
        >
          DEMO and PAPER work without any keys — PAPER trades the built-in
          shared paper account. After saving your own paper key, press
          RESTART ENGINE (or switch the mode pill DEMO → PAPER) to trade
          your own paper account instead. A LIVE-slot key only ever
          applies in LIVE mode, and LIVE stays locked behind the safety
          gates until you deliberately open them. Anthropic key changes
          apply immediately (no restart needed).
        </p>

        {/* P.91 Batch 6 — "Go LIVE" sits OUTSIDE the advanced accordion.
            Connecting a real account is the operator's biggest decision in
            this app; burying the checklist behind a disclosure is how a
            gate gets skipped. It renders in every mode so a PAPER operator
            can see the whole path before switching.

            P.107 — and it now sits ABOVE the advanced toggle. The toggle
            reads as the bottom of the drawer, so the one surface that says
            what to do next was rendering below what looks like the end. */}
        <LiveReadinessPanel />

        {/* P.91 Batch 5 — recipients sit with the SMTP credentials that
            make them work, not behind the advanced accordion: they are the
            other half of "where do my reports go?". */}
        <EmailRecipientsPanel />

        {/* P.98 H — what the top-right header P/L shows. Outside the
            advanced accordion: it changes the number the operator reads
            most, so the switch back to the whole-account view has to be as
            easy to find as the number itself. */}
        <PnlHeaderScopePanel />

        {/* P.77.C4 — everything below is expert territory. The five
            credential sections above are the Basics; these nine panels
            live behind ONE persisted accordion (default closed) so a
            new operator isn't wading through risk limits and diagnostic
            bundles to find the Save button. Pure re-grouping — every
            panel's internals are unchanged. */}
        <button
          type="button"
          onClick={toggleAdvanced}
          aria-expanded={advancedOpen}
          data-testid="settings-advanced-toggle"
          style={{
            display: "flex",
            alignItems: "center",
            gap: "var(--sp-2)",
            padding: "8px 12px",
            background: "transparent",
            color: advancedOpen ? "var(--cyan)" : "var(--text-secondary)",
            border: "1px dashed var(--border-subtle)",
            borderRadius: "var(--r-sm)",
            fontSize: "var(--fs-xs)",
            fontFamily: "var(--font-mono)",
            letterSpacing: "0.06em",
            textTransform: "uppercase",
            cursor: "pointer",
          }}
        >
          {advancedOpen
            ? "▾ Hide advanced settings"
            : "▸ Show advanced settings (9 panels)"}
        </button>

        {advancedOpen ? (
          <>
            <BaselineSettingsPanel />

            <ResetPnlPanel />

            {/* P.91 Batch 6 — LiveLockStatus is GONE: the six gates, their
                detail, and the actions that satisfy them (including clearing
                a kill flag) all live in the "Go LIVE" panel above. Two
                surfaces describing the same lock is how they drift apart. */}
            <PreflightStatusPanel />

            <FreezeWindowsPanel />

            <TaskHealthPanel />

            <DiagnosticBundleSection />

            <FederationPanel />

            {/* P.98 C — the multi-day hold policy sits WITH the risk
                surface: it is the ceiling on how long any position rides. */}
            <HoldPolicyPanel />

            <RiskLimits />
          </>
        ) : null}

        {/* P.78.A2 — deliberately OUTSIDE the advanced accordion: "how do I
            quit this thing?" must be findable by every operator, not just
            the ones who open expert panels. Also carries the tray hint. */}
        <QuitAppPanel />
      </div>
    </Drawer>
  );
}

/**
 * P.107 — "what do I do first?", answered once at the top of the drawer.
 *
 * The audit's finding was not that any single card was unclear — it was
 * that nine cards in a column imply no order, so a non-developer reads
 * them as nine unrelated optional things. They are not: the paper key
 * changes which account you trade, an alert channel is a HARD gate on
 * arming real money, and the dead-man's switch is the only alert that
 * can report this machine dying.
 *
 * Every step's state is DERIVED from what the backend already reports —
 * the credential list for "is the key saved", the readiness report for
 * "is an alert channel verified" and the LIVE gate count. Nothing here
 * is a stored flag that could drift from reality.
 */
function SetupChecklist({
  credByName,
  open,
}: {
  credByName: Record<string, { is_set: boolean; preview: string | null }>;
  open: boolean;
}) {
  // The readiness report is already fetched by the Go LIVE panel below;
  // TanStack dedupes on the shared key, so this adds no request.
  const readiness = useLiveReadiness({ enabled: open });
  const r = readiness.data;

  const gates = r?.gates ?? [];
  const gatesPassing = gates.filter((g) => g.passing).length;
  const alertsOk = r?.alerts?.ok === true;

  const focus = (field: string) => {
    window.dispatchEvent(
      new CustomEvent("tra:settings-focus", { detail: field }),
    );
  };

  type Step = {
    key: string;
    label: string;
    why: string;
    /** null = unknown (report not loaded yet) — never guessed. */
    done: boolean | null;
    field?: string;
    optional?: boolean;
  };

  const steps: Step[] = [
    {
      key: "demo",
      label: "Watch it trade with fake money",
      why: "Already working — DEMO and PAPER need no keys at all.",
      done: true,
    },
    {
      key: "paper",
      label: "Trade YOUR paper account",
      why: "Without this, PAPER trades a shared built-in account other installs also trade.",
      done: credByName["alpaca_key"]?.is_set === true,
      field: "alpaca_key",
    },
    {
      key: "alerts",
      label: "Get alerted on your phone",
      why: "Required before any strategy can be armed with real money. Phone push (ntfy) is the easiest of the three.",
      done: readiness.isSuccess ? alertsOk : null,
      field: "ntfy_topic",
    },
    {
      key: "deadman",
      label: "Know when this PC dies",
      why: "Every other alert is sent BY this app, so it cannot report its own death. Recommended, not required.",
      done: credByName["external_heartbeat_url"]?.is_set === true,
      field: "external_heartbeat_url",
      optional: true,
    },
    {
      key: "live",
      label: "Trade real money",
      why:
        gates.length > 0
          ? `${gatesPassing} of ${gates.length} safety checks passed — the Go LIVE panel below shows each one and how to satisfy it.`
          : "The Go LIVE panel below lists every safety check and how to satisfy it.",
      done: gates.length > 0 ? gatesPassing === gates.length : null,
      field: "live-readiness",
    },
  ];

  return (
    <div
      data-testid="settings-setup-checklist"
      style={{
        border: "1px solid var(--border-subtle)",
        borderRadius: "var(--r-sm)",
        padding: "var(--sp-3)",
        display: "flex",
        flexDirection: "column",
        gap: "var(--sp-2)",
      }}
    >
      <div
        style={{
          fontSize: "var(--fs-xs)",
          fontFamily: "var(--font-mono)",
          letterSpacing: "0.08em",
          textTransform: "uppercase",
          color: "var(--cyan)",
        }}
      >
        Start here — do these in order
      </div>
      <ol
        style={{
          margin: 0,
          paddingLeft: 0,
          listStyle: "none",
          display: "flex",
          flexDirection: "column",
          gap: "var(--sp-2)",
        }}
      >
        {steps.map((s, i) => {
          const mark =
            s.done === true ? "✓" : s.done === false ? String(i + 1) : "…";
          const markColor =
            s.done === true
              ? "var(--pos)"
              : s.done === false && !s.optional
                ? "var(--amber)"
                : "var(--text-tertiary)";
          return (
            <li
              key={s.key}
              data-testid={`setup-step-${s.key}`}
              data-done={s.done === null ? "unknown" : String(s.done)}
              style={{ display: "flex", gap: "var(--sp-2)" }}
            >
              <span
                aria-hidden="true"
                style={{
                  color: markColor,
                  fontFamily: "var(--font-mono)",
                  fontSize: "var(--fs-xs)",
                  minWidth: "1.2em",
                }}
              >
                {mark}
              </span>
              <span style={{ fontSize: "var(--fs-xs)", lineHeight: "var(--lh-relaxed)" }}>
                <span
                  style={{
                    color:
                      s.done === true
                        ? "var(--text-tertiary)"
                        : "var(--text-primary)",
                    fontWeight: s.done === true ? 400 : 600,
                  }}
                >
                  {s.label}
                </span>
                {s.optional ? (
                  <span style={{ color: "var(--text-tertiary)" }}> (optional)</span>
                ) : null}{" "}
                <span style={{ color: "var(--text-secondary)" }}>{s.why}</span>
                {s.field && s.done !== true ? (
                  <>
                    {" "}
                    <button
                      type="button"
                      onClick={() => focus(s.field as string)}
                      style={{
                        background: "transparent",
                        border: "none",
                        padding: 0,
                        color: "var(--cyan)",
                        fontSize: "var(--fs-xs)",
                        fontFamily: "var(--font-mono)",
                        cursor: "pointer",
                        textDecoration: "underline",
                      }}
                    >
                      Take me there →
                    </button>
                  </>
                ) : null}
              </span>
            </li>
          );
        })}
      </ol>
    </div>
  );
}

/**
 * P.98 C — the multi-day hold policy, as the operator sees it AND sets it.
 *
 * The checkbox is a real control: `POST /api/settings/risk-flags` persists
 * the choice and applies it to BOTH engines live — the primary orchestrator
 * and the validation-book runner move together, so the two books can never
 * diverge on hold caps. No restart needed, and a restart reproduces it.
 *
 * The IN-FORCE value is read back from `/api/health/summary` (what the
 * engine is actually applying) and falls back to the settings endpoint
 * before the first health poll lands.
 */
export function HoldPolicyPanel() {
  const { data: summary } = useHealthSummary();
  const { data: flags } = useRiskFlags();
  const setFlags = useSetRiskFlags();

  // The engine's own reading wins — /api/health/summary is what the
  // orchestrator is applying right now. The settings endpoint fills in
  // before the first health poll lands.
  const honored =
    summary?.honor_registered_holds_multi_day ??
    flags?.honor_registered_holds_multi_day ??
    null;
  const capDays =
    summary?.hold_cap_multi_day_days ?? flags?.hold_cap_multi_day_days ?? null;
  const defaultDays = flags?.hold_cap_default_days ?? 7;
  const busy = setFlags.isPending;

  return (
    <section
      data-testid="settings-hold-policy"
      style={{
        border: "1px solid var(--border-subtle)",
        borderRadius: "var(--r-sm)",
        padding: "var(--sp-3)",
        background: "var(--bg-panel-elevated)",
        display: "grid",
        gap: "var(--sp-2)",
      }}
    >
      <div
        style={{
          display: "flex",
          justifyContent: "space-between",
          alignItems: "baseline",
          gap: "var(--sp-2)",
        }}
      >
        <span
          className="label"
          style={{
            color: "var(--text-tertiary)",
            letterSpacing: "0.08em",
            fontSize: "var(--fs-xs)",
            textTransform: "uppercase",
          }}
        >
          Hold policy · multi-day positions
        </span>
        <label
          style={{
            display: "flex",
            alignItems: "center",
            gap: "var(--sp-2)",
            fontSize: "var(--fs-xs)",
            color: "var(--text-secondary)",
            cursor: busy || honored === null ? "default" : "pointer",
            opacity: busy ? 0.6 : 1,
            whiteSpace: "nowrap",
          }}
        >
          <input
            type="checkbox"
            data-testid="hold-policy-toggle"
            aria-label="Honor registered multi-day holds"
            checked={honored === true}
            disabled={busy || honored === null}
            onChange={(e) =>
              setFlags.mutate({
                honor_registered_holds_multi_day: e.target.checked,
              })
            }
          />
          Honor registered holds
        </label>
      </div>

      <div
        style={{
          display: "flex",
          alignItems: "center",
          gap: "var(--sp-2)",
          fontFamily: "var(--font-mono)",
          fontSize: "var(--fs-xs)",
          color: "var(--text-primary)",
          flexWrap: "wrap",
        }}
      >
        <span>honor_registered_holds_multi_day</span>
        <Pill variant={honored ? "ok" : honored === false ? "warn" : "neutral"}>
          {honored == null ? "UNKNOWN" : honored ? "ON" : "OFF"}
        </Pill>
        <span style={{ color: "var(--text-secondary)" }}>
          Hold cap:{" "}
          {capDays == null
            ? "—"
            : `${capDays} d (${
                honored ? "registered holds honored" : "flat platform cap"
              })`}
        </span>
      </div>

      <p
        style={{
          margin: 0,
          color: "var(--text-secondary)",
          fontSize: "var(--fs-xs)",
          lineHeight: 1.55,
        }}
      >
        <strong>What it changes.</strong> ON: a MULTI_DAY strategy keeps the
        holding horizon it was designed with, up to a platform ceiling of 35
        days. OFF: every position is cut to a flat 7-day cap, which forces a
        month-long design into a weekly round-trip — roughly 4× its intended
        turnover, and 4× the trading cost.
      </p>
      <p
        style={{
          margin: 0,
          color: "var(--text-secondary)",
          fontSize: "var(--fs-xs)",
          lineHeight: 1.55,
        }}
      >
        <strong>Who it affects.</strong> QUALITY 30 d, CROSS_ASSET 35 d and
        PAIRS 10 d run their full designed horizon while this is ON. TOM 7 d,
        RSI2 3 d, IBS 2 d and the INTRADAY strategies are unchanged either way
        — their designs already fit inside the 7-day cap. VMS stays at 7 d
        unless <code>vms_max_hold_days</code> is raised.
      </p>
      <p
        style={{
          margin: 0,
          color: "var(--amber)",
          fontSize: "var(--fs-xs)",
          lineHeight: 1.55,
        }}
      >
        Positions that are <strong>already open</strong> keep the horizon they
        were opened with — nothing is retroactively extended or shortened. Open
        rows whose horizon is shorter than their strategy's design are marked
        CAPPED in OPEN POSITIONS.
      </p>
      <p
        style={{
          margin: 0,
          color: "var(--text-tertiary)",
          fontSize: "var(--fs-xs)",
          lineHeight: 1.55,
        }}
      >
        Setting <code>honor_registered_holds_multi_day</code> (default ON).
        Toggling it takes effect immediately on the live engine AND on the
        validation book — both move together, so the two books stay
        comparable — and the choice survives a restart. OFF applies the flat{" "}
        {defaultDays}-day platform cap.
        {setFlags.isError ? (
          <>
            {" "}
            <span role="alert" style={{ color: "var(--neg)" }}>
              Save failed — the engine kept its current setting.
            </span>
          </>
        ) : null}
      </p>
    </section>
  );
}

interface SectionCardProps {
  section: Section;
  status: "ok" | "neutral" | "warn" | "err";
  draft: Record<string, string>;
  setDraft: React.Dispatch<React.SetStateAction<Record<string, string>>>;
  credByName: Record<string, { is_set: boolean; preview: string | null }>;
  highlightField: string | null;
  onClear: (key: string) => void;
  onTest: (service: CredentialService) => void;
  /** P.107 — saves the pending draft first; resolves false if the save
   *  failed, so the card does not then test a key that was never stored. */
  onSave: () => Promise<boolean>;
  testInFlight: boolean;
  testResult?: CredentialTestResult;
  /** P.107 — see FieldRow: never assert "NOT SET" from missing data. */
  credsState: "ok" | "loading" | "error";
}

function SectionCard({
  section,
  status,
  draft,
  setDraft,
  credByName,
  highlightField,
  onClear,
  onTest,
  onSave,
  testInFlight,
  testResult,
  credsState,
}: SectionCardProps) {
  // P.107 — is there unsaved text in THIS card? The test reads the saved
  // credential, so a pending draft has to be stored before testing.
  const hasDraft = section.fields.some(
    (f) => (draft[f.key] ?? "").trim().length > 0,
  );
  return (
    <section
      data-testid={`settings-section-${section.testService ?? "misc"}`}
      data-danger={section.danger ? "1" : undefined}
      style={{
        border: section.danger
          ? "1px solid var(--neg)"
          : "1px solid var(--border-default)",
        borderRadius: "var(--r-sm)",
        padding: "var(--sp-3)",
        display: "flex",
        flexDirection: "column",
        gap: "var(--sp-3)",
      }}
    >
      <header
        style={{
          display: "flex",
          justifyContent: "space-between",
          alignItems: "baseline",
          gap: "var(--sp-2)",
          flexWrap: "wrap",
        }}
      >
        <div
          style={{
            display: "flex",
            alignItems: "baseline",
            gap: "var(--sp-2)",
          }}
        >
          <span style={{ fontSize: "var(--fs-md)" }}>{section.emoji}</span>
          <strong
            style={{
              fontSize: "var(--fs-sm)",
              letterSpacing: "0.06em",
              textTransform: "uppercase",
              color: "var(--text-primary)",
              fontFamily: "var(--font-mono)",
            }}
          >
            {section.title}
          </strong>
          {/* P.107 — say BEFORE the save which cards rebuild the engine. */}
          {section.rebuildsEngine ? (
            <span
              data-testid="rebuilds-engine-tag"
              title="Saving this key restarts the trading engine: streams reconnect and strategies re-register. Open positions are re-adopted, not closed. Prefer to do this outside market hours."
              style={{
                fontSize: "10px",
                color: "var(--amber)",
                border: "1px solid var(--amber)",
                borderRadius: "var(--r-sm)",
                padding: "0 5px",
                whiteSpace: "nowrap",
              }}
            >
              restarts the engine
            </span>
          ) : null}
        </div>
        {/* P.107 — "CONNECTED" for a key that was only pasted was a claim
            the app had not checked. Saved-but-untested says so. */}
        <Pill variant={status} dot>
          {status === "ok"
            ? "CONNECTED"
            : status === "err"
            ? "FAILED"
            : status === "warn"
            ? "SAVED · NOT TESTED"
            : "NOT SET"}
        </Pill>
      </header>

      <p
        style={{
          margin: 0,
          color: "var(--text-tertiary)",
          fontSize: "var(--fs-xs)",
          lineHeight: "var(--lh-relaxed)",
        }}
      >
        {section.description}
      </p>

      {section.fields.map((f) => (
        <FieldRow
          key={f.key}
          field={f}
          draft={draft}
          setDraft={setDraft}
          stored={credByName[f.key]}
          highlight={highlightField === f.key}
          onClear={onClear}
          credsState={credsState}
        />
      ))}

      {section.testService ? (
        <div
          style={{
            display: "flex",
            alignItems: "center",
            gap: "var(--sp-2)",
            flexWrap: "wrap",
          }}
        >
          <button
            type="button"
            data-testid={`test-btn-${section.testService}`}
            // P.107 — the backend test reads the SAVED credential, not the
            // draft in the field above it. Pasting a LIVE key and pressing
            // the button directly beneath it returned "NOT_CONFIGURED — No
            // LIVE account key saved", because SAVE sits six cards below.
            // With a draft pending we save this section first, then test.
            onClick={async () => {
              if (hasDraft) {
                const saved = await onSave();
                if (!saved) return; // the save error is already surfaced
              }
              await onTest(section.testService!);
            }}
            disabled={testInFlight}
            style={testBtn}
            title={
              hasDraft
                ? "Saves what you typed in this card, then tests it"
                : "Tests the key already saved for this service"
            }
          >
            {testInFlight
              ? "TESTING…"
              : hasDraft
                ? "Save & test"
                : "Test connection"}
          </button>
          {testResult ? (
            <span
              style={{
                fontSize: "var(--fs-xs)",
                color: testResult.ok ? "var(--pos)" : "var(--neg)",
                fontFamily: "var(--font-mono)",
              }}
              data-testid={`test-result-${section.testService}`}
            >
              {testResult.ok ? "✓" : "✗"} {testResult.status}
              {testResult.detail ? ` — ${testResult.detail}` : ""}{" "}
              <span style={{ color: "var(--text-tertiary)" }}>
                ({testResult.latency_ms}ms)
              </span>
            </span>
          ) : null}
        </div>
      ) : null}

      {/* P.107 — this card's verification action. It lived only on the
          dashboard's Reports card, and it is the one action that marks
          EMAIL as the verified alert channel LIVE arming requires. */}
      {section.emailTest ? (
        <EmailTestButton hasDraft={hasDraft} onSave={onSave} />
      ) : null}

      {/* P.107 — the dead-man's switch has no "Test connection": one
          successful ping proves nothing, because what it exists to detect
          is the pings STOPPING. What it needs instead is a live status,
          and it had none — a typo'd URL looked exactly like a working one
          until the day the operator needed it. */}
      {section.heartbeatStatus ? <HeartbeatStatus /> : null}

      {/* P.91 — the broker account profile after a successful Alpaca
          test (paper or live). Never the full account number. */}
      {testResult?.ok && testResult.profile ? (
        <AccountProfileCard
          profile={testResult.profile}
          venue={testResult.venue ?? (section.danger ? "live" : "paper")}
        />
      ) : null}
    </section>
  );
}

/**
 * P.107 — "Send test email", in the card that holds the credentials it
 * uses. Mirrors the Save-&-test behaviour of the credential-test button:
 * the endpoint reads the SAVED SMTP user/password, so a pending draft is
 * stored first or the test reports "email_not_configured" for a password
 * the operator can see in the field above it.
 */
function EmailTestButton({
  hasDraft,
  onSave,
}: {
  hasDraft: boolean;
  onSave: () => Promise<boolean>;
}) {
  const sendTest = useSendTestReportEmail();
  const res = sendTest.data;
  return (
    <div
      style={{
        display: "flex",
        alignItems: "center",
        gap: "var(--sp-2)",
        flexWrap: "wrap",
      }}
    >
      <button
        type="button"
        data-testid="settings-send-test-email"
        onClick={async () => {
          if (hasDraft) {
            const saved = await onSave();
            if (!saved) return; // the save error is already surfaced
          }
          sendTest.mutate();
        }}
        disabled={sendTest.isPending}
        style={testBtn}
        title={
          hasDraft
            ? "Saves the sending address + App Password in this card, then sends a real test email"
            : "Sends a real test email using the saved sending address + App Password"
        }
      >
        {sendTest.isPending
          ? "SENDING…"
          : hasDraft
            ? "Save & send test email"
            : "✉️ Send test email"}
      </button>
      {res ? (
        <span
          data-testid="settings-send-test-email-result"
          style={{
            fontSize: "var(--fs-xs)",
            color: res.ok ? "var(--pos)" : "var(--neg)",
            fontFamily: "var(--font-mono)",
          }}
        >
          {res.ok
            ? `✓ Sent to ${res.recipients.join(", ") || "your recipients"} — email is now your verified alert channel.`
            : res.error === "email_not_configured"
              ? `✗ Not configured — missing ${(res.missing ?? []).join(", ") || "SMTP settings"}. SAVE them above first.`
              : `✗ Failed — ${res.error ?? "unknown error"}`}
        </span>
      ) : null}
      {sendTest.isError ? (
        <span
          role="alert"
          style={{
            fontSize: "var(--fs-xs)",
            color: "var(--neg)",
            fontFamily: "var(--font-mono)",
          }}
        >
          ✗ Could not reach the app to send it.
        </span>
      ) : null}
    </div>
  );
}

/**
 * P.107 — is the dead-man's switch actually pinging?
 *
 * The loop has written `external_heartbeat_ok` / `_last` to app.state on
 * every 60-second cycle since P.104 and NOTHING read them, so the one
 * alert path that survives this machine dying had no status anywhere in
 * the app: a typo'd ping URL looked identical to a working one, and the
 * operator would only find out on the day it mattered.
 *
 * `ok: null` means no URL is configured. That is the default and is NOT a
 * failure — it is reported as "not set up", never as a fault.
 */
function HeartbeatStatus() {
  const health = useHealthSummary();
  const hb = health.data?.external_heartbeat;

  if (health.isLoading && !health.data) {
    return (
      <div style={{ fontSize: "var(--fs-xs)", color: "var(--text-tertiary)" }}>
        Checking…
      </div>
    );
  }
  if (!hb) {
    // An older backend (or a failed read) — say so rather than claim a state.
    return (
      <div
        data-testid="heartbeat-status"
        style={{ fontSize: "var(--fs-xs)", color: "var(--text-tertiary)" }}
      >
        Status unavailable — this build does not report the ping.
      </div>
    );
  }

  const when = hb.last ? new Date(hb.last).toLocaleTimeString() : null;
  return (
    <div
      data-testid="heartbeat-status"
      style={{
        fontSize: "var(--fs-xs)",
        fontFamily: "var(--font-mono)",
        color:
          hb.ok === true
            ? "var(--pos)"
            : hb.ok === false
              ? "var(--neg)"
              : "var(--text-tertiary)",
      }}
    >
      {hb.ok === true
        ? `✓ Pinging — last ping ${when ?? "just now"}. If these stop, your monitor alerts you.`
        : hb.ok === false
          ? `✗ The ping is FAILING${
              when ? ` (last attempt ${when})` : ""
            } — your monitor will alarm for the wrong reason, or you are not covered at all. Check the URL above.`
          : "Not set up — no URL saved, so nothing outside this machine is watching."}
    </div>
  );
}

function AccountProfileCard({
  profile,
  venue,
}: {
  profile: NonNullable<CredentialTestResult["profile"]>;
  venue: "paper" | "live";
}) {
  const rows: Array<[string, string]> = [
    ["Venue", venue === "live" ? "LIVE (real money)" : "PAPER"],
    ["Account", profile.account_last4 ? `…${profile.account_last4}` : "—"],
    ["Status", profile.status ?? "—"],
    [
      "Equity",
      typeof profile.equity === "number"
        ? `$${profile.equity.toLocaleString(undefined, { maximumFractionDigits: 2 })}`
        : "—",
    ],
    [
      "Type",
      profile.account_type
        ? `${profile.account_type}${
            typeof profile.multiplier === "number" ? ` (${profile.multiplier}×)` : ""
          }`
        : "—",
    ],
    [
      "PDT flag",
      profile.pattern_day_trader ? "FLAGGED pattern day trader" : "not flagged",
    ],
    [
      "Day trades (5d)",
      typeof profile.daytrade_count === "number"
        ? String(profile.daytrade_count)
        : "—",
    ],
    [
      "Shorting",
      profile.shorting_enabled == null
        ? "—"
        : profile.shorting_enabled
        ? "enabled"
        : "disabled",
    ],
    [
      "Options level",
      profile.options_approved_level == null
        ? "—"
        : String(profile.options_approved_level),
    ],
  ];
  const blocked = profile.trading_blocked || profile.account_blocked;
  return (
    <div
      data-testid={`account-profile-${venue}`}
      style={{
        border: "1px dashed var(--border-subtle)",
        borderRadius: "var(--r-sm)",
        padding: "var(--sp-2) var(--sp-3)",
        display: "grid",
        gridTemplateColumns: "auto 1fr",
        columnGap: "var(--sp-3)",
        rowGap: 2,
        fontSize: "var(--fs-xs)",
        fontFamily: "var(--font-mono)",
      }}
    >
      {rows.map(([k, v]) => (
        <span key={k} style={{ display: "contents" }}>
          <span style={{ color: "var(--text-tertiary)" }}>{k}</span>
          <span style={{ color: "var(--text-primary)" }}>{v}</span>
        </span>
      ))}
      {blocked ? (
        <span
          role="alert"
          style={{ gridColumn: "1 / -1", color: "var(--neg)", marginTop: 4 }}
        >
          ⚠ Broker reports this account as{" "}
          {profile.account_blocked ? "ACCOUNT-BLOCKED" : "TRADING-BLOCKED"} —
          no order can be placed until Alpaca clears it.
        </span>
      ) : null}
    </div>
  );
}

function FieldRow({
  field,
  draft,
  setDraft,
  stored,
  highlight,
  onClear,
  credsState,
}: {
  field: FieldDef;
  draft: Record<string, string>;
  setDraft: React.Dispatch<React.SetStateAction<Record<string, string>>>;
  stored?: { is_set: boolean; preview: string | null };
  highlight: boolean;
  onClear: (key: string) => void;
  /** P.107 — the credential list is still loading / failed to load. The
   *  field must not claim "NOT SET" from data it does not have. */
  credsState: "ok" | "loading" | "error";
}) {
  // P.107 — clipboard feedback for the ntfy topic (see the Copy button).
  const [copyState, setCopyState] = useState<"ok" | "fail" | null>(null);
  return (
    <div>
      <div
        style={{
          display: "flex",
          alignItems: "baseline",
          justifyContent: "space-between",
          marginBottom: 4,
        }}
      >
        <label
          htmlFor={`fld-${field.key}`}
          style={{
            fontSize: "var(--fs-xs)",
            letterSpacing: "0.08em",
            textTransform: "uppercase",
            color: "var(--text-tertiary)",
            fontFamily: "var(--font-mono)",
          }}
        >
          {field.label}
        </label>
        {stored?.is_set ? (
          <span style={{ display: "inline-flex", gap: 6, alignItems: "center" }}>
            <Pill variant="ok" dot>
              SET
            </Pill>
            <span
              style={{
                color: "var(--text-tertiary)",
                fontSize: "var(--fs-xs)",
                fontFamily: "var(--font-mono)",
              }}
            >
              {stored.preview ?? "…????"}
            </span>
            <button
              type="button"
              onClick={() => onClear(field.key)}
              style={clearBtn}
            >
              clear
            </button>
          </span>
        ) : credsState === "loading" ? (
          <Pill variant="neutral">…</Pill>
        ) : credsState === "error" ? (
          <Pill variant="warn" dot>
            KEYCHAIN UNREADABLE
          </Pill>
        ) : (
          <Pill variant="neutral">NOT SET</Pill>
        )}
      </div>
      {field.options ? (
        // P.91 — non-secret choice (e.g. the Alpaca data plan). The
        // stored preview IS the current value for these (last-4 of
        // "BASIC" is "ASIC" — so we show the draft or a placeholder).
        <select
          id={`fld-${field.key}`}
          value={draft[field.key] ?? ""}
          onChange={(e) =>
            setDraft((s) => ({ ...s, [field.key]: e.target.value }))
          }
          aria-label={field.label}
          style={{
            ...inputStyle,
            ...(highlight
              ? { outline: "2px solid var(--cyan)", outlineOffset: 2 }
              : {}),
          }}
        >
          <option value="">
            {stored?.is_set ? "(keep current)" : "(choose)"}
          </option>
          {field.options.map((o) => (
            <option key={o.value} value={o.value}>
              {o.label}
            </option>
          ))}
        </select>
      ) : (
        <input
          id={`fld-${field.key}`}
          type={field.plain ? "text" : "password"}
          autoComplete="off"
          placeholder={
            field.plain
              ? "https://ntfy.sh"
              : stored?.is_set
                ? "(replace)"
                : "paste key"
          }
          value={draft[field.key] ?? ""}
          onChange={(e) =>
            setDraft((s) => ({ ...s, [field.key]: e.target.value }))
          }
          style={{
            ...inputStyle,
            // P.34 — temporary cyan ring when ConnectButton brought the
            // operator here.
            ...(highlight
              ? {
                  outline: "2px solid var(--cyan)",
                  outlineOffset: 2,
                }
              : {}),
          }}
        />
      )}
      {field.generate ? (
        <div style={{ display: "flex", gap: 6, marginTop: 6 }}>
          <button
            type="button"
            data-testid="ntfy-generate"
            onClick={() =>
              setDraft((s) => ({ ...s, [field.key]: generateNtfyTopic() }))
            }
            style={clearBtn}
          >
            Generate
          </button>
          <button
            type="button"
            data-testid="ntfy-copy"
            disabled={!draft[field.key]}
            // P.107 — `void navigator.clipboard?.writeText(v)` swallowed an
            // unavailable clipboard AND discarded the promise, so a
            // permission/non-secure-context rejection was invisible, and a
            // success gave no feedback either.
            onClick={async () => {
              const v = draft[field.key];
              if (!v) return;
              try {
                await navigator.clipboard.writeText(v);
                setCopyState("ok");
              } catch {
                setCopyState("fail");
              }
              window.setTimeout(() => setCopyState(null), 4000);
            }}
            style={clearBtn}
          >
            Copy
          </button>
          {copyState ? (
            <span
              data-testid="ntfy-copy-state"
              style={{
                fontSize: "var(--fs-xs)",
                alignSelf: "center",
                color: copyState === "ok" ? "var(--pos)" : "var(--amber)",
              }}
            >
              {copyState === "ok"
                ? "Copied ✓"
                : "Copy failed — select the topic below and copy it by hand"}
            </span>
          ) : null}
          {draft[field.key] ? (
            // P.107 — this is the ONLY time the topic is ever shown: the
            // field is a password input and the stored value is never
            // echoed back. It must be selectable, and it must say so.
            <div
              style={{
                flexBasis: "100%",
                border: "1px solid var(--amber)",
                borderRadius: "var(--r-sm)",
                padding: "var(--sp-2)",
                display: "flex",
                flexDirection: "column",
                gap: 4,
              }}
            >
              <span style={{ color: "var(--amber)", fontSize: "var(--fs-xs)" }}>
                Subscribe to this in the ntfy app now — you will not be shown
                it again after you save.
              </span>
              <input
                data-testid="ntfy-topic-draft"
                readOnly
                value={draft[field.key]}
                onFocus={(e) => e.currentTarget.select()}
                style={{
                  width: "100%",
                  fontFamily: "var(--font-mono)",
                  fontSize: "var(--fs-xs)",
                  color: "var(--text-primary)",
                  background: "var(--bg-panel)",
                  border: "1px solid var(--border-subtle)",
                  borderRadius: "var(--r-sm)",
                  padding: "4px 6px",
                }}
              />
            </div>
          ) : null}
        </div>
      ) : null}
      <span
        style={{
          color: "var(--text-tertiary)",
          fontSize: "var(--fs-xs)",
          marginTop: 2,
          display: "block",
        }}
      >
        {field.hint}
      </span>
    </div>
  );
}

/** P.100 — a long random ntfy topic, generated in the browser.
 *
 *  On the public ntfy.sh server the topic IS the credential: anyone who
 *  guesses or learns it can read the alerts and post fakes. 128 bits from
 *  the platform CSPRNG makes guessing hopeless; the operator never has to
 *  invent one (and "tra-alerts" is exactly what they would invent). */
export function generateNtfyTopic(): string {
  const bytes = new Uint8Array(16);
  if (typeof crypto !== "undefined" && crypto.getRandomValues) {
    crypto.getRandomValues(bytes);
  } else {
    for (let i = 0; i < bytes.length; i++) {
      bytes[i] = Math.floor(Math.random() * 256);
    }
  }
  const hex = Array.from(bytes)
    .map((b) => b.toString(16).padStart(2, "0"))
    .join("");
  return `tra-${hex}`;
}

const inputStyle: React.CSSProperties = {
  width: "100%",
  background: "var(--bg-app)",
  border: "1px solid var(--border-default)",
  color: "var(--text-primary)",
  padding: "8px 10px",
  fontFamily: "var(--font-mono)",
  fontSize: "var(--fs-sm)",
  borderRadius: "var(--r-sm)",
  boxSizing: "border-box",
};
const primaryBtn: React.CSSProperties = {
  flex: 1,
  padding: "8px 14px",
  background: "var(--cyan)",
  color: "var(--bg-app)",
  border: "1px solid var(--cyan)",
  fontSize: "var(--fs-sm)",
  letterSpacing: "0.08em",
  fontWeight: 700,
  textTransform: "uppercase",
  fontFamily: "var(--font-mono)",
  borderRadius: "var(--r-sm)",
  cursor: "pointer",
};
const secondaryBtn: React.CSSProperties = {
  padding: "8px 14px",
  background: "transparent",
  color: "var(--text-secondary)",
  border: "1px solid var(--border-default)",
  fontSize: "var(--fs-sm)",
  letterSpacing: "0.08em",
  fontWeight: 600,
  textTransform: "uppercase",
  fontFamily: "var(--font-mono)",
  borderRadius: "var(--r-sm)",
  cursor: "pointer",
};
const testBtn: React.CSSProperties = {
  padding: "4px 10px",
  background: "transparent",
  color: "var(--cyan)",
  border: "1px solid var(--cyan)",
  fontSize: "var(--fs-xs)",
  letterSpacing: "0.04em",
  fontWeight: 600,
  fontFamily: "var(--font-mono)",
  borderRadius: "var(--r-sm)",
  cursor: "pointer",
};
const clearBtn: React.CSSProperties = {
  background: "transparent",
  border: "none",
  color: "var(--text-tertiary)",
  fontSize: "var(--fs-xs)",
  cursor: "pointer",
  textDecoration: "underline",
};
