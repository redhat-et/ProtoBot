#!/usr/bin/env python3
"""Run one repository CI task.

The ``ci/Makefile`` targets delegate here so the workflow files stay
thin event bindings. Every task runs from the repository root and uses
only the Python standard library plus repository modules.

Tasks:

``classify``
    Print the changed paths grouped by taxonomy class.
``profile``
    Print the selected check profile and write it to ``$GITHUB_OUTPUT``
    when that variable is set. Fail on a mixed diff.
``lint``, ``validate``, ``test``, ``evidence``
    Run the existing repository scripts with the current interpreter.
``rehearse-gate``
    Run the gate invariant check, then the gate rehearsal.
``non-closing``
    Reject closing issue references in the pull-request title, body,
    and commit messages.

``profile`` and ``classify`` read the comparison base from
``PROTOBOT_SPLIT_GATE_BASE``, then ``GITHUB_BASE_SHA``. Outside CI,
they fall back to ``scripts.git_base.resolve_comparison_base``. They
fail closed when no base resolves; they never compare a tree with
itself silently.

The test and evidence tasks receive no credential from this module.
They inherit only the environment the caller supplies, which the
workflow keeps free of repository secrets and coordinator tokens.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from ci import aggregate, check_non_closing, go_module
from scripts import git_base
from scripts.ci import ci_is_enabled

SPLIT_GATE_BASE_ENV = "PROTOBOT_SPLIT_GATE_BASE"
GITHUB_BASE_ENV = "GITHUB_BASE_SHA"
CLASSES = ("specification", "process", "implementation")
SPLIT_GATE_PACKAGE = "./cmd/split-gate"
VALIDATOR_MODULE = REPO_ROOT / "validator"


class TaskError(Exception):
    """A configuration or environment problem that prevents a task."""


def _pull_request_first_parent(repo: Path) -> str | None:
    """Return the first parent of a merge-commit ``HEAD``, else ``None``.

    A pull-request CI checkout is a synthetic merge commit whose first
    parent is the tip of the base branch, so diffing that parent against
    ``HEAD`` isolates the pull request changes.
    """
    if git_base.resolve_revision_commit(repo, "HEAD^2") is None:
        return None
    first_parent = git_base.resolve_revision_commit(repo, "HEAD^1")
    if first_parent is None:
        raise TaskError("HEAD is a merge commit but its first parent does not resolve")
    return first_parent


def comparison_base(
    environ: Mapping[str, str] | None = None,
) -> tuple[str, bool, bool]:
    """Return ``(base, is_head, pull_request)`` for the split gate, or raise.

    The explicit split-gate override wins, then the workflow's
    ``GITHUB_BASE_SHA``. Outside CI the shared resolver supplies a
    default. Nothing resolving is a failure: a silent self-comparison
    would select the implementation profile regardless of the diff.
    In CI a base equal to HEAD is a failure for the same reason.

    For a ``pull_request`` event whose ``HEAD`` is a merge commit (a
    synthetic pull request merge commit checked out by CI), the base is
    replaced with ``HEAD^1``, the base branch tip, so the diff covers the
    pull request changes alone. The event base must be an ancestor of
    (or equal to) that first parent, else the task fails closed instead
    of selecting a base the pull request branch cannot account for.
    When the explicit ``PROTOBOT_SPLIT_GATE_BASE`` override already
    equals that first parent, the override is kept as given and pull
    request isolation is still applied to the split gate; a different
    explicit override is left unisolated.

    ``is_head`` is returned alongside *base* so ``split_gate_command``
    reuses it instead of re-deriving the same equality with its own
    ``git_commit_sha`` calls. ``pull_request`` is True only when pull
    request isolation was applied: either the base was replaced with the
    first parent, or the explicit override already equals it.
    """
    env = os.environ if environ is None else environ
    base = ""
    base_is_explicit = False
    for name in (SPLIT_GATE_BASE_ENV, GITHUB_BASE_ENV):
        value = env.get(name, "").strip()
        if value:
            base = value
            base_is_explicit = name == SPLIT_GATE_BASE_ENV
            break
    is_head: bool | None = None
    if not base and not ci_is_enabled(env):
        resolved, is_head = git_base.resolve_comparison_base(REPO_ROOT, env=dict(env))
        base = resolved or ""
    if not base:
        raise TaskError(
            "no comparison base resolved; set "
            f"{SPLIT_GATE_BASE_ENV} or {GITHUB_BASE_ENV}, or run outside CI "
            "where a default branch resolves"
        )
    if is_head is None:
        is_head = git_base.is_self_comparison(REPO_ROOT, base)
    pull_request = False
    if env.get("GITHUB_EVENT_NAME", "").strip() == "pull_request":
        first_parent = _pull_request_first_parent(REPO_ROOT)
        if first_parent is not None:
            if base_is_explicit:
                # Isolation is still applied when the explicit override
                # already names the first parent (the workflow binds
                # PROTOBOT_SPLIT_GATE_BASE to the selector's HEAD^1),
                # but the override itself is kept as given.
                resolved = git_base.resolve_revision_commit(REPO_ROOT, base)
                pull_request = resolved == first_parent
            else:
                if not git_base.is_ancestor(REPO_ROOT, base, first_parent):
                    raise TaskError(
                        f"comparison base {base} is not an ancestor of the "
                        f"first parent of HEAD ({first_parent}); "
                        "refusing to isolate the pull request diff"
                    )
                base = first_parent
                is_head = git_base.is_self_comparison(REPO_ROOT, base)
                pull_request = True
    try:
        git_base.reject_self_comparison(
            REPO_ROOT,
            base,
            is_head=is_head,
            is_ci=ci_is_enabled(env),
            label="the comparison base",
        )
    except git_base.SelfComparisonError as error:
        raise TaskError(str(error)) from error
    return base, is_head, pull_request


def split_gate_command(
    base: str, is_head: bool, pull_request: bool = False, batch: bool = False
) -> list[str]:
    """Return the split-gate command for *base*."""
    command = [
        "go",
        "run",
        "-mod=vendor",
        SPLIT_GATE_PACKAGE,
        "--target",
        str(REPO_ROOT),
        "--base",
        base,
    ]
    if is_head:
        command.append("--allow-self-comparison")
    if pull_request:
        command.append("--pull-request")
    if batch:
        command.append("--batch")
    return command


def _is_push_batch(environ: Mapping[str, str]) -> bool:
    """Return True when the split gate should batch-evaluate a push.

    ``ci/run.py profile`` runs only from the split-gate job in
    ``.github/workflows/ci-workflow.yaml``, whose ``push`` trigger is
    restricted to the default branch (tags trigger a separate,
    non-batched comparison, and the job's own ``if:`` excludes them
    before this task ever runs). So, within that job, a ``push`` event
    is always a default-branch push: GitHub Merge Queue or concurrent
    fast merges can deliver more than one independently reviewed pull
    request's merge commits in that single push, which a monolithic
    base..HEAD diff would conflate into a false mixed-diff failure even
    when none of the individual pull requests mixed classes
    (redhat-et/ProtoBot#963). ``--batch`` evaluates each pull request's
    commit separately instead.
    """
    return environ.get("GITHUB_EVENT_NAME", "").strip() == "push"


def _run_split_gate(environ: Mapping[str, str]) -> subprocess.CompletedProcess[str]:
    """Run the split-gate CLI and capture its JSON output."""
    env = dict(environ)
    env["GOWORK"] = "off"
    # The isolation decision comes from comparison_base, which derives
    # it from the event and the resolved base; this function does not
    # re-derive it from the environment. (The workflow binds
    # PROTOBOT_SPLIT_GATE_BASE to the selector's HEAD^1, so the
    # explicit-override check there is what keeps --pull-request set
    # on pull-request runs.)
    base, is_head, pull_request = comparison_base(environ)
    batch = _is_push_batch(environ)
    return subprocess.run(
        split_gate_command(base, is_head, pull_request, batch),
        cwd=str(VALIDATOR_MODULE),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def _run_command(command: list[str], environ: Mapping[str, str]) -> int:
    """Run one task command in the repository root and return its status."""
    return subprocess.run(
        command,
        cwd=str(REPO_ROOT),
        env=dict(environ),
        check=False,
    ).returncode


def _forward_diagnostics(stderr, result: subprocess.CompletedProcess[str]) -> None:
    """Forward the split-gate diagnostic stream."""
    if result.stderr:
        stderr.write(result.stderr)


def _failure_detail(result: subprocess.CompletedProcess[str]) -> str:
    """Return the split-gate stderr text, or its exit status."""
    detail = result.stderr.strip()
    if detail:
        return detail
    return f"split-gate exited with status {result.returncode}"


def _decode(result: subprocess.CompletedProcess[str]) -> dict:
    """Decode the split-gate JSON object or raise.

    ``go run`` maps a child exit 2 to exit 1, so the JSON document is
    the authority for the mixed-diff decision. Invalid output names the
    split-gate diagnostic stream so the caller sees the real failure.
    A failed process with no stdout is a usage or Git error, not a JSON
    decode error, so report its diagnostic directly.
    """
    if result.returncode != 0 and not result.stdout.strip():
        raise TaskError(_failure_detail(result))
    try:
        document = json.loads(result.stdout)
    except (json.JSONDecodeError, TypeError) as error:
        raise TaskError(
            f"cannot decode split-gate output: {error}: {_failure_detail(result)}"
        ) from error
    if not isinstance(document, dict):
        raise TaskError(
            f"split-gate output is not a JSON object: {_failure_detail(result)}"
        )
    if not isinstance(document.get("paths"), Mapping):
        raise TaskError(
            f"split-gate output paths is not a mapping: {_failure_detail(result)}"
        )
    return document


def format_classification(document: Mapping) -> str:
    """Return the classification grouped by taxonomy class."""
    lines: list[str] = []
    paths = document["paths"]
    for class_name in CLASSES:
        lines.append(f"{class_name}:")
        for path in paths.get(class_name, []):
            lines.append(f"  {path}")
    return "\n".join(lines) + "\n"


def classify(environ, stdout, stderr) -> int:
    """Print the changed paths grouped by taxonomy class."""
    result = _run_split_gate(environ)
    _forward_diagnostics(stderr, result)
    document = _decode(result)
    stdout.write(format_classification(document))
    if document.get("mixed"):
        return 1
    if result.returncode != 0:
        raise TaskError(f"split-gate failed: {_failure_detail(result)}")
    return 0


def profile(environ, stdout, stderr) -> int:
    """Print and publish the selected check profile."""
    result = _run_split_gate(environ)
    _forward_diagnostics(stderr, result)
    document = _decode(result)
    if document.get("mixed"):
        stdout.write(format_classification(document))
        return 1
    if result.returncode != 0:
        raise TaskError(f"split-gate failed: {_failure_detail(result)}")
    value = document.get("profile", "")
    line = f"profile={value}\n"
    stdout.write(line)
    destination = environ.get("GITHUB_OUTPUT", "").strip()
    if destination:
        try:
            with open(destination, "a", encoding="utf-8") as handle:
                handle.write(line)
        except OSError as error:
            stderr.write(f"ci/run.py: cannot write {destination}: {error}\n")
            return 2
    return 0


def lint(environ, stdout, stderr) -> int:
    """Run the repository lint wrapper over the CI configuration."""
    del stdout, stderr
    return _run_command(
        [sys.executable, "scripts/lint.py", "--all-files", "--online-if-ci"],
        environ,
    )


def validate(environ, stdout, stderr) -> int:
    """Run the V2 specification validator."""
    del stdout, stderr
    return _run_command([sys.executable, "scripts/check_spec_validator.py"], environ)


def test(environ, stdout, stderr) -> int:
    """Run the Gherkin suite and optional association report."""
    del stdout, stderr
    command = [sys.executable, "scripts/run_gherkin_tests.py"]
    report = environ.get("GHERKIN_REPORT", "").strip()
    if report:
        command.extend(["--out", report])
    return _run_command(command, environ)


def evidence(environ, stdout, stderr) -> int:
    """Generate the requirement evidence report."""
    del stdout, stderr
    destination = environ.get("EVIDENCE_REPORT", "").strip() or "evidence-report.json"
    return _run_command(
        [
            sys.executable,
            "scripts/generate_evidence_report.py",
            "--out",
            destination,
        ],
        environ,
    )


def _resolve_executable(value: str, environ: Mapping[str, str]) -> str:
    """Return the PATH-resolved executable, or the original value."""
    found = shutil.which(value, path=environ.get("PATH", os.defpath))
    return found if found is not None else value


def rehearse_gate(environ, stdout, stderr) -> int:
    """Check the gate invariant, then rehearse the gate."""
    del stdout, stderr
    python_override = environ.get("GATE_PYTHON", "").strip()
    pre_commit_override = environ.get("GATE_PRE_COMMIT", "").strip()
    gate_python = _resolve_executable(python_override or "python3", environ)
    gate_pre_commit = _resolve_executable(pre_commit_override or "pre-commit", environ)
    invariant = _run_command([gate_python, "scripts/check_gate_invariant.py"], environ)
    if invariant != 0:
        return invariant
    command = [gate_python, "scripts/rehearse_gate.py"]
    if python_override or pre_commit_override:
        command.extend(["--pre-commit", gate_pre_commit])
    if python_override:
        command.extend(["--python", gate_python])
    return _run_command(command, environ)


def go_module_task(environ, stdout, stderr) -> int:
    """Run the shared checks for the requested Go module."""
    module = environ.get("PROTOBOT_GO_MODULE", "")
    if not module.strip():
        raise TaskError("PROTOBOT_GO_MODULE is required")
    try:
        return go_module.run_checks(
            REPO_ROOT,
            module,
            stdout=stdout,
            stderr=stderr,
            environ=environ,
        )
    except go_module.ModuleError as error:
        raise TaskError(str(error)) from error


def discover(environ, stdout, stderr) -> int:
    """Discover Go modules and publish the JSON matrix output."""
    result = subprocess.run(
        [sys.executable, "scripts/discover_go_modules.py"],
        cwd=str(REPO_ROOT),
        env=dict(environ),
        capture_output=True,
        text=True,
        check=False,
    )
    if result.stderr:
        stderr.write(result.stderr)
    if result.returncode != 0:
        return result.returncode
    line = f"modules={result.stdout.strip()}\n"
    destination = environ.get("GITHUB_OUTPUT", "").strip()
    if destination:
        try:
            with open(destination, "a", encoding="utf-8") as handle:
                handle.write(line)
        except OSError as error:
            raise TaskError(f"cannot write {destination}: {error}") from error
    else:
        stdout.write(line)
    return 0


def aggregate_task(environ, stdout, stderr) -> int:
    """Evaluate the ci-success aggregate gate."""
    del stderr
    try:
        return aggregate.evaluate(environ, stdout)
    except aggregate.AggregateError as error:
        raise TaskError(str(error)) from error


def _split_commit_messages(output: str) -> list[str]:
    """Split ``git log --format=%B%x00`` output into commit messages.

    ``%B`` prints the raw message (subject and body) and ``%x00`` emits
    NUL after it, so splitting on NUL yields one chunk per commit. NUL
    cannot occur in a commit message; other control characters such as
    RS (\\x1e) may, and must be preserved. Git prints a newline after
    each entry, so chunks are stripped and empties dropped; an empty
    range yields an empty list.
    """
    messages: list[str] = []
    for chunk in output.split("\x00"):
        message = chunk.strip()
        if message:
            messages.append(message)
    return messages


def _commit_messages(environ: Mapping[str, str]) -> list[str]:
    """Return the commit messages to check, from ``COMMIT_MESSAGES`` or git.

    Commit order follows ``git log`` (newest first). On a pull request
    checkout, HEAD is a synthetic merge commit, so ``commit message 1``
    is the merge message, not the tip commit; every message is checked
    regardless of order.
    """
    raw = environ.get("COMMIT_MESSAGES")
    if raw is not None and raw.strip():
        try:
            document = json.loads(raw)
        except json.JSONDecodeError as error:
            raise TaskError(
                f"COMMIT_MESSAGES must be a JSON array of strings: {error}"
            ) from error
        if not isinstance(document, list) or any(
            not isinstance(item, str) for item in document
        ):
            raise TaskError("COMMIT_MESSAGES must be a JSON array of strings")
        if not document:
            raise TaskError(
                "COMMIT_MESSAGES is an empty array; refusing to check zero commits"
            )
        return list(document)
    # An empty COMMIT_MESSAGES falls through to the git range.
    base, _is_head, _pull_request = comparison_base(environ)
    # Resolve the base to a commit before the git call. comparison_base
    # only strips whitespace from an explicit override; a leading-dash
    # value would otherwise be read as an option by git log, which can
    # turn the commit scan into a no-op (fail open).
    resolved = git_base.resolve_revision_commit(REPO_ROOT, base)
    if resolved is None:
        raise TaskError(f"comparison base {base!r} does not resolve to a commit")
    result = subprocess.run(
        ["git", "log", "--format=%B%x00", "--end-of-options", f"{resolved}..HEAD"],
        cwd=str(REPO_ROOT),
        env=dict(environ),
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        detail = result.stderr.decode("utf-8", errors="replace").strip() or (
            f"git log exited with status {result.returncode}"
        )
        raise TaskError(f"cannot list commits in {base}..HEAD: {detail}")
    try:
        output = result.stdout.decode("utf-8")
    except UnicodeDecodeError as error:
        raise TaskError(f"commit messages are not valid UTF-8: {error}") from error
    return _split_commit_messages(output)


def non_closing(environ, stdout, stderr) -> int:
    """Reject closing references in the pull-request title, body, and commits."""
    del stderr
    event = environ.get("GITHUB_EVENT_NAME", "").strip()
    if event not in ("", "pull_request", "merge_group"):
        stdout.write(
            f"non-closing: no pull request context for event '{event}'; "
            "nothing to check\n"
        )
        return 0
    title = environ.get("PR_TITLE")
    body = environ.get("PR_BODY")
    if event == "pull_request" and (title is None or not title.strip()):
        raise TaskError("PR_TITLE is required for pull_request runs")
    commits = _commit_messages(environ)
    result = check_non_closing.check_references(
        title=title or "",
        body=body or "",
        commits=commits,
    )
    for violation in result.violations:
        stdout.write(f"::error::{violation}\n")
    if result.is_valid:
        stdout.write("non-closing: no closing references found\n")
        return 0
    return 1


TASKS: dict[str, Callable] = {
    "classify": classify,
    "profile": profile,
    "lint": lint,
    "validate": validate,
    "test": test,
    "evidence": evidence,
    "rehearse-gate": rehearse_gate,
    "discover": discover,
    "go-module": go_module_task,
    "aggregate": aggregate_task,
    "non-closing": non_closing,
}


def main(
    argv: Sequence[str] | None = None,
    environ: Mapping[str, str] | None = None,
    stdout=None,
    stderr=None,
) -> int:
    """Run one task named by the first argument and return its status."""
    arguments = list(sys.argv[1:] if argv is None else argv)
    env = dict(os.environ) if environ is None else environ
    out = sys.stdout if stdout is None else stdout
    err = sys.stderr if stderr is None else stderr

    if not arguments:
        err.write("ci/run.py: task name is required\n")
        return 2
    task_name = arguments[0]
    task = TASKS.get(task_name)
    if task is None:
        err.write(f"ci/run.py: unknown task {task_name!r}\n")
        return 2
    if len(arguments) > 1:
        err.write("ci/run.py: unexpected arguments: " + " ".join(arguments[1:]) + "\n")
        return 2
    try:
        return task(env, out, err)
    except TaskError as error:
        err.write(f"ci/run.py: {error}\n")
        return 2


if __name__ == "__main__":
    sys.exit(main())
