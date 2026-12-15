"""P.88 — regenerate EXISTING report HTML files with the current pipeline.

The operator's Desktop folder accumulates report files written by older
builds (raw-UTC / ET-labeled timestamps, pre-P.85 shallow sections).
This script re-renders every file that ALREADY exists in the folder —
same cadence, same period label — through the current p48.x pipeline
(local-time labels, full deep sections, deterministic narrative), then
overwrites the file in place. It never invents new periods and never
touches the scheduler watermark.

Data source: pass ``--db`` a SNAPSHOT of the operator's trading.db
(take one with the sqlite backup API; never point this at the live DB
of a running instance). Generation writes its own bookkeeping rows
(baseline_reports upsert, daily_reports) into that snapshot — which is
disposable — while the HTML lands in ``--reports-dir``.

Dry-run by default: generates + renders everything and reports what
WOULD be written. Pass ``--confirm`` to overwrite the files.

Usage:
    python -m scripts.regenerate_report_files \
        --db C:/path/to/snapshot.db \
        --reports-dir "C:/Users/you/OneDrive/Desktop/TRA Trading Reports" \
        [--confirm]
"""
from __future__ import annotations

import argparse
import asyncio
import sys
from contextlib import suppress
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

CADENCES = ("daily", "weekly", "monthly", "quarterly", "seasonal", "annual")

_KIND_BY_CADENCE = {
    "weekly": "WEEKLY",
    "monthly": "MONTHLY",
    "quarterly": "QUARTERLY",
    "seasonal": "SEASONAL",
    "annual": "ANNUAL",
}


def anchor_date_for(cadence: str, label: str) -> date:
    """A date guaranteed to fall inside the period the label names —
    the bounds functions recompute the exact window (and label) from it."""
    if cadence == "daily":
        return date.fromisoformat(label)
    if cadence == "weekly":
        year, week = label.split("-W")
        return date.fromisocalendar(int(year), int(week), 3)
    if cadence == "monthly":
        year, month = label.split("-")
        return date(int(year), int(month), 15)
    if cadence == "quarterly":
        year, q = label.split("-Q")
        return date(int(year), 3 * int(q) - 1, 15)
    if cadence == "seasonal":
        year, season = label.split("-", 1)
        if season == "BEST6":
            # Nov (y-1) → Apr (y); labeled by END year — Feb 1 is inside.
            return date(int(year), 2, 1)
        return date(int(year), 7, 15)  # SELLMAY: May 1 → Oct 31
    if cadence == "annual":
        return date(int(label), 7, 1)
    raise ValueError(f"unknown cadence {cadence!r}")


def discover_files(root: Path) -> list[tuple[str, str, Path]]:
    """Every existing (cadence, label, path) under the reports root."""
    out: list[tuple[str, str, Path]] = []
    for cadence in CADENCES:
        sub = root / cadence
        if not sub.is_dir():
            continue
        for f in sorted(sub.glob(f"{cadence}_*.html")):
            label = f.stem[len(cadence) + 1:]
            if label:
                out.append((cadence, label, f))
    return out


