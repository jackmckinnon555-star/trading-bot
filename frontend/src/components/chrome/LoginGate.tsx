/**
 * LoginGate (P.55) — full-screen password screen for cloud deploys.
 *
 * The desktop app never shows this: with no TRA_DASHBOARD_PASSWORD
 * set, the backend serves every request without auth and no 401 ever
 * fires. On a cloud deploy, the first 401 from any API call raises
 * the `tra:auth-required` event (see lib/api.ts); this gate confirms
 * via GET /api/auth/status that a login is actually required, then
 * overlays the dashboard until POST /api/auth/login succeeds (which
 * sets the HttpOnly session cookie). After login the whole query
 * cache is invalidated so every panel refetches with the cookie.
 */
import { useCallback, useEffect, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { api } from "../../lib/api";
import { BrandMark } from "./BrandMark";

interface AuthStatus {
  auth_required: boolean;
  authenticated: boolean;
}

export function LoginGate() {
  const qc = useQueryClient();
  const [open, setOpen] = useState(false);
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let cancelled = false;
    const onAuthRequired = async () => {
      try {
        const st = await api.get<AuthStatus>("/api/auth/status");
        if (!cancelled && st.auth_required && !st.authenticated) {
          setOpen(true);
        }
      } catch {
        // Old backend without /api/auth/status (or transient error):
        // don't trap the operator behind a gate the server can't lift.
      }
    };
    window.addEventListener("tra:auth-required", onAuthRequired);
    return () => {
      cancelled = true;
      window.removeEventListener("tra:auth-required", onAuthRequired);
    };
  }, []);

  const submit = useCallback(
    async (e?: React.FormEvent) => {
      e?.preventDefault();
      if (!password || busy) return;
      setBusy(true);
      setError(null);
      try {
        await api.post("/api/auth/login", { password });
        setOpen(false);
        setPassword("");
        // Everything fetched pre-login 401'd — refetch the world.
        qc.invalidateQueries();
      } catch (err) {
        const status = (err as { status?: number }).status;
        setError(
          status === 429
            ? "Too many attempts — wait a minute and try again."
            : "Wrong password.",
        );
      } finally {
        setBusy(false);
      }
    },
    [password, busy, qc],
  );

  if (!open) return null;

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label="Dashboard login"
      data-testid="login-gate"
      style={{
        position: "fixed",
        inset: 0,
        zIndex: 200,
        display: "flex",
        alignItems: "center",
        justifyContent: "center",
        background: "var(--bg-base, #0b0e11)",
      }}
    >
      <form
        onSubmit={submit}
        style={{
          display: "flex",
          flexDirection: "column",
          gap: 12,
          width: "min(360px, calc(100vw - 32px))",
          padding: 24,
          background: "var(--bg-panel-elevated)",
          border: "1px solid var(--border-subtle)",
          borderRadius: "var(--r-md, 8px)",
          fontFamily: "var(--font-mono)",
        }}
      >
        <div
          style={{
            display: "flex",
            alignItems: "center",
            gap: 10,
            color: "var(--text-secondary)",
            fontWeight: 700,
            letterSpacing: "0.10em",
            fontSize: "var(--fs-sm)",
          }}
        >
          <BrandMark size={28} />
          TRA TRADING
        </div>
        <div style={{ color: "var(--text-tertiary)", fontSize: "var(--fs-xs)" }}>
          This dashboard is password-protected. Enter the dashboard
          password to continue.
        </div>
        <input
          type="password"
          autoFocus
          value={password}
          onChange={(e) => setPassword(e.target.value)}
          placeholder="Password"
          aria-label="Dashboard password"
          style={{
            background: "var(--bg-panel)",
            color: "var(--text-primary)",
            border: "1px solid var(--border-subtle)",
            borderRadius: "var(--r-sm)",
            padding: "8px 10px",
            fontFamily: "var(--font-mono)",
            fontSize: "var(--fs-sm)",
          }}
        />
        {error ? (
          <div
            role="alert"
            style={{ color: "var(--neg)", fontSize: "var(--fs-xs)" }}
          >
            {error}
          </div>
        ) : null}
        <button
          type="submit"
          disabled={!password || busy}
          style={{
            background: "var(--cyan)",
            color: "var(--text-primary)",
            border: "none",
            borderRadius: "var(--r-sm)",
            padding: "8px 10px",
            fontFamily: "var(--font-mono)",
            fontSize: "var(--fs-sm)",
            fontWeight: 700,
            cursor: busy ? "wait" : "pointer",
          }}
        >
          {busy ? "Signing in…" : "Sign in"}
        </button>
      </form>
    </div>
  );
}
