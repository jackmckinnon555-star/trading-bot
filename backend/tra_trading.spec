# PyInstaller spec for TRA Trading desktop bundle.
#
# Build with:  uv run pyinstaller tra_trading.spec --clean --noconfirm
#
# Output:      dist/TraTrading{.exe}  (single-file binary, ~80–120 MB)
#
# Cross-platform: this spec is shared across Windows, macOS, Linux. The
# data-file separator differs by OS; PyInstaller normalizes it for us.
# pyinstaller-hooks-contrib already covers most third-party packages.

# noqa
import atexit
import os
import re
import sys
from pathlib import Path
from PyInstaller.utils.hooks import (
    collect_data_files,
    collect_submodules,
    copy_metadata,
)


SPEC_DIR = Path(SPECPATH).resolve()
APP_NAME = "TraTrading"

# ─────────────────── P.90 B8 — version stamping ───────────────────
#
# Single source of version truth is installer/tra_trading.iss
# (#define MyAppVersion "pXX.Y"). Stamp it into app/_version.py BEFORE
# Analysis so the bundled binary reports its real release via
# /api/health — "we shipped a fix" and "the fix is running" become the
# same fact. Dev checkouts keep the committed APP_VERSION = "dev".

_iss_path = SPEC_DIR.parent / "installer" / "tra_trading.iss"
_iss_match = re.search(
    r'^#define\s+MyAppVersion\s+"([^"]+)"\s*$',
    _iss_path.read_text(encoding="utf-8"),
    re.MULTILINE,
)
if not _iss_match:
    # Fail-fast (mirrors the web_static check below): a binary that
    # reports "dev" would defeat the whole version-identity feature and
    # the operator's update-available badge.
    raise RuntimeError(
        f"Could not parse MyAppVersion from {_iss_path}; refusing to "
        "build an unversioned binary. Expected a line like: "
        '#define MyAppVersion "p48.2"'
    )
_app_version = _iss_match.group(1)
_version_py = SPEC_DIR / "app" / "_version.py"
# P.91 Batch 7 second-pass review — the stamp used to be one-way: it wrote
# the release version into the SOURCE file and left it there, telling the
# reader to "restore it via git". This repo has no git history, so that was
# unactionable — and the consequences were real:
#   * every build left the working tree dirty with a build artifact;
#   * a dev (non-frozen) run afterwards reported the RELEASE version instead
#     of "dev", so "which build am I running?" answered wrongly;
#   * test_version_module_exports_a_string pins the committed "dev" default,
#     so the unit suite went RED after every build and read as a code
#     regression rather than a build artifact.
# The stamp is now restored on interpreter exit, which also covers a build
# that fails or is interrupted part-way.
_version_py_original = (
    _version_py.read_text(encoding="utf-8") if _version_py.exists() else None
)
_version_py.write_text(
    f'''
"""P.90 B8 - app version identity.

AUTO-STAMPED by tra_trading.spec at build time from
installer/tra_trading.iss (#define MyAppVersion). The committed
default is APP_VERSION = "dev"; the spec restores it when the build
process exits, so this stamp should never outlive a build.
"""

APP_VERSION: str = "{_app_version}"
''',
    encoding="utf-8",
)
print(f"NOTICE: stamped app/_version.py with APP_VERSION={_app_version!r} (from tra_trading.iss).")


def _restore_version_py(
    _path=_version_py, _original=_version_py_original, _stamped=_app_version
):
    """Put the committed `dev` default back once the bundle is written."""
    if _original is None:
        return
    try:
        if _path.read_text(encoding="utf-8") == _original:
            return  # already restored / never changed
        _path.write_text(_original, encoding="utf-8")
        print(
            f"NOTICE: restored app/_version.py (un-stamped {_stamped!r}); "
            "the built binary keeps the stamped version."
        )
    except Exception as _e:  # never fail a finished build over this
        print(f"WARNING: could not restore app/_version.py: {_e}")


atexit.register(_restore_version_py)

