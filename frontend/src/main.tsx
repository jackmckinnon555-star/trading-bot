/**
 * App bootstrap.
 *
 * Theme CSS is imported here in a fixed order: tokens → reset → globals.
 * This guarantees CSS-variable values exist before the reset references them.
 *
 * StrictMode is intentionally OFF for the initial App render because the WS
 * client (Step 9) is a ref-counted singleton — StrictMode's double-invoke
 * would produce two parallel WS connections during development. Once the
 * singleton lands, StrictMode can be re-enabled.
 */
import React from "react";
import ReactDOM from "react-dom/client";
import { App } from "./App";
import { applyAppearance, readAppearance } from "./lib/hooks/useAppearance";

import "./theme/tokens.css";
import "./theme/reset.css";
import "./theme/globals.css";
// P.94 — the five instrument worlds. Loaded last so the
// `:root[data-world]` blocks win the cascade. Inert unless the instrument
// shell is active, because that is the only time the attribute is set.
import "./theme/worlds.css";

// P.94 — paint the stored shell/world onto <html> BEFORE the first React
// render so a non-default appearance never flashes the classic palette.
applyAppearance(readAppearance());

const rootEl = document.getElementById("root");
if (!rootEl) {
  throw new Error("#root element missing from index.html");
}

ReactDOM.createRoot(rootEl).render(<App />);

// Vite HMR — keep dev fast.
if (import.meta.hot) {
  import.meta.hot.accept();
}

// React import kept for JSX runtime detection in older toolchains.
void React;
