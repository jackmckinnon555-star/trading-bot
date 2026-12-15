"""Federation identity — instance_id + operator user_id (P.43 Phase 0).

Three identity layers will exist in the full federation build:
  * `instance_id` — a UUID4 minted once per install, stable until
    `--reset`. Identifies a machine across the federation.
  * `user_id`     — the operator's initials (e.g. "JM"). Identifies a
    person; tags audit rows.
  * `team_id`     — assigned by the hub when an instance pairs into a
    team. Always None in Phase 0 (solo mode).

Phase 0 implements instance_id + user_id only. instance_id is a flat
file under the user-data dir (same pattern as the `.onboarded`
marker); user_id lives in `engine_state` so it survives restarts and
rides the existing persistence path.
"""
from __future__ import annotations

import uuid

from app import paths

_INSTANCE_ID_FILENAME = "instance_id"
_USER_ID_STATE_KEY = "federation_user_id"
_DEFAULT_USER_ID = "OP"


def _instance_id_path():
    return paths.user_data_dir() / _INSTANCE_ID_FILENAME


def get_instance_id() -> str:
    """Return this install's stable instance_id, minting + persisting a
    fresh UUID4 on first call. Stable for the life of the install
    (cleared only by `--reset`, which wipes the user-data dir)."""
    path = _instance_id_path()
    try:
        existing = path.read_text(encoding="utf-8").strip()
        if existing:
            return existing
    except FileNotFoundError:
        pass
    except Exception:
        # Unreadable file — fall through and re-mint.
        pass

    new_id = str(uuid.uuid4())
    try:
        path.write_text(new_id, encoding="utf-8")
    except Exception:
        # If we can't persist, return the in-memory value anyway —
        # it just won't be stable across restarts on this odd FS.
        pass
    return new_id


def normalize_user_id(raw: str | None) -> str:
    """Clean operator-supplied initials: strip, uppercase, cap at 8
    chars, fall back to the default when empty."""
    cleaned = (raw or "").strip().upper()
    if not cleaned:
        return _DEFAULT_USER_ID
    return cleaned[:8]


async def get_user_id(engine_state_repo) -> str:
    """Return the operator's user_id from engine_state, defaulting to
    "OP" when unset. `engine_state_repo` may be None (degraded boot)."""
    if engine_state_repo is None:
        return _DEFAULT_USER_ID
    try:
        value = await engine_state_repo.get(_USER_ID_STATE_KEY)
    except Exception:
        return _DEFAULT_USER_ID
    if isinstance(value, str) and value.strip():
        return value
    if isinstance(value, dict):
        # engine_state values are sometimes wrapped in a dict.
        inner = value.get("user_id")
        if isinstance(inner, str) and inner.strip():
            return inner
    return _DEFAULT_USER_ID


async def set_user_id(engine_state_repo, raw: str | None) -> str:
    """Persist a normalized operator user_id to engine_state. Returns
    the normalized value actually stored."""
    normalized = normalize_user_id(raw)
    if engine_state_repo is not None:
        await engine_state_repo.set(_USER_ID_STATE_KEY, normalized)
    return normalized
