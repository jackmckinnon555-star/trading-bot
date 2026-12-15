"""scripts/backtest.py with --bar-source real + fixture parquet cache.

Per pivot plan §P.12.1 T1.B acceptance:
> Uses a small fixture parquet (1 week of AAPL bars) checked into
> `backend/tests/fixtures/bars/`; runs `BetterMomentumStrategy` against
> it; asserts the JSON output includes `bar_source: "real"`.

The fixture is generated at test-collection time so we don't carry binary
parquet files in the repo. Deterministic seed → identical results across
machines.
"""
from __future__ import annotations
import json
import random
import subprocess
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest


REPO_ROOT = Path(__file__).resolve().parents[2]
TMP_BARS_ROOT = REPO_ROOT / "data" / "backtest" / "bars_test_fixture"


pyarrow = pytest.importorskip("pyarrow")
pq = pytest.importorskip("pyarrow.parquet")


def _make_fixture_parquet(symbol: str = "AAPL", *, days: int = 5) -> Path:
    """Synthesize ~5 days × 78 5-min bars and write to parquet."""
    sym_dir = TMP_BARS_ROOT / symbol.upper()
    sym_dir.mkdir(parents=True, exist_ok=True)

    rng = random.Random(42)
    today = date.today()
    start = today - timedelta(days=days)
    closes: list[float] = [100.0]
    opens: list[float] = []
    highs: list[float] = []
    lows: list[float] = []
    volumes: list[float] = []
    timestamps: list[str] = []

    for d in range(days):
        bar_date = start + timedelta(days=d)
        if bar_date.weekday() >= 5:
            continue
        for bar_idx in range(78):  # 6.5h × 12 5-min bars
            ts = datetime(
                bar_date.year, bar_date.month, bar_date.day,
                9, 30, tzinfo=timezone.utc,
            ) + timedelta(minutes=5 * bar_idx)
            ret = rng.gauss(0.0001, 0.005)  # ~5% annualized vol band
            o = closes[-1]
            c = o * (1 + ret)
            h = max(o, c) * (1 + abs(rng.gauss(0, 0.001)))
            l = min(o, c) * (1 - abs(rng.gauss(0, 0.001)))
            opens.append(o)
            highs.append(h)
            lows.append(l)
            closes.append(c)
            volumes.append(rng.randint(50_000, 500_000))
            timestamps.append(ts.isoformat())
    closes_out = closes[1:]  # drop the seed

    # Group by year-month and write each parquet file.
    groups: dict[str, dict[str, list]] = {}
    for ts, o, h, l, c, v in zip(timestamps, opens, highs, lows, closes_out, volumes):
        ym = ts[:7]
        groups.setdefault(ym, {"ts": [], "open": [], "high": [], "low": [], "close": [], "volume": []})
        groups[ym]["ts"].append(ts)
        groups[ym]["open"].append(o)
        groups[ym]["high"].append(h)
        groups[ym]["low"].append(l)
        groups[ym]["close"].append(c)
        groups[ym]["volume"].append(v)

    for ym, cols in groups.items():
        table = pyarrow.table(cols)
        out_path = sym_dir / f"{ym}.parquet"
        pq.write_table(table, out_path)

    return sym_dir


def _cleanup_fixture():
    """Remove the fixture cache root."""
    if TMP_BARS_ROOT.exists():
        for p in sorted(TMP_BARS_ROOT.rglob("*"), reverse=True):
            if p.is_file():
                p.unlink()
            elif p.is_dir():
                p.rmdir()
        if TMP_BARS_ROOT.exists():
            TMP_BARS_ROOT.rmdir()


@pytest.fixture
def parquet_fixture():
    sym_dir = _make_fixture_parquet()
    yield sym_dir
    _cleanup_fixture()


def test_backtest_real_bars_reads_parquet_cache(parquet_fixture, tmp_path):
    """Run the backtest CLI with --bar-source real + custom cache root;
    assert the JSON output records `bar_source: "synthetic_realvol"` (P.72
    honesty relabel — parametric ledger scaled by real vol) and a non-null
    realized_vol_observed."""
    today = date.today()
    one_month_ago = today - timedelta(days=20)

    # P.14 F11 — write outputs to tmp_path so the test doesn't pollute
    # the repo's data/backtest/ folder.
    isolated_results = tmp_path / "results"
    cmd = [
        sys.executable,
        "-m",
        "scripts.backtest",
        "BetterMomentumStrategy",
        "--from",
        one_month_ago.isoformat(),
        "--to",
        today.isoformat(),
        "--capital",
        "50000",
        "--bar-source",
        "real",
        "--bars-cache-root",
        str(TMP_BARS_ROOT),
        "--bars-symbol",
        "AAPL",
        "--results-dir",
        str(isolated_results),
    ]
    result = subprocess.run(
        cmd,
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, (
        f"backtest CLI exited with {result.returncode}\n"
        f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    )
    # Pull JSON from the isolated dir (F11 verification).
    matches = sorted(isolated_results.glob(f"BetterMomentumStrategy-{one_month_ago.isoformat()}-{today.isoformat()}-results.json"))
    assert matches, "results JSON not written"
    payload = json.loads(matches[-1].read_text(encoding="utf-8"))
    # P.72 honesty relabel — BetterMomentum's parametric ledger scaled by
    # real observed vol is stamped `synthetic_realvol`, NOT `real` (which is
    # now reserved for a genuine bar-by-bar replay). The parquet cache is
    # still read (realized_vol_observed proves it), it just no longer
    # overstates a synthetic ledger as a real-bar backtest.
    assert payload["bar_source"] == "synthetic_realvol", (
        f"expected bar_source 'synthetic_realvol', got {payload['bar_source']!r}"
    )
    assert payload["realized_vol_observed"] is not None
    assert payload["realized_vol_observed"] > 0


def test_backtest_real_bars_falls_back_when_cache_missing(tmp_path):
    """With --bar-source real but no cache, the CLI falls back to
    synthetic and stamps `bar_source: synthetic_fallback`."""
    today = date.today()
    cmd = [
        sys.executable,
        "-m",
        "scripts.backtest",
        "BetterMomentumStrategy",
        "--from",
        (today - timedelta(days=10)).isoformat(),
        "--to",
        today.isoformat(),
        "--capital",
        "50000",
        "--bar-source",
        "real",
        "--bars-cache-root",
        str(tmp_path / "empty_cache"),
        "--bars-symbol",
        "ZZZZ",  # guaranteed cache miss
    ]
    result = subprocess.run(
        cmd, cwd=REPO_ROOT, capture_output=True, text=True, timeout=60
    )
    assert result.returncode == 0
    assert "synthetic_fallback" in result.stdout
