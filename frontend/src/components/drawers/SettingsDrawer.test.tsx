/**
 * P.34 — SettingsDrawer focus listener test.
 *
 * Verifies the drawer subscribes to `tra:settings-focus` events
 * (dispatched by AppFrame when ConnectButton fires `tra:open-drawer`
 * with a `focusField`), scrolls + focuses the named input, and
 * applies a temporary highlight ring.
 */
import {
  describe,
  expect,
  it,
  vi,
  beforeEach,
  afterEach,
} from "vitest";
import { fireEvent, render, screen, act } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

import { SettingsDrawer, generateNtfyTopic } from "./SettingsDrawer";


// P.43.A — stub the federation status call so FederationPanel
// doesn't fire a real, unmocked network request (a latent flake).
// Every OTHER URL is left to REJECT — that is exactly what happened
// before this mock existed (no global fetch stub → real fetch
// fails), so the drawer's other panels stay in their error/loading
// branches. Returning a blanket `{}` success instead would crash
// panels like LiveLockStatus that expect a shaped payload.
let originalFetch: typeof fetch;

function mockFetch() {
  global.fetch = vi.fn((input: RequestInfo | URL) => {
    const url = typeof input === "string" ? input : input.toString();
    if (url.includes("/api/federation/status")) {
      return Promise.resolve(
        new Response(
          JSON.stringify({
            mode: "solo",
            instance_id: "test-instance-0001",
            user_id: "OP",
            team_id: null,
            note: "Solo mode — team sync ships in a future release.",
          }),
          {
            status: 200,
            headers: { "Content-Type": "application/json" },
          },
        ),
      );
    }
    return Promise.reject(new Error("not mocked in SettingsDrawer test"));
  }) as unknown as typeof fetch;
}

beforeEach(() => {
  originalFetch = global.fetch;
  mockFetch();
});
afterEach(() => {
  global.fetch = originalFetch;
});


function withClient(node: React.ReactNode) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return (
    <MemoryRouter>
      <QueryClientProvider client={qc}>{node}</QueryClientProvider>
    </MemoryRouter>
  );
}

