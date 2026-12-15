"""scripts/baseline_report_now.py

Operator-facing one-shot CLI for the BASELINE reports. Reads the
same DB the running app uses, builds the report for the current
period (week / month / year), persists to `baseline_reports`, and
writes an artifact JSON file under
`<user_data_dir>/baseline_reports/[period_kind/]YYYY-{WW|MM|}.json`.

Use:
    python -m scripts.baseline_report_now
    python -m scripts.baseline_report_now --period weekly
    python -m scripts.baseline_report_now --period monthly
    python -m scripts.baseline_report_now --period annual
    python -m scripts.baseline_report_now --no-anthropic
    python -m scripts.baseline_report_now --sleeve 10000 --tier 5000 25000 100000

When Anthropic key is missing (or `--no-anthropic`), narrative_md = None
and the rest of the report still ships.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path

import structlog


def _parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Run a BASELINE report.")
    p.add_argument(
        "--period",
        choices=["weekly", "monthly", "annual"],
        default="weekly",
        help="Period kind for the report (default: weekly).",
    )
    p.add_argument(
        "--no-anthropic", action="store_true",
        help="Skip Anthropic narrative generation even when key is present.",
    )
    p.add_argument(
        "--sleeve", type=float, default=10_000.0,
        help="Sleeve equity per strategy (must match running app).",
    )
    p.add_argument(
        "--tier", type=float, nargs="+",
        default=[5_000.0, 25_000.0, 100_000.0, 500_000.0],
        help="Capital tiers to project to.",
    )
    p.add_argument(
        "--out", type=Path, default=None,
        help="Override artifacts directory (default: <user_data_dir>/baseline_reports).",
    )
    return p.parse_args()


async def _amain(args: argparse.Namespace) -> int:
    from app.config import Settings
    from app.db.repos.baseline_book_repo import BaselineBookRepo
    from app.db.repos.baseline_report_repo import BaselineReportRepo
    from app.db.repos.baseline_trade_repo import BaselineTradeRepo
    from app.db.session import Database
    from app.modules.baseline.weekly_report import generate_baseline_report
    from app.paths import user_data_dir

    log = structlog.get_logger("scripts.baseline_report_now")

    settings = Settings()
    db = await Database.connect(settings.database_url)
    await db.run_pragmas()

    anthropic = None
    if not args.no_anthropic:
        try:
            from app.modules.market_data.anthropic_client import AnthropicClient
            api_key = os.environ.get("ANTHROPIC_API_KEY")
            if api_key:
                anthropic = AnthropicClient(api_key=api_key)
        except Exception as e:
            log.warning("anthropic_unavailable", err=str(e))

    artifacts_root = args.out or (user_data_dir() / "baseline_reports")

    period_kind = args.period.upper()  # WEEKLY | MONTHLY | ANNUAL

    try:
        envelope = await generate_baseline_report(
            period_kind=period_kind,
            book_repo=BaselineBookRepo(db),
            trade_repo=BaselineTradeRepo(db),
            report_repo=BaselineReportRepo(db),
            anthropic=anthropic,
            capital_tiers=list(args.tier),
            sleeve_equity=float(args.sleeve),
            artifacts_root=artifacts_root,
        )
    finally:
        await db.close()

    print(
        json.dumps(
            {
                "period_kind": envelope.period_kind,
                "period_label": envelope.period_label,
                "iso_week": envelope.iso_week,
                "report_id": envelope.report_id,
                "artifact_path": envelope.artifact_path,
                "n_strategies": len(envelope.payload["strategies"]),
                "narrative_present": envelope.narrative_md is not None,
                "aggregate": envelope.payload["aggregate"],
            },
            indent=2,
        )
    )
    return 0


def main() -> int:
    args = _parse_args()
    return asyncio.run(_amain(args))


if __name__ == "__main__":
    raise SystemExit(main())
