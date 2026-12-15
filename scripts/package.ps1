# TRA Trading - desktop bundle build script (Windows).
#
# Usage:  powershell -ExecutionPolicy Bypass -File scripts\package.ps1
#
# Steps:
#   1. Build the React frontend into backend\app\web_static
#   2. Run PyInstaller against backend\tra_trading.spec
#   3. Stage the .exe + README into a versioned folder under dist\
#   4. Zip the staging folder for distribution
#
# Requires: pnpm, uv on PATH.

$ErrorActionPreference = "Stop"

$RepoRoot   = (Resolve-Path "$PSScriptRoot\..").Path
$Backend    = Join-Path $RepoRoot "backend"
$Frontend   = Join-Path $RepoRoot "frontend"
$WebStatic  = Join-Path $Backend "app\web_static"
$DistRoot   = Join-Path $RepoRoot "dist"
$Version    = (Get-Date -Format "yyyyMMdd-HHmm")
$StageDir   = Join-Path $DistRoot "TraTrading-$Version-windows-x64"

Write-Host ""
Write-Host "==> TRA Trading desktop bundle"
Write-Host "    Repo root  : $RepoRoot"
Write-Host "    Version    : $Version"
Write-Host "    Stage dir  : $StageDir"
Write-Host ""

# 1. Frontend build
Write-Host "[1/4] Building frontend (Vite) -> $WebStatic"
Push-Location $Frontend
try {
    pnpm install --silent
    if ($LASTEXITCODE -ne 0) { throw "pnpm install failed (exit $LASTEXITCODE)" }
    pnpm build
    # P.103 round 23 — Windows PowerShell does not throw on a native
    # command's non-zero exit, and web_static already holds the previous
    # bundle, so without this check a failed build packaged a stale UI.
    if ($LASTEXITCODE -ne 0) { throw "Frontend build failed (exit $LASTEXITCODE); not packaging a stale web_static" }
} finally {
    Pop-Location
}
if (-not (Test-Path $WebStatic)) {
    throw "Frontend build did not produce $WebStatic"
}

# 2. PyInstaller
Write-Host "[2/4] Bundling Python backend (PyInstaller)"
Push-Location $Backend
try {
    uv sync --extra dev --extra ml
    if (Test-Path (Join-Path $Backend "build")) { Remove-Item -Recurse -Force (Join-Path $Backend "build") }
    if (Test-Path (Join-Path $Backend "dist"))  { Remove-Item -Recurse -Force (Join-Path $Backend "dist") }
    uv run pyinstaller tra_trading.spec --clean --noconfirm
} finally {
    Pop-Location
}

$ExeSrc = Join-Path $Backend "dist\TraTrading.exe"
if (-not (Test-Path $ExeSrc)) {
    throw "PyInstaller did not produce $ExeSrc"
}

# 3. Stage
Write-Host "[3/4] Staging artifacts in $StageDir"
if (Test-Path $StageDir) { Remove-Item -Recurse -Force $StageDir }
New-Item -ItemType Directory -Force -Path $StageDir | Out-Null

Copy-Item $ExeSrc -Destination (Join-Path $StageDir "TraTrading.exe")
# P.41.E F8 — bundle SHARE.md (recipient quick-start) as README.md, not
# DISTRIBUTION.md (which is internal deploy notes). Per P.37 SHARE.md is
# the canonical recipient-facing onboarding doc.
Copy-Item (Join-Path $RepoRoot "SHARE.md") -Destination (Join-Path $StageDir "README.md") -ErrorAction SilentlyContinue

# 4. Zip
Write-Host "[4/4] Zipping bundle"
$ZipPath = "$StageDir.zip"
if (Test-Path $ZipPath) { Remove-Item -Force $ZipPath }
Compress-Archive -Path $StageDir -DestinationPath $ZipPath

$ExeBytes = (Get-Item (Join-Path $StageDir "TraTrading.exe")).Length
$ZipBytes = (Get-Item $ZipPath).Length

Write-Host ""
Write-Host "==> DONE"
Write-Host "    EXE  $([math]::Round($ExeBytes / 1MB, 1)) MB  $ExeSrc"
Write-Host "    ZIP  $([math]::Round($ZipBytes / 1MB, 1)) MB  $ZipPath"
Write-Host ""
Write-Host "    Test it:  $($StageDir)\TraTrading.exe"
Write-Host "    Share it: send the .zip - recipients unzip + double-click."
Write-Host ""
