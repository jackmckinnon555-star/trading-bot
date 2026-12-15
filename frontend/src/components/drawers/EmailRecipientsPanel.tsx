/**
 * EmailRecipientsPanel — who the report emails go to (P.91 Batch 5).
 *
 * The recipient list shipped hardcoded in backend config with no writer, so
 * an operator connecting their own account had no in-app way to send their
 * own reports anywhere else. This reads/writes the persisted list through
 * /api/settings/email-recipients (POST — the backend's CORS allow_methods
 * excludes PUT).
 *
 * Honest about delivery: recipients alone don't send anything. Email only
 * goes out once a sending Gmail + App Password are stored in Credentials
 * above, which is exactly what `email_enabled` reports.
 */
import { useEffect, useState } from "react";

import { Pill } from "../primitives";
import {
  useEmailRecipients,
  useSaveEmailRecipients,
} from "../../lib/hooks/useSettings";

export function EmailRecipientsPanel(): JSX.Element {
  const q = useEmailRecipients({ failFast: true });
  const save = useSaveEmailRecipients();

  const [draft, setDraft] = useState<string>("");
  const [hydrated, setHydrated] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [savedMsg, setSavedMsg] = useState<string | null>(null);

  // Hydrate once from the server, then leave the operator's typing alone.
  useEffect(() => {
    if (hydrated || !q.data) return;
    setDraft(q.data.recipients.join(", "));
    setHydrated(true);
  }, [q.data, hydrated]);

  const onSave = async () => {
    setErrorMsg(null);
    setSavedMsg(null);
    try {
      const out = await save.mutateAsync(draft);
      setDraft(out.recipients.join(", "));
      setSavedMsg(
        out.recipients.length === 0
          ? "Saved — report email is now OFF (no recipients)."
          : `Saved — reports will be emailed to ${out.recipients.length} recipient(s).`,
      );
    } catch (e) {
      setErrorMsg(e instanceof Error ? e.message : "Save failed — try again.");
    }
  };

  const data = q.data;
  const dirty = hydrated && draft !== (data?.recipients.join(", ") ?? "");

  return (
    <section
      style={{
        border: "1px solid var(--border-subtle)",
        borderRadius: "var(--r-md)",
        padding: 12,
        marginTop: 12,
      }}
    >
      <div
        style={{
          display: "flex",
          alignItems: "center",
          gap: 8,
          marginBottom: 6,
        }}
      >
        <span className="panel-header">📬 Report recipients</span>
        {data ? (
          <Pill variant={data.email_enabled ? "ok" : "neutral"}>
            {data.email_enabled ? "EMAIL ON" : "EMAIL OFF"}
          </Pill>
        ) : null}
        {data?.source === "config_default" ? (
          <Pill variant="neutral">DEFAULT</Pill>
        ) : null}
      </div>

      <p
        style={{
          fontSize: "var(--fs-xs)",
          color: "var(--text-tertiary)",
          margin: "0 0 8px",
        }}
      >
        Comma-separated addresses that receive the daily / weekly / monthly /
        quarterly / seasonal / annual reports. Leave it empty to stop emailing
        reports (the files are still written to your reports folder either
        way).
      </p>

      <label
        htmlFor="tra-email-recipients"
        style={{ display: "block", fontSize: "var(--fs-xs)", marginBottom: 4 }}
      >
        Recipients
      </label>
      <input
        id="tra-email-recipients"
        type="text"
        value={draft}
        onChange={(e) => setDraft(e.target.value)}
        placeholder="you@example.com, someone@example.com"
        aria-label="Report email recipients"
        style={{ width: "100%", boxSizing: "border-box" }}
      />

      {data && !data.email_enabled && data.recipients.length > 0 ? (
        <p
          style={{
            fontSize: "var(--fs-xs)",
            color: "var(--warn)",
            margin: "6px 0 0",
          }}
        >
          Recipients are set, but no email will send until you store SMTP_USER
          + SMTP_PASSWORD in Credentials above.
        </p>
      ) : null}

      {errorMsg ? (
        <p
          role="alert"
          style={{
            fontSize: "var(--fs-xs)",
            color: "var(--neg)",
            margin: "6px 0 0",
          }}
        >
          {errorMsg}
        </p>
      ) : null}
      {savedMsg ? (
        <p
          style={{
            fontSize: "var(--fs-xs)",
            color: "var(--pos)",
            margin: "6px 0 0",
          }}
        >
          {savedMsg}
        </p>
      ) : null}

      <div style={{ marginTop: 8 }}>
        <button
          type="button"
          onClick={() => void onSave()}
          disabled={save.isPending || !dirty}
        >
          {save.isPending ? "Saving…" : "Save recipients"}
        </button>
      </div>
    </section>
  );
}
