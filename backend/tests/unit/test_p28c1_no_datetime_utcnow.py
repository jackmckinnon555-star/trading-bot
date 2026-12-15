"""P.28.C1 — AST walk verifying no `datetime.utcnow()` calls remain.

`datetime.utcnow()` is deprecated in Python 3.12+ and may be removed
in Python 3.13. Replacement: `datetime.now(timezone.utc)`. This test
walks every .py file under `backend/app/` and fails if any call
to `datetime.utcnow(...)` is found.

A grep-equivalent check at test time prevents regression.
"""
from __future__ import annotations
import ast
from pathlib import Path



_APP_ROOT = Path(__file__).resolve().parents[2] / "app"


def _find_utcnow_calls(tree: ast.AST) -> list[tuple[int, int]]:
    """Return (line, col) for every `datetime.utcnow(...)` call."""
    hits: list[tuple[int, int]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        # Match `datetime.utcnow(...)` — Attribute over Name.
        if (
            isinstance(func, ast.Attribute)
            and func.attr == "utcnow"
            and isinstance(func.value, ast.Name)
            and func.value.id == "datetime"
        ):
            hits.append((node.lineno, node.col_offset))
    return hits


def test_no_datetime_utcnow_in_app() -> None:
    offenders: list[str] = []
    for py_file in _APP_ROOT.rglob("*.py"):
        # Skip __pycache__ and any generated files
        if "__pycache__" in py_file.parts:
            continue
        try:
            source = py_file.read_text(encoding="utf-8")
        except Exception:
            continue
        try:
            tree = ast.parse(source, filename=str(py_file))
        except SyntaxError:
            continue
        for line, col in _find_utcnow_calls(tree):
            offenders.append(f"{py_file.relative_to(_APP_ROOT.parent)}:{line}:{col}")

    assert not offenders, (
        "Found `datetime.utcnow()` calls — replace with "
        "`datetime.now(timezone.utc)`:\n  "
        + "\n  ".join(offenders)
    )
