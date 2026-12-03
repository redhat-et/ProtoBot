#!/usr/bin/env python3
"""Generate the exact-SHA requirement evidence report.

The report joins the active requirement records under ``spec/requirements``
with the Gherkin test associations produced by
``scripts/run_gherkin_tests.py``. It records one result per active
requirement and keeps failing, skipped, and untested results distinct from
incomplete collection. See ``docs/architecture.md`` ("Tests and requirement
evidence report" and "Evidence report") for the contract.

The report is derived CI output, not committed authority. A missing or
malformed association report marks the whole collection incomplete. A valid
association report marks collection complete even when the test runner exits
non-zero for failing scenarios, so a failing run still yields complete
failing evidence. A requirement with collected results plus a ``missing``
association is ``incomplete`` because at least one associated feature has no
execution entry, even when every collected scenario passed.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
SCHEMA_VERSION = 1

COMPLETE = "complete"
INCOMPLETE = "incomplete"

PASSING = "passing"
FAILING = "failing"
SKIPPED = "skipped"
UNTESTED = "untested"

_SHA_RE = re.compile(r"[0-9a-f]{40,64}")
_FAILING_TEST_STATUSES = frozenset({"failed"})
_SKIPPED_TEST_STATUSES = frozenset({"skipped", "pending"})
_INCOMPLETE_TEST_STATUSES = frozenset({"ambiguous", "undefined"})
_MISSING_TEST_STATUS = "missing"
_NULL_SCALARS = frozenset({"null", "Null", "NULL", "~"})
_GIT_TIMEOUT_SECONDS = 30
_GHERKIN_TIMEOUT_SECONDS = 120
_POST_KILL_TIMEOUT_SECONDS = 5

# ``start_new_session`` and process-group signalling are POSIX-only. On other
# platforms, a timeout terminates only the wrapper process itself.
_SUPPORTS_PROCESS_GROUPS = sys.platform != "win32"


class EvidenceError(RuntimeError):
    """A deterministic input error that makes evidence collection incomplete."""


def _top_level_scalar(text: str, field: str) -> str | None:
    """Return one unindented YAML scalar without requiring a YAML dependency.

    Requirement records are governed, validated YAML files. The evidence
    generator only needs the top-level ``id`` and ``status`` fields, so this
    deliberately narrow reader avoids making report generation depend on a
    third-party parser while still rejecting records that omit those fields.
    """
    pattern = re.compile(rf"^{re.escape(field)}:\s*(.*?)\s*$")
    for line in text.splitlines():
        if not line or line[0].isspace() or line.startswith("#"):
            continue
        match = pattern.match(line)
        if match is None:
            continue
        return _yaml_scalar(match.group(1))
    return None


def _strip_comment(value: str) -> str:
    """Return *value* without a trailing comment and without outer spaces."""
    comment = re.search(r"\s+#", value)
    if comment is not None:
        value = value[: comment.start()]
    return value.strip()


def _quoted_scalar(value: str) -> str:
    """Return the content of one quoted YAML scalar at the start of *value*.

    A backslash in a double-quoted value escapes the next character. Two single
    quotes in a single-quoted value produce one quote.
    """
    quote = value[0]
    chars: list[str] = []
    index = 1
    while index < len(value):
        char = value[index]
        if quote == '"' and char == "\\" and index + 1 < len(value):
            chars.append(value[index + 1])
            index += 2
            continue
        if char == quote:
            if quote == "'" and index + 1 < len(value) and value[index + 1] == "'":
                chars.append("'")
                index += 2
                continue
            return "".join(chars).strip()
        chars.append(char)
        index += 1
    return ""


def _yaml_scalar(value: str) -> str:
    """Return one YAML scalar, dropping comments outside quoted values.

    Explicit YAML null forms ``null``, ``Null``, ``NULL``, and ``~`` return as
    absent. The reader is deliberately narrow and does not resolve every YAML
    null spelling, for example the ``!!null`` tag.
    """
    value = value.strip()
    if not value or value.startswith("#"):
        return ""

    if value[0] in "\"'":
        return _quoted_scalar(value)

    value = _strip_comment(value)
    if value in _NULL_SCALARS:
        return ""
    return value


def discover_active_requirements(requirements_dir: Path) -> list[str]:
    """Return sorted active requirement IDs from *requirements_dir*.

    Non-active records are ignored by the evidence report. A malformed active
    record, duplicate active IDs, or a nested requirement record is an
    incomplete-collection error rather than a silent gap.
    """
    if not requirements_dir.is_dir():
        raise EvidenceError(f"requirements directory not found: {requirements_dir}")

    nested = sorted(
        path
        for path in requirements_dir.iterdir()
        if path.is_dir()
        and any(
            candidate.is_file()
            for pattern in ("*.yaml", "*.yml")
            for candidate in path.rglob(pattern)
        )
    )
    if nested:
        raise EvidenceError(
            "requirements directory must be flat; "
            f"found requirement records in subdirectory: {nested[0].name}"
        )

    paths = sorted(
        path
        for pattern in ("*.yaml", "*.yml")
        for path in requirements_dir.glob(pattern)
        if path.is_file()
    )
    active_ids: set[str] = set()
    for path in paths:
        text = path.read_text(encoding="utf-8")
        status = _top_level_scalar(text, "status")
        if not status:
            raise EvidenceError(f"{path.name}: missing top-level status")
        if status != "active":
            continue

        requirement_id = _top_level_scalar(text, "id")
        if not requirement_id:
            raise EvidenceError(f"{path.name}: active requirement has no ID")
        if requirement_id in active_ids:
            raise EvidenceError(f"duplicate active requirement ID: {requirement_id}")
        active_ids.add(requirement_id)

    return sorted(active_ids)


def _input_pathspecs(repo_root: Path, features: str) -> list[str]:
    """Return repository-relative paths that feed evidence collection."""
    repo = repo_root.resolve()
    feature_path = Path(features)
    if not feature_path.is_absolute():
        feature_path = repo / "tests" / "gherkin" / feature_path

    paths = (
        repo / "spec" / "requirements",
        repo / "tests" / "gherkin",
        feature_path,
    )
    pathspecs: list[str] = []
    for path in paths:
        try:
            pathspecs.append(str(path.resolve().relative_to(repo)))
        except ValueError as exc:
            raise EvidenceError(
                f"evidence input is outside the repository: {path}"
            ) from exc
    return pathspecs


def _run_git(
    repo_root: Path,
    args: list[str],
    action: str,
) -> subprocess.CompletedProcess[str]:
    """Run a local git command and translate faults to EvidenceError.

    ``action`` must read as the phrase in ``cannot <action>``. The function
    translates launch, decode, and timeout faults only. A non-zero exit status
    returns to the caller as ``CompletedProcess`` and does not raise.
    """
    try:
        return subprocess.run(
            ["git", *args],
            cwd=str(repo_root),
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            timeout=_GIT_TIMEOUT_SECONDS,
        )
    except (OSError, UnicodeError, subprocess.SubprocessError) as exc:
        raise EvidenceError(f"cannot {action}: {exc}") from exc


def _reject_ignored_inputs(repo_root: Path, features: str) -> None:
    """Reject ignored files under the inputs that collection reads from disk."""
    try:
        pathspecs = _input_pathspecs(repo_root, features)
    except (OSError, UnicodeError) as exc:
        raise EvidenceError(f"cannot inspect ignored inputs: {exc}") from exc

    completed = _run_git(
        repo_root,
        [
            "ls-files",
            "--others",
            "--ignored",
            "--exclude-standard",
            "--",
            *pathspecs,
        ],
        "inspect ignored inputs",
    )

    ignored = completed.stdout.strip()
    if completed.returncode != 0:
        detail = completed.stderr.strip() or ignored
        raise EvidenceError(
            f"cannot inspect ignored inputs{': ' + detail if detail else ''}"
        )
    if ignored:
        first = ignored.splitlines()[0]
        raise EvidenceError(
            f"ignored input files would enter the evidence report: {first}"
        )


def read_commit_sha(repo_root: Path, features: str = "features") -> str:
    """Return the exact commit SHA of a clean checkout at *repo_root*.

    Running against a dirty worktree would attribute working-tree results to
    the committed ``HEAD``, so dirty tracked or untracked inputs are rejected.
    """
    completed = _run_git(repo_root, ["rev-parse", "HEAD"], "read commit SHA")

    sha = completed.stdout.strip().lower()
    if completed.returncode != 0 or not _SHA_RE.fullmatch(sha):
        detail = completed.stderr.strip() or completed.stdout.strip()
        raise EvidenceError(f"cannot read commit SHA{': ' + detail if detail else ''}")

    status = _run_git(
        repo_root,
        ["status", "--porcelain", "--untracked-files=all"],
        "inspect working tree",
    )

    if status.returncode != 0:
        detail = status.stderr.strip() or status.stdout.strip()
        raise EvidenceError(
            f"cannot inspect working tree{': ' + detail if detail else ''}"
        )
    if status.stdout.strip():
        raise EvidenceError(
            "working tree has uncommitted changes; "
            "exact-SHA evidence requires a clean checkout"
        )
    _reject_ignored_inputs(repo_root, features)
    return sha


def _read_association_report(path: Path) -> list[dict[str, Any]]:
    """Read and validate the Gherkin association report at *path*."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise EvidenceError(f"cannot read association report: {exc}") from exc
    if not isinstance(data, list):
        raise EvidenceError("association report must be a JSON array")

    associations: list[dict[str, Any]] = []
    for index, entry in enumerate(data):
        if not isinstance(entry, dict):
            raise EvidenceError(f"association report entry {index} is not an object")
        requirement_id = entry.get("requirement_id")
        status = entry.get("status")
        if not isinstance(requirement_id, str) or not requirement_id:
            raise EvidenceError(
                f"association report entry {index} has no requirement_id"
            )
        if not isinstance(status, str) or not status:
            raise EvidenceError(f"association report entry {index} has no status")

        association: dict[str, Any] = {
            "requirement_id": requirement_id,
            "status": status,
        }
        for field in ("feature", "uri", "scenario"):
            value = entry.get(field)
            if value is not None and not isinstance(value, str):
                raise EvidenceError(
                    f"association report entry {index} has non-string {field}"
                )
            association[field] = value or ""
        if not association["scenario"] and status != _MISSING_TEST_STATUS:
            raise EvidenceError(
                f"association report entry {index} has no scenario for status {status}"
            )
        associations.append(association)
    return associations


