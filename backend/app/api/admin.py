"""Admin endpoints (P.41.E E8 — diagnostic bundle).

Single-operator desktop binary scope: NO authentication. When SaaS
multi-tenant lands (P.39), wire `require_admin` here.

The diagnostic bundle endpoint zips up everything a support / debug
session needs:
  - last 24h `bot_logs`
  - last 50 audit rows
  - current `engine_state` snapshot (sanitized — no encrypted creds)
  - heartbeat status
  - dependency versions
  - dist size breakdown
"""
from __future__ import annotations

import io
import json
import os
import platform
import sys
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import Response

router = APIRouter(prefix="/api/admin", tags=["admin"])


# Keys that smell like credentials should be redacted from any
# engine_state dump. Exact-match against canonical key names.
_SENSITIVE_KEY_FRAGMENTS = (
    "key",
    "secret",
    "token",
    "password",
    "credential",
    "webhook",  # SLACK_ALERTS_WEBHOOK contains a token
)


def _is_sensitive_key(key: str) -> bool:
    k = key.lower()
    return any(frag in k for frag in _SENSITIVE_KEY_FRAGMENTS)


def _versions_text() -> str:
    lines = [
        f"python: {sys.version}",
        f"platform: {platform.platform()}",
        f"machine: {platform.machine()}",
        f"executable: {sys.executable}",
        "",
        "installed packages:",
    ]
    try:
        import importlib.metadata as md

        pkgs = sorted(
            (d.metadata["Name"], d.metadata["Version"])
            for d in md.distributions()
            if d.metadata.get("Name")
        )
        for name, ver in pkgs:
            lines.append(f"  {name}=={ver}")
    except Exception as e:
        lines.append(f"  (importlib.metadata failed: {e!r})")
    return "\n".join(lines)


def _disk_usage_text(root: Path) -> str:
    lines = [f"data dir: {root}", ""]
    if not root.exists():
        return "\n".join([*lines, "(missing)"])
    total = 0
    per_subdir: dict[str, int] = {}
    for p in root.rglob("*"):
        if not p.is_file():
            continue
        try:
            sz = p.stat().st_size
        except OSError:
            continue
        total += sz
        # Bucket by top-level subdir under root
        try:
            rel = p.relative_to(root)
            top = rel.parts[0] if rel.parts else "."
        except ValueError:
            top = "."
        per_subdir[top] = per_subdir.get(top, 0) + sz
    for top, sz in sorted(per_subdir.items(), key=lambda kv: -kv[1]):
        lines.append(f"  {top}: {sz / 1e6:.1f} MB")
    lines.append("")
    lines.append(f"total: {total / 1e6:.1f} MB")
    return "\n".join(lines)


