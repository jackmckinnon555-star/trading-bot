/**
 * P.101 review 20 (LOOPS19-5 / CLM19-TASKS-1) — a loop in the backend's spawn
 * grace (`in_grace`: started this session, no beat yet, inside its start-up
 * grace - the drawdown throttle's 5-min boot delay after a relaunch) is
 * "starting", not dead. Round 19's pill turned red with "safety loop down"
 * for ~5 min after most relaunches while the health badge, applying the same
 * grace, was green. The copy (the skeptic) stays true for the whole grace
 * window: "no beat yet since it started", not "its first beat is not due".
 *
 * Tests named CONTROL pass on the pre-round-20 files too.
 */
import { createElement } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, within } from "@testing-library/react";
import { useQuery } from "@tanstack/react-query";
import type * as ReactQuery from "@tanstack/react-query";
import { summarizeTasks, taskTone } from "./taskHealth";
import type { HealthTaskRow } from "../types/api";
import { TasksHealthPill } from "../components/chrome/TasksHealthPill";
import { TaskHealthPanel } from "../components/drawers/TaskHealthPanel";

vi.mock("@tanstack/react-query", async (importOriginal) => {
  const actual = await importOriginal<typeof ReactQuery>();
  return { ...actual, useQuery: vi.fn() };
});

function ago(seconds: number): string {
  return new Date(Date.now() - seconds * 1000).toISOString();
}

function row(p: Partial<HealthTaskRow> & { name: string }): HealthTaskRow {
  return {
    last_heartbeat_ts: ago(5),
    expected_interval_s: 60,
    alive: true,
    last_error: null,
    last_error_at: null,
    ...p,
  };
}

function serve(tasks: HealthTaskRow[]): void {
  vi.mocked(useQuery).mockReturnValue({
    data: { status: "ok", tasks },
    error: null,
    isLoading: false,
  } as unknown as ReturnType<typeof useQuery>);
}

function aliveRows(n: number): HealthTaskRow[] {
  return Array.from({ length: n }, (_, i) =>
    row({ name: `loop_${String(i).padStart(2, "0")}`, spawned: true }),
  );
}

/** The throttle right after a relaunch: its row is the last process's
 * (8 h old), it was started a moment ago, first beat at +300 s. */
const THROTTLE_STARTING = row({
  name: "drawdown_throttle_loop", safety: true, spawned: true, alive: false,
  in_grace: true, expected_interval_s: 300, last_heartbeat_ts: ago(8 * 3600),
});

beforeEach(() => {
  vi.mocked(useQuery).mockReset();
});

describe("a loop in its spawn grace is starting, not dead", () => {
  it("summary: not dead, not a safety loop down, tone ok; counted as not alive", () => {
    const s = summarizeTasks([...aliveRows(20), THROTTLE_STARTING]);
    expect(s.dead).toEqual([]);
    expect(s.deadSafety).toEqual([]);
    expect(s.tone).toBe("ok");
    expect(s.alive).toBe(20);
    expect(s.total).toBe(21);
    expect(taskTone(THROTTLE_STARTING)).toBe("starting");
  });

  it("CONTROL: the same row past its grace is a dead safety loop (red)", () => {
    const s = summarizeTasks([
      ...aliveRows(20),
      { ...THROTTLE_STARTING, in_grace: false },
    ]);
    expect(s.deadSafety.map((t) => t.name)).toEqual(["drawdown_throttle_loop"]);
    expect(s.tone).toBe("err");
  });

  it("pill: not red, no 'safety loop down', says it is starting", () => {
    serve([...aliveRows(20), THROTTLE_STARTING]);
    render(createElement(TasksHealthPill));
    const btn = screen.getByRole("button");
    expect(btn.textContent).not.toContain("🔴");
    expect(btn.getAttribute("title")).not.toContain("safety loop down");
    expect(btn.getAttribute("title")).toContain("1 starting (no beat yet in this run)");
    fireEvent.click(btn);
    const dialog = screen.getByRole("dialog");
    expect(within(dialog).getByText("starting - no beat yet since it started (judged dead after its start-up grace)")).toBeTruthy();
    expect(within(dialog).queryByText("🔴", { exact: false })).toBeNull();
  });

  it("panel: a grey 'starting' row with its note, header not red", () => {
    serve([row({ name: "breaker_loop", safety: true, spawned: true }), THROTTLE_STARTING]);
    render(createElement(TaskHealthPanel));
    const tones = Array.from(
      screen.getByRole("table").querySelectorAll("span[aria-label]"),
    ).map((e) => e.getAttribute("aria-label"));
    expect(tones).toEqual(["starting", "ok"]);
    expect(screen.getByText("starting - no beat yet since it started (judged dead after its start-up grace)")).toBeTruthy();
    expect(screen.getByRole("status").className).not.toContain("chip--err");
  });
});