describe("SettingsDrawer", () => {
  it("renders the credential sections with their headings (P.91 two Alpaca slots)", () => {
    render(withClient(<SettingsDrawer open={true} onClose={() => {}} />));
    expect(screen.getByText(/Paper account · OPTIONAL/)).toBeInTheDocument();
    expect(screen.getByText(/LIVE account · REAL MONEY/)).toBeInTheDocument();
    expect(screen.getByText(/LLM · OPTIONAL/)).toBeInTheDocument();
    expect(screen.getByText(/News \+ Events/)).toBeInTheDocument();
    expect(screen.getByText(/^Alerts ·/)).toBeInTheDocument();
  });

  it("P.104 — the dead-man's-switch card renders with its field", () => {
    // The only alert path that survives the app or the host dying; every
    // other channel dispatches on our own event loop. If this card is not
    // reachable the operator cannot configure the one thing that would have
    // told them about 6 mid-session host crashes.
    render(withClient(<SettingsDrawer open={true} onClose={() => {}} />));
    expect(screen.getByText(/Dead-man's switch/)).toBeInTheDocument();
    expect(
      screen.getByText(/EXTERNAL_HEARTBEAT_URL \(optional\)/),
    ).toBeInTheDocument();
  });

  it("P.98 H — the header P/L switch is mounted outside the advanced accordion", () => {
    render(withClient(<SettingsDrawer open={true} onClose={() => {}} />));
    expect(document.getElementById("fld-pnl-header-scope")).not.toBeNull();
    expect(
      screen.getByRole("radio", { name: /Whole account \(previous view\)/ }),
    ).toBeInTheDocument();
  });

  /**
   * P.95 P1e — the Alerts section copy must not undersell the gate.
   *
   * `guarded_enable` (backend/app/modules/strategies/live_enable.py, gate 3)
   * REFUSES to arm any strategy in LIVE unless an alert channel was verified
   * within ALERT_MAX_AGE_DAYS (7) AND is still configured. Calling that
   * section "OPTIONAL" taught the operator the opposite of the rule they
   * were about to hit while connecting a real brokerage account.
   */
  it("P.95 — Alerts section is labelled REQUIRED FOR LIVE, not OPTIONAL", () => {
    render(withClient(<SettingsDrawer open={true} onClose={() => {}} />));
    const section = screen.getByTestId("settings-section-slack");
    const text = section.textContent ?? "";

    // The false "OPTIONAL" label is gone from the title.
    const title = screen.getByText(/^Alerts ·/).textContent ?? "";
    expect(title).not.toMatch(/optional/i);
    expect(title).toMatch(/required for live/i);

    // The body states BOTH halves of the rule: hard requirement in LIVE,
    // optional elsewhere.
    expect(text).toMatch(/LIVE/);
    expect(text).toMatch(/optional in DEMO|optional in PAPER|DEMO \/ PAPER|DEMO and PAPER/i);
    // …and names the ≤7-day verification window the backend enforces.
    expect(text).toMatch(/7 days|7-day/i);
  });

  /**
   * P.95 P1e — the EMAIL_ALERTS_TO hint used to say "SMTP server is
   * configured server-side via env vars". It is not: the sender + App
   * Password are KEYCHAIN credentials entered in the "Email reports"
   * section directly below, and host/port default to Gmail in config.py.
   * The operator has chosen the email alert path, so this hint is on the
   * critical path to a verified channel.
   */
  it("P.95 — EMAIL_ALERTS_TO hint points at the Email reports section, not env vars", () => {
    render(withClient(<SettingsDrawer open={true} onClose={() => {}} />));
    const section = screen.getByTestId("settings-section-slack");
    const text = section.textContent ?? "";

    // The false claim is gone.
    expect(text).not.toMatch(/server-side/i);
    expect(text).not.toMatch(/env var/i);

    // It points at where the credentials really live…
    expect(text).toMatch(/Email reports/);
    // …warns that Gmail needs an App Password, not the account password…
    expect(text).toMatch(/16-character/i);
    expect(text).toMatch(/App Password/i);
    // …and names the ONE button that stamps the email channel verified.
    expect(text).toMatch(/Send test email/i);
  });

  it("P.91 — LIVE slot is a separate, red-framed section with its own inputs + data-plan select", () => {
    render(withClient(<SettingsDrawer open={true} onClose={() => {}} />));
    const live = screen.getByTestId("settings-section-alpaca_live");
    expect(live.getAttribute("data-danger")).toBe("1");
    expect(
      screen.getByTestId("settings-section-alpaca").getAttribute("data-danger"),
    ).toBeNull();
    expect(document.getElementById("fld-alpaca_live_key")).not.toBeNull();
    expect(document.getElementById("fld-alpaca_live_secret")).not.toBeNull();
    // The paper section carries the data-plan choice as a <select>.
    const plan = document.getElementById("fld-alpaca_data_plan");
    expect(plan).not.toBeNull();
    expect(plan!.tagName).toBe("SELECT");
    // The retired alpaca_paper flag has NO field anywhere.
    expect(document.getElementById("fld-alpaca_paper")).toBeNull();
  });

  it("P.91 — renders the account profile card after a successful LIVE test", async () => {
    // Route the live-slot test to a fake success with a profile.
    global.fetch = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/settings/credentials/test/alpaca_live")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              ok: true,
              status: "OK",
              detail: "LIVE account verified — account …5678",
              latency_ms: 42,
              slot: "live",
              venue: "live",
              profile: {
                account_last4: "5678",
                status: "ACTIVE",
                equity: 21000,
                pattern_day_trader: false,
                daytrade_count: 1,
                multiplier: 2,
                account_type: "margin",
                shorting_enabled: false,
                options_approved_level: 0,
                trading_blocked: false,
                account_blocked: false,
              },
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          ),
        );
      }
      void init;
      return Promise.reject(new Error("not mocked"));
    }) as unknown as typeof fetch;

    render(withClient(<SettingsDrawer open={true} onClose={() => {}} />));
    const live = screen.getByTestId("settings-section-alpaca_live");
    const btn = live.querySelector("button");
    expect(btn).not.toBeNull();
    await act(async () => {
      fireEvent.click(btn!);
      await new Promise((r) => setTimeout(r, 50));
    });
    const card = await screen.findByTestId("account-profile-live");
    expect(card.textContent).toContain("…5678");
    expect(card.textContent).toContain("margin");
    expect(card.textContent).toContain("LIVE (real money)");
    // Never the full account number.
    expect(card.textContent).not.toContain("PA12345678");
  });

  it("renders the Federation panel (P.43 Phase 0) behind the advanced accordion", () => {
    // P.77.C4 — the nine expert panels live behind a persisted accordion
    // that defaults CLOSED; the persisted flag opens it.
    localStorage.setItem("tra:settings-advanced-open", "1");
    try {
      render(withClient(<SettingsDrawer open={true} onClose={() => {}} />));
      expect(screen.getByTestId("federation-panel")).toBeInTheDocument();
      expect(screen.getByText("Federation")).toBeInTheDocument();
    } finally {
      localStorage.removeItem("tra:settings-advanced-open");
    }
  });

  it("hides the expert panels by default behind the advanced toggle (P.77.C4)", () => {
    localStorage.removeItem("tra:settings-advanced-open");
    render(withClient(<SettingsDrawer open={true} onClose={() => {}} />));
    expect(screen.queryByTestId("federation-panel")).toBeNull();
    const toggle = screen.getByTestId("settings-advanced-toggle");
    expect(toggle.getAttribute("aria-expanded")).toBe("false");
    fireEvent.click(toggle);
    expect(screen.getByTestId("federation-panel")).toBeInTheDocument();
    expect(localStorage.getItem("tra:settings-advanced-open")).toBe("1");
    localStorage.removeItem("tra:settings-advanced-open");
  });

  it("renders all credential inputs with stable IDs", () => {
    render(withClient(<SettingsDrawer open={true} onClose={() => {}} />));
    for (const id of [
      "fld-alpaca_key",
      "fld-alpaca_secret",
      "fld-anthropic_key",
      "fld-finnhub_key",
      "fld-polygon_news_key",
      "fld-slack_alerts_webhook",
      "fld-email_alerts_to",
      // P.100 — ntfy phone alerts.
      "fld-ntfy_topic",
      "fld-ntfy_server",
      "fld-ntfy_token",
    ]) {
      expect(document.getElementById(id)).not.toBeNull();
    }
  });

  it("scrolls + focuses the named input when tra:settings-focus fires", async () => {
    render(withClient(<SettingsDrawer open={true} onClose={() => {}} />));
    const input = document.getElementById(
      "fld-anthropic_key",
    ) as HTMLInputElement | null;
    expect(input).not.toBeNull();

    await act(async () => {
      window.dispatchEvent(
        new CustomEvent("tra:settings-focus", { detail: "anthropic_key" }),
      );
      // Drawer schedules the focus on a 250ms timeout; advance past it.
      await new Promise((r) => setTimeout(r, 350));
    });

    expect(document.activeElement).toBe(input);
  });

  it("P.99 — a focus target inside the closed advanced section opens it, then lands there", async () => {
    localStorage.removeItem("tra:settings-advanced-open");
    render(withClient(<SettingsDrawer open={true} onClose={() => {}} />));
    expect(document.getElementById("fld-reset-pnl")).toBeNull();

    await act(async () => {
      window.dispatchEvent(
        new CustomEvent("tra:settings-focus", { detail: "reset-pnl" }),
      );
      // 250 ms deferral + the re-try once the section has rendered.
      await new Promise((r) => setTimeout(r, 450));
    });

    const target = document.getElementById("fld-reset-pnl");
    expect(target).not.toBeNull();
    expect(screen.getByTestId("settings-advanced-toggle")).toHaveAttribute(
      "aria-expanded",
      "true",
    );
    expect(document.activeElement).toBe(target);
    localStorage.removeItem("tra:settings-advanced-open");
  });
});