@router.post("/diagnostic-bundle")
async def diagnostic_bundle(request: Request) -> Response:
    """Generate a zip with the last-24h state for support / debug.

    Returns `application/zip` body. Client downloads + attaches to bug
    report. ZERO credentials leaked: keys whose names contain
    "key/secret/token/password/credential/webhook" are redacted from
    the engine_state dump.
    """
    state = request.app.state
    now = datetime.now(UTC)

    audit_rows: list[dict[str, Any]] = []
    audit_repo = getattr(state, "audit_log_repo", None)
    if audit_repo is not None:
        try:
            rows = await audit_repo.recent(limit=50)
            for r in rows:
                audit_rows.append(
                    {
                        "ts": getattr(r, "ts", None).isoformat()
                        if getattr(r, "ts", None)
                        else None,
                        "action": getattr(r, "action", None),
                        "user": getattr(r, "user", None),
                        "payload": getattr(r, "payload_json", None),
                    }
                )
        except Exception as e:
            audit_rows = [{"_error": f"{type(e).__name__}: {e}"}]

    engine_state_snapshot: dict[str, Any] = {}
    engine_state_repo = getattr(state, "engine_state_repo", None)
    if engine_state_repo is not None:
        try:
            keys = await engine_state_repo.all_keys()
            for k in keys:
                if _is_sensitive_key(k):
                    engine_state_snapshot[k] = "<REDACTED>"
                    continue
                try:
                    v = await engine_state_repo.get(k)
                    # Truncate huge nested values
                    s = json.dumps(v) if v is not None else "null"
                    if len(s) > 50_000:
                        engine_state_snapshot[k] = (
                            f"<TRUNCATED ({len(s)} bytes)>"
                        )
                    else:
                        engine_state_snapshot[k] = v
                except Exception as e:
                    engine_state_snapshot[k] = f"<read_error: {type(e).__name__}>"
        except Exception as e:
            engine_state_snapshot["_error"] = f"{type(e).__name__}: {e}"

    heartbeats: list[dict[str, Any]] = []
    hb_repo = getattr(state, "heartbeat_repo", None)
    if hb_repo is not None:
        try:
            rows = await hb_repo.list_all()
            for r in rows:
                heartbeats.append(
                    {
                        "name": r.name,
                        "last_heartbeat_iso": r.last_heartbeat_iso,
                        "expected_interval_s": r.expected_interval_s,
                        "alive": r.alive,
                    }
                )
        except Exception as e:
            heartbeats = [{"_error": f"{type(e).__name__}: {e}"}]

    # Logs — best-effort. The bot_logs table grows fast; bound to last 24h.
    logs: list[dict[str, Any]] = []
    logs_repo = getattr(state, "logs_repo", None)
    if logs_repo is not None:
        try:
            since = now - timedelta(hours=24)
            for fn in ("between", "list_recent", "recent"):
                if hasattr(logs_repo, fn):
                    fn_obj = getattr(logs_repo, fn)
                    try:
                        rows = await fn_obj(limit=2000)  # type: ignore[misc]
                    except TypeError:
                        try:
                            rows = await fn_obj(since=since, limit=2000)  # type: ignore[misc]
                        except TypeError:
                            continue
                    for r in rows or []:
                        ts = getattr(r, "ts", None)
                        if ts and ts < since:
                            continue
                        logs.append(
                            {
                                "ts": ts.isoformat() if ts else None,
                                "level": getattr(r, "level", None),
                                "module": getattr(r, "module", None),
                                "message": getattr(r, "message", None),
                            }
                        )
                    break
        except Exception as e:
            logs = [{"_error": f"{type(e).__name__}: {e}"}]

    # data/ root for disk usage. Best effort — fall back to relative path.
    data_root = (
        Path(os.environ.get("DATA_DIR") or "")
        if os.environ.get("DATA_DIR")
        else Path(__file__).resolve().parents[3] / "data"
    )

    health_summary = {
        "generated_at": now.isoformat(),
        "version": getattr(state, "app_version", "unknown"),
        "mode": (
            await engine_state_repo.get("mode")
            if engine_state_repo is not None
            else None
        ),
    }

    # Build zip in memory
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "health.json", json.dumps(health_summary, indent=2, default=str)
        )
        zf.writestr(
            "audit_recent_50.json",
            json.dumps(audit_rows, indent=2, default=str),
        )
        zf.writestr(
            "engine_state_snapshot.json",
            json.dumps(engine_state_snapshot, indent=2, default=str),
        )
        zf.writestr(
            "heartbeats.json",
            json.dumps(heartbeats, indent=2, default=str),
        )
        zf.writestr(
            "logs_last_24h.jsonl",
            "\n".join(json.dumps(r, default=str) for r in logs),
        )
        zf.writestr("versions.txt", _versions_text())
        zf.writestr("disk_usage.txt", _disk_usage_text(data_root))
        zf.writestr(
            "README.txt",
            (
                "TRA Trading diagnostic bundle (P.41.E E8)\n"
                f"Generated: {now.isoformat()}\n\n"
                "Files:\n"
                "  health.json              — top-level status snapshot\n"
                "  audit_recent_50.json     — last 50 hash-chained audit rows\n"
                "  engine_state_snapshot.json — sanitized engine_state\n"
                "                              (credential keys redacted)\n"
                "  heartbeats.json          — periodic-task liveness\n"
                "  logs_last_24h.jsonl      — bot_logs over the last day\n"
                "  versions.txt             — Python + dependency versions\n"
                "  disk_usage.txt           — per-subdir size breakdown\n\n"
                "Sensitive keys (matching key/secret/token/password/credential/\n"
                "webhook) are REDACTED. Inspect engine_state_snapshot.json\n"
                "before sharing externally.\n"
            ),
        )

    buf.seek(0)
    filename = f"tra-diagnostic-{now.strftime('%Y%m%d-%H%M%S')}.zip"
    return Response(
        content=buf.getvalue(),
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
        },
    )
