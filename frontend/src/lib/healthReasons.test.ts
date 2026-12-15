/**
 * healthReasons (P.106) — the hero card must NAME the problem.
 *
 * The regression these pin: the card used to say "running with a warning —
 * check the SYSTEM badge" while `/api/health/summary` already carried the
 * operator-readable reason. Every case below is a real payload shape from
 * `app/api/health.py`.
 */
import { describe, it, expect } from "vitest";

import { explainHealth } from "./healthReasons";
import type { HealthSummary } from "./hooks/useHealthSummary";

function base(over: Partial<HealthSummary> = {}): HealthSummary {
  return {
    status: "ok",
    ts: "2026-09-22T00:00:00Z",
    overall: "green",
    reasons: [],
    engine_running: true,
    paused: false,
    kill_switch_engaged: false,
    breaker_tier: "OK",
    breaker_loss_pct: null,
    strategies_armed: 10,
    errors_1h: 0,
    warnings_1h: 0,
    last_trade_ago_s: null,
    data_source: "live",
    most_recent_bar_age_s: null,
    clock_skew_s: 0,
    internet_ok: true,
    internet_last_check: null,
    db_size_mb: 1,
    ...over,
  } as HealthSummary;
}

describe("explainHealth", () => {
  it("says nothing when the bot is healthy", () => {
    expect(explainHealth(base())).toEqual([]);
    expect(explainHealth(undefined)).toEqual([]);
  });

  it("names the alert-channel gap and offers the fix that closes it", () => {
    // The amber every operator hits first. The backend already writes the
    // reason; before P.106 the card threw it away.
    const out = explainHealth(
      base({
        overall: "amber",
        reasons: ["wiring_gaps_1"],
        wiring: {
          status: "gaps",
          gaps: 1,
          acknowledged: 2,
          detail: [
            {
              key: "alert_channel_verified",
              label: "a verified alert channel can reach the operator",
              reason:
                "no alert channel has been verified - CRITICAL events reach the dashboard and the audit log only. Settings -> Alerts, then press Test.",
              severity: "amber",
            },
          ],
        },
      }),
    );
    expect(out).toHaveLength(1);
    expect(out[0]?.short).toMatch(/No alert channel is verified/i);
    // The full backend text survives as the hover detail — nothing is lost.
    expect(out[0]?.text).toMatch(/Settings -> Alerts/);
    expect(out[0]?.fix?.drawer).toBe("settings");
    expect(out[0]?.fix?.field).toBe("ntfy_topic");
  });

  it("never renders the bare wiring count beside the gap it describes", () => {
    const out = explainHealth(
      base({
        overall: "amber",
        reasons: ["wiring_gaps_1"],
        wiring: {
          status: "gaps",
          gaps: 1,
          acknowledged: 0,
          detail: [
            {
              key: "alert_channel_verified",
              label: "x",
              reason: "no alert channel has been verified",
              severity: "amber",
            },
          ],
        },
      }),
    );
    expect(out.map((e) => e.key)).toEqual(["wiring:alert_channel_verified"]);
  });

  it("shows the redirected-state note verbatim", () => {
    const note =
      "Running against redirected state — TRA_DATA_DIR is set, so all app state is being read from somewhere else.";
    const out = explainHealth(
      base({
        overall: "amber",
        reasons: ["state_redirected"],
        state_redirect: note,
      } as Partial<HealthSummary>),
    );
    expect(out).toHaveLength(1);
    expect(out[0]?.text).toBe(note);
  });

  it("puts a kill-switch reason first, above everything else", () => {
    const out = explainHealth(
      base({
        overall: "red",
        reasons: ["kill_switch_engaged", "errors_1h_4"],
        kill_switch_engaged: true,
        kill_reason_decoded: "Daily-loss breaker hit the flatten tier.",
      }),
    );
    expect(out[0]?.text).toBe("Daily-loss breaker hit the flatten tier.");
    // …and the bare kill code is not repeated underneath it.
    expect(out.map((e) => e.key)).not.toContain("kill_switch_engaged");
  });

  it("translates machine codes into sentences a non-developer can act on", () => {
    const out = explainHealth(
      base({
        overall: "red",
        reasons: ["internet_offline", "clock_skew_1800s", "breaker_PAUSE"],
        internet_ok: false,
        clock_skew_s: 1800,
        breaker_tier: "PAUSE",
      }),
    );
    const texts = out.map((e) => e.short);
    expect(texts[0]).toMatch(/No internet connection/i);
    expect(texts[1]).toMatch(/clock is off by about 30 minutes/i);
    expect(texts[2]).toMatch(/breaker is at PAUSE/i);
    // No raw code leaks into operator-facing text.
    expect(texts.join(" ")).not.toMatch(/clock_skew|breaker_|internet_offline/);
  });

  it("routes error counts to the log rather than leaving them unactionable", () => {
    const out = explainHealth(
      base({ overall: "amber", reasons: ["errors_1h_7"], errors_1h: 7 }),
    );
    expect(out[0]?.short).toBe("7 errors in the last hour.");
    expect(out[0]?.fix?.drawer).toBe("audit");
  });

  it("keeps every short form on one line", () => {
    const long = "x".repeat(400);
    const out = explainHealth(
      base({
        overall: "amber",
        reasons: ["wiring_gaps_1"],
        wiring: {
          status: "gaps",
          gaps: 1,
          acknowledged: 0,
          detail: [
            { key: "something_new", label: "l", reason: long, severity: "amber" },
          ],
        },
      }),
    );
    expect(out[0]?.short.length).toBeLessThanOrEqual(120);
    expect(out[0]?.text).toBe(long); // full text still available on hover
  });

  it("ignores acknowledged wiring gaps — they are not a problem", () => {
    const out = explainHealth(
      base({
        overall: "green",
        reasons: [],
        wiring: {
          status: "ok",
          gaps: 0,
          acknowledged: 1,
          detail: [
            {
              key: "known_deferred",
              label: "l",
              reason: "documented deferral",
              severity: "acknowledged",
            },
          ],
        },
      }),
    );
    expect(out).toEqual([]);
  });
});

