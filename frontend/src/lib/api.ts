/**
 * Tiny REST client. Uses fetch directly (no axios) so the bundle stays small.
 *
 * Centralized so:
 *   - `Accept: application/json` is sent on every call
 *   - non-2xx responses throw a typed ApiError
 *   - the dev proxy in vite.config.ts handles same-origin in development
 */
import type { ApiError } from "../types/api";

export class ApiClientError extends Error {
  status: number;
  detail: string;
  /** P.91 Batch 4 — the RAW `detail` payload (object for structured
   *  refusals such as the LIVE enable path's `{status, reasons, verdict}`)
   *  so a caller can branch on it instead of re-parsing the flattened
   *  string. `undefined` when the body wasn't JSON. */
  raw?: unknown;
  constructor(status: number, detail: string, raw?: unknown) {
    super(`API ${status}: ${detail}`);
    this.status = status;
    this.detail = detail;
    this.raw = raw;
  }
}

/**
 * P.91 — FastAPI `detail` is a string for plain HTTPExceptions but an
 * OBJECT for structured refusals (e.g. `POST /api/mode/live` → 409
 * `{error, blockers:[...]}`, `/live-readiness/live-trading-enabled` → 400
 * `{error, msg}`). Rendering an object through template strings gave the
 * operator "[object Object]"; flatten it to something readable.
 */
export function detailToString(detail: unknown, fallback = ""): string {
  if (detail == null) return fallback;
  if (typeof detail === "string") return detail || fallback;
  if (Array.isArray(detail)) {
    // pydantic 422 validation errors: [{loc, msg, type}, ...]
    const parts = detail
      .map((d) => {
        if (d && typeof d === "object" && "msg" in (d as Record<string, unknown>)) {
          const loc = Array.isArray((d as { loc?: unknown[] }).loc)
            ? (d as { loc: unknown[] }).loc.slice(1).join(".")
            : "";
          const msg = String((d as { msg: unknown }).msg);
          return loc ? `${loc}: ${msg}` : msg;
        }
        return detailToString(d);
      })
      .filter(Boolean);
    return parts.length ? parts.join("; ") : fallback;
  }
  if (typeof detail === "object") {
    const d = detail as Record<string, unknown>;
    if (Array.isArray(d.blockers) && d.blockers.length) {
      // P.96 B3 — mask the machine code (operators saw the raw
      // "live_unlocked_failed" in every blocked-LIVE toast) and, when the
      // backend attached per-gate details, append the first failing
      // gate's HINT so the toast says what to DO, not just which gate.
      const head =
        d.error === "live_unlocked_failed"
          ? "LIVE is locked: "
          : typeof d.error === "string" && d.error
            ? `${d.error}: `
            : "";
      let out = `${head}${d.blockers.map(String).join(" · ")}`;
      if (Array.isArray(d.details)) {
        const withHint = d.details.find(
          (g): g is { hint: string } =>
            !!g &&
            typeof g === "object" &&
            typeof (g as { hint?: unknown }).hint === "string" &&
            ((g as { hint: string }).hint || "").length > 0,
        );
        if (withHint) out += ` — ${withHint.hint}`;
      }
      return out;
    }
    if (typeof d.msg === "string" && d.msg) return d.msg;
    if (typeof d.message === "string" && d.message) return d.message;
    if (typeof d.error === "string" && d.error) return d.error;
    try {
      return JSON.stringify(detail);
    } catch {
      return fallback;
    }
  }
  return String(detail);
}

async function parseError(
  res: Response,
): Promise<{ text: string; raw: unknown }> {
  try {
    const body = (await res.json()) as ApiError | { detail?: unknown };
    return {
      text: detailToString(body.detail, res.statusText) || res.statusText,
      raw: body.detail,
    };
  } catch {
    return { text: res.statusText, raw: undefined };
  }
}

async function request<T>(
  path: string,
  init?: RequestInit & { json?: unknown },
): Promise<T> {
  const headers: Record<string, string> = {
    Accept: "application/json",
    ...((init?.headers as Record<string, string>) ?? {}),
  };
  let body: BodyInit | undefined = init?.body ?? undefined;
  if (init?.json !== undefined) {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(init.json);
  }
  const res = await fetch(path, { ...init, headers, body });
  if (!res.ok) {
    // P.55 — dashboard auth: a 401 means the backend wants a login
    // (TRA_DASHBOARD_PASSWORD is set, e.g. cloud deploys). LoginGate
    // listens for this event and shows the password screen. The auth
    // endpoints themselves are excluded so a wrong password doesn't
    // re-trigger the gate it's already showing.
    if (res.status === 401 && !path.startsWith("/api/auth/")) {
      try {
        window.dispatchEvent(new CustomEvent("tra:auth-required"));
      } catch {
        /* non-browser test env */
      }
    }
    const parsed = await parseError(res);
    throw new ApiClientError(res.status, parsed.text, parsed.raw);
  }
  // 204 / empty body
  if (res.status === 204) return undefined as T;
  return (await res.json()) as T;
}

export const api = {
  get: <T>(path: string) => request<T>(path),
  post: <T>(path: string, json?: unknown) =>
    request<T>(path, { method: "POST", json }),
  put: <T>(path: string, json?: unknown) =>
    request<T>(path, { method: "PUT", json }),
  delete: <T>(path: string) => request<T>(path, { method: "DELETE" }),
};

/** URL builder for query-string params. Accepts any object whose values
 * are primitives — internally we coerce missing/null values away. */
export type QueryParams = Record<
  string,
  string | number | boolean | undefined | null
>;

export function url(path: string, params?: object): string {
  if (!params) return path;
  const usp = new URLSearchParams();
  for (const [k, v] of Object.entries(params as Record<string, unknown>)) {
    if (v === undefined || v === null) continue;
    usp.set(k, String(v));
  }
  const qs = usp.toString();
  return qs ? `${path}?${qs}` : path;
}
