#!/usr/bin/env python3
"""Fail if a ``scripts/*.py`` function exceeds a cyclomatic complexity ceiling.

Used as the ``python-complexity`` local pre-commit hook (offline, per
ADR-0005, ``docs/decisions/0005-commit-hook-framework.md``). ``.golangci.yml``
enforces ``gocyclo``'s cyclomatic complexity ceiling of 10 for every Go
module, grandfathering pre-existing functions with named per-function
exclusions (see ``validator/.golangci.yml``), but no equivalent gate existed
for the Python scripts in ``scripts/``. PR #987 grew
``scripts/coordinator_mutations.py``'s ``check_preconditions`` from 54 to 91
decision points without any automated check flagging the growth (issue
#1023).

Complexity is computed per function (``def``/``async def``, including
methods and nested functions) with the standard McCabe formula: start at 1
and add 1 for each ``if``/``elif`` branch, ``for``/``async for`` loop,
``while`` loop, ``except`` handler, ``assert`` statement, ternary
expression (``IfExp``), comprehension ``if`` clause, and ``match`` ``case``
clause with a non-wildcard pattern; add ``len(values) - 1`` for each
``and``/``or`` chain (``BoolOp``). A nested function's or lambda's body is
not counted toward its enclosing function -- it is measured on its own.
This mirrors ``gocyclo``'s branch-counting approach closely enough for the
ceiling in this repository (AGENTS.md Rule 2) but is not a drop-in
replacement for a dedicated tool such as ``mccabe`` or ``radon``.

Grandfathering uses a local JSON baseline
(``.python-complexity-baseline.json``, repository root) mapping a
POSIX-style relative file path to a mapping of qualified function name
(dotted, e.g. ``Class.method`` or ``outer.inner`` for a nested function) to
its ceiling value, measured at the time the entry was added. Unlike
``scripts/check_baseline_ratchet.py``'s ``.skillsaw-baseline.json`` ratchet
(CI-only; compares the working tree against a git base branch), this
baseline is an offline, local gate check: a function's current measured
complexity must equal its baseline entry exactly, so the baseline cannot
silently drift stale as a function is refactored, and no VCS access or base
ref is needed to enforce it. A baseline entry is required precisely when a
function's current complexity exceeds ``CEILING``; an entry for a function
at or below ``CEILING`` is rejected as unnecessary.

A function not listed in the baseline must have complexity at or below
``CEILING`` (10, matching ``gocyclo``'s ``min-complexity`` setting). A
listed function's current complexity must equal its baseline value exactly:
the baseline must equal the current tree at check time (offline equality);
an entry may only be lowered, never raised, and any increase fails -- but
there is no cross-commit comparison against a previous revision. Lower means
the baseline entry was not lowered to match a completed refactor. A baseline
entry naming a function that no longer exists in the file (renamed, removed,
or decomposed away, e.g. by issue #1024) is also rejected, so the baseline
cannot silently point at history that no longer matches the file.

Raising an entry requires both a matching complexity growth and an explicit
review-visible edit; the accepted risk (an entry raised together with growth
passes) was authorized by the maintainer, referencing this PR (PR #1050).

Only ``scripts/*.py`` (direct children of ``scripts/``, not subdirectories
such as ``scripts/nulldevice/``, which holds Go source) is in scope, matching
the issue's stated scope and AGENTS.md Rule 2.
"""

from __future__ import annotations

import argparse
import ast
import json
import sys
from pathlib import Path
from typing import NamedTuple

REPO_ROOT = Path(__file__).resolve().parent.parent
BASELINE_PATH = REPO_ROOT / ".python-complexity-baseline.json"
CEILING = 10


class ComplexityError(ValueError):
    """A Python source file could not be parsed or measured."""


class FunctionComplexity(NamedTuple):
    """One measured function within a file."""

    qualname: str
    lineno: int
    complexity: int


def _is_wildcard_case(case: ast.match_case) -> bool:
    """Return True for a ``case _:`` (or bare-name capture) wildcard clause.

    A wildcard ``MatchAs`` with no sub-pattern always matches, so it is not
    a decision point the way an ``elif`` or an earlier ``case`` is.
    """
    pattern = case.pattern
    return (
        isinstance(pattern, ast.MatchAs)
        and pattern.pattern is None
        and case.guard is None
    )