describe("explainHealth — cross-mode orphaned positions (P.107)", () => {
  // The condition nothing in the app reported: a row left OPEN under a
  // mode we are no longer running. Every exit path is mode-scoped, so the
  // app manages nothing about it — and a mode switch could create this
  // silently and permanently.
  it("names the symbols and says the app no longer manages them", () => {
    const out = explainHealth(
      base({
        overall: "amber",
        reasons: ["cross_mode_open_positions_2"],
        cross_mode_open_positions: [
          { symbol: "CRM", source: "PAPER" },
          { symbol: "SPY", source: "PAPER" },
        ],
      } as Partial<HealthSummary>),
    );
    expect(out).toHaveLength(1);
    expect(out[0]?.short).toContain("CRM");
    expect(out[0]?.short).toContain("SPY");
    expect(out[0]?.short).toMatch(/no longer manages/i);
    expect(out[0]?.text).toMatch(/expire at the close/i);
    // The bare count must not also render as its own raw code.
    expect(out.map((e) => e.key)).not.toContain("cross_mode_open_positions_2");
  });

  it("uses singular wording for one position", () => {
    const out = explainHealth(
      base({
        overall: "amber",
        reasons: ["cross_mode_open_positions_1"],
        cross_mode_open_positions: [{ symbol: "AAPL", source: "LIVE" }],
      } as Partial<HealthSummary>),
    );
    expect(out[0]?.short).toMatch(/1 position left open in LIVE \(AAPL\)/);
    expect(out[0]?.short).not.toMatch(/positions/);
  });

  it("says nothing when there are none", () => {
    expect(
      explainHealth(base({ cross_mode_open_positions: [] } as Partial<HealthSummary>)),
    ).toEqual([]);
  });
});
