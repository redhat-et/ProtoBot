#!/usr/bin/env python3
"""Build and run the V2 specification validator against the local checkout.

Used as the ``spec-validator`` local pre-commit hook (and via
``scripts/lint.py``). The validator is built from ``validator/`` with
module downloads disabled, so the check needs no network access and no
credentials; the Go module cache (or a vendor directory) must already
hold the dependencies. The working tree is compared against a
comparison base: the merge base of ``HEAD`` with the first resolvable
candidate (see ``scripts/git_base.py``). Under ``CI=true`` the only
candidates are ``GITHUB_BASE_SHA`` and the event base that
``GITHUB_EVENT_NAME`` selects (``PULL_REQUEST_BASE_SHA`` for
``pull_request``, ``MERGE_GROUP_BASE_SHA`` for ``merge_group``,
``PUSH_BEFORE_SHA`` for ``push``). In CI the check probes neither
``GITHUB_BASE_REF`` nor default-branch refs, and ``GITHUB_BASE_SHA``
must carry a value the workflow derived from the event
(``scripts/select_comparison_base.py`` supplies it). Outside CI the
candidates are ``GITHUB_BASE_SHA``, ``GITHUB_BASE_REF``, and the
default branch (``upstream/main``, ``origin/main``, ``main``), in
that order, so a local run needs no event payload. When none resolves
and ``CI`` is not ``true``, the tree is compared with ``HEAD`` itself, the
base-relative checks (text immutability, deletion, replacement) cannot
fire, and a note says so on stderr. Under ``CI=true`` that same
fallback instead fails closed with a diagnostic naming the missing
inputs, so a pull request cannot delete a specification record and get
a green check simply because no base resolved.
Set ``PROTOBOT_VALIDATOR_BASE`` to compare against another revision; a
value starting with ``-`` (option injection) or containing ``:`` (path
smuggling) is rejected.
Validator diagnostics are printed unchanged and fail the hook.

Limitations: the validator reads the working tree, not the index. A
staged deletion (``git rm --cached``) whose file stays on disk is not seen
as a deletion, and an untracked draft under ``spec/`` is validated and can
fail a commit that does not touch it.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path

try:
    from go_dependency_errors import is_dependency_error as _is_dependency_error
except ImportError:  # imported as ``scripts.<module>``
    from scripts.go_dependency_errors import (
        is_dependency_error as _is_dependency_error,
    )

try:
    import git_base
except ImportError:  # imported as ``scripts.<module>``
    from scripts import git_base

try:
    from ci import ci_is_enabled as _ci_is_enabled
except ImportError:  # imported as ``scripts.<module>``
    from scripts.ci import ci_is_enabled as _ci_is_enabled

REPO_ROOT = Path(__file__).resolve().parent.parent
VALIDATOR_MODULE = Path("validator")
VALIDATOR_PACKAGE = "./cmd/validator"
BASE_ENV = "PROTOBOT_VALIDATOR_BASE"
DEFAULT_BASE_CANDIDATES = git_base.DEFAULT_BASE_REF_CANDIDATES
# Event name -> the event base variable ``check`` consults for it.
# The authoritative event-to-variable mapping is
# ``git_base._EVENT_BASE_ENV_VARS``; a new event added there must be
# added here too.
CI_EVENT_BASE_ENV_VARS = {
    "pull_request": "PULL_REQUEST_BASE_SHA",
    "merge_group": "MERGE_GROUP_BASE_SHA",
    "push": "PUSH_BEFORE_SHA",
}
# CI base inputs: the variables ``check`` consults under ``CI=true``.
# ``GITHUB_BASE_SHA`` applies to every event and carries the value the
# workflow derives from the event with
# ``scripts/select_comparison_base.py``.
CI_BASE_ENV_VARS = ("GITHUB_BASE_SHA", *CI_EVENT_BASE_ENV_VARS.values())
# Variables forwarded to ``git_base.resolve_comparison_base`` under CI.
# Under CI the script withholds ``GITHUB_BASE_REF`` because the shared
# helper probes ``origin/<ref>``, a mutable branch tip. Outside CI the
# script forwards only ``GITHUB_BASE_SHA`` and ``GITHUB_BASE_REF``.
CI_FORWARDED_ENV_VARS = ("GITHUB_EVENT_NAME", *CI_BASE_ENV_VARS)
FALLBACK_NOTE = (
    "note: no default-branch ref resolved; comparing the working tree with "
    "HEAD, so base-relative checks are skipped"
)


def resolve_base(
    repo_root: Path = REPO_ROOT,
    env: dict[str, str] | None = None,
) -> tuple[str, bool]:
    """Return ``(base_revision, base_is_head)`` for the validator run.

    ``PROTOBOT_VALIDATOR_BASE`` wins when set, and is passed through
    unresolved so the validator itself reports an invalid override (values
    starting with ``-`` or containing ``:`` are rejected). An
    unresolvable or unresolved override is not retried against
    ``git_base.resolve_comparison_base`` because an explicit override
    should never be silently replaced by an automatically discovered
    base. Otherwise the base is the merge base of ``HEAD`` with the
    first resolvable candidate from ``git_base.resolve_comparison_base``,
    so a feature branch is compared against where it diverged. Under
    ``CI=true`` the candidates are ``GITHUB_BASE_SHA`` and the event
    base selected by ``GITHUB_EVENT_NAME``: this script withholds
    ``GITHUB_BASE_REF`` (the shared helper would probe
    ``origin/<ref>``) and passes no default-branch candidates.
    ``GITHUB_BASE_SHA`` must carry a value the workflow derived from
    the event. Outside CI the candidates are ``GITHUB_BASE_SHA``,
    ``GITHUB_BASE_REF``, and ``DEFAULT_BASE_CANDIDATES``, in that
    order, and the event variables are not forwarded. When no
    candidate resolves, the base is ``HEAD`` itself.
    """
    environ = os.environ if env is None else env
    override = environ.get(BASE_ENV, "").strip()
    if override:
        head = git_base.git_commit_sha(repo_root, "HEAD")
        resolved = git_base.resolve_revision_commit(repo_root, override)
        return override, resolved is not None and resolved == head
    ci = _ci_is_enabled(environ)
    if ci:
        base_env = {name: environ.get(name, "") for name in CI_FORWARDED_ENV_VARS}
    else:
        base_env = {
            "GITHUB_BASE_SHA": environ.get("GITHUB_BASE_SHA", ""),
            "GITHUB_BASE_REF": environ.get("GITHUB_BASE_REF", ""),
        }
    base, is_head = git_base.resolve_comparison_base(
        repo_root,
        env=base_env,
        default_candidates=() if ci else DEFAULT_BASE_CANDIDATES,
    )
    if base is None:
        return "HEAD", True
    return base, is_head


def _ci_base_input_state(repo_root: Path, environ: dict[str, str], name: str) -> str:
    """Return one sentence describing the state of the CI input *name*."""
    value = environ.get(name, "").strip()
    if not value:
        return f"{name} is not set."
    if not git_base.git_ref_exists(repo_root, value):
        return f"{name} is set but resolves to no commit in this checkout."
    return f"{name} is set but produced no comparison base."


def build_ci_missing_base_message(repo_root: Path, environ: dict[str, str]) -> str:
    """Return the diagnostic ``check`` prints when CI resolves no base.

    The diagnostic names the ``GITHUB_EVENT_NAME`` value and the state
    of each CI base input the event selects: ``GITHUB_BASE_SHA``,
    which applies to every event, plus the event's base variable. Each
    selected input is not set, resolves to no commit in the checkout,
    or produces no comparison base. A set input for another event is
    reported as ignored, never as unresolved. The message also states
    that CI ignores ``GITHUB_BASE_REF`` and default-branch refs, and
    that the run refuses to compare the working tree with ``HEAD``.
    It validates no input syntax and suggests no fetch.
    """
    event = environ.get("GITHUB_EVENT_NAME", "").strip()
    if event:
        event_text = f"GITHUB_EVENT_NAME: {event}"
    else:
        event_text = "GITHUB_EVENT_NAME is not set"
    event_var = CI_EVENT_BASE_ENV_VARS.get(event)
    states = [_ci_base_input_state(repo_root, environ, "GITHUB_BASE_SHA")]
    if event_var:
        states.append(_ci_base_input_state(repo_root, environ, event_var))
    for var in CI_EVENT_BASE_ENV_VARS.values():
        if var != event_var and environ.get(var, "").strip():
            ignored_for = f"a {event} event" if event else "this event"
            states.append(f"{var} is set but ignored for {ignored_for}.")
    return (
        f"no comparison base resolved in CI. {event_text}. "
        f"{' '.join(states)} "
        "GITHUB_BASE_REF and default-branch refs are ignored in CI. "
        "Refusing to compare the working tree with HEAD."
    )


def build_validator(
    output: Path,
    repo_root: Path = REPO_ROOT,
) -> tuple[bool, str]:
    """Build the validator binary offline. Returns ``(ok, message)``."""
    module = repo_root / VALIDATOR_MODULE
    cmd = ["go", "build", "-o", str(output), VALIDATOR_PACKAGE]
    env = os.environ.copy()
    env["GOWORK"] = "off"
    env["GOPROXY"] = "off"
    env["GOFLAGS"] = "-mod=vendor" if (module / "vendor").is_dir() else "-mod=readonly"
    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            cwd=str(module),
            env=env,
            check=False,
        )
    except FileNotFoundError:
        return False, "go not found on PATH"
    if result.returncode == 0:
        return True, ""
    detail = (result.stdout + result.stderr).strip()
    if _is_dependency_error(detail):
        return False, (
            "validator build failed: module dependencies could not be "
            "resolved offline. Ensure GOMODCACHE is populated or vendor/ "
            f"is present.\n{detail}"
        )
    return False, f"validator build failed:\n{detail}"


def check(repo_root: Path = REPO_ROOT, env: dict[str, str] | None = None) -> int:
    """Build the validator and run it on *repo_root*. Returns an exit code."""
    environ = os.environ if env is None else env
    override = environ.get(BASE_ENV, "").strip()
    if override and not git_base.is_safe_revision_expression(override):
        print(
            f"{BASE_ENV} must not start with '-' or contain ':': {override!r}",
            file=sys.stderr,
        )
        return 1
    base, base_is_head = resolve_base(repo_root, env)
    if base == "HEAD" and base_is_head and not override:
        if _ci_is_enabled(environ):
            print(
                build_ci_missing_base_message(repo_root, environ),
                file=sys.stderr,
            )
            return 1
        print(FALLBACK_NOTE, file=sys.stderr)
    with tempfile.TemporaryDirectory(prefix="protobot-validator-") as tmp:
        binary = Path(tmp) / "validator"
        ok, message = build_validator(binary, repo_root)
        if not ok:
            print(message, file=sys.stderr)
            return 1
        cmd = [str(binary), f"--target={repo_root}", f"--base={base}"]
        if base_is_head:
            cmd.append("--allow-self-comparison")
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            cwd=str(repo_root),
            check=False,
        )
    output = (result.stdout + result.stderr).strip()
    if result.returncode != 0:
        print(
            f"spec validator failed (base {base}, status {result.returncode}):",
            file=sys.stderr,
        )
        if output:
            print(output, file=sys.stderr)
        return 1
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "files",
        nargs="*",
        help="positional file arguments are accepted and ignored for CLI compatibility with sibling check scripts",
    )
    parser.parse_args(argv)
    return check()


if __name__ == "__main__":
    sys.exit(main())
