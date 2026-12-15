"""Backtest results API (P.21.F4 + run-from-UI).

Surfaces the latest stored backtest result JSON for a given strategy so
the frontend's Strategy Lab can render the equity curve + verdict
without re-running the CLI. The CLI writes to `data/backtest/`; this
endpoint just reads the freshest match.

Also exposes a fire-and-forget /run endpoint that spawns the CLI as a
subprocess so the operator can trigger backtests from the dashboard
without typing into a shell.

  GET  /api/backtest/results?strategy=MOMENTUM_V2
       → { status: "ok", result: { ... } } | { status: "no_results" }
  GET  /api/backtest/list
       → { status: "ok", strategies: [...] }
  POST /api/backtest/run    body: { strategy, from_date, to_date, capital? }
       → { status: "started", run_id, pid }
  GET  /api/backtest/run/{run_id}/status
       → { status: "running" | "done" | "error", started_at, finished_at?,
           strategy, result?, stderr_tail? }
  GET  /api/backtest/capabilities
       → { status: "ok", run_available, reason }

P.101 C8 — the installed app cannot run backtests: the CLI lives in
`scripts/`, which the PyInstaller build does not bundle, and
`sys.executable` is TraTrading.exe, not a Python interpreter. /run now
refuses with 501 there instead of reporting "started" for a run that
could only fail.
"""
from __future__ import annotations

import asyncio
import json
import sys
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from app import paths
from app.modules.strategies.backtest_ids import (
    RUNTIME_ID_TO_CLI,
    cli_name_for,
    runtime_id_for,
)

router = APIRouter(prefix="/api/backtest", tags=["backtest"])

_FROZEN_RUN_REASON = (
    "Backtests can't be started from the installed app — the backtest "
    "command-line tool isn't bundled with it. Run it from a source checkout: "
    "python -m scripts.backtest <Strategy> --from YYYY-MM-DD --to YYYY-MM-DD"
)


def _run_available() -> tuple[bool, str | None]:
    if getattr(sys, "frozen", False):
        return False, _FROZEN_RUN_REASON
    return True, None


# Module-level run tracker. Keyed by run_id. Survives only the lifetime
# of the running backend process — runs are best-effort, not durable.
class _Run(BaseModel):
    run_id: str
    strategy: str
    cli_name: str
    from_date: str
    to_date: str
    capital: float
    pid: int | None = None
    started_at: str
    finished_at: str | None = None
    state: str = "running"        # "running" | "done" | "error"
    return_code: int | None = None
    stderr_tail: str = ""

_RUNS: dict[str, _Run] = {}


class BacktestRunRequest(BaseModel):
    strategy: str
    from_date: str = Field(..., description="ISO date YYYY-MM-DD")
    to_date: str = Field(..., description="ISO date YYYY-MM-DD")
    capital: float = 50_000.0
    cost_model: str = "realistic"


def _results_dir() -> Path:
    """Root for backtest result JSONs.

    The CLI writes here too. We tolerate the dir not existing yet — most
    fresh installs don't have any results until the operator runs the
    first sweep.
    """
    # P.31 F13 — In a frozen PyInstaller exe, `__file__` resolves
    # under `_MEIPASS/...` (a temp dir that doesn't mirror the dev
    # tree), so `parents[2]` produces a doomed path. The fallback
    # chain works but the wrong precedence is slow + emits a stat()
    # against a non-existent path on every call. Reorder so user-data
    # (where production results actually live) is tried first.
    repo_backend_data = Path(__file__).resolve().parents[2] / "data" / "backtest"
    candidates = [
        # P.101 C8 — where the CLI actually writes since P.62
        # (`scripts.backtest._resolve_results_dir`). This endpoint used to
        # look only in `…/data/backtest`, so no current result was found.
        paths.user_data_dir() / "backtest",
        paths.user_data_dir() / "data" / "backtest",
        Path.cwd() / "data" / "backtest",
        Path.cwd() / "backend" / "data" / "backtest",
        repo_backend_data,
        Path("data/backtest"),
    ]
    for c in candidates:
        if c.exists():
            return c
    # Default to user_data_dir (will be created on first write).
    return candidates[0]


