/**
 * Vitest setup — runs before every test file.
 *
 * happy-dom is the default DOM implementation (faster than jsdom). We extend
 * expect with @testing-library/jest-dom matchers so component tests can use
 * .toBeInTheDocument() etc.
 */
import "@testing-library/jest-dom/vitest";
import { afterEach } from "vitest";
import { cleanup } from "@testing-library/react";

afterEach(() => {
  cleanup();
});

// Stub matchMedia for components that read prefers-reduced-motion.
if (typeof window !== "undefined" && !window.matchMedia) {
  window.matchMedia = ((query: string) => ({
    matches: false,
    media: query,
    onchange: null,
    addEventListener: () => {},
    removeEventListener: () => {},
    addListener: () => {},
    removeListener: () => {},
    dispatchEvent: () => false,
  })) as unknown as typeof window.matchMedia;
}

// Stub WebSocket for tests that mount components which acquire the WS
// singleton (AppFrame mounts useWsConnection on every render). happy-dom
// doesn't ship a WebSocket constructor — our singleton's reconnect logic
// is exercised in dedicated tests; here we just need a no-op so renders
// don't crash with TypeError.
if (typeof globalThis.WebSocket === "undefined") {
  class StubWebSocket {
    static readonly CONNECTING = 0 as const;
    static readonly OPEN = 1 as const;
    static readonly CLOSING = 2 as const;
    static readonly CLOSED = 3 as const;
    readyState = 0;
    url: string;
    onopen: ((ev: unknown) => void) | null = null;
    onmessage: ((ev: unknown) => void) | null = null;
    onclose: ((ev: unknown) => void) | null = null;
    onerror: ((ev: unknown) => void) | null = null;
    constructor(url: string) {
      this.url = url;
    }
    addEventListener(): void {}
    removeEventListener(): void {}
    send(): void {}
    close(): void {
      this.readyState = 3;
    }
  }
  // @ts-expect-error — happy-dom-only stub
  globalThis.WebSocket = StubWebSocket;
}
