/**
 * WhatsNewPill + WhatsNewModal — P.41.C N4.
 *
 * After a fresh install (or any release that bumps RELEASES[0].version),
 * a small "What's new" pill appears in the header. Click → modal lists
 * up to 4 most-recent releases with their bullet highlights.
 *
 * Dismiss writes the latest version id to localStorage so the pill
 * stays hidden until the next release.
 */
import { useEffect, useState } from "react";
import { createPortal } from "react-dom";
import {
  CURRENT_VERSION,
  hasUnseenRelease,
  markReleaseSeen,
  RELEASES,
} from "../../lib/release_notes";

interface WhatsNewPillProps {
  /** External trigger so cmdk can force-show the modal. */
  forceOpen?: boolean;
  onForceConsumed?: () => void;
}

export function WhatsNewPill({
  forceOpen,
  onForceConsumed,
}: WhatsNewPillProps = {}) {
  const [hasUnseen, setHasUnseen] = useState<boolean>(() => hasUnseenRelease());
  const [modalOpen, setModalOpen] = useState(false);

  useEffect(() => {
    if (forceOpen) {
      setModalOpen(true);
      onForceConsumed?.();
    }
  }, [forceOpen, onForceConsumed]);

  const dismiss = () => {
    markReleaseSeen();
    setHasUnseen(false);
    setModalOpen(false);
  };

  if (!hasUnseen && !modalOpen) return null;

  return (
    <>
      {hasUnseen && (
        <button
          type="button"
          onClick={() => setModalOpen(true)}
          title={`What's new in ${CURRENT_VERSION}`}
          aria-label={`What's new in ${CURRENT_VERSION}`}
          style={{
            display: "inline-flex",
            alignItems: "center",
            gap: 4,
            padding: "2px 8px",
            background: "var(--cyan)",
            color: "var(--bg-base)",
            border: "1px solid var(--cyan)",
            fontSize: "var(--fs-xs)",
            fontWeight: 700,
            letterSpacing: "0.06em",
            borderRadius: "var(--r-sm)",
            cursor: "pointer",
            fontFamily: "var(--font-mono)",
          }}
        >
          ✨ NEW
        </button>
      )}
      {modalOpen && <WhatsNewModal onClose={dismiss} />}
    </>
  );
}

function WhatsNewModal({ onClose }: { onClose: () => void }) {
  // Esc closes.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  return createPortal(
    <div
      data-testid="whats-new-modal"
      role="dialog"
      aria-label="What's new"
      onClick={onClose}
      style={{
        position: "fixed",
        inset: 0,
        background: "rgba(0,0,0,0.65)",
        zIndex: 10001,
        display: "flex",
        alignItems: "center",
        justifyContent: "center",
        padding: "var(--sp-3)",
      }}
    >
      <div
        onClick={(e) => e.stopPropagation()}
        style={{
          maxWidth: 600,
          width: "100%",
          maxHeight: "80vh",
          overflowY: "auto",
          background: "var(--bg-panel)",
          border: "1px solid var(--border-default)",
          borderRadius: "var(--r-md)",
          padding: "var(--sp-4)",
          boxShadow: "0 8px 32px rgba(0,0,0,0.6)",
        }}
      >
        <div
          style={{
            display: "flex",
            justifyContent: "space-between",
            alignItems: "baseline",
            marginBottom: "var(--sp-3)",
          }}
        >
          <strong
            style={{
              fontSize: "var(--fs-lg)",
              color: "var(--text-primary)",
              letterSpacing: "0.04em",
            }}
          >
            ✨ What's new
          </strong>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close"
            style={{
              background: "transparent",
              border: 0,
              color: "var(--text-tertiary)",
              fontSize: "var(--fs-lg)",
              cursor: "pointer",
              padding: 0,
            }}
          >
            ✕
          </button>
        </div>
        <div style={{ display: "flex", flexDirection: "column", gap: "var(--sp-4)" }}>
          {RELEASES.slice(0, 4).map((r) => (
            <article key={r.version}>
              <div
                style={{
                  display: "flex",
                  justifyContent: "space-between",
                  alignItems: "baseline",
                  marginBottom: "var(--sp-1)",
                }}
              >
                <strong style={{ color: "var(--text-primary)", fontSize: "var(--fs-md)" }}>
                  {r.headline}
                </strong>
                <span
                  style={{
                    fontFamily: "var(--font-mono)",
                    fontSize: "var(--fs-xs)",
                    color: "var(--text-tertiary)",
                  }}
                >
                  {r.version} · {r.date}
                </span>
              </div>
              <ul
                style={{
                  margin: 0,
                  paddingLeft: "1.2em",
                  color: "var(--text-secondary)",
                  fontSize: "var(--fs-sm)",
                  lineHeight: 1.55,
                }}
              >
                {r.highlights.map((h, i) => (
                  <li key={i} style={{ marginBottom: 2 }}>
                    {h}
                  </li>
                ))}
              </ul>
            </article>
          ))}
        </div>
      </div>
    </div>,
    document.body,
  );
}
