#!/usr/bin/env python3
"""Run the Go AST null-device checker on the given Go files.

Used as the ``check-portable-null-device`` CI-only pre-commit hook
(ADR-0005). The checker itself lives in ``scripts/nulldevice``
and uses only the Go standard library (``go/parser``, ``go/ast``), so it
runs offline. This wrapper passes absolute file paths, because the Go tool
runs from its own module directory, and keeps repository-relative paths
out of ``go run`` argument parsing.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
TOOL_DIR = REPO_ROOT / "scripts" / "nulldevice"


def check(files: list[str]) -> int:
    """Run the Go checker on the ``.go`` entries of *files*.

    Non-Go arguments are ignored. ``_test.go`` files are Go files, so this
    check passes them to the Go checker like any other ``.go`` file. Paths are
    made absolute because the Go tool runs from its own module directory.
    Returns the checker's exit code, or 1 when ``go`` is not on ``PATH``.
    """
    go_files = [str(Path(f).resolve()) for f in files if f.endswith(".go")]
    if not go_files:
        return 0
    env = {**os.environ, "GOWORK": "off"}
    try:
        result = subprocess.run(
            ["go", "run", "-C", str(TOOL_DIR), ".", *go_files],
            env=env,
            check=False,
        )
    except FileNotFoundError:
        print("ERROR: go not found on PATH", file=sys.stderr)
        return 1
    return result.returncode


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "files",
        nargs="*",
        help="Go source files (paths relative to the repository root)",
    )
    args = parser.parse_args(argv)
    return check(args.files)


if __name__ == "__main__":
    sys.exit(main())
