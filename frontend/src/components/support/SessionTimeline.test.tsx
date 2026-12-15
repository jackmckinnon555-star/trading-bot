/**
 * P.41.A.3 — SessionTimeline rendering smoke tests.
 */
import { describe, expect, it } from "vitest";
import { render, screen } from "@testing-library/react";

import { SessionTimeline } from "./SessionTimeline";
import type { AgentSessionRow } from "../../types/api";


function _row(overrides: Partial<AgentSessionRow> = {}): AgentSessionRow {
  return {
    id: 1,
    started_at: "2026-05-04T14:30:00Z",
    finished_at: null,
    status: "active",
    trigger_source: "operator_drawer",
    trigger_payload: null,
    request_text: "fix /api/foo",
    mode_at_start: "DEMO",
    summary: null,
    tokens_in: 0,
    tokens_out: 0,
    cost_usd: 0,
    tool_calls_made: 0,
    elapsed_s: 0,
    files_modified: [],
    events: [],
    ...overrides,
  };
}


describe("SessionTimeline", () => {
  it("renders empty-state for active session with no events", () => {
    render(<SessionTimeline session={_row()} />);
    expect(screen.getByText(/Waiting for first tool call/)).toBeInTheDocument();
    expect(screen.getByText(/SESSION #1/)).toBeInTheDocument();
  });

  it("renders empty-state copy for finished session with no events", () => {
    render(
      <SessionTimeline
        session={_row({ status: "fixed", events: [] })}
      />,
    );
    expect(
      screen.getByText(/No events recorded for this session/),
    ).toBeInTheDocument();
  });

  it("folds tool_call + tool_result into one row", () => {
    render(
      <SessionTimeline
        session={_row({
          events: [
            { kind: "session_started" } as any,
            {
              kind: "tool_call",
              tool: "read_file",
              call_id: "t1",
              args: { path: "backend/app/api/foo.py" },
            } as any,
            {
              kind: "tool_result",
              call_id: "t1",
              ok: true,
              preview: "file contents...",
              duration_ms: 12,
            } as any,
            {
              kind: "session_finished",
              status: "fixed",
              summary: "done",
            } as any,
          ],
        })}
      />,
    );
    expect(screen.getByText(/read_file/)).toBeInTheDocument();
    expect(screen.getByText(/12ms/)).toBeInTheDocument();
    expect(screen.getByText(/Session started/)).toBeInTheDocument();
    expect(
      screen.getByText(/Session finished — fixed · done/),
    ).toBeInTheDocument();
  });

  it("renders assistant_text events distinctly", () => {
    render(
      <SessionTimeline
        session={_row({
          events: [
            {
              kind: "assistant_text",
              text: "Reading the relevant endpoint...",
            } as any,
          ],
        })}
      />,
    );
    expect(
      screen.getByText(/Reading the relevant endpoint/),
    ).toBeInTheDocument();
  });
});