def _kill_process_group(proc: subprocess.Popen[Any]) -> None:
    """Terminate the process group, falling back to a single-process kill."""
    if _SUPPORTS_PROCESS_GROUPS:
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except OSError:
            # The group is already gone, this host's sandboxing
            # denies process-group signals outright, or any other
            # OS error occurred. Fall back to the single-process
            # kill so the wrapper itself is still reaped even
            # though descendants may survive.
            proc.kill()
    else:
        proc.kill()


def _run_wrapper(
    argv: list[str],
    repo_root: Path,
    timeout: float,
    post_kill_timeout: float | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run the Gherkin wrapper, killing its process group on timeout or interrupt.

    ``run_gherkin_tests.py`` starts ``go run`` descendants of its own, and
    ``go run`` itself starts the compiled binary as a further descendant.
    ``subprocess.run``'s timeout handling signals only the direct child, so a
    timed-out collection can leave those descendants running on the host
    until the job ends. Starting the wrapper in a new session puts it and
    every descendant it spawns in one process group, so a timeout or interrupt
    can terminate the whole group instead of only the wrapper (POSIX only; see
    ``_SUPPORTS_PROCESS_GROUPS``).
    """
    if post_kill_timeout is None:
        post_kill_timeout = _POST_KILL_TIMEOUT_SECONDS

    with subprocess.Popen(
        argv,
        cwd=str(repo_root),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        encoding="utf-8",
        errors="replace",
        start_new_session=_SUPPORTS_PROCESS_GROUPS,
    ) as proc:
        try:
            stdout, stderr = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            _kill_process_group(proc)
            try:
                stdout, stderr = proc.communicate(timeout=post_kill_timeout)
            except subprocess.TimeoutExpired as exc:
                # Descendants may still be holding the output pipes open
                # after a single-process kill. Close the pipe descriptors
                # so the reader does not hang indefinitely.
                for pipe in (proc.stdout, proc.stderr):
                    if pipe is not None:
                        try:
                            pipe.close()
                        except OSError:
                            pass
                if isinstance(exc.output, bytes):
                    stdout = exc.output.decode("utf-8", errors="replace")
                else:
                    stdout = exc.output or ""
                if isinstance(exc.stderr, bytes):
                    stderr = exc.stderr.decode("utf-8", errors="replace")
                else:
                    stderr = exc.stderr or ""
            raise subprocess.TimeoutExpired(
                argv, timeout, output=stdout, stderr=stderr
            ) from None
        except BaseException:
            _kill_process_group(proc)
            proc.wait()
            raise
        return subprocess.CompletedProcess(argv, proc.returncode, stdout, stderr)


def collect_associations(
    repo_root: Path,
    features: str,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Run the Gherkin suite and return associations plus collection status.

    ``run_gherkin_tests.py`` writes its association report only after tag
    extraction succeeds. Its exit status 1 represents failing scenarios, so a
    valid report at exit 1 is complete failing evidence rather than a
    collection error. Other non-zero statuses, a missing report, or malformed
    JSON are incomplete collection.
    """
    wrapper = repo_root / "scripts" / "run_gherkin_tests.py"
    with tempfile.TemporaryDirectory(prefix="protobot-evidence-") as tmp:
        report_path = Path(tmp) / "associations.json"
        try:
            completed = _run_wrapper(
                [
                    sys.executable,
                    str(wrapper),
                    "--features",
                    features,
                    "--out",
                    str(report_path),
                ],
                repo_root,
                _GHERKIN_TIMEOUT_SECONDS,
            )
        except (OSError, UnicodeError, subprocess.SubprocessError) as exc:
            return [], {
                "status": INCOMPLETE,
                "exit_code": None,
                "error": f"cannot run Gherkin tests: {exc}",
            }

        if not report_path.is_file():
            log = "\n".join(
                part.strip() for part in (completed.stdout, completed.stderr) if part
            )
            detail = f": {log[-2000:]}" if log else ""
            return [], {
                "status": INCOMPLETE,
                "exit_code": completed.returncode,
                "error": f"association report was not produced{detail}",
            }

        try:
            associations = _read_association_report(report_path)
        except EvidenceError as exc:
            return [], {
                "status": INCOMPLETE,
                "exit_code": completed.returncode,
                "error": str(exc),
            }

        if completed.returncode not in (0, 1):
            return associations, {
                "status": INCOMPLETE,
                "exit_code": completed.returncode,
                "error": "Gherkin collection exited with an unexpected status",
            }

        return associations, {
            "status": COMPLETE,
            "exit_code": completed.returncode,
            "error": None,
        }


def _requirement_status(test_statuses: list[str]) -> str:
    """Classify one requirement from its collected scenario statuses."""
    if not test_statuses:
        return UNTESTED

    statuses = set(test_statuses)
    if statuses & _FAILING_TEST_STATUSES:
        return FAILING
    if statuses & _INCOMPLETE_TEST_STATUSES:
        return INCOMPLETE
    if statuses == {_MISSING_TEST_STATUS}:
        return UNTESTED
    if _MISSING_TEST_STATUS in statuses:
        return INCOMPLETE
    if statuses & _SKIPPED_TEST_STATUSES:
        return SKIPPED
    if statuses == {"passed"}:
        return PASSING
    return INCOMPLETE


def build_requirements(
    active_ids: list[str],
    associations: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Build deterministic per-requirement evidence entries."""
    active = set(active_ids)
    statuses_by_requirement: dict[str, list[str]] = {
        requirement_id: [] for requirement_id in active_ids
    }
    tests_by_requirement: dict[str, list[dict[str, str]]] = {
        requirement_id: [] for requirement_id in active_ids
    }
    for association in associations:
        requirement_id = association["requirement_id"]
        if requirement_id not in active:
            continue
        scenario = association.get("scenario", "")
        status = association["status"]
        statuses_by_requirement[requirement_id].append(status)
        if not scenario:
            continue
        tests_by_requirement[requirement_id].append(
            {
                "feature": association.get("feature", ""),
                "uri": association.get("uri", ""),
                "scenario": scenario,
                "status": status,
            }
        )

    requirements: list[dict[str, Any]] = []
    for requirement_id in sorted(active_ids):
        tests = sorted(
            tests_by_requirement[requirement_id],
            key=lambda test: (test["uri"], test["scenario"], test["status"]),
        )
        requirements.append(
            {
                "requirement_id": requirement_id,
                "status": _requirement_status(statuses_by_requirement[requirement_id]),
                "tests": tests,
            }
        )
    return requirements


def make_report(
    commit_sha: str | None,
    active_ids: list[str],
    associations: list[dict[str, Any]],
    collection: dict[str, Any],
) -> dict[str, Any]:
    """Assemble the exact-SHA evidence report document."""
    requirements = build_requirements(active_ids, associations)
    if collection["status"] != COMPLETE:
        for requirement in requirements:
            requirement["status"] = INCOMPLETE

    counts = Counter(requirement["status"] for requirement in requirements)
    return {
        "schema_version": SCHEMA_VERSION,
        "commit_sha": commit_sha,
        "status": collection["status"],
        "collection": collection,
        "summary": {
            "active_requirements": len(requirements),
            "passing": counts[PASSING],
            "failing": counts[FAILING],
            "skipped": counts[SKIPPED],
            "untested": counts[UNTESTED],
            "incomplete": counts[INCOMPLETE],
        },
        "requirements": requirements,
    }


def generate_report(repo_root: Path, features: str) -> dict[str, Any]:
    """Collect inputs and generate one evidence report."""
    errors: list[str] = []
    try:
        commit_sha: str | None = read_commit_sha(repo_root, features)
    except EvidenceError as exc:
        commit_sha = None
        errors.append(str(exc))

    try:
        active_ids = discover_active_requirements(repo_root / "spec" / "requirements")
    except (EvidenceError, OSError, UnicodeError) as exc:
        active_ids = []
        errors.append(str(exc))

    if errors:
        collection = {
            "status": INCOMPLETE,
            "exit_code": None,
            "error": "; ".join(errors),
        }
        return make_report(commit_sha, active_ids, [], collection)

    associations, collection = collect_associations(repo_root, features)
    return make_report(commit_sha, active_ids, associations, collection)


def _write_report(report: dict[str, Any], out: Path) -> None:
    """Write *report* as deterministic, pretty-printed JSON."""
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=REPO_ROOT,
        help="repository checkout to report on (default: this script's repository)",
    )
    parser.add_argument(
        "--features",
        default="features",
        help=(
            "directory or .feature file passed to run_gherkin_tests.py "
            "(default: features)"
        ),
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help="write the evidence report here (default: <repo-root>/evidence-report.json)",
    )
    args = parser.parse_args(argv)

    repo_root = args.repo_root.resolve()
    out = args.out or (repo_root / "evidence-report.json")
    report = generate_report(repo_root, args.features)
    try:
        _write_report(report, out)
    except OSError as exc:
        sys.stderr.write(f"generate_evidence_report: failed writing {out}: {exc}\n")
        return 2

    summary = report["summary"]
    sys.stderr.write(
        "generate_evidence_report: "
        f"{report['status']} report at {out} for {report['commit_sha'] or 'unknown'} "
        f"({summary['passing']} passing, {summary['failing']} failing, "
        f"{summary['skipped']} skipped, {summary['untested']} untested, "
        f"{summary['incomplete']} incomplete)\n"
    )

    if report["status"] != COMPLETE:
        return 1
    if report["collection"]["exit_code"] not in (0, None):
        return 1
    if any(
        requirement["status"] in {FAILING, INCOMPLETE}
        for requirement in report["requirements"]
    ):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
