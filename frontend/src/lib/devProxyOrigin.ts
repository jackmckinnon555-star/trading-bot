/**
 * P.103 round 22 (security#1) — the Origin the Vite dev proxy forwards.
 *
 * The backend's origin guard refuses a state-changing /api request whose
 * Origin is another site. The dev proxy's `changeOrigin` rewrites the Host
 * header to the backend but not the Origin, so the dev UI on any port but the
 * one on CORS_ORIGINS was refused on every button.
 *
 * Returns the backend origin to send instead when the request came from the
 * dev server's own page on a loopback address (its Origin is exactly the
 * address it was sent to), else null (the Origin is forwarded as it is, and a
 * page on another site is still refused). Used by vite.config.ts only.
 */
const LOOPBACK = new Set(["localhost", "127.0.0.1", "[::1]"]);

export function devProxyOrigin(
  origin: string | undefined,
  host: string | undefined,
  backend: string,
): string | null {
  if (!origin || !host) return null;
  const h = host.trim().toLowerCase();
  const name = h.startsWith("[") ? h.slice(0, h.indexOf("]") + 1) : (h.split(":")[0] ?? "");
  if (!LOOPBACK.has(name) && !name.endsWith(".localhost")) return null;
  const o = origin.trim().toLowerCase();
  if (o !== `http://${h}` && o !== `https://${h}`) return null;
  return backend;
}