def _list_strategies() -> list[str]:
    """List the catalog ids that have at least one stored backtest result.

    Filenames follow `<CLI_NAME>-YYYY-MM-DD-YYYY-MM-DD-results.json`.
    We parse out `<CLI_NAME>` (everything before the last 22 chars of
    `-YYYY-MM-DD-YYYY-MM-DD`) and reverse-map to the catalog id.
    """
    import re

    d = _results_dir()
    if not d.exists():
        return []
    out: set[str] = set()
    pat = re.compile(r"^(.+?)-(\d{4}-\d{2}-\d{2})-(\d{4}-\d{2}-\d{2})$")
    for p in d.glob("*-results.json"):
        stem = p.name[: -len("-results.json")]
        m = pat.match(stem)
        cli_name = m.group(1) if m else stem
        if not cli_name:
            continue
        out.add(runtime_id_for(cli_name))
    return sorted(out)


def _latest_result(strategy_id: str) -> dict[str, Any] | None:
    """Find the freshest backtest JSON for `strategy_id`.

    `strategy_id` is the UI-facing id (e.g. "CALENDAR_SEASONALITY"). The
    CLI writes files under its class-name (e.g.
    "CalendarSeasonalityStrategy-..."). We look up both.
    """
    d = _results_dir()
    if not d.exists():
        return None
    sid = strategy_id.strip().upper()
    candidates_glob: list[str] = []
    cli = cli_name_for(sid)
    if cli:
        candidates_glob.append(f"{cli}-*-results.json")
    candidates_glob.append(f"{sid}-*-results.json")  # legacy / catalog-id-named files
    matches: list[Path] = []
    for pat in candidates_glob:
        matches.extend(d.glob(pat))
    if not matches:
        return None
    matches.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    for path in matches:
        try:
            with path.open("r", encoding="utf-8") as fh:
                data = json.load(fh)
        except Exception:
            continue
        # P.98 B3 — a result the research ledger retired is invisible to every
        # other consumer; the viewer skips it too.
        if isinstance(data, dict) and _is_superseded(data):
            continue
        return _regrade_fixture_verdict(data)
    return None


def _is_superseded(data: dict[str, Any]) -> bool:
    flag = data.get("superseded")
    return flag is True or (isinstance(flag, str) and flag.strip().lower() == "true")


def _regrade_fixture_verdict(data: Any) -> Any:
    """Serve a stored result with the verdict it can earn today.

    Only a replay of real market bars can earn `EDGE_DETECTED` now (the same
    gate `bar_replay.edge_verdict` applies). Result files written before that
    keep their old verdict on disk: the Strategy Lab viewer showed PAIRS'
    seeded-random 34.9 Sharpe (a fixture replay) and CALENDAR_SEASONALITY's
    assumed-win-rate ledger (`synthetic_fallback`) as a green EDGE_DETECTED.
    The file is left as it is; the response carries `NO_EDGE` plus the stored
    verdict and why it changed.
    """
    if not isinstance(data, dict) or data.get("verdict") != "EDGE_DETECTED":
        return data
    from app.modules.strategies.bar_replay import FIXTURE_BAR_SOURCES

    src = str(data.get("bar_source") or "").strip().lower()
    if src == "daily_replay":
        return data
    if src == "real":
        # The harness stopped writing a final "real" label in P.72; a file
        # carrying it is an older parametric ledger.
        why = (
            "Labelled 'real' by an older build: an assumed-win-rate ledger "
            "scaled by real volatility, not a replay of market bars."
        )
    elif src in FIXTURE_BAR_SOURCES:
        why = f"Run on fixture data ({src}), which proves the pipeline, not a market edge."
    elif src.startswith("synthetic"):
        why = f"Computed from an assumed win rate ({src}), not a replay of market bars."
    else:
        why = "No market-bar source is recorded for this result."
    out = dict(data)
    out["stored_verdict"] = data["verdict"]
    out["verdict"] = "NO_EDGE"
    out["verdict_note"] = (
        why + " The file on disk still says EDGE_DETECTED; only a replay of real "
        "market bars can earn that verdict now."
    )
    return out


