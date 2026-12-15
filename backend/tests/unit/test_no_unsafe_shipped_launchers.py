"""P.95 A8 — no shipped script may bind the trading API to the LAN.

`backend/scripts/start_live.sh` used to end with

    exec uv run uvicorn app.main:create_app --factory --host 0.0.0.0 ...

with no `dashboard_password`. `Settings.dashboard_password` defaults to
empty *because the desktop app binds 127.0.0.1* — empty means "no auth
anywhere". Pair the two and every device on the operator's network
reaches the full trading API unauthenticated: the mode switch, the
kill-flag clear endpoint, order entry. (The same script also armed the
LIVE unlock flag from `date -u` while `live_trading_lock.py` reads
machine-local `date.today()`, so for a Mountain-time operator after
17:00 it armed TOMORROW.) The file's own header said "LEGACY / HEADLESS
ONLY" — the docstring-says-one-thing / code-does-another pattern this
project keeps getting burned by. It was deleted.

This test pins the CLASS, not the file: any future launcher dropped into
a shipped `scripts/` tree that binds 0.0.0.0 fails here.

Deliberately out of scope: `Dockerfile`, `docker-compose.yml`, and
`infra/` — a container's 0.0.0.0 is the container's own loopback-
equivalent and the port mapping is the boundary. `cli.py` is also out of
scope: `--host` there is an explicit, documented opt-in the operator
types, not a default baked into a double-clickable script.
"""
from __future__ import annotations

import re
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[2]
REPO = BACKEND.parent

#: Directories of *shipped* scripts an operator might run directly.
SCRIPT_DIRS = [BACKEND / "scripts", REPO / "scripts"]

#: Executable/launcher-ish things. (`.py` included: a Python launcher
#: calling `uvicorn.run(host="0.0.0.0")` is the same defect.)
_SUFFIXES = {".sh", ".bash", ".ps1", ".cmd", ".bat", ".py"}

_BIND_ALL = re.compile(r"0\.0\.0\.0")
_SERVER_HINT = re.compile(r"uvicorn|hypercorn|gunicorn|app\.main|--host|\bhost\b", re.I)

_WHY = (
    "A shipped launcher binds the trading API to 0.0.0.0 (all interfaces).\n"
    "`Settings.dashboard_password` ships EMPTY because the desktop app binds\n"
    "127.0.0.1 — empty means no auth on any /api/* route or the websocket.\n"
    "Bind 0.0.0.0 with that default and every device on the LAN can switch\n"
    "the engine to LIVE, clear the kill flag, and place orders, with no\n"
    "credential at all. If a headless deploy genuinely needs a LAN bind, it\n"
    "belongs in the container path (Dockerfile / compose, where the port\n"
    "mapping is the boundary) or behind an explicit `--host` the operator\n"
    "types — never as the default in a script that ships next to the app.\n"
    "Offending line(s):\n  "
)


def _shipped_scripts() -> list[Path]:
    out: list[Path] = []
    for d in SCRIPT_DIRS:
        if not d.is_dir():
            continue
        for p in sorted(d.rglob("*")):
            if p.is_file() and p.suffix.lower() in _SUFFIXES:
                if "__pycache__" in p.parts:
                    continue
                out.append(p)
    return out


def test_no_shipped_script_binds_all_interfaces():
    offenders: list[str] = []
    for path in _shipped_scripts():
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:  # pragma: no cover - unreadable file
            continue
        lines = text.splitlines()
        for lineno, raw in enumerate(lines, start=1):
            code = raw.split("#", 1)[0]
            if not _BIND_ALL.search(code):
                continue
            # A `--host \` continuation puts the value on its own line, so
            # look at a small neighbourhood for the server context.
            window = "\n".join(lines[max(0, lineno - 6) : lineno + 2])
            if _SERVER_HINT.search(window):
                offenders.append(
                    f"{path.relative_to(REPO).as_posix()}:{lineno}: {raw.strip()}"
                )
    assert not offenders, _WHY + "\n  ".join(offenders)


def test_legacy_start_live_launcher_is_gone():
    """The specific file that carried the defect stays deleted.

    It also wrote the LIVE 'armed for today' flag from `date -u` while
    `app/modules/executor/live_trading_lock.py` reads a machine-local
    `date.today()` — west of UTC, after ~17:00 local, it armed tomorrow's
    date. The in-app 'Go LIVE' panel evaluates the same gates correctly."""
    legacy = BACKEND / "scripts" / "start_live.sh"
    assert not legacy.exists(), (
        f"{legacy} is back. It binds 0.0.0.0 with no dashboard password and "
        "arms the LIVE unlock flag in the wrong timezone. Use the in-app "
        "Settings -> 'Go LIVE' readiness panel instead."
    )
