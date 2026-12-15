/**
 * BotLogsPage — full Step 34 layout.
 *
 * Bound to the LOGS Zustand slice (capped at 1000 — see store.ts). The
 * 10-rejection banner reads `rejection_index` from optimizer state.
 */
import { useState } from "react";
import { Panel } from "../components/primitives";
import { BotLogStream } from "../components/domain/BotLogStream";
import { useStore, selectLogs } from "../lib/store";
import { useOptimizerState } from "../lib/hooks/useOptimizerState";

export default function BotLogsPage() {
  const logs = useStore(selectLogs);
  const { data: optState } = useOptimizerState();
  const [bannerDismissed, setBannerDismissed] = useState(false);

  const rejectionBanner =
    optState && (optState.consecutive_rejections ?? 0) >= 10 && !bannerDismissed
      ? {
          count: optState.consecutive_rejections,
          onDismiss: () => setBannerDismissed(true),
        }
      : null;

  return (
    <Panel
      title="BOT LOGS"
      meta={<span className="label">{logs.length} buffered</span>}
      flush
    >
      <div style={{ padding: "var(--sp-3)" }}>
        <BotLogStream
          logs={logs}
          height={560}
          rejectionBanner={rejectionBanner}
        />
      </div>
    </Panel>
  );
}
