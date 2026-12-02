#!/usr/bin/env python3
"""Discover the Go modules that CI must check (issue #628).

CI derives its Go module matrix from this script instead of a static
job list. A static list left ``tests/gherkin`` without the shared module
checks, because ``AGENTS.md`` Rule 2 reserves this file for manual human
pull requests.
The walk enumerates ``go.mod`` paths through ``git ls-files``, because
a filesystem walk also finds worktree copies such as
``.worktrees/**/go.mod``. An author must add at least one Go file to a
module, because the shared checks fail on a ``go.mod``-only module.

The script prints one JSON array of repository-relative module
directories, for example ``["drafting-table", "validator"]``, and exits
0. It exits 1 with a diagnostic on stderr when git is missing, when
git fails, or when it discovers no module, because GitHub Actions
rejects an empty matrix.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from collections.abc import Iterable, Sequence
from pathlib import Path, PurePosixPath

REPO_ROOT = Path(__file__).resolve().parent.parent

# ``tests/lint/fixtures`` is test data for
# ``tests/lint/test_violations.sh``, not a module to check: the
# directory declares ``module linttest`` and holds no Go packages.
# The prefix is excluded silently, so this constant is the only way to
# remove a module from CI. An added entry needs review, because it
# removes that module from every shared check.
EXCLUDED_MODULES = ("tests/lint/fixtures",)

# ``--others --exclude-standard`` adds an untracked, non-ignored
# module, so local verification sees a new module before it is
# committed. ``-z`` separates paths with NUL, so git never quotes a
# path that holds a space, quote, backslash, or non-ASCII character.
_LS_FILES_ARGS = (
    "git",
    "ls-files",
    "-z",
    "--cached",
    "--others",
    "--exclude-standard",
    "--",
    "*go.mod",
)


def _is_excluded(directory: str) -> bool:
    """Return True when *directory* is an excluded module or below one."""
    return any(
        directory == excluded or directory.startswith(f"{excluded}/")
        for excluded in EXCLUDED_MODULES
    )


def module_dirs(go_mod_paths: Iterable[str]) -> list[str]:
    """Map repository-relative ``go.mod`` paths to module directories.

    Returns the sorted directories as POSIX strings. A path whose file
    name is not exactly ``go.mod`` yields nothing, so the ``*go.mod``
    pathspec cannot match a file such as ``tools/backup-go.mod``. A
    path with a ``vendor`` component yields nothing; no current tree
    exercises this exclusion, because ``go mod vendor`` copies no
    ``go.mod`` today, so the exclusion is defensive. A path in or
    below ``EXCLUDED_MODULES`` yields nothing.
    """
    dirs: set[str] = set()
    for path in go_mod_paths:
        go_mod = PurePosixPath(path)
        if go_mod.name != "go.mod":
            continue
        if "vendor" in go_mod.parts:
            continue
        directory = str(go_mod.parent)
        if _is_excluded(directory):
            continue
        dirs.add(directory)
    return sorted(dirs)


def discover_modules() -> list[str]:
    """Enumerate ``go.mod`` paths through git and map them to directories.

    Raises ``FileNotFoundError`` when git is missing and
    ``subprocess.CalledProcessError`` when git fails, so ``main`` can
    fail closed with one diagnostic per cause.
    """
    result = subprocess.run(
        _LS_FILES_ARGS,
        cwd=REPO_ROOT,
        capture_output=True,
        check=True,
    )
    return module_dirs(os.fsdecode(path) for path in result.stdout.split(b"\0") if path)


def _invalid_directory(modules: Iterable[str]) -> str | None:
    """Return the first module directory that holds a newline or carriage return."""
    return next(
        (module for module in modules if "\n" in module or "\r" in module), None
    )


def main(argv: Sequence[str] | None = None) -> int:
    """Print the discovered modules as one JSON array."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args(argv)
    try:
        modules = discover_modules()
    except FileNotFoundError:
        print(
            "ERROR: git not found on PATH; cannot enumerate go.mod files",
            file=sys.stderr,
        )
        return 1
    except subprocess.CalledProcessError as error:
        print(
            f"ERROR: git ls-files failed with exit status {error.returncode}",
            file=sys.stderr,
        )
        detail = os.fsdecode(error.stderr or b"").strip()
        if detail:
            print(detail, file=sys.stderr)
        return 1
    if not modules:
        print(
            "ERROR: no Go modules discovered; GitHub Actions rejects an empty matrix",
            file=sys.stderr,
        )
        return 1
    invalid = _invalid_directory(modules)
    if invalid is not None:
        print(
            f"ERROR: module directory {invalid!r} contains a newline or carriage "
            "return; a module directory must not contain a newline or carriage "
            "return",
            file=sys.stderr,
        )
        return 1
    print(json.dumps(modules))
    return 0


if __name__ == "__main__":
    sys.exit(main())
