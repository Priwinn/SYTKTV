"""Architecture guardrails: source file size caps and layer import rules.

Usage:
    python scripts/check_architecture.py
    python scripts/check_architecture.py --soft-500

Hard cap: every hand-written source file must be <= 1000 physical lines.
Preferred cap: <= 500 lines (reported as warnings; --soft-500 makes it fatal).
"""

from __future__ import annotations

import argparse
import ast
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
HARD_CAP = 1000
SOFT_CAP = 500
EXCLUDE_DIRS = {
    ".git", "venv", "node_modules", "__pycache__", "data", "tools",
    ".mypy_cache", ".ruff_cache", ".pytest_cache",
}
SOURCE_SUFFIXES = {".py", ".js"}
# Vendored model code is kept intact; it already satisfies the 1,000-line hard
# cap and is exempt from the preferred <500 advisory.
VENDORED_PREFIXES = ("src/backend/services/roformer/",)
# Generated data tables are one long line and are not hand-maintained logic.
GENERATED_FILES = {"extension/romanization_data.js"}


def iter_source_files() -> list[Path]:
    out: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(ROOT):
        dirnames[:] = [d for d in dirnames if d not in EXCLUDE_DIRS]
        for name in filenames:
            path = Path(dirpath) / name
            if path.suffix.lower() not in SOURCE_SUFFIXES:
                continue
            rel = path.relative_to(ROOT).as_posix()
            if rel in GENERATED_FILES:
                continue
            out.append(path)
    return sorted(out)


def count_lines(path: Path) -> int:
    try:
        return len(path.read_text(encoding="utf-8", errors="ignore").splitlines())
    except OSError:
        return 0


def check_file_sizes(soft_fatal: bool = False) -> tuple[list[str], list[str]]:
    failures: list[str] = []
    warnings: list[str] = []
    for path in iter_source_files():
        lines = count_lines(path)
        rel = path.relative_to(ROOT).as_posix()
        if lines > HARD_CAP:
            failures.append(f"{rel}: {lines} lines exceeds hard cap {HARD_CAP}")
        elif lines >= SOFT_CAP and not rel.startswith(VENDORED_PREFIXES):
            msg = f"{rel}: {lines} lines exceeds preferred {SOFT_CAP}"
            if soft_fatal:
                failures.append(msg)
            else:
                warnings.append(msg)
    return failures, warnings


def _imports_in_python(path: Path) -> set[str]:
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except Exception:
        return set()
    out: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                out.add(alias.name)
        elif isinstance(node, ast.ImportFrom) and node.module:
            out.add(node.module)
    return out


def check_layer_boundaries() -> list[str]:
    failures: list[str] = []
    for path in iter_source_files():
        if path.suffix != ".py":
            continue
        rel = path.relative_to(ROOT).as_posix()
        pkg_rel = rel[4:] if rel.startswith("src/") else rel
        imports = _imports_in_python(path)
        if pkg_rel.startswith("backend/domain/") or pkg_rel.startswith("backend/interfaces/"):
            forbidden = {
                m for m in imports
                if m.startswith("backend.services")
                or m.startswith("backend.core")
                or m.startswith("backend.playback")
                or m.startswith("ui")
                or m.startswith("PySide6")
            }
            if forbidden:
                failures.append(
                    f"{rel}: layer must not import {sorted(forbidden)}"
                )
        if pkg_rel.startswith("ui/"):
            forbidden = {
                m for m in imports
                if m.startswith("backend.core")
                or m.startswith("backend.playback")
            }
            # Allow compatibility facades only; internal core/playback modules
            # must not leak into UI.
            if forbidden:
                failures.append(
                    f"{rel}: UI must use player interfaces/facades, not {sorted(forbidden)}"
                )
    return failures


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--soft-500", action="store_true")
    args = parser.parse_args(argv)
    size_failures, warnings = check_file_sizes(soft_fatal=args.soft_500)
    layer_failures = check_layer_boundaries()
    for w in warnings:
        print(f"[warn] {w}")
    failures = size_failures + layer_failures
    for f in failures:
        print(f"[fail] {f}")
    files = iter_source_files()
    over_soft = [
        p for p in files
        if count_lines(p) >= SOFT_CAP
        and not p.relative_to(ROOT).as_posix().startswith(VENDORED_PREFIXES)
    ]
    over_hard = [p for p in files if count_lines(p) > HARD_CAP]
    print(
        f"checked {len(files)} source files; "
        f"over {SOFT_CAP}: {len(over_soft)}; over {HARD_CAP}: {len(over_hard)}"
    )
    if failures:
        print(f"architecture check FAILED ({len(failures)} issue(s))")
        return 1
    print("architecture check PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
