"""8-hour soak test driver (P.29 / §P.28.D6).

Boots the full lifespan with accelerated periodic-loop cadences,
runs for the configured duration, and asserts:

  - RSS stays under 700 MB throughout
  - All periodic loops alive at end (heartbeat within 2× cadence)
  - Audit chain verifies clean
  - No file-handle leak (Linux only — psutil.Process.num_fds)

Default duration is 8 hours; override via env `TRA_SOAK_HOURS`.
For development quick-test, set to 0.05 (3 minutes).

Usage:
    TRA_SOAK_HOURS=8 python -m scripts.soak_test

Output:
    - Hourly progress log to stdout
    - data/soak/soak-YYYY-MM-DD-HH-MM.log JSON summary on completion
    - Non-zero exit code on any assertion failure
"""
from __future__ import annotations
import asyncio
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path


def _try_psutil():
    try:
        import psutil  # type: ignore[import-not-found]

        return psutil
    except ImportError:
        return None


async def main() -> int:
    psutil_mod = _try_psutil()
    duration_hours = float(os.environ.get("TRA_SOAK_HOURS", "8"))
    duration_s = duration_hours * 3600
    rss_limit_mb = int(os.environ.get("TRA_SOAK_RSS_LIMIT_MB", "700"))

    # Accelerate periodic loops so 8h soak exercises many cycles.
    os.environ.setdefault("TRA_LIFECYCLE_LOOP_DELAY_S", "0")
    os.environ.setdefault("TRA_LIFECYCLE_LOOP_INTERVAL_S", "300")  # 5 min
    os.environ.setdefault("TRA_EQUITY_WRITER_INTERVAL_S", "60")
    os.environ.setdefault("TRA_EQUITY_WRITER_BOOT_DELAY_S", "10")
    os.environ.setdefault("TRA_SNAPSHOT_PRUNE_INTERVAL_S", "300")
    os.environ.setdefault("TRA_SNAPSHOT_PRUNE_BOOT_DELAY_S", "30")
    os.environ.setdefault("TRA_COUNTERFACTUAL_COLLAPSE_INTERVAL_S", "300")
    os.environ.setdefault("TRA_COUNTERFACTUAL_COLLAPSE_BOOT_DELAY_S", "60")
    # No real broker
    os.environ.setdefault("ALPACA_KEY", "")
    os.environ.setdefault("ALPACA_SECRET", "")
    os.environ.setdefault("MODE", "DEMO")

    from app.config import Settings  # noqa: E402
    from app.db.models import Base  # noqa: E402
    from app.db.session import Database  # noqa: E402
    from app.lifespan import lifespan as lifespan_cm  # noqa: E402
    from app.main import create_app  # noqa: E402

    soak_dir = Path("data/soak")
    soak_dir.mkdir(parents=True, exist_ok=True)
    db_file = soak_dir / "soak.db"
    if db_file.exists():
        db_file.unlink()
    db_url = f"sqlite+aiosqlite:///{db_file}"

    pre_db = await Database.connect(db_url)
    await pre_db.run_pragmas()
    async with pre_db.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await pre_db.close()

    app = create_app()
    app.state.settings = Settings(
        alpaca_key="",
        alpaca_secret="",
        mode="DEMO",
        demo_replay_loop=False,
        database_url=db_url,
    )

    print(f"[soak] starting {duration_hours:.2f}h run; RSS limit {rss_limit_mb} MB")
    start_unix = time.time()
    end_unix = start_unix + duration_s
    initial_rss_mb = 0.0
    initial_fds = -1
    if psutil_mod is not None:
        proc = psutil_mod.Process(os.getpid())
        initial_rss_mb = proc.memory_info().rss / 1024 / 1024
        try:
            initial_fds = proc.num_fds()
        except (AttributeError, NotImplementedError):
            initial_fds = -1
    rss_peak_mb = initial_rss_mb

    failures: list[str] = []

    async with lifespan_cm(app):
        last_report = start_unix
        while time.time() < end_unix:
            await asyncio.sleep(min(60.0, max(1.0, end_unix - time.time())))
            now = time.time()

            # Track RSS peak.
            if psutil_mod is not None:
                rss_mb = psutil_mod.Process(os.getpid()).memory_info().rss / 1024 / 1024
                if rss_mb > rss_peak_mb:
                    rss_peak_mb = rss_mb
                if rss_mb > rss_limit_mb:
                    failures.append(
                        f"RSS exceeded {rss_limit_mb} MB at "
                        f"{(now - start_unix) / 3600:.2f}h "
                        f"(observed {rss_mb:.0f} MB)"
                    )
                    break

            # Hourly progress.
            if now - last_report > 3600 or duration_s < 3600:
                hrs = (now - start_unix) / 3600.0
                print(
                    f"[soak] {hrs:.2f}h elapsed; RSS peak {rss_peak_mb:.0f} MB"
                )
                last_report = now

        # Final assertions.
        try:
            heartbeat_repo = app.state.heartbeat_repo
            heartbeats = await heartbeat_repo.list_all()
            dead = [h for h in heartbeats if not h.alive]
            if dead:
                failures.append(
                    f"dead loops at end: {[h.name for h in dead]}"
                )
        except Exception as e:
            failures.append(f"heartbeat_repo unreachable: {e}")

        try:
            audit_logger = app.state.audit_logger
            ok, err = audit_logger.verify_chain()
            if not ok:
                failures.append(f"audit chain broken: {err}")
        except Exception as e:
            failures.append(f"audit verify failed: {e}")

        # FD leak check (Linux only).
        if psutil_mod is not None and initial_fds >= 0:
            try:
                final_fds = psutil_mod.Process(os.getpid()).num_fds()
                leaked = final_fds - initial_fds
                if leaked > 50:
                    failures.append(
                        f"FD leak: {leaked} new handles "
                        f"({initial_fds} → {final_fds})"
                    )
            except Exception:
                pass

    summary = {
        "started_at": datetime.fromtimestamp(start_unix, tz=timezone.utc).isoformat(),
        "ended_at": datetime.now(timezone.utc).isoformat(),
        "duration_hours": duration_hours,
        "rss_initial_mb": round(initial_rss_mb, 1),
        "rss_peak_mb": round(rss_peak_mb, 1),
        "rss_limit_mb": rss_limit_mb,
        "initial_fds": initial_fds,
        "passed": len(failures) == 0,
        "failures": failures,
    }
    summary_path = soak_dir / (
        f"soak-{datetime.now(timezone.utc).strftime('%Y-%m-%d-%H-%M')}.json"
    )
    summary_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(f"[soak] summary written → {summary_path}")
    print(f"[soak] result: {'PASSED' if summary['passed'] else 'FAILED'}")
    if failures:
        for f in failures:
            print(f"  - {f}")
    return 0 if summary["passed"] else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
