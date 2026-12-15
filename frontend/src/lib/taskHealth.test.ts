/**
 * P.101 review 19 — one reading of `/api/health/tasks` (lib/taskHealth.ts)
 * shared by the header pill (TasksHealthPill) and the Settings panel
 * (TaskHealthPanel).
 *
 * Before round 19 the pill counted every row's backend `alive` flag with a
 * dead-count-only tone, while the panel recomputed liveness itself (age <
 * 2x expected, no 120 s floor, a 1 s window for interval 0), so a fast loop
 * read dead in the panel while the pill and the API said alive. Neither
 * showed `last_error` (a loop failing every cycle read green), a dead
 * real-money safety loop among many live ones was only amber, and rows for
 * loops this process does not run read dead forever.
 *
 * The `taskTone` / `summarizeTasks` unit tests are CONTROLS: taskHealth.ts
 * is new in round 19, so on the pre-round-19 tree they fail only by the
 * module's absence. The component tests below them are the failing-first
 * proof: each fails against the ORIGINAL TasksHealthPill / TaskHealthPanel
 * for a behavioural reason and passes on the current ones.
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

const SEC = 1000;

function ago(seconds: number): string {
  return new Date(Date.now() - seconds * SEC).toISOString();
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

beforeEach(() => {
  vi.mocked(useQuery).mockReset();
});

// ───────────── taskHealth.ts (CONTROLS: new module) ─────────────

describe("taskTone (CONTROL: new in round 19 - absent before)", () => {
  it("a row not running this session is idle, whatever its alive flag", () => {
    expect(taskTone(row({ name: "a", spawned: false, alive: false }))).toBe("idle");
    expect(taskTone(row({ name: "a", spawned: false, alive: true }))).toBe("idle");
    expect(
      taskTone(row({ name: "a", spawned: false, alive: false, last_error: "x" })),
    ).toBe("idle");
  });

  it("not alive is err (even with an error), before any warn", () => {
    expect(taskTone(row({ name: "a", alive: false }))).toBe("err");
    expect(taskTone(row({ name: "a", alive: false, last_error: "boom" }))).toBe("err");
    expect(taskTone(row({ name: "a", spawned: true, alive: false }))).toBe("err");
  });

  it("alive with a last_error is warn; alive and clean is ok", () => {
    expect(taskTone(row({ name: "a", last_error: "boom" }))).toBe("warn");
    expect(taskTone(row({ name: "a" }))).toBe("ok");
    expect(taskTone(row({ name: "a", last_error: "" }))).toBe("ok");
  });

  it("spawned null / missing is treated as running (unknown, not idle)", () => {
    expect(taskTone(row({ name: "a", spawned: null }))).toBe("ok");
    expect(taskTone(row({ name: "a", spawned: undefined, alive: false }))).toBe("err");
  });
});

describe("summarizeTasks (CONTROL: new in round 19 - absent before)", () => {
  it("idle rows are listed apart and excluded from the total", () => {
    const s = summarizeTasks([
      ...aliveRows(3),
      row({ name: "old_a", spawned: false, alive: false }),
      row({ name: "old_b", spawned: false, alive: false }),
    ]);
    expect(s.total).toBe(3);
    expect(s.alive).toBe(3);
    expect(s.idle.map((t) => t.name)).toEqual(["old_a", "old_b"]);
    expect(s.running).toHaveLength(3);
    expect(s.dead).toEqual([]);
    expect(s.tone).toBe("ok");
  });

  it("a dead safety loop is err even when most loops are alive", () => {
    const s = summarizeTasks([
      ...aliveRows(9),
      row({ name: "breaker_loop", safety: true, alive: false, spawned: true }),
    ]);
    expect(s.total).toBe(10);
    expect(s.alive).toBe(9);
    expect(s.deadSafety.map((t) => t.name)).toEqual(["breaker_loop"]);
    expect(s.tone).toBe("err");
  });

  it("a dead safety row that is not running this session is not counted", () => {
    const s = summarizeTasks([
      ...aliveRows(3),
      row({ name: "reconciler", safety: true, alive: false, spawned: false }),
    ]);
    expect(s.deadSafety).toEqual([]);
    expect(s.tone).toBe("ok");
  });

  it("half or more of the running loops dead is err", () => {
    const s = summarizeTasks([
      ...aliveRows(2),
      row({ name: "d1", alive: false }),
      row({ name: "d2", alive: false }),
    ]);
    expect(s.dead).toHaveLength(2);
    expect(s.alive).toBe(2);
    expect(s.tone).toBe("err");
  });

  it("one dead non-safety loop, or one erroring loop, is warn", () => {
    expect(
      summarizeTasks([...aliveRows(4), row({ name: "d1", alive: false })]).tone,
    ).toBe("warn");
    const s = summarizeTasks([
      ...aliveRows(4),
      row({ name: "e1", last_error: "realized_read_failed" }),
    ]);
    expect(s.erroring.map((t) => t.name)).toEqual(["e1"]);
    expect(s.dead).toEqual([]);
    expect(s.alive).toBe(5);
    expect(s.tone).toBe("warn");
  });

  it("a dead loop with an error counts as dead, not erroring", () => {
    const s = summarizeTasks([
      ...aliveRows(4),
      row({ name: "d1", alive: false, last_error: "boom" }),
    ]);
    expect(s.dead.map((t) => t.name)).toEqual(["d1"]);
    expect(s.erroring).toEqual([]);
  });

  it("no rows is ok with a zero total", () => {
    const s = summarizeTasks([]);
    expect(s).toMatchObject({ alive: 0, total: 0, tone: "ok" });
  });
});

// ───────────── TasksHealthPill (failing-first vs the original) ─────────────

describe("TasksHealthPill reads the shared summary", () => {
  it("counts only loops running this session; their rows are listed apart, not dead", () => {
    serve([
      ...aliveRows(3),
      row({ name: "baseline_refresh", spawned: false, alive: false, last_heartbeat_ts: ago(3 * 86400) }),
      row({ name: "old_report_a", spawned: false, alive: false, last_heartbeat_ts: ago(3 * 86400) }),
      row({ name: "old_report_b", spawned: false, alive: false, last_heartbeat_ts: ago(3 * 86400) }),
    ]);
    render(createElement(TasksHealthPill));
    const btn = screen.getByRole("button");
    // pre-round-19: "3/6 TASKS" and red (3 of 6 'dead')
    expect(btn.textContent).toContain("3/3 TASKS");
    expect(btn.textContent).toContain("🟢");
    fireEvent.click(btn);
    const dialog = screen.getByRole("dialog");
    expect(
      within(dialog).getByText(/Not running this session/).textContent,
    ).toContain("baseline_refresh, old_report_a, old_report_b");
    expect(within(dialog).queryByText("🔴", { exact: false })).toBeNull();
  });

  it("a dead real-money safety loop turns it red even when most loops are alive", () => {
    serve([
      ...aliveRows(9),
      row({ name: "breaker_loop", safety: true, spawned: true, alive: false, last_heartbeat_ts: ago(900) }),
    ]);
    render(createElement(TasksHealthPill));
    const btn = screen.getByRole("button");
    expect(btn.textContent).toContain("9/10 TASKS");
    // pre-round-19: amber (1 dead of 10 < half)
    expect(btn.textContent).toContain("🔴");
    expect(btn.getAttribute("title")).toContain("safety loop down: breaker_loop");
  });

  it("a loop that runs but fails every cycle is amber, flagged and its error shown", () => {
    serve([
      ...aliveRows(2),
      row({ name: "breaker_loop", safety: true, spawned: true, last_error: "realized_read_failed: database is locked" }),
    ]);
    render(createElement(TasksHealthPill));
    const btn = screen.getByRole("button");
    // pre-round-19: green, no error count
    expect(btn.textContent).toContain("🟡");
    expect(screen.getByTestId("tasks-pill-errors").textContent).toContain("1 ERR");
    expect(btn.getAttribute("aria-label")).toBe("3 of 3 backend tasks alive, 1 with errors");
    fireEvent.click(btn);
    expect(
      within(screen.getByRole("dialog")).getByText("realized_read_failed: database is locked"),
    ).toBeTruthy();
  });
});

// ───────────── TaskHealthPanel (failing-first vs the original) ─────────────

function headerChip(): HTMLElement {
  return screen.getByRole("status");
}

/** The status dot of each row, in the panel's order (problems first). */
function dotTones(): (string | null)[] {
  return Array.from(
    screen.getByRole("table").querySelectorAll("span[aria-label]"),
  ).map((e) => e.getAttribute("aria-label"));
}

