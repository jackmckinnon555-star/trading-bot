#!/usr/bin/env python
"""Single-installer convention enforcer (P.37).

Per pivot plan §P.37 — operator's complaint that the dist/ dir was
accumulating versioned installer files when it should hold exactly one
canonical TraTrading-Setup.exe at any moment. This script keeps only
the allow-listed file names and deletes every other artifact.

Run:
    python scripts/clean_dist.py             # interactive: list files,
                                              # ask for confirmation
    python scripts/clean_dist.py --force     # CI mode, no prompt
    python scripts/clean_dist.py --check-only  # exit 1 if dist needs cleanup,
                                                # 0 if already clean (no deletes)

The convention:
    dist/
      ├── TraTrading-Setup.exe          (canonical installer)
      ├── TraTrading-Setup.SHA256SUMS   (hash of the installer)
      ├── TraTrading.exe                (optional standalone binary)
      ├── TraTrading.SHA256SUMS         (hash of the standalone)
      ├── README.md                     (optional README)
      └── .gitignore                    (deliberately committed)
Anything else gets removed.
"""
from __future__ import annotations
import argparse
import shutil
import sys
from pathlib import Path


# Files we ALWAYS keep. Anything else in dist/ is treated as
# accumulated-build clutter and gets removed.
KEEP_PATTERNS = frozenset(
    {
        "TraTrading-Setup.exe",
        "TraTrading-Setup.SHA256SUMS",
        "TraTrading.exe",
        "TraTrading.SHA256SUMS",
        "README.md",
        ".gitignore",
        ".gitkeep",
    }
)


def find_clutter(dist: Path) -> list[Path]:
    if not dist.exists():
        return []
    out: list[Path] = []
    for p in sorted(dist.iterdir()):
        if p.name in KEEP_PATTERNS:
            continue
        out.append(p)
    return out


def fmt_size(n: int) -> str:
    if n < 1024:
        return f"{n} B"
    if n < 1024**2:
        return f"{n / 1024:.1f} KB"
    if n < 1024**3:
        return f"{n / 1024**2:.1f} MB"
    return f"{n / 1024**3:.2f} GB"


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Enforce single-installer convention in dist/.",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="skip the y/N confirmation prompt; for CI use",
    )
    parser.add_argument(
        "--check-only",
        action="store_true",
        help=(
            "exit 1 if dist/ has clutter, 0 if already clean. No deletes."
        ),
    )
    args = parser.parse_args()

    dist = Path(__file__).resolve().parent.parent / "dist"
    if not dist.exists():
        print(f"dist not found: {dist}")
        return 0

    clutter = find_clutter(dist)
    if not clutter:
        print(f"dist/ is clean ({dist}).")
        return 0

    total_bytes = 0
    print(f"dist/ contains {len(clutter)} non-canonical item(s) at {dist}:")
    for p in clutter:
        if p.is_file():
            sz = p.stat().st_size
            total_bytes += sz
            print(f"  [F]  {p.name:60} {fmt_size(sz):>10}")
        else:
            print(f"  [D]  {p.name:60} (dir)")
    print(f"  Total: {fmt_size(total_bytes)} across {len(clutter)} items.")

    if args.check_only:
        print("--check-only: exiting 1 (dist/ needs cleanup).")
        return 1

    if not args.force:
        ans = input("Delete? [y/N]: ").strip().lower()
        if ans != "y":
            print("Aborted.")
            return 1

    removed = 0
    failed = 0
    for p in clutter:
        try:
            if p.is_dir():
                shutil.rmtree(p)
            else:
                p.unlink()
            removed += 1
        except Exception as e:
            print(f"  failed: {p.name}: {e}")
            failed += 1
    print(f"Removed {removed}/{len(clutter)} item(s); {failed} failure(s).")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