describe("SettingsDrawer — P.100 ntfy phone alerts", () => {
  it("renders the ntfy section with the generate + copy controls", () => {
    render(withClient(<SettingsDrawer open={true} onClose={() => {}} />));
    expect(screen.getByText(/Phone alerts \(ntfy\)/)).toBeTruthy();
    expect(screen.getByTestId("ntfy-generate")).toBeTruthy();
    expect(screen.getByTestId("ntfy-copy")).toBeTruthy();
  });

  it("states the honest limit — no alert reaches you when the app is not running", () => {
    render(withClient(<SettingsDrawer open={true} onClose={() => {}} />));
    expect(
      screen.getByText(/machine is asleep, offline, or the app is not running/),
    ).toBeTruthy();
  });

  it("generates a long random topic (guessable topics are the whole risk)", () => {
    const a = generateNtfyTopic();
    const b = generateNtfyTopic();
    expect(a).toMatch(/^tra-[0-9a-f]{32}$/);
    expect(a).not.toBe(b);
  });
});

describe("SettingsDrawer — P.107 orientation + verification actions", () => {
  it("states the order of operations at the top, before any card", () => {
    // The audit's finding was not that a card was unclear — it was that
    // nine cards in a column imply no order, so a non-developer reads them
    // as nine unrelated optional things. They are not.
    render(withClient(<SettingsDrawer open={true} onClose={() => {}} />));
    const list = screen.getByTestId("settings-setup-checklist");
    expect(list).toBeInTheDocument();
    expect(list.textContent).toMatch(/do these in order/i);

    // Every step the operator has to walk, in the order they walk it.
    for (const key of ["demo", "paper", "alerts", "deadman", "live"]) {
      expect(screen.getByTestId(`setup-step-${key}`)).toBeInTheDocument();
    }
  });

  it("marks the no-setup step done and never guesses an unknown one", () => {
    // With the credential list unavailable (fetch rejects in this suite),
    // the alert-channel and LIVE steps must read as UNKNOWN, not as "not
    // done" — claiming a gate is unsatisfied from data we could not read
    // is the same class of lie as claiming it is satisfied.
    render(withClient(<SettingsDrawer open={true} onClose={() => {}} />));
    expect(screen.getByTestId("setup-step-demo")).toHaveAttribute(
      "data-done",
      "true",
    );
    expect(screen.getByTestId("setup-step-alerts")).toHaveAttribute(
      "data-done",
      "unknown",
    );
    expect(screen.getByTestId("setup-step-live")).toHaveAttribute(
      "data-done",
      "unknown",
    );
  });

  it("puts 'Send test email' in the card that holds the SMTP credentials", () => {
    // It used to live only on the dashboard's Reports card, while this
    // card's copy sent the operator hunting for it — and it is the ONE
    // action that marks EMAIL as the verified alert channel LIVE needs.
    render(withClient(<SettingsDrawer open={true} onClose={() => {}} />));
    const btn = screen.getByTestId("settings-send-test-email");
    expect(btn).toBeInTheDocument();
    expect(btn.textContent).toMatch(/send test email/i);
  });

  it("the Alerts card still says it is required for LIVE while naming the pick-one rule", () => {
    render(withClient(<SettingsDrawer open={true} onClose={() => {}} />));
    const title = screen.getByText(/^Alerts ·/).textContent ?? "";
    expect(title).toMatch(/required for live/i);
    expect(title).toMatch(/pick one/i);
    expect(title).not.toMatch(/optional/i);
  });
});
