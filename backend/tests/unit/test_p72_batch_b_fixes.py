"""P.72 audit batch-B regression tests.

  #8  settings anthropic credential-test: uses `_available` + correct
      synthesize kwargs (was `_enabled` + system/user → always NOT_CONFIGURED).
  #9  backtest.py honesty: a parametric ledger scaled by real vol is
      stamped `synthetic_realvol`, never `real`.
  #1  engine_state upsert-arbiter self-heal: a composite-PK engine_state
      (migration-0006 shape) gets a unique index on `key` so ON CONFLICT
      (key) works after _reconcile_schema.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest


# ─────────────────────── #8 anthropic credential test ───────────────────────


class _FakeAnthropic:
    """Mirrors the real AnthropicClient's `_available` flag + synthesize sig."""

    def __init__(self, *, available: bool):
        self._available = available
        self.calls: list[dict] = []

    async def synthesize(self, *, system_prompt, user_prompt, feature=None,
                         max_tokens=64, **_):
        self.calls.append({"system_prompt": system_prompt,
                           "user_prompt": user_prompt, "feature": feature,
                           "max_tokens": max_tokens})
        return "ok"


def _req(anthropic):
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(anthropic=anthropic)))


@pytest.mark.asyncio
async def test_anthropic_test_reports_ok_when_key_available():
    from app.api.settings import test_credential
    client = _FakeAnthropic(available=True)
    out = await test_credential("anthropic", _req(client))
    assert out["ok"] is True
    assert out["status"] == "OK"
    # Called synthesize with the CORRECT kwargs (system_prompt/user_prompt).
    assert client.calls and client.calls[0]["system_prompt"]
    assert client.calls[0]["user_prompt"] == "ok"
    assert client.calls[0]["max_tokens"] == 1


@pytest.mark.asyncio
async def test_anthropic_test_reports_not_configured_when_unavailable():
    from app.api.settings import test_credential
    out = await test_credential("anthropic", _req(_FakeAnthropic(available=False)))
    assert out["ok"] is False
    assert out["status"] == "NOT_CONFIGURED"


# ─────────────────────── #9 backtest bar_source honesty ───────────────────────


def test_realvol_scaled_synthetic_ledger_is_not_stamped_real(tmp_path, monkeypatch):
    """A momentum backtest with --bar-source real that finds a parquet vol
    cache must stamp `synthetic_realvol` (parametric ledger), NOT `real`."""
    import scripts.backtest as bt

    # Force the vol-cache lookup to "hit" so the real-vol-scale branch runs.
    monkeypatch.setattr(bt, "_load_realized_vol_from_cache", lambda *a, **k: 0.25)
    argv = [
        "BetterMomentumStrategy",              # positional strategy
        "--bar-source", "real",
        "--from", "2025-01-01", "--to", "2025-03-01",
        "--seed", "1",
        "--results-dir", str(tmp_path),
    ]
    rc = bt.main(argv)
    assert rc == 0
    import json
    results = list(tmp_path.glob("*.json"))
    assert results, "backtest wrote no result json"
    data = json.loads(results[0].read_text(encoding="utf-8"))
    assert data["bar_source"] == "synthetic_realvol"
    assert data["bar_source"] != "real"


# ─────────────────────── #1 engine_state arbiter heal ───────────────────────


@pytest.mark.asyncio
async def test_reconcile_heals_engine_state_upsert_arbiter(tmp_path):
    """A composite-PK engine_state (migration-0006 shape) has no unique
    constraint on `key` alone → ON CONFLICT (key) would fail. After
    _reconcile_schema the unique index exists and the upsert works."""
    import sqlite3
    from app.db.bootstrap import _reconcile_schema

    db_file = tmp_path / "legacy.db"
    # Build the migration-0006 engine_state shape by hand (composite PK,
    # NO standalone unique index on key). Use a nullable tenant_id so the
    # INSERT can succeed once the arbiter exists (the point under test is
    # the ON CONFLICT arbiter, not tenant_id NOT NULL).
    con = sqlite3.connect(db_file)
    con.execute(
        'CREATE TABLE engine_state ('
        '  tenant_id TEXT NOT NULL DEFAULT "default", '
        '  "key" TEXT NOT NULL, '
        '  value_json TEXT NOT NULL, '
        '  updated_at TIMESTAMP, '
        '  PRIMARY KEY (tenant_id, "key")'
        ')'
    )
    con.commit()
    con.close()

    url = f"sqlite+aiosqlite:///{db_file}"
    fixed = _reconcile_schema(url)  # noqa: F841 — may create other tables too

    # The unique index on `key` alone now exists.
    con = sqlite3.connect(db_file)
    idx_sql = con.execute(
        "SELECT name FROM sqlite_master WHERE type='index' "
        "AND tbl_name='engine_state'"
    ).fetchall()
    con.close()
    names = {r[0] for r in idx_sql}
    assert "uq_engine_state_key" in names

    # And an ON CONFLICT (key) upsert now resolves against it
    # (parameterized to avoid inline-literal escaping).
    ins = (
        'INSERT INTO engine_state (tenant_id, "key", value_json) '
        'VALUES (?, ?, ?) '
        'ON CONFLICT ("key") DO UPDATE SET value_json = excluded.value_json'
    )
    con = sqlite3.connect(db_file)
    con.execute(ins, ("default", "kp", "{}"))
    con.execute(ins, ("default", "kp", '{"x":1}'))
    row = con.execute(
        'SELECT value_json FROM engine_state WHERE "key"=?', ("kp",)
    ).fetchone()
    n = con.execute(
        'SELECT COUNT(*) FROM engine_state WHERE "key"=?', ("kp",)
    ).fetchone()[0]
    con.close()
    assert row[0] == '{"x":1}'  # upsert updated the row...
    assert n == 1               # ...didn't duplicate it
