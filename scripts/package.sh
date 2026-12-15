#!/usr/bin/env bash
# TRA Trading — desktop bundle build script (macOS + Linux).
#
# Usage:  bash scripts/package.sh
#
# Mirrors scripts/package.ps1. Requires `pnpm` and `uv` on PATH.

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BACKEND="$REPO_ROOT/backend"
FRONTEND="$REPO_ROOT/frontend"
WEB_STATIC="$BACKEND/app/web_static"
DIST_ROOT="$REPO_ROOT/dist"
VERSION="$(date +%Y%m%d-%H%M)"
case "$(uname -s)" in
  Darwin) OS_TAG="macos" ;;
  Linux)  OS_TAG="linux" ;;
  *)      OS_TAG="unknown" ;;
esac
ARCH_TAG="$(uname -m)"
STAGE_DIR="$DIST_ROOT/TraTrading-$VERSION-$OS_TAG-$ARCH_TAG"

echo
echo "==> TRA Trading desktop bundle"
echo "    Repo root  : $REPO_ROOT"
echo "    Version    : $VERSION"
echo "    Stage dir  : $STAGE_DIR"
echo

# 1. Frontend
echo "[1/4] Building frontend (Vite) → $WEB_STATIC"
(cd "$FRONTEND" && pnpm install --silent && pnpm build)
test -d "$WEB_STATIC" || { echo "frontend build failed"; exit 1; }

# 2. PyInstaller
echo "[2/4] Bundling Python backend (PyInstaller)"
(
  cd "$BACKEND"
  uv sync --extra dev --extra ml
  rm -rf build dist
  uv run pyinstaller tra_trading.spec --clean --noconfirm
)

EXE_NAME="TraTrading"
[[ "$OS_TAG" == "macos" ]] && EXE_NAME="TraTrading.app/Contents/MacOS/TraTrading"
EXE_SRC="$BACKEND/dist/$EXE_NAME"
test -f "$EXE_SRC" || { echo "PyInstaller did not produce $EXE_SRC"; exit 1; }

# 3. Stage
echo "[3/4] Staging artifacts in $STAGE_DIR"
rm -rf "$STAGE_DIR"
mkdir -p "$STAGE_DIR"
cp "$EXE_SRC" "$STAGE_DIR/"
[[ -f "$REPO_ROOT/DISTRIBUTION.md" ]] && cp "$REPO_ROOT/DISTRIBUTION.md" "$STAGE_DIR/README.md"

# 4. Zip
echo "[4/4] Zipping bundle"
ZIP_PATH="$STAGE_DIR.zip"
rm -f "$ZIP_PATH"
(cd "$DIST_ROOT" && zip -r "$(basename "$ZIP_PATH")" "$(basename "$STAGE_DIR")" >/dev/null)

EXE_BYTES=$(stat -c%s "$STAGE_DIR/$(basename "$EXE_NAME")" 2>/dev/null || stat -f%z "$STAGE_DIR/$(basename "$EXE_NAME")")
ZIP_BYTES=$(stat -c%s "$ZIP_PATH" 2>/dev/null || stat -f%z "$ZIP_PATH")

echo
echo "==> DONE"
printf "    EXE  %.1f MB  %s\n" "$(echo "$EXE_BYTES / 1048576" | bc -l)" "$EXE_SRC"
printf "    ZIP  %.1f MB  %s\n" "$(echo "$ZIP_BYTES / 1048576" | bc -l)" "$ZIP_PATH"
echo
echo "    Test it:  $STAGE_DIR/$(basename "$EXE_NAME")"
echo "    Share it: send the .zip — recipients unzip + double-click."
echo