@router.get("/list")
async def list_strategies(_: Request) -> dict[str, Any]:
    return {"status": "ok", "strategies": _list_strategies()}


@router.get("/capabilities")
async def capabilities() -> dict[str, Any]:
    ok, reason = _run_available()
    return {"status": "ok", "run_available": ok, "reason": reason}


@router.post("/run")
async def run_backtest(req: BacktestRunRequest) -> dict[str, Any]:
    """Spawn the backtest CLI as a subprocess. Returns immediately with
    a run_id; the operator polls /run/{run_id}/status for completion."""
    ok, reason = _run_available()
    if not ok:
        raise HTTPException(status_code=501, detail=reason)
    sid = req.strategy.strip().upper()
    cli = cli_name_for(sid)
    if cli is None:
        raise HTTPException(
            status_code=400,
            detail=(
                f"no backtest exists for strategy id {req.strategy!r}; "
                f"expected one of {sorted(RUNTIME_ID_TO_CLI)}"
            ),
        )
    # Sanity-check the dates parse cleanly so we surface a 400 instead of
    # a 500 buried in the subprocess stderr.
    for k, v in {"from_date": req.from_date, "to_date": req.to_date}.items():
        try:
            datetime.fromisoformat(v)
        except Exception:
            raise HTTPException(
                status_code=400, detail=f"{k} must be ISO date (YYYY-MM-DD)"
            )

    run_id = uuid.uuid4().hex[:12]
    started = datetime.now(UTC).isoformat()
    run = _Run(
        run_id=run_id,
        strategy=sid,
        cli_name=cli,
        from_date=req.from_date,
        to_date=req.to_date,
        capital=req.capital,
        started_at=started,
    )
    _RUNS[run_id] = run

    # Build the subprocess command. Run with the same Python interpreter
    # that's serving the API so the venv resolves correctly.
    script_args = [
        sys.executable,
        "-m",
        "scripts.backtest",
        cli,
        "--from",
        req.from_date,
        "--to",
        req.to_date,
        "--capital",
        str(req.capital),
        "--cost-model",
        req.cost_model,
    ]

    # Async fire-and-forget supervisor.
    async def _supervise() -> None:
        try:
            proc = await asyncio.create_subprocess_exec(
                *script_args,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=str(Path(__file__).resolve().parents[2]),  # backend/
            )
            run.pid = proc.pid
            _, stderr = await proc.communicate()
            run.return_code = proc.returncode
            run.stderr_tail = (stderr or b"").decode("utf-8", errors="replace")[-2000:]
            run.state = "done" if proc.returncode == 0 else "error"
        except Exception as e:
            run.state = "error"
            run.stderr_tail = f"supervisor error: {e!r}"
        finally:
            run.finished_at = datetime.now(UTC).isoformat()

    asyncio.create_task(_supervise(), name=f"backtest.{run_id}")

    return {
        "status": "started",
        "run_id": run_id,
        "strategy": sid,
        "cli_name": cli,
        "started_at": started,
    }


@router.get("/run/{run_id}/status")
async def run_status(run_id: str) -> dict[str, Any]:
    run = _RUNS.get(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="run_id not found")
    out: dict[str, Any] = run.model_dump()
    if run.state == "done":
        out["result"] = _latest_result(run.strategy)
    return out


@router.get("/results")
async def get_results(_: Request, strategy: str) -> dict[str, Any]:
    sid = strategy.strip().upper()
    if not sid:
        return {"status": "bad_strategy", "result": None}
    res = _latest_result(sid)
    if res is None:
        return {
            "status": "no_results",
            "result": None,
            "hint": (
                f"Run `python -m scripts.backtest {cli_name_for(sid) or sid} "
                "--from YYYY-MM-DD --to YYYY-MM-DD` to populate."
            ),
        }
    return {"status": "ok", "result": res}