class _BodyComplexityVisitor(ast.NodeVisitor):
    """AST visitor counting McCabe complexity decision points in a function body."""

    def __init__(self) -> None:
        self.complexity = 1

    def visit_FunctionDef(self, inner: ast.AST) -> None:
        return None

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_Lambda(self, inner: ast.AST) -> None:
        return None

    def visit_If(self, inner: ast.If) -> None:
        self.complexity += 1
        self.generic_visit(inner)

    def visit_IfExp(self, inner: ast.IfExp) -> None:
        self.complexity += 1
        self.generic_visit(inner)

    def visit_For(self, inner: ast.For) -> None:
        self.complexity += 1
        self.generic_visit(inner)

    visit_AsyncFor = visit_For

    def visit_While(self, inner: ast.While) -> None:
        self.complexity += 1
        self.generic_visit(inner)

    def visit_ExceptHandler(self, inner: ast.ExceptHandler) -> None:
        self.complexity += 1
        self.generic_visit(inner)

    def visit_Assert(self, inner: ast.Assert) -> None:
        self.complexity += 1
        self.generic_visit(inner)

    def visit_BoolOp(self, inner: ast.BoolOp) -> None:
        self.complexity += len(inner.values) - 1
        self.generic_visit(inner)

    def visit_comprehension(self, inner: ast.comprehension) -> None:
        self.complexity += len(inner.ifs)
        self.generic_visit(inner)

    def visit_match_case(self, inner: ast.match_case) -> None:
        if not _is_wildcard_case(inner):
            self.complexity += 1
        self.generic_visit(inner)


def _measure_function_body(node: ast.AST) -> int:
    """Return the McCabe complexity of *node* (a function/async function).

    Counts decision points within *node*'s own body only; a nested
    ``FunctionDef``/``AsyncFunctionDef``/``Lambda`` boundary stops the
    count there because it is measured separately by the caller.
    """
    visitor = _BodyComplexityVisitor()
    for statement in node.body:  # type: ignore[attr-defined]
        visitor.visit(statement)
    return visitor.complexity


def _iter_functions(
    tree: ast.AST, qualname_prefix: str = ""
) -> list[tuple[ast.AST, str]]:
    """Return ``(node, qualname)`` for every function defined under *tree*.

    Walks every statement, not only direct children, so a function nested
    inside an ``if``/``try``/``with`` block is still found. ``qualname`` is
    dotted through enclosing classes and functions (e.g. ``Foo.method`` or
    ``outer.inner``) so nested functions with the same local name in
    different scopes do not collide in the baseline.
    """
    found: list[tuple[ast.AST, str]] = []
    for child in ast.iter_child_nodes(tree):
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
            qualname = f"{qualname_prefix}{child.name}"
            found.append((child, qualname))
            found.extend(_iter_functions(child, qualname_prefix=f"{qualname}."))
        elif isinstance(child, ast.ClassDef):
            found.extend(
                _iter_functions(
                    child, qualname_prefix=f"{qualname_prefix}{child.name}."
                )
            )
        else:
            found.extend(_iter_functions(child, qualname_prefix=qualname_prefix))
    return found


def measure_file(source: str, filename: str = "<string>") -> list[FunctionComplexity]:
    """Return the measured complexity of every function in *source*.

    Raises :class:`ComplexityError` if *source* is not valid Python.
    """
    try:
        tree = ast.parse(source, filename=filename)
    except SyntaxError as error:
        raise ComplexityError(f"cannot parse {filename}: {error}") from error
    return [
        FunctionComplexity(qualname, node.lineno, _measure_function_body(node))
        for node, qualname in _iter_functions(tree)
    ]


def _validate_ceiling_entry(
    path: Path, file_path: object, qualname: object, value: object
) -> None:
    """Raise :class:`ComplexityError` if one baseline ceiling entry is malformed."""
    valid_value = isinstance(value, int) and not isinstance(value, bool)
    if not isinstance(qualname, str) or not valid_value:
        raise ComplexityError(f"{path}: malformed ceiling for {file_path}:{qualname!r}")


def _validate_baseline_shape(path: Path, data: object) -> dict[str, dict[str, int]]:
    """Raise :class:`ComplexityError` if *data* is not a valid baseline document."""
    if not isinstance(data, dict):
        raise ComplexityError(f"{path} must be a JSON object")
    for file_path, entries in data.items():
        if not isinstance(file_path, str) or not isinstance(entries, dict):
            raise ComplexityError(f"{path}: malformed entry for {file_path!r}")
        for qualname, value in entries.items():
            _validate_ceiling_entry(path, file_path, qualname, value)
    return data


def load_baseline(path: Path | None = None) -> dict[str, dict[str, int]]:
    """Return the parsed baseline, or an empty mapping if *path* is absent.

    *path* defaults to the module-level ``BASELINE_PATH``, read at call
    time (not bound as a default argument) so a test patching it with
    ``mock.patch.object`` sees the override.
    """
    if path is None:
        path = BASELINE_PATH
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        raise ComplexityError(f"invalid JSON in {path}: {error}") from error
    return _validate_baseline_shape(path, data)


