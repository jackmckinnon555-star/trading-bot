"""P.95 P1f — every script OPERATIONS.md tells the operator to run must exist.

OPERATIONS.md is the document an operator opens during an incident. A step
that names a script which was never written (or was deleted) is worse than
no step at all: it burns time in the exact minutes that matter and it makes
the rest of the procedure look trustworthy by association.

The pre-real-money audit found three such ghosts referenced eight times
between the pre-live checklist and the emergency procedures:

  * ``scripts/check_no_keys.py``      (checklist items 11 + 17)
  * ``scripts/audit_alpaca_state.py`` (checklist item 28, monthly review,
                                       engine-crash + kill-flag procedures)
  * ``scripts/refit_garch_all.py``    (monthly review)

This test pins the CLASS of defect rather than those three names, so any
future edit that cites a non-existent script fails here instead of failing
on the operator's console during a real incident.

Resolution is deliberately generous — a mention resolves if the file exists
at the repo root OR under ``backend/`` (the doc writes ``scripts/foo.py``
for both ``<repo>/scripts/foo.py`` and ``<repo>/backend/scripts/foo.py``,
and ``python -m scripts.foo`` is run with ``backend/`` on the path). A
failure therefore means the file genuinely is not in the repo at all.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
OPERATIONS = REPO_ROOT / "OPERATIONS.md"

# `scripts/<name>.py` — the path form used in checklist + emergency steps.
_PATH_RE = re.compile(r"scripts/([A-Za-z0-9_]+\.py)")
# `python -m scripts.<name>` — the module form used in the launch protocol.
_MODULE_RE = re.compile(r"\bscripts\.([A-Za-z0-9_]+)\b")

# Directories a `scripts/...` mention may legitimately resolve under.
_SEARCH_ROOTS = (REPO_ROOT, REPO_ROOT / "backend")


@pytest.fixture(scope="module")
def text() -> str:
    assert OPERATIONS.is_file(), f"OPERATIONS.md not found at {OPERATIONS}"
    return OPERATIONS.read_text(encoding="utf-8")


def _mentions(doc: str) -> list[str]:
    """Every distinct script filename OPERATIONS.md tells the operator to
    run, in either the path or the `python -m` module form."""
    names = set(_PATH_RE.findall(doc))
    names |= {f"{m}.py" for m in _MODULE_RE.findall(doc)}
    return sorted(names)


def _candidates(filename: str) -> list[Path]:
    return [root / "scripts" / filename for root in _SEARCH_ROOTS]


def _resolve(filename: str) -> Path | None:
    for c in _candidates(filename):
        if c.is_file():
            return c
    return None


def test_the_extractor_actually_finds_the_references(text: str) -> None:
    """Guard the guard — a regex that silently matches nothing would make
    every assertion below vacuously green."""
    found = _mentions(text)
    assert len(found) >= 3, (
        "extracted suspiciously few script references from OPERATIONS.md "
        f"({found!r}) — the regex, not the doc, is probably wrong"
    )


def test_every_script_referenced_by_operations_md_exists(text: str) -> None:
    missing: list[str] = []
    for name in _mentions(text):
        if _resolve(name) is None:
            looked = ", ".join(str(p.relative_to(REPO_ROOT)) for p in _candidates(name))
            missing.append(f"scripts/{name} (looked in: {looked})")
    assert not missing, (
        "OPERATIONS.md tells the operator to run scripts that do not exist "
        "anywhere in the repo:\n  - " + "\n  - ".join(missing)
    )
