/**
 * AuditDrawer — full hash-chained audit log surfaced via the existing
 * AuditLogPanel. Drawer is the only access point now that the multi-page
 * nav is gone.
 *
 * P.24 (gap U5) — also surfaces a "✓ chain verified" / "✗ chain broken"
 * badge that calls /api/audit/verify-chain on drawer open. React Query
 * caches the verdict for 5 min so reopening doesn't hammer the file
 * read.
 */
import { Drawer } from "./Drawer";
import { AuditLogPanel } from "../domain/AuditLogPanel";
import { Pill } from "../primitives";
import { useQuery } from "@tanstack/react-query";
import { api } from "../../lib/api";

interface VerifyChainResp {
  status: "ok" | "failed" | "no_logger" | "no_file";
  ok: boolean;
  detail: string | null;
  file: string | null;
}

function useChainVerify(enabled: boolean) {
  return useQuery<VerifyChainResp>({
    queryKey: ["audit", "verify-chain"],
    queryFn: () => api.get<VerifyChainResp>("/api/audit/verify-chain"),
    enabled,
    staleTime: 5 * 60 * 1000,
    refetchOnWindowFocus: false,
    retry: false,
  });
}

export function AuditDrawer({
  open,
  onClose,
}: {
  open: boolean;
  onClose: () => void;
}) {
  const { data, isLoading, refetch, isFetching } = useChainVerify(open);
  return (
    <Drawer open={open} onClose={onClose} title="Audit Log" width={640}>
      <div style={{ display: "flex", flexDirection: "column", gap: "var(--sp-3)" }}>
        <div
          style={{
            display: "flex",
            justifyContent: "space-between",
            alignItems: "center",
            gap: "var(--sp-2)",
            flexWrap: "wrap",
          }}
        >
          <ChainStatus data={data} loading={isLoading} />
          {/* P.38 — manual re-verify button. Useful when an alert
              fires and the operator wants to confirm the chain on
              demand without leaving the drawer. */}
          <button
            type="button"
            onClick={() => refetch()}
            disabled={isFetching}
            aria-label="Re-verify audit chain"
            style={{
              padding: "4px 12px",
              fontSize: "var(--fs-xs)",
              fontFamily: "var(--font-mono)",
              fontWeight: 600,
              letterSpacing: "0.06em",
              background: "transparent",
              color: "var(--cyan)",
              border: "1px solid var(--cyan)",
              borderRadius: "var(--r-sm)",
              cursor: isFetching ? "wait" : "pointer",
              opacity: isFetching ? 0.6 : 1,
              whiteSpace: "nowrap",
            }}
          >
            {isFetching ? "Verifying…" : "Re-verify chain"}
          </button>
        </div>
        <AuditLogPanel />
      </div>
    </Drawer>
  );
}

function ChainStatus({
  data,
  loading,
}: {
  data: VerifyChainResp | undefined;
  loading: boolean;
}) {
  if (loading) {
    return (
      <Banner tone="info" title="Verifying audit chain…">
        Hashing the current month's JSONL file. Usually under a second.
      </Banner>
    );
  }
  if (!data) return null;
  if (data.status === "no_logger") {
    return (
      <Banner tone="info" title="Audit logger not wired">
        Verification skipped — the lifespan didn't initialise the audit
        logger (most likely you're in a fresh DEMO without entries yet).
      </Banner>
    );
  }
  if (data.status === "no_file") {
    return (
      <Banner tone="info" title="No audit entries this month">
        Nothing to verify yet. Hash chain starts on the first audit
        write.
      </Banner>
    );
  }
  if (data.ok) {
    return (
      <Banner tone="ok" title="✓ Audit chain verified">
        Every hash links to the prior entry. Tamper-evident as designed.
      </Banner>
    );
  }
  return (
    <Banner tone="err" title="✗ Audit chain BROKEN">
      {data.detail ?? "Hash mismatch detected — investigate before trusting any subsequent entry."}
    </Banner>
  );
}

function Banner({
  tone,
  title,
  children,
}: {
  tone: "ok" | "err" | "info";
  title: string;
  children: React.ReactNode;
}) {
  const accent =
    tone === "ok"
      ? "var(--pos)"
      : tone === "err"
      ? "var(--neg)"
      : "var(--text-tertiary)";
  return (
    <div
      style={{
        border: `1px solid ${accent}`,
        borderLeftWidth: 3,
        padding: "8px 12px",
        background:
          tone === "ok"
            ? "rgba(46,204,113,0.08)"
            : tone === "err"
            ? "rgba(255,77,77,0.10)"
            : "rgba(255,255,255,0.02)",
        display: "flex",
        flexDirection: "column",
        gap: 4,
      }}
    >
      <div style={{ display: "flex", gap: 6, alignItems: "center" }}>
        <Pill variant={tone === "ok" ? "ok" : tone === "err" ? "err" : "neutral"}>
          {tone === "ok" ? "VERIFIED" : tone === "err" ? "BROKEN" : "INFO"}
        </Pill>
        <span
          style={{
            color: "var(--text-primary)",
            fontFamily: "var(--font-mono)",
            fontSize: "var(--fs-sm)",
            fontWeight: 600,
          }}
        >
          {title}
        </span>
      </div>
      <span
        style={{
          color: "var(--text-secondary)",
          fontSize: "var(--fs-xs)",
          lineHeight: 1.5,
        }}
      >
        {children}
      </span>
    </div>
  );
}
