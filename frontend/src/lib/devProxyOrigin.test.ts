/**
 * P.103 round 22 (security#1) — the Vite dev proxy gives its own page's
 * requests the backend's origin, and only those.
 */
import { describe, expect, it } from "vitest";

import { devProxyOrigin } from "./devProxyOrigin";

const BACKEND = "http://localhost:8000";

describe("devProxyOrigin", () => {
  it.each([
    ["http://localhost:5180", "localhost:5180"],
    ["http://127.0.0.1:5173", "127.0.0.1:5173"],
    ["http://[::1]:5174", "[::1]:5174"],
    ["http://app.localhost:5180", "app.localhost:5180"],
  ])("the dev server's own page %s gets the backend origin", (origin, host) => {
    expect(devProxyOrigin(origin, host, BACKEND)).toBe(BACKEND);
  });

  it.each([
    // another site's page posting through the dev server
    ["https://evil.example", "localhost:5180"],
    // another local port
    ["http://localhost:9999", "localhost:5180"],
    // a non-loopback name (DNS rebinding) is never rewritten
    ["http://evil.example:5180", "evil.example:5180"],
    // a LAN address: not loopback
    ["http://192.168.1.5:5173", "192.168.1.5:5173"],
    // no Origin (not a browser request) or no Host
    [undefined, "localhost:5180"],
    ["http://localhost:5180", undefined],
  ])("keeps %s (sent to %s) as it is", (origin, host) => {
    expect(devProxyOrigin(origin, host, BACKEND)).toBeNull();
  });
});
