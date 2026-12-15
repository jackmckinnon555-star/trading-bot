# Trading Bot — Build & Operations Makefile
.PHONY: help install dev test test-py test-py-fast test-frontend lint format 
        typecheck build clean share share-preflight clean-dist build-installer

help:
	@echo "Trading Bot — Available targets"
	@echo ""
	@echo "  install       Install all dependencies (Python + Node)"
	@echo "  dev           Run backend (8000) + frontend (5173) dev servers"
	@echo "  test          Run all tests"
	@echo "  test-py       Run Python tests only"
	@echo "  test-frontend Run frontend tests only"
	@echo "  lint          Lint Python (ruff F,E9) + frontend (tsc, eslint)"
	@echo "  format        Auto-format all code"
	@echo "  typecheck     Run mypy + tsc"
	@echo "  build         Production build (frontend)"
	@echo "  clean         Remove build artifacts"

install:
	cd backend && uv sync --all-extras
	cd frontend && pnpm install --frozen-lockfile
	@command -v pre-commit >/dev/null 2>&1 && pre-commit install || echo "pre-commit not installed; skipping hook"

dev:
	@echo "Starting backend (8000) + frontend (5173)..."
	@(cd backend && uv run uvicorn app.main:create_app --factory --reload --port 8000 --log-level info) & \
	(cd frontend && pnpm dev --host 0.0.0.0) ; wait

test: test-py test-frontend

test-py:
	cd backend && uv run pytest -v -m "not slow and not live"

test-py-fast:
	cd backend && uv run pytest -v -m "not slow"

test-frontend:
	cd frontend && pnpm test

lint:
	cd backend && uv run ruff check app scripts tests --select F,E9
	cd frontend && pnpm typecheck && pnpm lint

format:
	cd backend && uv run ruff format . && uv run ruff check --fix .
	cd frontend && pnpm format && pnpm lint:fix

typecheck:
	cd backend && uv run mypy app
	cd frontend && pnpm typecheck

build:
	cd frontend && pnpm build

# P.22.5 — single-file desktop bundle. Vite is configured to write
# directly into backend/app/web_static so PyInstaller picks it up.
build-installer:
	cd frontend && pnpm install --frozen-lockfile && pnpm build
	cd backend && uv sync --all-extras
	cd backend && uv run pyinstaller tra_trading.spec --clean --noconfirm
	@echo ""
	@echo "Built: backend/dist/TraTrading$$( [ -e backend/dist/TraTrading.exe ] && echo .exe )"
	@ls -lh backend/dist/

# P.37 — single canonical installer convention. Wipes dist/ first so
# we never accumulate versioned duplicates. Output is exactly one
# TraTrading-Setup.exe (the Inno installer) + its SHA256SUMS, plus
# the optional TraTrading.exe standalone for advanced operators.
# P.41.E F17 — verify ISCC exists BEFORE running clean-dist so a missing
# Inno Setup install doesn't leave dist/ in an inconsistent intermediate
# state. `share-preflight` is a phony dependency that fails fast.
share-preflight:
	@if [ ! -e "$$LOCALAPPDATA/Programs/Inno Setup 6/ISCC.exe" ] && \
	    [ ! -e "/c/Program Files (x86)/Inno Setup 6/ISCC.exe" ]; then \
	  echo "ERROR: ISCC.exe (Inno Setup 6) not found at expected paths."; \
	  echo "  Install Inno Setup 6 from https://jrsoftware.org/isinfo.php"; \
	  echo "  then re-run \`make share\`."; \
	  echo "Aborting BEFORE clean-dist so dist/ is preserved."; \
	  exit 1; \
	fi

share: share-preflight clean-dist build-installer
	@mkdir -p dist
	@cp backend/dist/TraTrading.exe dist/TraTrading.exe 2>/dev/null || true
	@if [ -e "$$LOCALAPPDATA/Programs/Inno Setup 6/ISCC.exe" ]; then \
	  "$$LOCALAPPDATA/Programs/Inno Setup 6/ISCC.exe" installer/tra_trading.iss; \
	elif [ -e "/c/Program Files (x86)/Inno Setup 6/ISCC.exe" ]; then \
	  "/c/Program Files (x86)/Inno Setup 6/ISCC.exe" installer/tra_trading.iss; \
	else \
	  echo "ERROR: ISCC.exe disappeared between preflight and run."; \
	  exit 1; \
	fi
	@if [ ! -e dist/TraTrading-Setup.exe ]; then \
	  echo "ERROR: ISCC ran but dist/TraTrading-Setup.exe was not produced."; \
	  exit 1; \
	fi
	@cd dist && \
	  if [ -e TraTrading-Setup.exe ]; then \
	    (sha256sum TraTrading-Setup.exe 2>/dev/null \
	      || certutil -hashfile TraTrading-Setup.exe SHA256 \
	          | grep -v 'CertUtil\|hash of') \
	      > TraTrading-Setup.SHA256SUMS; \
	    echo "Built: dist/TraTrading-Setup.exe"; \
	  fi; \
	  if [ -e TraTrading.exe ]; then \
	    (sha256sum TraTrading.exe 2>/dev/null \
	      || certutil -hashfile TraTrading.exe SHA256 \
	          | grep -v 'CertUtil\|hash of') \
	      > TraTrading.SHA256SUMS; \
	  fi; \
	  ls -lh

# P.37 — wipes dist/ of every non-canonical artifact so repeat builds
# don't accumulate `TraTrading-Setup-pXX-YYYYMMDD.exe` files. Run
# explicitly via `make clean-dist` (interactive) or implicitly via
# `make share` (no-prompt, --force).
clean-dist:
	@python scripts/clean_dist.py --force

clean:
	rm -rf backend/.pytest_cache backend/.mypy_cache backend/.ruff_cache backend/htmlcov backend/coverage.xml
	rm -rf frontend/dist frontend/node_modules/.vite
	find . -type d -name __pycache__ -exec rm -rf {} + 2>/dev/null || true
