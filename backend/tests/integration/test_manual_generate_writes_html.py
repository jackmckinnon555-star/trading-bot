"""P.83 — manual report generation writes the operator-facing HTML file.

Previously `POST /api/baseline/reports/generate` produced only the DB
row + JSON artifact — the Desktop HTML silently stayed stale. The
handler now renders + writes (with deep sections) exactly like the
scheduler and returns `file_path`.

Direct-handler style (thoughts-endpoint precedent): a SimpleNamespace
request carrying real repos on a test DB + a tmp reports root via the
settings override.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.api.baseline import generate_report
from app.db.repos.baseline_book_repo import BaselineBookRepo
from app.db.repos.baseline_trade_repo import BaselineTradeRepo
from app.db.repos.engine_state_repo import EngineStateRepo


@pytest.mark.asyncio
async def test_manual_generate_returns_file_path_and_writes_html(
    db, tmp_path: Path, monkeypatch
):
    # Isolation env must NOT leak in from the harness (the settings override
    # below is what this test pins). P.99 — running unisolated needs the
    # explicit opt-in, and the per-user default is patched to tmp so nothing
    # lands in the operator's real folder.
    import platformdirs

    monkeypatch.setattr(
        platformdirs, "user_data_dir",
        lambda *a, **k: str(tmp_path / "platform-default"),
    )
    monkeypatch.setenv("TRA_ALLOW_DEFAULT_DATA_DIR", "1")
    monkeypatch.delenv("TRA_DATA_DIR", raising=False)

    book_repo = BaselineBookRepo(db)
    trade_repo = BaselineTradeRepo(db)
    book = await book_repo.open_book(
        strategy_id="MOMENTUM_V2", starting_equity=10_000.0
    )
    now = datetime.now(UTC).replace(tzinfo=None)
    tid = await trade_repo.insert({
        "book_id": book,
        "strategy_id": "MOMENTUM_V2",
        "symbol": "AAPL",
        "side": "BUY",
        "entry_time": now - timedelta(hours=5),
        "entry_price": 200.0,
        "qty": 10,
        "status": "OPEN",
    })
    await trade_repo.mark_closed(
        tid, exit_time=now, exit_price=204.0, pnl=40.0,
        pnl_pct=0.02, reason="TARGET",
    )

    reports_root = tmp_path / "reports-root"
    settings = SimpleNamespace(
        baseline_capital_tiers=[5_000.0, 50_000.0],
        baseline_starting_equity_per_strategy=10_000.0,
        reports_output_dir=str(reports_root),
    )
    runner = SimpleNamespace(book_repo=book_repo, trade_repo=trade_repo)
    request = SimpleNamespace(
        app=SimpleNamespace(
            state=SimpleNamespace(
                baseline_runner=runner,
                settings=settings,
                anthropic=None,
                audit_logger=None,
                db=db,
                engine_state_repo=EngineStateRepo(db),
                equity_curve_repo=None,
                strategy_repo=None,
            )
        )
    )

    body = await generate_report(request, period_kind="WEEKLY")

    assert body["status"] == "ok"
    assert body["file_path"] is not None
    out = Path(body["file_path"])
    assert out.is_file()
    assert out.parent == reports_root / "weekly"
    html = out.read_text(encoding="utf-8")
    assert "Weekly Report" in html
    assert "MOMENTUM_V2" in html
    # P.83 — deep content landed: the deterministic narrative replaces
    # the permanent "No narrative generated" placeholder.
    assert "No narrative generated" not in html
    assert "closed 1 trade" in html
    # Self-containment holds on the deep output too.
    assert "src=" not in html and "http://" not in html
