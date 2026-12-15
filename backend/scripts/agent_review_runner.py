"""scripts/agent_review_runner.py — Phase 1 collector for the
`trading-baseline-review` subagent.

Runs the existing baseline + performance-review CLIs as subprocesses,
snapshots their outputs into `<repo>/data/agent-reports/_inbox/<run-id>/`,
and writes a `manifest.json` the subagent reads to compose its brief.

This script is mechanical — no LLM calls, no real-money mutations,
no narrative generation by default. Anthropic narratives are opt-in
via `--enable-narrative` (still costs API tokens).

Usage:
    python -m scripts.agent_review_runner --period weekly
    python -m scripts.agent_review_runner --period daily
    python -m scripts.agent_review_runner --period daily --day 2026-05-28
    python -m scripts.agent_review_runner --period monthly --month 2026-04
    python -m scripts.agent_review_runner --period weekly --dry-run
    python -m scripts.agent_review_runner --period monthly --enable-narrative
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import uuid
from datetime import date, datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
BACKEND_ROOT = HERE.parent
REPO_ROOT = BACKEND_ROOT.parent
INBOX_ROOT = REPO_ROOT / "data" / "agent-reports" / "_inbox"


def _parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="scripts.agent_review_runner")
    p.add_argument(
        "--period",
        choices=["daily", "weekly", "monthly"],
        default="weekly",
        help="Review cadence. Daily = baseline + last-24h perf. "
             "Weekly = baseline + last-7-days perf. "
             "Monthly = baseline + calendar-month perf.",
    )
    p.add_argument(
        "--month",
        default=None,
        help="YYYY-MM for monthly review (default: previous calendar month).",
    )
    p.add_argument(
        "--day",
        default=None,
        help="YYYY-MM-DD for daily review (default: today UTC).",
    )
    p.add_argument(
        "--enable-narrative",
        action="store_true",
        help="Allow baseline_report_now to call Anthropic. Costs tokens.",
    )
    p.add_argument(
        "--dry-run",
        action="store_true",
        help="Skip subprocess execution; still emit a manifest stub.",
    )
    p.add_argument(
        "--tenant",
        default="default",
        help="Tenant id passed to monthly_report.",
    )
    p.add_argument(
        "--run-id",
        default=None,
        help="Override run-id (default: UTC timestamp + short uuid).",
    )
    return p.parse_args()


def _run_id(override: str | None) -> str:
    if override:
        return override
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return f"{stamp}-{uuid.uuid4().hex[:6]}"


def _default_month() -> str:
    today = date.today()
    if today.month == 1:
        prev = date(today.year - 1, 12, 1)
    else:
        prev = date(today.year, today.month - 1, 1)
    return prev.strftime("%Y-%m")


def _exec(
    cmd: list[str],
    *,
    cwd: Path,
    log_path: Path,
    dry_run: bool,
) -> dict[str, object]:
    """Run a subprocess, tee stdout+stderr into log_path, return a summary."""
    entry: dict[str, object] = {
        "cmd": cmd,
        "cwd": str(cwd),
        "log_path": str(log_path),
        "started_at": datetime.now(timezone.utc).isoformat(),
    }
    if dry_run:
        entry["skipped"] = True
        entry["returncode"] = None
        log_path.write_text(f"DRY_RUN: would have executed {' '.join(cmd)}\n", encoding="utf-8")
        return entry

    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("w", encoding="utf-8") as fh:
        proc = subprocess.run(
            cmd,
            cwd=str(cwd),
            stdout=fh,
            stderr=subprocess.STDOUT,
            text=True,
            check=False,
        )
    entry["returncode"] = proc.returncode
    entry["finished_at"] = datetime.now(timezone.utc).isoformat()
    return entry


def main() -> int:
    args = _parse_args()
    run_id = _run_id(args.run_id)
    inbox = INBOX_ROOT / run_id
    inbox.mkdir(parents=True, exist_ok=True)

    # Prefer the backend venv python so cron / subagent invocations from
    # other cwds still resolve to the interpreter that has structlog,
    # SQLAlchemy, etc. installed. Fall back to sys.executable for devs
    # running the script directly inside an already-activated venv.
    venv_py = BACKEND_ROOT / ".venv" / "Scripts" / "python.exe"
    if not venv_py.exists():
        venv_py = BACKEND_ROOT / ".venv" / "bin" / "python"
    py = str(venv_py) if venv_py.exists() else sys.executable

    manifest: dict[str, object] = {
        "run_id": run_id,
        "period": args.period,
        "tenant": args.tenant,
        "dry_run": bool(args.dry_run),
        "enable_narrative": bool(args.enable_narrative),
        "created_at": datetime.now(timezone.utc).isoformat(),
        "inbox_dir": str(inbox),
        "steps": [],
        "outputs": {},
    }

    # ── Step 1: baseline report (weekly or monthly) ────────────────
    # Daily intentionally reuses the weekly baseline snapshot — the baseline
    # cadence has no daily mode and we'd rather attach a fresh weekly
    # baseline than skip the step entirely.
    period_kind = "monthly" if args.period == "monthly" else "weekly"
    baseline_cmd = [py, "-m", "scripts.baseline_report_now", "--period", period_kind]
    if not args.enable_narrative:
        baseline_cmd.append("--no-anthropic")
    baseline_log = inbox / "baseline_report.log"
    manifest["steps"].append(
        {"name": "baseline_report", **_exec(baseline_cmd, cwd=BACKEND_ROOT, log_path=baseline_log, dry_run=args.dry_run)}
    )

    # ── Step 2: performance review (daily/weekly/monthly window) ────
    perf_json = inbox / "performance_report.json"
    perf_cmd = [py, "-m", "scripts.monthly_report", "--tenant", args.tenant, "--json-out", str(perf_json)]
    if args.period == "daily":
        day = args.day or date.today().strftime("%Y-%m-%d")
        manifest["day"] = day
        perf_cmd.extend(["--day", day])
    elif args.period == "weekly":
        perf_cmd.append("--week")
    else:
        month = args.month or _default_month()
        manifest["month"] = month
        perf_cmd.extend(["--month", month])
    perf_log = inbox / "performance_report.log"
    manifest["steps"].append(
        {"name": "performance_report", **_exec(perf_cmd, cwd=BACKEND_ROOT, log_path=perf_log, dry_run=args.dry_run)}
    )
    if perf_json.exists():
        manifest["outputs"]["performance_report_json"] = str(perf_json)

    # ── Step 3: baseline state snapshot (read-only DB peek) ────────
    state_path = inbox / "baseline_state.json"
    state_step: dict[str, object] = {"name": "baseline_state_snapshot"}
    if args.dry_run:
        state_step["skipped"] = True
        state_path.write_text("{\"dry_run\": true}\n", encoding="utf-8")
    else:
        try:
            snapshot = _snapshot_baseline_state(args.tenant)
            state_path.write_text(json.dumps(snapshot, indent=2, default=str), encoding="utf-8")
            state_step["returncode"] = 0
            manifest["outputs"]["baseline_state_json"] = str(state_path)
        except Exception as e:  # noqa: BLE001 — collector is best-effort
            state_step["error"] = repr(e)
            state_step["returncode"] = 1
            state_path.write_text(json.dumps({"error": repr(e)}, indent=2), encoding="utf-8")
    manifest["steps"].append(state_step)

    # ── Manifest ────────────────────────────────────────────────────
    manifest_path = inbox / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2, default=str), encoding="utf-8")

    # Stdout summary for the caller (the subagent or cron)
    print(json.dumps({
        "run_id": run_id,
        "inbox_dir": str(inbox),
        "manifest": str(manifest_path),
        "steps_ok": all((s.get("returncode") in (0, None)) for s in manifest["steps"]),
    }, indent=2))
    return 0


def _snapshot_baseline_state(tenant: str) -> dict[str, object]:
    """Read the baseline state directly from the DB (no HTTP).

    Falls back to a minimal stub when the DB or relevant tables are absent
    so the runner stays useful in dev environments that haven't booted the
    full app.
    """
    out: dict[str, object] = {
        "tenant": tenant,
        "snapshot_at": datetime.now(timezone.utc).isoformat(),
        "books": [],
        "recent_reports": [],
    }
    try:
        sys.path.insert(0, str(BACKEND_ROOT))
        from app import paths  # type: ignore
        import sqlite3

        db_url = paths.database_url()
        # Only the sqlite path is supported here; for Postgres deployments
        # the subagent will hit the HTTP /api/baseline/state endpoint.
        if not db_url.startswith("sqlite"):
            out["note"] = "non-sqlite db; agent should hit /api/baseline/state"
            return out
        db_path = db_url.split("///", 1)[-1]
        if not Path(db_path).exists():
            out["note"] = f"db file missing at {db_path}; nothing to snapshot"
            return out
        with sqlite3.connect(db_path) as conn:
            conn.row_factory = sqlite3.Row
            # SELECT * so the snapshot stays schema-agnostic — table layouts
            # drift over time and we'd rather capture whatever's there than
            # crash on a missing column.
            try:
                rows = conn.execute(
                    "SELECT * FROM baseline_books LIMIT 50"
                ).fetchall()
                out["books"] = [dict(r) for r in rows]
            except sqlite3.OperationalError as e:
                out["books_error"] = str(e)
            try:
                rows = conn.execute(
                    "SELECT * FROM baseline_reports LIMIT 10"
                ).fetchall()
                out["recent_reports"] = [dict(r) for r in rows]
            except sqlite3.OperationalError as e:
                out["recent_reports_error"] = str(e)
    except Exception as e:  # noqa: BLE001
        out["error"] = repr(e)
    return out


if __name__ == "__main__":
    raise SystemExit(main())
