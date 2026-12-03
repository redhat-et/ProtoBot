#!/usr/bin/env python3
"""Run the shared checks for one Go module.

The ``go-module`` task in ``ci/Makefile`` runs this module. The module
path comes from ``PROTOBOT_GO_MODULE`` and must name a directory inside
the repository with a ``go.mod`` file. Every Go command runs with
``GOWORK=off`` from the module directory, so a workspace sibling cannot
change the result.

The steps run in this order:

1. download module dependencies;
2. check formatting of first-party Go files, excluding ``vendor/``;
3. run golangci-lint;
4. run go vet;
5. run the tests;
6. when the module has a ``vendor/`` directory, regenerate it and check
   that the tracked and untracked content is unchanged.

The module uses only the Python standard library.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

STEP_DOWNLOAD = "Download module dependencies"
STEP_FORMAT = "Check formatting"
STEP_LINT = "Run golangci-lint"
STEP_VET = "Run vet"
STEP_TEST = "Run tests"
STEP_VENDOR = "Verify vendor directory consistency"

Run = Callable[..., subprocess.CompletedProcess]


class ModuleError(Exception):
    """The module path is invalid."""


def validate_module_path(repo_root: Path, module: str) -> Path:
    """Return the resolved module directory, or raise ``ModuleError``."""
    if not module or not module.strip():
        raise ModuleError("module path is required")
    if "\n" in module or "\r" in module:
        raise ModuleError("module path must not contain a newline or carriage return")
    candidate = Path(module)
    if candidate.is_absolute():
        raise ModuleError("module path must be relative")
    if any(part == ".." for part in candidate.parts):
        raise ModuleError("module path must not contain a '..' component")
    root = repo_root.resolve()
    resolved = (root / candidate).resolve()
    try:
        resolved.relative_to(root)
    except ValueError as error:
        raise ModuleError("module path resolves outside the repository") from error
    if not (resolved / "go.mod").is_file():
        raise ModuleError(f"module path {module!r} has no go.mod")
    return resolved


def first_party_go_files(module_dir: Path) -> list[Path]:
    """Return the module's Go files, excluding ``vendor/``."""
    return sorted(
        path
        for path in module_dir.rglob("*.go")
        if "vendor" not in path.relative_to(module_dir).parts
    )


def _header(stdout, label: str) -> None:
    print(f"==> {label}", file=stdout)


def _run_step(
    label: str,
    command: Sequence[str],
    module_dir: Path,
    environment: Mapping[str, str],
    run: Run,
    stdout,
    stderr,
) -> int:
    """Print a header, stream one command, and return its status."""
    _header(stdout, label)
    try:
        result = run(
            list(command),
            cwd=str(module_dir),
            env=dict(environment),
            check=False,
        )
    except FileNotFoundError:
        print(f"ERROR: cannot run {command[0]}: not found", file=stderr)
        return 1
    return result.returncode


def _check_formatting(
    module_dir: Path,
    environment: Mapping[str, str],
    run: Run,
    stdout,
    stderr,
) -> int:
    """Check first-party Go formatting and print the files that need it."""
    _header(stdout, STEP_FORMAT)
    files = first_party_go_files(module_dir)
    if not files:
        print("No first-party Go files.", file=stdout)
        return 0
    relative = [str(path.relative_to(module_dir)) for path in files]
    try:
        result = run(
            ["gofmt", "-l", "--", *relative],
            cwd=str(module_dir),
            env=dict(environment),
            check=False,
            capture_output=True,
            text=True,
        )
    except FileNotFoundError:
        print("ERROR: cannot run gofmt: not found", file=stderr)
        return 1
    if result.returncode != 0:
        if result.stderr:
            print(result.stderr, file=stderr, end="")
        return 1
    needed = result.stdout.strip()
    if needed:
        print("These files need gofmt:", file=stdout)
        print(needed, file=stdout)
        return 1
    return 0


def _check_vendor(
    module_dir: Path,
    environment: Mapping[str, str],
    run: Run,
    stdout,
    stderr,
) -> int:
    """Regenerate and verify a module's ``vendor/`` directory."""
    vendor = module_dir / "vendor"
    if not vendor.is_dir():
        return 0
    _header(stdout, STEP_VENDOR)
    for command in (
        ["go", "mod", "vendor"],
        ["git", "diff", "--exit-code", "--", "vendor/"],
    ):
        try:
            result = run(
                command,
                cwd=str(module_dir),
                env=dict(environment),
                check=False,
            )
        except FileNotFoundError:
            print(f"ERROR: cannot run {command[0]}: not found", file=stderr)
            return 1
        if result.returncode != 0:
            return 1

    try:
        result = run(
            ["git", "status", "--porcelain", "--", "vendor/"],
            cwd=str(module_dir),
            env=dict(environment),
            check=False,
            capture_output=True,
            text=True,
        )
    except FileNotFoundError:
        print("ERROR: cannot run git: not found", file=stderr)
        return 1
    if result.returncode != 0:
        if result.stderr:
            print(result.stderr, file=stderr, end="")
        return 1
    untracked = result.stdout.strip()
    if untracked:
        print("Untracked files detected in vendor/:", file=stdout)
        print(untracked, file=stdout)
        return 1
    return 0


def run_checks(
    repo_root: Path,
    module: str,
    *,
    run: Run = subprocess.run,
    which: Callable[[str], str | None] = shutil.which,
    stdout=None,
    stderr=None,
    environ: Mapping[str, str] | None = None,
) -> int:
    """Run the shared module checks and return 0 or 1."""
    module_dir = validate_module_path(repo_root, module)
    out = sys.stdout if stdout is None else stdout
    err = sys.stderr if stderr is None else stderr
    environment = dict(os.environ if environ is None else environ)
    environment["GOWORK"] = "off"

    if (
        _run_step(
            STEP_DOWNLOAD,
            ["go", "mod", "download"],
            module_dir,
            environment,
            run,
            out,
            err,
        )
        != 0
    ):
        return 1
    if _check_formatting(module_dir, environment, run, out, err) != 0:
        return 1

    lint = which("golangci-lint")
    if lint is None:
        print("ERROR: golangci-lint not found on PATH", file=err)
        return 1
    if (
        _run_step(
            STEP_LINT,
            [lint, "run", "--timeout=5m"],
            module_dir,
            environment,
            run,
            out,
            err,
        )
        != 0
    ):
        return 1
    if (
        _run_step(
            STEP_VET,
            ["go", "vet", "./..."],
            module_dir,
            environment,
            run,
            out,
            err,
        )
        != 0
    ):
        return 1
    if (
        _run_step(
            STEP_TEST,
            ["go", "test", "-v", "./..."],
            module_dir,
            environment,
            run,
            out,
            err,
        )
        != 0
    ):
        return 1
    if _check_vendor(module_dir, environment, run, out, err) != 0:
        return 1
    return 0