async def regenerate_all(
    db_url: str,
    reports_dir: Path,
    *,
    confirm: bool,
    equity_mode_arg: str | None = None,
) -> int:
    from app.config import Settings
    from app.db.repos.baseline_report_repo import BaselineReportRepo
    from app.db.repos.baseline_trade_repo import BaselineTradeRepo
    from app.db.repos.conviction_snapshot_repo import ConvictionSnapshotRepo
    from app.db.repos.daily_report_repo import DailyReportRepo
    from app.db.repos.equity_curve_repo import EquityCurveRepo
    from app.db.repos.strategy_repo import StrategyRepo
    from app.db.repos.trades_repo import TradesRepo
    from app.db.session import Database
    from app.db.repos.baseline_book_repo import BaselineBookRepo
    from app.modules.baseline.weekly_report import (
        _BOUNDS_BY_KIND,
        generate_baseline_report,
    )
    from app.modules.notifier.daily_report import (
        DailyReportBuilder,
        compute_digest,
    )
    from app.modules.reports import report_file_writer as _rfw
    from app.modules.reports.deep_sections import (
        build_deep_sections,
        build_deterministic_narrative,
        build_trend_row,
        collect_baseline_trend,
    )
    from app.modules.reports.scheduler_runner import (
        _account_section,
        _parse_date,
    )

    settings = Settings()
    db = await Database.connect(db_url)
    trades_repo = TradesRepo(db)
    baseline_trade_repo = BaselineTradeRepo(db)
    baseline_book_repo = BaselineBookRepo(db)
    equity_repo = EquityCurveRepo(db)
    strategy_repo = StrategyRepo(db)
    conviction_repo = ConvictionSnapshotRepo(db)
    # P.98 review2 [C12] — the designed-vs-applied hold columns use the
    # operator's hold toggle as PERSISTED in the snapshot DB (engine_state
    # `risk_flags`), else the Settings default.
    honor_multi_day = bool(getattr(settings, "honor_registered_holds_multi_day", True))
    try:
        from app.db.repos.engine_state_repo import EngineStateRepo

        _flags = await EngineStateRepo(db).get("risk_flags")
        if isinstance(_flags, dict) and "honor_registered_holds_multi_day" in _flags:
            honor_multi_day = bool(_flags["honor_registered_holds_multi_day"])
    except Exception:  # noqa: BLE001 — an older snapshot may lack the key
        pass
    # P.94 — the operational ledgers. Optional: an older snapshot DB may
    # predate the incidents table, in which case the section is omitted
    # rather than the report failing.
    try:
        from app.db.repos.incident_repo import IncidentRepo

        incident_repo = IncidentRepo(db)
    except Exception:
        incident_repo = None
    try:
        from app.db.repos.risk_breaches_repo import RiskBreachesRepo

        risk_breaches_repo = RiskBreachesRepo(db)
    except Exception:
        risk_breaches_repo = None
    equity_mode = equity_mode_arg

    files = discover_files(reports_dir)
    print(f"found {len(files)} existing report file(s) under {reports_dir}")
    if not files:
        return 0

    scratch_artifacts = reports_dir / "_regen_artifacts_tmp"
    ok = skipped = failed = 0
    deep_failures: list[str] = []

    for cadence, label, path in files:
        try:
            anchor = anchor_date_for(cadence, label)
        except Exception as e:
            print(f"  SKIP {path.name}: unparseable label ({e})")
            skipped += 1
            continue

        try:
            if cadence == "daily":
                day_trades = await trades_repo.list_closed_on(anchor)
                # DailyReportBuilder probes `.available` — hand it a
                # keyless stub so the deterministic path runs.
                from types import SimpleNamespace

                builder = DailyReportBuilder(
                    anthropic=SimpleNamespace(available=False),
                    reports_repo=DailyReportRepo(db),
                    broadcaster=None,
                )
                res = await builder.build(trades=day_trades, day=anchor)
                digest = compute_digest(day_trades, day=anchor)
                payload: dict[str, Any] = {
                    "period_label": label,
                    "period_start": anchor.isoformat(),
                    "period_end": anchor.isoformat(),
                    "trades": digest.trades,
                    "wins": digest.wins,
                    "losses": digest.losses,
                    "win_rate": digest.win_rate,
                    "total_pnl": digest.total_pnl,
                    "profit_factor": digest.profit_factor,
                    "avg_slippage": digest.avg_slippage,
                    "avg_win": digest.avg_win,
                    "avg_loss": digest.avg_loss,
                    "best_win": digest.best_win,
                    "worst_loss": digest.worst_loss,
                    "top_tags": digest.top_tags,
                    "reason_breakdown": digest.reason_breakdown,
                }
                narrative = res.get("narrative_md")
                deep_trades = day_trades
                period_start = period_end = anchor
                trend_rows = None
                with suppress(Exception):
                    days: list[date] = []
                    cursor = anchor
                    while len(days) < 10:
                        if cursor.weekday() < 5:
                            days.append(cursor)
                        cursor = cursor - timedelta(days=1)
                    days.reverse()
                    trend_rows = [
                        build_trend_row(
                            day.isoformat(),
                            day_trades if day == anchor
                            else await trades_repo.list_closed_on(day),
                            current=(day == anchor),
                        )
                        for day in days
                    ]
            else:
                kind = _KIND_BY_CADENCE[cadence]
                # Sanity: the bounds fn must reproduce the file's label
                # from our anchor — otherwise we'd overwrite the wrong
                # period's file. Tuple shape: (start, end,
                # legacy_iso_week, PERIOD_LABEL).
                _, _, _, computed_label = _BOUNDS_BY_KIND[kind](anchor)
                if computed_label != label:
                    print(
                        f"  SKIP {path.name}: label mismatch "
                        f"(anchor {anchor} → {computed_label!r})"
                    )
                    skipped += 1
                    continue
                ref_dt = datetime(
                    anchor.year, anchor.month, anchor.day, 12, 0, tzinfo=UTC
                )
                envelope = await generate_baseline_report(
                    period_kind=kind,
                    book_repo=baseline_book_repo,
                    trade_repo=baseline_trade_repo,
                    report_repo=BaselineReportRepo(db),
                    anthropic=None,
                    capital_tiers=list(settings.baseline_capital_tiers),
                    sleeve_equity=float(
                        settings.baseline_starting_equity_per_strategy
                    ),
                    artifacts_root=scratch_artifacts,
                    audit_logger=None,
                    now=ref_dt,
                )
                payload = envelope.payload
                narrative = envelope.narrative_md
                period_start = _parse_date(payload.get("period_start"), anchor)
                period_end = _parse_date(payload.get("period_end"), anchor)
                # P.96 C1 — scheduler parity: periodic reports lead with
                # the REAL account. Deep sections + trend describe the
                # account; the baseline envelope renders as the labelled
                # validation section. This is the change the 74-file
                # regeneration exists to apply.
                real_trades = await trades_repo.list_closed_between(
                    start=period_start, end=period_end
                )
                payload["account"] = _account_section(
                    compute_digest(real_trades, day=period_end)
                )
                deep_trades = real_trades
                trend_rows = None
                with suppress(Exception):
                    trend_rows = await collect_baseline_trend(
                        trades_repo,
                        cadence=cadence,
                        period_start=period_start,
                        period_end=period_end,
                        bucket_attr="exit_time",
                    )

            # P.94 — this used to be `with suppress(Exception)`, so a
            # report that silently lost EVERY deep section still printed
            # WROTE and counted as a success. With ~73 files to rewrite,
            # a section that fails everywhere must be visible, not
            # swallowed. The report still ships (a shallow report beats
            # no report) but the failure is named on stdout.
            try:
                deep = await build_deep_sections(
                    cadence=cadence,
                    period_start=period_start,
                    period_end=period_end,
                    trades=deep_trades,
                    equity_repo=equity_repo,
                    strategy_repo=strategy_repo,
                    conviction_repo=conviction_repo,
                    trend_rows=trend_rows,
                    mode=equity_mode,
                    incident_repo=incident_repo,
                    risk_breaches_repo=risk_breaches_repo,
                    honor_multi_day=honor_multi_day,
                )
                deep["narrative_auto"] = build_deterministic_narrative(
                    cadence=cadence,
                    period_label=label,
                    payload=payload,
                    deep=deep,
                )
                payload["deep"] = deep
            except Exception as e:
                print(
                    f"  WARN {cadence}_{label}: deep sections failed "
                    f"({type(e).__name__}: {e}) - writing a shallow report"
                )
                deep_failures.append(f"{cadence}_{label}")

            html_str = _rfw.render_html(
                cadence=cadence,
                period_label=label,
                payload=payload,
                narrative_md=narrative,
            )
            if confirm:
                out = _rfw.write_report_file(
                    cadence=cadence,
                    period_label=label,
                    html_str=html_str,
                    output_root=reports_dir,
                )
                print(f"  WROTE {out} ({len(html_str):,} chars)")
            else:
                print(
                    f"  would write {path} ({len(html_str):,} chars, "
                    f"dry-run)"
                )
            ok += 1
        except Exception as e:
            print(f"  FAIL {path.name}: {type(e).__name__}: {e}")
            failed += 1

    # The baseline generator drops JSON artifacts we don't want littering
    # the operator's report folder.
    with suppress(Exception):
        import shutil

        if scratch_artifacts.is_dir():
            shutil.rmtree(scratch_artifacts)

    mode = "WROTE" if confirm else "dry-run"
    print(
        f"done ({mode}): {ok} regenerated, {skipped} skipped, "
        f"{failed} failed of {len(files)}"
    )
    if deep_failures:
        print(
            f"  {len(deep_failures)} report(s) lost their deep sections: "
            + ", ".join(deep_failures[:8])
            + (" ..." if len(deep_failures) > 8 else "")
        )
    return 0 if failed == 0 else 1


