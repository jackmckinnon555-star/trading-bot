/// <reference types="vitest" />
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import { visualizer } from "rollup-plugin-visualizer";
import path from "node:path";
import type { ProxyOptions } from "vite";
import { devProxyOrigin } from "./src/lib/devProxyOrigin";

const BACKEND = "http://localhost:8000";

// P.103 round 22 (security#1) — the backend's origin guard refuses a
// state-changing request whose Origin is another site. `changeOrigin`
// rewrites the Host to the backend, not the Origin, so the dev UI on any
// port but the one on CORS_ORIGINS (5173) was refused on every button. A
// request from the dev server's own page on a loopback address gets the
// backend's origin; one from any other page keeps its own and is still
// refused.
const passOwnOrigin: NonNullable<ProxyOptions["configure"]> = (proxy) => {
  proxy.on("proxyReq", (proxyReq, req) => {
    const to = devProxyOrigin(req.headers.origin, req.headers.host, BACKEND);
    if (to) proxyReq.setHeader("origin", to);
  });
  proxy.on("proxyReqWs", (proxyReq, req) => {
    const to = devProxyOrigin(req.headers.origin, req.headers.host, BACKEND);
    if (to) proxyReq.setHeader("origin", to);
  });
};

// Per plan §10: initial JS bundle ≤ 350 KB gzipped. The vendor split is
// hand-tuned because Plotly basic is ~216 KB gz and MUST stay isolated so it
// only loads on routes that need it (Analytics).
export default defineConfig({
  plugins: [
    react(),
    visualizer({
      filename: "dist/stats.html",
      gzipSize: true,
      brotliSize: true,
      open: false,
    }),
  ],
  resolve: {
    alias: {
      "@": path.resolve(__dirname, "src"),
    },
  },
  server: {
    port: 5173,
    strictPort: false,
    proxy: {
      "/api": {
        target: BACKEND,
        changeOrigin: true,
        configure: passOwnOrigin,
      },
      "/ws": {
        target: "ws://localhost:8000",
        ws: true,
        changeOrigin: true,
        configure: passOwnOrigin,
      },
    },
  },
  build: {
    // Build output goes into the backend's static-mount path so PyInstaller
    // bundles the SPA via --add-data "app/web_static;app/web_static".
    outDir: path.resolve(__dirname, "../backend/app/web_static"),
    emptyOutDir: true,
    target: "es2022",
    // P.31 F6 — sourcemaps belong in dev only. Bundling them adds
    // ~2.3MB to backend/app/web_static (roughly doubling the SPA
    // bundle) which the PyInstaller installer carries unchanged.
    // `pnpm dev` always emits sourcemaps; production `pnpm build`
    // produces a leaner bundle.
    sourcemap: process.env.NODE_ENV === "development",
    chunkSizeWarningLimit: 1024,
    rollupOptions: {
      output: {
        manualChunks: {
          react: ["react", "react-dom", "react-router-dom"],
          query: ["@tanstack/react-query"],
          table: ["@tanstack/react-table", "@tanstack/react-virtual"],
          plotly: ["plotly.js-basic-dist-min", "react-plotly.js"],
          charts: ["lightweight-charts", "recharts", "uplot"],
          cmdk: ["cmdk"],
        },
      },
    },
  },
  test: {
    environment: "happy-dom",
    setupFiles: ["./src/test-setup.ts"],
    globals: true,
    css: true,
  },
});