def check_file(
    rel_path: str, source: str, baseline: dict[str, dict[str, int]]
) -> list[str]:
    """Return diagnostic strings for every violation found in *rel_path*."""
    try:
        functions = measure_file(source, filename=rel_path)
    except ComplexityError as error:
        return [f"ERROR: {error}"]

    file_baseline = baseline.get(rel_path, {})
    measured_by_qualname = {entry.qualname: entry for entry in functions}
    diagnostics: list[str] = []

    for entry in functions:
        baseline_value = file_baseline.get(entry.qualname)
        if baseline_value is None:
            if entry.complexity > CEILING:
                diagnostics.append(
                    f"ERROR: {rel_path}:{entry.lineno}: function "
                    f"'{entry.qualname}' has cyclomatic complexity "
                    f"{entry.complexity}, exceeding the ceiling of "
                    f"{CEILING}. Refactor it into smaller functions, or "
                    f"add a grandfathering entry to "
                    f"{BASELINE_PATH.name} if this is pre-existing debt "
                    "being tracked for later decomposition."
                )
            continue
        if baseline_value <= CEILING:
            diagnostics.append(
                f"ERROR: {rel_path}: baseline entry for function "
                f"'{entry.qualname}' ({baseline_value}) is at or below "
                f"the ceiling of {CEILING} and is unnecessary; remove it "
                f"from {BASELINE_PATH.name}."
            )
        elif entry.complexity > baseline_value:
            diagnostics.append(
                f"ERROR: {rel_path}:{entry.lineno}: function "
                f"'{entry.qualname}' complexity increased from the "
                f"baselined {baseline_value} to {entry.complexity}. "
                "The baseline must equal the current tree at check time "
                "(offline equality); an entry may only be lowered, never "
                "raised, and any increase fails -- but there is no "
                "cross-commit comparison against a previous revision. "
                "Reduce the complexity instead of raising the baseline."
            )
        elif entry.complexity < baseline_value:
            diagnostics.append(
                f"ERROR: {rel_path}:{entry.lineno}: function "
                f"'{entry.qualname}' complexity decreased from the "
                f"baselined {baseline_value} to {entry.complexity}. "
                f"Lower its entry in {BASELINE_PATH.name} to "
                f"{entry.complexity} (or remove the entry entirely if "
                f"{entry.complexity} is at or below the ceiling of "
                f"{CEILING}) to ratchet the baseline down."
            )

    for qualname in file_baseline:
        if qualname not in measured_by_qualname:
            diagnostics.append(
                f"ERROR: {rel_path}: baseline entry for function "
                f"'{qualname}' does not match any function in the file "
                f"(renamed, removed, or decomposed); update or remove it "
                f"in {BASELINE_PATH.name}."
            )

    return diagnostics


def _default_targets() -> list[Path]:
    """Return every ``scripts/*.py`` file (direct children only)."""
    return sorted((REPO_ROOT / "scripts").glob("*.py"))


def _relative(path: Path) -> str:
    """Return *path* as a POSIX string relative to ``REPO_ROOT``, or as given."""
    try:
        return path.resolve().relative_to(REPO_ROOT).as_posix()
    except ValueError:
        return path.as_posix()


def _in_scope(rel_path: str) -> bool:
    """Return True when *rel_path* is a direct child of ``scripts/``.

    Excludes files under a ``scripts/`` subdirectory (e.g. a nested
    ``scripts/<pkg>/*.py``), matching the hook's declared scope.
    """
    return rel_path.startswith("scripts/") and "/" not in rel_path[len("scripts/") :]


def _check_one_path(
    path: Path, baseline: dict[str, dict[str, int]]
) -> tuple[str | None, list[str]]:
    """Return ``(rel_path, diagnostics)``, or ``(None, [])`` if out of scope."""
    rel_path = _relative(path)
    if not _in_scope(rel_path):
        return None, []
    try:
        source = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        return rel_path, [f"ERROR: {rel_path}: cannot read file: {error}"]
    return rel_path, check_file(rel_path, source, baseline)


def check(files: list[str] | None) -> int:
    """Return 0 when every targeted ``scripts/*.py`` function is in bounds."""
    if files:
        targets = [Path(entry) for entry in files if entry.endswith(".py")]
    else:
        targets = _default_targets()

    if not targets:
        print("No Python files to check.")
        return 0

    try:
        baseline = load_baseline()
    except ComplexityError as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1

    had_violation = False
    checked = 0
    for path in targets:
        rel_path, diagnostics = _check_one_path(path, baseline)
        if rel_path is None:
            continue
        checked += 1
        for diagnostic in diagnostics:
            had_violation = True
            print(diagnostic, file=sys.stderr)

    if had_violation:
        return 1
    print(f"{checked} Python file(s) OK.")
    return 0


def main(argv: list[str] | None = None) -> int:
    """Parse CLI arguments and check ``scripts/*.py`` files for complexity."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "files",
        nargs="*",
        help=(
            "Python files to check (paths relative to the repository "
            "root); only files directly under 'scripts/' are measured. "
            "With no arguments, every 'scripts/*.py' file is checked."
        ),
    )
    parser.add_argument(
        "--files",
        nargs="*",
        dest="flag_files",
        help=(
            "Python files to check (optional alias for positional "
            "arguments, matching 'scripts/lint.py --files' and "
            "'pre-commit run --files')"
        ),
    )
    args = parser.parse_args(argv)
    target_files = (args.files or []) + (args.flag_files or [])
    return check(target_files if target_files else None)


if __name__ == "__main__":
    sys.exit(main())