describe("TaskHealthPanel reads the backend's alive and last_error", () => {
  it("interval 0 follows the backend's alive, not a 1 s window", () => {
    // the backend reads interval 0 with a one-hour fallback: alive
    serve([row({ name: "session_brief", expected_interval_s: 0, last_heartbeat_ts: ago(600) })]);
    render(createElement(TaskHealthPanel));
    // pre-round-19: max(1, 0) = 1 s expected -> 600 s old = dead
    expect(dotTones()).toEqual(["ok"]);
    expect(headerChip().className).toContain("chip--ok");
    expect(headerChip().textContent).toContain("1/1 alive");
  });

  it("a fast loop inside the backend's 120 s floor reads alive in the panel AND the pill", () => {
    // 30 s loop, last beat 100 s ago: backend tolerance max(120, 60) = 120 -> alive
    serve([row({ name: "audit_cache_loop", expected_interval_s: 30, last_heartbeat_ts: ago(100) })]);
    render(
      createElement("div", null, createElement(TasksHealthPill), createElement(TaskHealthPanel)),
    );
    expect(screen.getByRole("button").textContent).toContain("1/1 TASKS");
    // pre-round-19 panel: 100 s >= 3 x 30 s -> red while the pill said alive
    expect(dotTones()).toEqual(["ok"]);
    expect(headerChip().textContent).toContain("1/1 alive");
  });

  it("a row not running this session reads grey with a note and is not counted", () => {
    serve([
      row({ name: "equity_writer_loop", spawned: true, safety: true }),
      row({ name: "baseline_refresh", spawned: false, alive: false, expected_interval_s: 3600, last_heartbeat_ts: ago(3 * 86400) }),
    ]);
    render(createElement(TaskHealthPanel));
    // pre-round-19: a red 'dead' row and "1/2 alive"
    // sorted: the running row first, the idle one last
    expect(dotTones()).toEqual(["ok", "idle"]);
    expect(screen.getByText("not running this session")).toBeTruthy();
    expect(headerChip().textContent).toContain("1/1 alive");
    expect(headerChip().className).toContain("chip--ok");
    expect(screen.getByText("equity_writer_loop ⛨")).toBeTruthy();
  });

  it("a loop failing every cycle is amber with its error under it", () => {
    serve([
      row({ name: "reconciler", spawned: true, safety: true, expected_interval_s: 120, last_error: "RuntimeError: list_orders failed" }),
      row({ name: "report_scheduler", spawned: true }),
    ]);
    render(createElement(TaskHealthPanel));
    // pre-round-19: both dots ok, no error text, a green "2/2 alive"
    expect(dotTones()).toEqual(["warn", "ok"]);
    expect(screen.getByTestId("task-note").textContent).toBe("RuntimeError: list_orders failed");
    expect(headerChip().textContent).toContain("2/2 alive");
    expect(headerChip().textContent).toContain("1 with errors");
    expect(headerChip().className).toContain("chip--warn");
  });

  it("a dead safety loop makes the header red even when most loops are alive", () => {
    serve([
      ...aliveRows(9),
      row({ name: "breaker_loop", safety: true, spawned: true, alive: false, last_heartbeat_ts: ago(900) }),
    ]);
    render(createElement(TaskHealthPanel));
    // pre-round-19: 9 of 10 ok -> amber
    expect(headerChip().className).toContain("chip--err");
    expect(headerChip().textContent).toContain("9/10 alive");
    expect(dotTones().filter((t) => t === "err")).toHaveLength(1);
  });
});
