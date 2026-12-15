"""P.43 Phase 0 — federation identity tests.

instance_id: minted once, persisted to the user-data dir, stable
across calls. user_id: normalized + round-trips through engine_state.
"""
from __future__ import annotations
from pathlib import Path

import pytest

from app.modules.federation import identity


class _FakeEngineState:
    """Minimal async engine_state_repo stand-in."""

    def __init__(self) -> None:
        self.store: dict[str, object] = {}

    async def get(self, key: str):
        return self.store.get(key)

    async def set(self, key: str, value) -> None:
        self.store[key] = value


# ─────────────────────────── instance_id ───────────────────────────


def test_instance_id_minted_and_persisted(monkeypatch, tmp_path: Path):
    from app import paths as _paths

    monkeypatch.setattr(_paths, "user_data_dir", lambda: tmp_path)
    first = identity.get_instance_id()
    assert first
    # Persisted to a flat file.
    assert (tmp_path / "instance_id").read_text(encoding="utf-8").strip() == first


def test_instance_id_stable_across_calls(monkeypatch, tmp_path: Path):
    from app import paths as _paths

    monkeypatch.setattr(_paths, "user_data_dir", lambda: tmp_path)
    a = identity.get_instance_id()
    b = identity.get_instance_id()
    assert a == b


def test_instance_id_is_uuid_shaped(monkeypatch, tmp_path: Path):
    import uuid as _uuid
    from app import paths as _paths

    monkeypatch.setattr(_paths, "user_data_dir", lambda: tmp_path)
    val = identity.get_instance_id()
    # Must parse as a UUID.
    _uuid.UUID(val)


# ─────────────────────────── user_id ───────────────────────────


def test_normalize_user_id():
    assert identity.normalize_user_id("  jm  ") == "JM"
    assert identity.normalize_user_id("") == "OP"
    assert identity.normalize_user_id(None) == "OP"
    assert identity.normalize_user_id("abcdefghijk") == "ABCDEFGH"  # capped 8


@pytest.mark.asyncio
async def test_user_id_defaults_to_OP_when_unset():
    state = _FakeEngineState()
    assert await identity.get_user_id(state) == "OP"
    # None repo also degrades gracefully.
    assert await identity.get_user_id(None) == "OP"


@pytest.mark.asyncio
async def test_user_id_round_trips():
    state = _FakeEngineState()
    stored = await identity.set_user_id(state, "ak")
    assert stored == "AK"
    assert await identity.get_user_id(state) == "AK"