# ───────────────────────── Bundled data ─────────────────────────
#
# 1. The built frontend SPA → app/web_static
# 2. The alembic migrations directory → alembic
# 3. Required package metadata for `importlib.metadata` lookups
#
# NB: Vite must produce app/web_static/ BEFORE invoking pyinstaller.
# The build script (scripts/package.ps1 / scripts/package.sh) chains
# `pnpm build` then `pyinstaller`.

datas = []
web_static = SPEC_DIR / "app" / "web_static"
if web_static.exists():
    datas.append((str(web_static), "app/web_static"))
elif os.environ.get("TRA_ALLOW_HEADLESS_BUILD") == "1":
    # Escape hatch for backend-only smoke builds (no SPA needed).
    print("NOTICE: app/web_static missing — TRA_ALLOW_HEADLESS_BUILD=1 set; building headless.")
else:
    # P.41.E F7 — fail-fast. Pre-P.41.E this was a print() that silently
    # shipped a binary without the SPA — recipients got a 404 on every
    # browser request after install. Build script must run `pnpm build`
    # before pyinstaller.
    raise RuntimeError(
        "app/web_static is missing; refusing to ship a headless binary. "
        "Run `cd frontend && pnpm build` first (it writes to "
        "../backend/app/web_static), or set TRA_ALLOW_HEADLESS_BUILD=1 "
        "for an explicit backend-only build."
    )

# P.72 — the committed exe icon (the TRA candlestick mark). Generated by
# `python -m scripts.gen_logo_assets` and checked in; build-time-only, so it
# is NOT added to datas. Fail fast if it vanishes — shipping the default
# Windows icon would be a silent branding regression.
APP_ICON = SPEC_DIR / "assets" / "tra.ico"
if not APP_ICON.exists():
    raise RuntimeError(
        "backend/assets/tra.ico is missing; run "
        "`python -m scripts.gen_logo_assets` to regenerate the app icon."
    )

# P.49 — bundle the built-in Alpaca DATA-only key (paper account) IFF it
# was dropped in locally at build time. The file is gitignored; the build
# host materializes it from a secret (or the operator copies the .example
# and fills it in). Absent → DEMO falls back to yfinance, build still works.
builtin_data_key = SPEC_DIR / "app" / "defaults" / "builtin_data_key.json"
if builtin_data_key.exists():
    datas.append((str(builtin_data_key), "app/defaults"))
    print("NOTICE: bundling built-in Alpaca DATA key (paper, data-only).")
else:
    print(
        "NOTICE: no app/defaults/builtin_data_key.json — DEMO will use the "
        "keyless yfinance feed (drop the file in to bundle a data key)."
    )

alembic_dir = SPEC_DIR / "alembic"
if alembic_dir.exists():
    datas.append((str(alembic_dir), "alembic"))

alembic_ini = SPEC_DIR / "alembic.ini"
if alembic_ini.exists():
    datas.append((str(alembic_ini), "."))

# Pull metadata for libs that introspect their own dist-info.
for pkg in (
    "alpaca-py",
    "anthropic",
    "structlog",
    "fastapi",
    "pydantic",
    "pydantic-settings",
    "alembic",
    "sqlalchemy",
    "pandas",
    "scipy",
    "statsmodels",
    "yfinance",
    "finnhub-python",
    "keyring",
    "platformdirs",
):
    try:
        datas += copy_metadata(pkg)
    except Exception:
        pass

datas += collect_data_files("yfinance")

# ─────────────────────── Hidden imports ───────────────────────
#
# PyInstaller's static analysis misses dynamic imports. Ensure the
# OS-keyring backends + uvicorn workers + alpaca live streams + alembic
# migration scripts are pulled in.

hiddenimports: list[str] = []

# Keyring backends — picked at runtime via entry-points
hiddenimports += [
    "keyring.backends.Windows",
    "keyring.backends.macOS",
    "keyring.backends.SecretService",
    "keyring.backends.kwallet",
    "keyring.backends.fail",
    "keyring.backends.null",
]

