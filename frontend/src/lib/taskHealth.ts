/**
 * P.101 review 19 — one reading of `/api/health/tasks` for the header pill
 * and the Settings panel, so they cannot disagree.
 *
 * Before this, the pill counted the backend's `alive` flag while the panel
 * recomputed liveness itself (age < 2x expected, with no 120 s floor and a
 * 1 s fallback for interval 0), so fast loops turned red in the panel while
 * the pill said alive. Neither showed `last_error`, so a loop that kept
 * running but failed every cycle read green in both. Rows for loops this
 * process does not run (baseline off, no key, a dashboard-only boot) read
 * dead forever instead of "not running this session".
 */
import type { HealthTaskRow } from "../types/api";

export type TaskTone = "ok" | "warn" | "err" | "idle" | "starting";

/** ok: alive, no error · warn: alive but its last cycle failed ·
 * err: not alive · idle: not running this session ·
 * starting: started this session, no beat yet, still inside the backend's
 * start-up grace (`in_grace` - P.101 review 20); judged dead after it. */
export function taskTone(t: HealthTaskRow): TaskTone {
  if (t.spawned === false) return "idle";
  if (!t.alive) return t.in_grace ? "starting" : "err";
  if (t.last_error) return "warn";
  return "ok";
}

export interface TaskSummary {
  running: HealthTaskRow[];
  idle: HealthTaskRow[];
  dead: HealthTaskRow[];
  /** P.101 review 20 — running, no beat yet, inside its start-up grace (not dead yet). */
  starting: HealthTaskRow[];
  erroring: HealthTaskRow[];
  deadSafety: HealthTaskRow[];
  alive: number;
  total: number;
  tone: "ok" | "warn" | "err";
}

export function summarizeTasks(tasks: HealthTaskRow[]): TaskSummary {
  const running = tasks.filter((t) => t.spawned !== false);
  const idle = tasks.filter((t) => t.spawned === false);
  // P.101 review 20 — a loop in the backend's spawn grace (the drawdown
  // throttle's 5-min boot delay after a relaunch) is starting, not dead: it
  // turned the pill red with "safety loop down" while the health badge,
  // which applies the same grace, said nothing was wrong.
  const dead = running.filter((t) => !t.alive && !t.in_grace);
  const starting = running.filter((t) => !t.alive && !!t.in_grace);
  const erroring = running.filter((t) => t.alive && !!t.last_error);
  const deadSafety = dead.filter((t) => !!t.safety);
  const total = running.length;
  const alive = running.filter((t) => t.alive).length;
  let tone: TaskSummary["tone"] = "ok";
  // A dead real-money safety loop is red on its own; otherwise red once
  // half the running loops are dead.
  if (deadSafety.length > 0 || (total > 0 && dead.length >= total / 2)) {
    tone = "err";
  } else if (dead.length > 0 || erroring.length > 0) {
    tone = "warn";
  }
  return { running, idle, dead, starting, erroring, deadSafety, alive, total, tone };
}