def main() -> int:
    ap = argparse.ArgumentParser(
        description="Regenerate existing report HTML files with the "
        "current pipeline (local-time labels + full deep sections)."
    )
    ap.add_argument(
        "--db", required=True,
        help="Path to a SNAPSHOT trading.db (never the live DB).",
    )
    ap.add_argument(
        "--reports-dir", required=True,
        help="The reports folder whose existing files get regenerated.",
    )
    ap.add_argument(
        "--confirm", action="store_true",
        help="Actually overwrite the files (default: dry-run).",
    )
    ap.add_argument(
        "--equity-mode", default=None, choices=["DEMO", "PAPER", "LIVE"],
        help=(
            "Scope the equity-curve read to one mode. One SQLite file "
            "serves DEMO/PAPER/LIVE, so leaving this unset reproduces the "
            "old unscoped read, which can splice two modes into one curve "
            "and draw a profit that never happened. Pass the mode the "
            "reports actually describe."
        ),
    )
    args = ap.parse_args()

    db_path = Path(args.db)
    if not db_path.is_file():
        print(f"snapshot DB not found: {db_path}", file=sys.stderr)
        return 2
    reports_dir = Path(args.reports_dir)
    if not reports_dir.is_dir():
        print(f"reports dir not found: {reports_dir}", file=sys.stderr)
        return 2

    url = f"sqlite+aiosqlite:///{db_path.as_posix()}"
    return asyncio.run(
        regenerate_all(
            url,
            reports_dir,
            confirm=args.confirm,
            equity_mode_arg=args.equity_mode,
        )
    )


if __name__ == "__main__":
    raise SystemExit(main())