# Uvicorn / ASGI internals
hiddenimports += [
    "uvicorn.lifespan.on",
    "uvicorn.lifespan.off",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.http.h11_impl",
    "uvicorn.protocols.websockets.auto",
    "uvicorn.protocols.websockets.websockets_impl",
    "uvicorn.loops.auto",
    "uvicorn.loops.asyncio",
]

# alembic dynamically imports the migration scripts in versions/.
#
# P.91 Batch 7 second-pass review — "alembic.versions" was listed here but is
# NOT an importable module: `alembic/versions/` is a plain script directory
# that alembic loads BY PATH at runtime, and it is already bundled as DATA
# above (see `alembic_dir`). PyInstaller therefore emitted
# `ERROR: Hidden import 'alembic.versions' not found` on every single build —
# a real error line in the build log that meant nothing, which is how real
# ones get ignored. Removed; the 19 migration scripts still ship as data and
# `collect_submodules("alembic")` below covers the real package.
hiddenimports += [
    "alembic.runtime.migration",
]
hiddenimports += collect_submodules("alembic")

# SQLAlchemy dialect plugins are loaded by string id at runtime — without
# explicit hidden imports PyInstaller drops them from the bundle and the
# DB connect crashes with `No module named 'aiosqlite'`.
hiddenimports += [
    "aiosqlite",
    "sqlalchemy.dialects.sqlite",
    "sqlalchemy.dialects.sqlite.aiosqlite",
    "sqlalchemy.dialects.sqlite.pysqlite",
    "sqlalchemy.dialects.postgresql",
    "sqlalchemy.dialects.postgresql.asyncpg",
    "sqlalchemy.dialects.postgresql.psycopg2",
]

# P.95 — `tzdata` is a TRANSITIVE dependency (via pandas), declared in no
# manifest and no hiddenimports list. `app/engine.py` evaluates
# ZoneInfo("America/New_York") at MODULE IMPORT, and every ET trading-day
# decision (the arm flag, the LIVE daily counters, RTH gating) depends on
# it — so a build that drops it fails loudly at boot rather than subtly,
# but it fails completely. Pin it explicitly, data files included.
hiddenimports += ["tzdata"]
datas += collect_data_files("tzdata")

# Alpaca-py + Anthropic SDK have a few lazy imports.
hiddenimports += collect_submodules("alpaca")
hiddenimports += collect_submodules("anthropic")

# Statsmodels lazy-loads tsa internals; pre-pull to avoid first-call surprise.
hiddenimports += collect_submodules("statsmodels.tsa")

# Our own app package — collect everything so dynamic strategy plugins work.
hiddenimports += collect_submodules("app")

# P.41.M — system-tray icon (app/tray.py imports pystray + PIL inside
# try/except so PyInstaller's static analysis misses them). Explicit
# hidden imports ensure the windowed exe can construct the tray.
hiddenimports += [
    "pystray",
    "pystray._win32",
    "pystray._darwin",
    "pystray._gtk",
    "pystray._appindicator",
    "PIL",
    "PIL.Image",
]

# ─────────────────────── Excludes ───────────────────────
#
# Drop heavy unused libs to keep the bundle reasonable. tkinter is
# pulled by matplotlib's import chain even when we never use plots.

excludes = [
    "tkinter",
    "matplotlib",
    "PyQt5",
    "PyQt6",
    "PySide2",
    "PySide6",
    "IPython",
    "jupyter",
    "notebook",
    "pytest",
    "_pytest",
]

# ─────────────────────── Analysis ───────────────────────

block_cipher = None

a = Analysis(
    [str(SPEC_DIR / "cli.py")],
    pathex=[str(SPEC_DIR)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

# Single-file binary — slower first launch (extracts to TEMP) but a
# single file to ship.
exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.zipfiles,
    a.datas,
    [],
    name=APP_NAME,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,                # UPX often triggers AV false positives
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,            # P.41.M — windowed app; no CMD window flash. Operator quits via system-tray icon (app/tray.py). Logs still written to user_log_dir().
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(APP_ICON),  # P.72 — the TRA candlestick mark (backend/assets/tra.ico)
)
