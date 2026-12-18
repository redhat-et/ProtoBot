"""Tests for the coordinator post-script (issue #369).

Exercises `.fullsend/scripts/post-protobot-coordinator.sh` against a local
git checkout and a fake `gh` CLI that serves canned GitHub API responses
and logs every call it receives, following the hermetic-fake-tool pattern
`scripts/test_pre_protobot_coordinator.py` already uses for the sibling
preflight pre-script.
"""

from __future__ import annotations

import itertools
import json
import os
import re
import subprocess
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path

if __package__:
    from scripts import host_tool, rehearse_gate
else:
    import host_tool
    import rehearse_gate

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / ".fullsend" / "scripts" / "post-protobot-coordinator.sh"
VALIDATE_PROPOSAL = REPO_ROOT / "scripts" / "validate_coordinator_proposal.py"
COORDINATOR_MUTATIONS = REPO_ROOT / "scripts" / "coordinator_mutations.py"
COORDINATOR_ADMISSION = REPO_ROOT / "scripts" / "coordinator_admission.py"
COORDINATOR_REDISPATCH = REPO_ROOT / "scripts" / "coordinator_redispatch.py"
PARSE_MANAGED_ISSUE_SCOPE = REPO_ROOT / "scripts" / "parse_managed_issue_scope.py"
VERIFY_SOURCE_EXCLUSIONS = REPO_ROOT / "scripts" / "verify_source_exclusions.py"

COVERS = (
    "scripts/coordinator_mutations.py",
    "scripts/validate_coordinator_proposal.py",
    "scripts/coordinator_admission.py",
    "scripts/coordinator_redispatch.py",
    "scripts/parse_managed_issue_scope.py",
)

REPO_SLUG = "octo/example"
STATUS_ISSUE = 705
MAIN_SHA = "a" * 40

# Dispatches on method + path. `gh api [--method M] <path> [flags...]` --
# every call this wrapper makes names the path as the first positional
# argument after an optional `--method`. Logs every invocation (and the
# content of any `key=@file` field) to FAKE_GH_LOG so a test can assert on
# what was sent without racing the real script's own temp-file cleanup.
FAKE_GH = r"""#!/usr/bin/env bash
set -euo pipefail
if [ -n "${FAKE_GH_LOG:-}" ]; then
  {
    printf '%s\n' "$*"
    prev=""
    for arg in "$@"; do
      is_field=0
      case "${prev}" in
        -F|--field)
          is_field=1
          ;;
      esac
      case "${arg}" in
        -F*|--field=*)
          is_field=1
          ;;
      esac
      if [ "${is_field}" -eq 1 ]; then
        case "${arg}" in
          *=@*)
            file="${arg#*=@}"
            echo "--- file: ${file} ---"
            cat "${file}" 2>/dev/null || true
            echo "--- end file ---"
            ;;
        esac
      fi
      prev="${arg}"
    done
  } >> "${FAKE_GH_LOG}"
fi
if [ "${1:-}" != "api" ]; then
  echo "fake gh: unsupported subcommand: ${1:-}" >&2
  exit 1
fi
shift
method="GET"
while [ $# -gt 0 ]; do
  case "$1" in
    --method)
      method="$2"
      shift 2
      ;;
    --paginate|--slurp)
      shift
      ;;
    --jq)
      shift 2
      ;;
    *)
      break
      ;;
  esac
done
path="${1:-}"
shift || true

if [ -n "${FAKE_GH_ADVERSARIAL_ERR:-}" ]; then
  printf '%b\n' "${FAKE_GH_ADVERSARIAL_ERR}" >&2
  exit 1
fi

case "${path}" in
  repos/*/commits/main)
    if [ -n "${FAKE_GH_MAIN_FAIL:-}" ]; then
      echo "fake gh: simulated commits/main failure" >&2
      exit 1
    fi
    if [ -n "${FAKE_GH_MAIN_FAIL_AFTER:-}" ]; then
      count=0
      if [ -f "${FAKE_GH_MAIN_CALLS_FILE}" ]; then
        count="$(cat "${FAKE_GH_MAIN_CALLS_FILE}")"
      fi
      count=$((count + 1))
      echo "${count}" > "${FAKE_GH_MAIN_CALLS_FILE}"
      if [ "${count}" -gt "${FAKE_GH_MAIN_FAIL_AFTER}" ]; then
        echo "fake gh: simulated commits/main failure on call ${count}" >&2
        exit 1
      fi
      if [ -n "${FAKE_GH_MAIN_SHA_LIST:-}" ]; then
        python3 -c "import sys; shas = sys.argv[1].split(','); idx = min(int(sys.argv[2]) - 1, len(shas) - 1); print(shas[idx])" "${FAKE_GH_MAIN_SHA_LIST}" "${count}"
      else
        cat "${FAKE_GH_MAIN_SHA_FILE}"
      fi
    elif [ -n "${FAKE_GH_MAIN_SHA_LIST:-}" ]; then
      count=0
      if [ -f "${FAKE_GH_MAIN_CALLS_FILE}" ]; then
        count="$(cat "${FAKE_GH_MAIN_CALLS_FILE}")"
      fi
      count=$((count + 1))
      echo "${count}" > "${FAKE_GH_MAIN_CALLS_FILE}"
      python3 -c "import sys; shas = sys.argv[1].split(','); idx = min(int(sys.argv[2]) - 1, len(shas) - 1); print(shas[idx])" "${FAKE_GH_MAIN_SHA_LIST}" "${count}"
    else
      cat "${FAKE_GH_MAIN_SHA_FILE}"
    fi
    ;;
  repos/*/pulls*)
    if [ -n "${FAKE_GH_PULLS_FAIL:-}" ]; then
      echo "fake gh: simulated pulls failure" >&2
      exit 1
    fi
    case "${path}" in
      *state=closed*)
        if [ -n "${FAKE_GH_CLOSED_PRS_FILE:-}" ] && [ -f "${FAKE_GH_CLOSED_PRS_FILE}" ]; then
          cat "${FAKE_GH_CLOSED_PRS_FILE}"
        else
          echo "[]"
        fi
        ;;
      *)
        if [ -n "${FAKE_GH_OPEN_PRS_FILE:-}" ] && [ -f "${FAKE_GH_OPEN_PRS_FILE}" ]; then
          cat "${FAKE_GH_OPEN_PRS_FILE}"
        else
          echo "[]"
        fi
        ;;
    esac
    ;;
  repos/*/actions/runs/*)
    if [ -n "${FAKE_GH_RUN_FAIL:-}" ]; then
      echo "fake gh: simulated run fetch failure" >&2
      exit 1
    fi
    run_id="${path##*/}"
    if ! [[ "${run_id}" =~ ^[0-9]+$ ]]; then
      echo "fake gh: unexpected actions run-by-id path: ${path}" >&2
      exit 1
    fi
    if [ -n "${FAKE_GH_CODER_RUN_FILE:-}" ] && [ -f "${FAKE_GH_CODER_RUN_FILE}" ]; then
      # The fixture is served for exactly the requested id: its embedded id
      # must equal the id parsed from the path, or callers would silently
      # observe a mismatched run.
      fixture_id="$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1], encoding="utf-8")).get("id"))' "${FAKE_GH_CODER_RUN_FILE}" 2>/dev/null || echo unparseable)"
      if [ "${fixture_id}" != "${run_id}" ]; then
        echo "fake gh: FAKE_GH_CODER_RUN_FILE fixture id ${fixture_id} does not match requested run id ${run_id}" >&2
        exit 1
      fi
      cat "${FAKE_GH_CODER_RUN_FILE}"
    else
      printf '{"id": %s, "name": "fullsend", "event": "issue_comment", "head_branch": "main", "status": "completed", "conclusion": "failure", "created_at": "2026-01-01T00:00:00Z", "updated_at": "2026-01-01T00:00:00Z"}\n' "${run_id}"
    fi
    ;;
  repos/*/actions/runs*)
    if [ -n "${FAKE_GH_RUNS_FAIL:-}" ]; then
      echo "fake gh: simulated runs failure" >&2
      exit 1
    fi
    case "${path}" in
      *status=in_progress*)
        if [ -n "${FAKE_GH_LIVE_RUNS_FILE:-}" ] && [ -f "${FAKE_GH_LIVE_RUNS_FILE}" ]; then
          cat "${FAKE_GH_LIVE_RUNS_FILE}"
        else
          echo "{\"workflow_runs\": []}"
        fi
        ;;
      *status=queued*)
        if [ -n "${FAKE_GH_QUEUED_RUNS_FILE:-}" ] && [ -f "${FAKE_GH_QUEUED_RUNS_FILE}" ]; then
          cat "${FAKE_GH_QUEUED_RUNS_FILE}"
        else
          echo "{\"workflow_runs\": []}"
        fi
        ;;
      *)
        echo "fake gh: unhandled actions runs path: ${path}" >&2
        exit 1
        ;;
    esac
    ;;
  repos/*/issues/*/labels/*)
    label="${path##*/}"
    if [ "${method}" = "DELETE" ] && [ "${label}" = "ready-to-code" ] && [ -n "${FAKE_GH_READY_TO_CODE_DELETE_FAIL:-}" ]; then
      echo "fake gh: simulated ready-to-code label delete failure" >&2
      exit 1
    fi
    for missing in ${FAKE_GH_ABSENT_LABELS:-}; do
      if [ "${label}" = "${missing}" ]; then
        echo "fake gh: label not found: ${label}" >&2
        exit 1
      fi
    done
    echo "{}"
    ;;
  repos/*/issues/*/labels)
    if [ "${method}" = "POST" ] && [ -n "${FAKE_GH_NEEDS_HUMAN_POST_FAIL:-}" ]; then
      for arg in "$@"; do
        case "${arg}" in
          *=needs-human)
            echo "fake gh: simulated needs-human label post failure" >&2
            exit 1
            ;;
        esac
      done
    fi
    if [ "${method}" = "POST" ] && [ -n "${FAKE_GH_READY_TO_CODE_POST_FAIL:-}" ]; then
      for arg in "$@"; do
        case "${arg}" in
          *=ready-to-code)
            echo "fake gh: simulated ready-to-code label post failure" >&2
            exit 1
            ;;
        esac
      done
    fi
    echo "[]"
    ;;
  repos/*/issues/*/comments*)
    rest="${path#repos/}"
    rest="${rest#*/}"
    rest="${rest#*/}"
    rest="${rest#issues/}"
    issue_number="${rest%%/*}"
    if [ "${method}" = "GET" ] && [ -n "${FAKE_GH_ISSUE_COMMENTS_DIR:-}" ] && [ -n "${FAKE_GH_COMMENTS_AFTER_FILE:-}" ]; then
      # Serve the "after" comments fixture instead of the base one once the
      # per-issue GET count reaches FAKE_GH_COMMENTS_AFTER_COUNT (default 2),
      # modeling a comment posted between two fetches of the same issue.
      counter_file="${FAKE_GH_ISSUE_COMMENTS_DIR}/.comments_get_${issue_number}"
      count=0
      if [ -f "${counter_file}" ]; then
        count="$(cat "${counter_file}")"
      fi
      count=$((count + 1))
      echo "${count}" > "${counter_file}"
      if [ "${count}" -ge "${FAKE_GH_COMMENTS_AFTER_COUNT:-2}" ]; then
        cat "${FAKE_GH_COMMENTS_AFTER_FILE}"
        exit 0
      fi
    fi
    if [ "${method}" = "GET" ]; then
      if [ -n "${FAKE_GH_COMMENTS_FAIL:-}" ]; then
        echo "fake gh: simulated comments failure" >&2
        exit 1
      fi
      if [ -n "${FAKE_GH_ISSUE_COMMENTS_DIR:-}" ] && [ -f "${FAKE_GH_ISSUE_COMMENTS_DIR}/comments_${issue_number}.json" ]; then
        cat "${FAKE_GH_ISSUE_COMMENTS_DIR}/comments_${issue_number}.json"
      elif [ -n "${FAKE_GH_ISSUE_COMMENTS_FILE:-}" ] && [ -f "${FAKE_GH_ISSUE_COMMENTS_FILE}" ]; then
        cat "${FAKE_GH_ISSUE_COMMENTS_FILE}"
      else
        echo "[]"
      fi
    else
      # Fail every comment POST except the status-issue summary comment,
      # so the abort-on-comment-failure path can be exercised without
      # breaking the final summary post.
      if [ -n "${FAKE_GH_ESCALATION_COMMENT_FAIL:-}" ] && [ "${issue_number:-}" != "${FAKE_GH_STATUS_ISSUE_NUMBER:-}" ]; then
        echo "fake gh: simulated escalation comment failure" >&2
        exit 1
      fi
      echo "{\"id\": 4242}"
    fi
    ;;
  repos/*/issues/*/events*)
    rest="${path#repos/}"
    rest="${rest#*/}"
    rest="${rest#*/}"
    rest="${rest#issues/}"
    issue_number="${rest%%/*}"
    if [ -n "${FAKE_GH_ISSUE_EVENTS_DIR:-}" ]; then
      if [ -f "${FAKE_GH_ISSUE_EVENTS_DIR}/events_${issue_number}.json" ]; then
        cat "${FAKE_GH_ISSUE_EVENTS_DIR}/events_${issue_number}.json"
      else
        echo "fake gh: events file missing for issue ${issue_number}" >&2
        exit 1
      fi
    elif [ -n "${FAKE_GH_ISSUE_EVENTS_FILE:-}" ]; then
      if [ -f "${FAKE_GH_ISSUE_EVENTS_FILE}" ]; then
        cat "${FAKE_GH_ISSUE_EVENTS_FILE}"
      else
        echo "fake gh: events file missing: ${FAKE_GH_ISSUE_EVENTS_FILE}" >&2
        exit 1
      fi
    else
      echo "[]"
    fi
    ;;
  repos/*/issues/comments/*)
    comment_id="${path##*/}"
    if [ "${method}" = "PATCH" ] && [ -n "${FAKE_GH_PATCH_FAIL:-}" ]; then
      echo "fake gh: simulated comment patch failure" >&2
      exit 1
    fi
    if [ "${method}" = "PATCH" ] && [ -n "${FAKE_GH_PATCH_FAIL_AFTER:-}" ]; then
      if [ -z "${FAKE_GH_PATCH_CALLS_FILE:-}" ]; then
        echo "fake gh: FAKE_GH_PATCH_CALLS_FILE must be set with FAKE_GH_PATCH_FAIL_AFTER" >&2
        exit 1
      fi
      count=0
      if [ -f "${FAKE_GH_PATCH_CALLS_FILE}" ]; then
        count="$(cat "${FAKE_GH_PATCH_CALLS_FILE}")"
      fi
      count=$((count + 1))
      echo "${count}" > "${FAKE_GH_PATCH_CALLS_FILE}"
      if [ "${count}" -gt "${FAKE_GH_PATCH_FAIL_AFTER}" ]; then
        echo "fake gh: simulated comment patch failure on call ${count}" >&2
        exit 1
      fi
    fi
    case "${method}" in
      PATCH|GET)
        echo "{\"id\": ${comment_id}}"
        ;;
      *)
        echo "{}"
        ;;
    esac
    ;;
  repos/*/issues/*)
    issue_number="${path##*/}"
    if [ "${method}" = "GET" ] && [ -n "${FAKE_GH_ISSUE_FAIL:-}" ] && [ "${issue_number}" != "${FAKE_GH_STATUS_ISSUE_NUMBER:-}" ]; then
      echo "fake gh: simulated issue read failure" >&2
      exit 1
    fi
    if [ "${method}" = "GET" ] && [ -n "${FAKE_GH_ISSUE_FAIL_AFTER:-}" ] && [ "${issue_number}" != "${FAKE_GH_STATUS_ISSUE_NUMBER:-}" ]; then
      counter_file="${FAKE_GH_ISSUE_FAIL_COUNT_FILE:?must be set with FAKE_GH_ISSUE_FAIL_AFTER}"
      count=0
      if [ -f "${counter_file}" ]; then
        count="$(cat "${counter_file}")"
      fi
      count=$((count + 1))
      echo "${count}" > "${counter_file}"
      if [ "${count}" -gt "${FAKE_GH_ISSUE_FAIL_AFTER}" ]; then
        echo "fake gh: simulated issue read failure" >&2
        exit 1
      fi
    fi
    if [ "${issue_number}" = "${FAKE_GH_STATUS_ISSUE_NUMBER:-}" ] && [ "${method}" = "GET" ]; then
      cat "${FAKE_GH_STATUS_ISSUE_FILE}"
    else
      for closed in ${FAKE_GH_CLOSED_ISSUES:-}; do
        if [ "${issue_number}" = "${closed}" ]; then
          echo "{\"number\": ${issue_number}, \"state\": \"closed\", \"labels\": [{\"name\": \"assignment-active\"}]}"
          exit 0
        fi
      done
      found=1
      for missing in ${FAKE_GH_MISSING_ISSUES:-}; do
        if [ "${issue_number}" = "${missing}" ]; then
          found=0
        fi
      done
      if [ "${found}" -eq 0 ]; then
        echo "fake gh: issue not found: ${issue_number}" >&2
        exit 1
      fi
      issue_labels='{"name": "assignment-active"}, {"name": "ready-to-code"}'
      if [ -n "${FAKE_GH_ISSUE_LABELS:-}" ]; then
        issue_labels="$(python3 -c 'import sys; print(", ".join(f"{{\"name\": \"{label}\"}}" for label in sys.argv[1].split(",") if label))' "${FAKE_GH_ISSUE_LABELS}")"
      fi
      echo "{\"number\": ${issue_number}, \"state\": \"open\", \"labels\": [${issue_labels}]}"
    fi
    ;;
  repos/*/issues)
    echo "{\"number\": 9999}"
    ;;
  *)
    echo "fake gh: unhandled path: ${path} (method=${method})" >&2
    exit 1
    ;;
esac
"""

HOST_TOOLS = ("bash", "cat", "git", "grep", "jq", "mktemp", "python3", "rm")

HERMETIC_GIT = {
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_SYSTEM": os.devnull,
}
IDENTITY = {
    "GIT_AUTHOR_NAME": "dev",
    "GIT_AUTHOR_EMAIL": "dev@example.com",
    "GIT_COMMITTER_NAME": "dev",
    "GIT_COMMITTER_EMAIL": "dev@example.com",
}


def _git(cwd: Path, *args: str) -> str:
    env = {**rehearse_gate.without_untrusted_variables(os.environ), **HERMETIC_GIT}
    for key, value in IDENTITY.items():
        env.setdefault(key, value)
    result = subprocess.run(
        ["git", *args], cwd=cwd, check=False, capture_output=True, text=True, env=env
    )
    if result.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {result.stderr}")
    return result.stdout.strip()


def _valid_proposal(**overrides: object) -> dict:
    proposal = {
        "schema_version": 1,
        "evaluated_main_sha": MAIN_SHA,
        "partial": False,
        "partial_reason": None,
        "reviewer_routing": [],
        "gap_accounting": [],
        "managed_issue_proposals": [],
        "unresolved_items": [],
    }
    proposal.update(overrides)
    return proposal


def _managed_issue(
    number: int,
    labels: list[str],
    requirements: list[str] | None = None,
    dependencies: list[int] | None = None,
    admission_marker: bool = False,
) -> dict:
    """Build an `open-issues.json` entry with a body admission can parse.

    `admission_marker` appends the marker admission writes into its own
    repair issues, as a repair issue admission itself created would carry.
    """
    deps = ", ".join(f"#{d}" for d in (dependencies or []))
    body = (
        "Intent: x\n"
        f"Requirements: {', '.join(requirements or [])}\n"
        f"Dependencies: {deps or 'none'}\n"
    )
    if admission_marker:
        body += "_(protobot-coordinator admission)_\n"
    return {
        "number": number,
        "title": f"issue {number}",
        "state": "open",
        "labels": labels,
        "pull_request": False,
        "body": body,
    }


def _complete_evidence_report(statuses: dict[str, str]) -> dict:
    return {
        "schema_version": 1,
        "status": "complete",
        "requirements": [
            {"requirement_id": req, "status": status}
            for req, status in statuses.items()
        ],
    }


def _managed_issue_active(
    number: int,
    labels: list[str] | None = None,
    requirements: list[str] | None = None,
    dependencies: list[int] | None = None,
    body_extra: str = "",
) -> dict:
    """Build an `open-issues.json` entry for a dispatched managed issue.

    Reuses `_managed_issue` for the body convention; `labels` defaults to
    the ordinary `assignment-active` + `ready-to-code` dispatch pair.
    """
    issue = _managed_issue(
        number,
        labels if labels is not None else ["assignment-active", "ready-to-code"],
        requirements=requirements,
        dependencies=dependencies,
    )
    if body_extra:
        issue["body"] += body_extra
    return issue


_MARKER_IDS = itertools.count(4100)


def _marker_comment(
    login: str,
    preflight: int,
    no_pr: int,
    last_run_id: str | None,
    created: str,
    updated: str,
    marker_id: int | None = None,
) -> dict:
    """Render a retry marker comment the way `read_retry_marker` sees it."""
    args = [
        "python3",
        str(COORDINATOR_REDISPATCH),
        "render-marker",
        "--preflight-retry-count",
        str(preflight),
        "--no-pr-retry-count",
        str(no_pr),
    ]
    if last_run_id is not None:
        args += ["--last-run-id", last_run_id]
    body = subprocess.run(args, check=True, capture_output=True, text=True).stdout
    return {
        "id": marker_id if marker_id is not None else next(_MARKER_IDS),
        "body": body,
        "user": {"login": login, "type": "Bot"},
        "created_at": created,
        "updated_at": updated,
    }


def _raw_marker_comment(
    body: str,
    login: str,
    created: str,
    updated: str,
    marker_id: int | None = None,
) -> dict:
    """Wrap a hand-written marker body (for malformed-marker tests)."""
    return {
        "id": marker_id if marker_id is not None else next(_MARKER_IDS),
        "body": body,
        "user": {"login": login, "type": "Bot"},
        "created_at": created,
        "updated_at": updated,
    }


def _iso(minutes_ago: float) -> str:
    return (datetime.now(UTC) - timedelta(minutes=minutes_ago)).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )


def _coder_status_comment(
    run_id: int,
    created_minutes_ago: float,
    terminal: bool = True,
    comment_id: int | None = None,
) -> dict:
    """Render the agent-status comment a dispatched coder run posts.

    `terminal` controls whether the comment also carries the
    `fullsend:status:terminal` line, which the runner adds once the run
    finishes; a non-terminal comment means the coder is still running.
    """
    body = f"<!-- fullsend:agent-status:{run_id} -->\n"
    if terminal:
        body += "<!-- fullsend:status:terminal -->\n"
    body += "fullsend: coder run status\n"
    return {
        "id": comment_id if comment_id is not None else next(_MARKER_IDS),
        "body": body,
        "user": {"login": "fullsend-ai-coder[bot]", "type": "Bot"},
        "created_at": _iso(created_minutes_ago),
        "updated_at": _iso(created_minutes_ago),
    }


def _completed_coder_run(
    run_id: int, conclusion: str, created_minutes_ago: float
) -> dict:
    """Render the Actions API payload for a completed dispatched coder run.

    The runner actually dispatches coder runs from the issue with
    `head_branch: main`; only the status comment ties a run to an issue.
    """
    return {
        "id": run_id,
        "name": "fullsend",
        "event": "issue_comment",
        "head_branch": "main",
        "status": "completed",
        "conclusion": conclusion,
        "created_at": _iso(created_minutes_ago),
        "updated_at": _iso(created_minutes_ago),
    }


def _patch_bodies(log_text: str, comment_id: int) -> list[str]:
    """Extract the body payloads of every PATCH to the given comment id.

    The fake `gh` logs `PATCH … -F body=@<file>` followed by the file's
    contents between `--- file: <path> ---` and `--- end file ---`.
    """
    pattern = re.compile(
        rf"PATCH repos/{re.escape(REPO_SLUG)}/issues/comments/{comment_id}[^\n]*\n"
        r"--- file: \S+ ---\n(.*?)\n--- end file ---",
        re.DOTALL,
    )
    return pattern.findall(log_text)


class _CoordinatorPostScriptFixture(unittest.TestCase):
    """Shared hermetic checkout, fake `gh` CLI, and env plumbing.

    Holds no `test_*` methods itself; `CoordinatorPostScriptTests` and
    `CoordinatorAdmissionIntegrationTests` each subclass it directly (not
    each other) so neither pulls in the other's test methods.
    """

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        tmp = Path(self._tmp.name)

        self.target = tmp / "target-repo"
        self.target.mkdir()
        _git(self.target, "init", "-q", "-b", "main")
        (self.target / "scripts").mkdir()
        for name, src in (
            ("validate_coordinator_proposal.py", VALIDATE_PROPOSAL),
            ("coordinator_mutations.py", COORDINATOR_MUTATIONS),
            ("coordinator_admission.py", COORDINATOR_ADMISSION),
            ("coordinator_redispatch.py", COORDINATOR_REDISPATCH),
            ("parse_managed_issue_scope.py", PARSE_MANAGED_ISSUE_SCOPE),
            ("verify_source_exclusions.py", VERIFY_SOURCE_EXCLUSIONS),
        ):
            (self.target / "scripts" / name).write_text(
                src.read_text(encoding="utf-8"), encoding="utf-8"
            )
        (self.target / "README.md").write_text("placeholder\n", encoding="utf-8")
        _git(self.target, "add", "-A")
        _git(self.target, "commit", "-q", "-m", "initial")

        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        snapshot_dir.mkdir()
        self._write_snapshot(snapshot_dir)

        self.output_dir = tmp / "output"
        self.output_dir.mkdir()
        self._write_proposal(_valid_proposal())

        bin_dir = tmp / "bin"
        bin_dir.mkdir()
        for tool in HOST_TOOLS:
            (bin_dir / tool).symlink_to(host_tool.require_host_binary(tool))
        (bin_dir / "gh").write_text(FAKE_GH)
        (bin_dir / "gh").chmod(0o755)

        self.main_calls_file = tmp / "main_calls.txt"
        self.fixtures = tmp / "fixtures"
        self.fixtures.mkdir()
        self.gh_log = tmp / "gh.log"
        self.gh_log.write_text("")
        (self.fixtures / "main_sha").write_text(MAIN_SHA, encoding="utf-8")
        self._write_status_issue(state="open")

        self.env = {
            **rehearse_gate.without_untrusted_variables(os.environ),
            **IDENTITY,
            **HERMETIC_GIT,
            "PATH": str(bin_dir),
            "REPO_DIR": str(self.target),
            "GITHUB_REPOSITORY": REPO_SLUG,
            "GH_TOKEN": "fake-write-token",
            "FULLSEND_OUTPUT_DIR": str(self.output_dir),
            "FULLSEND_COORDINATOR_STATUS_ISSUE": str(STATUS_ISSUE),
            "FAKE_GH_LOG": str(self.gh_log),
            "FAKE_GH_MAIN_SHA_FILE": str(self.fixtures / "main_sha"),
            "FAKE_GH_MAIN_CALLS_FILE": str(self.main_calls_file),
            "FAKE_GH_STATUS_ISSUE_FILE": str(self.fixtures / "status_issue.json"),
            "FAKE_GH_STATUS_ISSUE_NUMBER": str(STATUS_ISSUE),
        }
        for name in (
            "GITHUB_ACTIONS",
            "GITHUB_TOKEN",
            "FULLSEND_VALIDATED_ITERATION_DIR",
        ):
            self.env.pop(name, None)
        # `FULLSEND_OUTPUT_DIR` is already pinned to `self.output_dir` by the
        # literal key above, which overrides whatever `os.environ` (spread
        # via `without_untrusted_variables`) carries. `without_untrusted_variables`
        # does not scrub `FULLSEND_VALIDATED_ITERATION_DIR`, and this
        # suite's own fs-code sandbox sets it once output validation passes
        # (issue #971's second regression): popped above so every test's
        # proposal-resolution path is hermetic and a test that wants it set
        # does so explicitly via `extra` kwargs on `_run()`.

    def _write_snapshot(
        self,
        snapshot_dir: Path,
        main_sha: str = MAIN_SHA,
        status_issue_number: int = STATUS_ISSUE,
        open_issues: list[dict] | None = None,
        open_pull_requests: list[dict] | None = None,
        live_runs: list[dict] | None = None,
        evidence_report: dict | None = None,
        source_ask_inventory: list[dict] | None = None,
    ) -> None:
        (snapshot_dir / "snapshot.json").write_text(
            json.dumps(
                {
                    "main_sha": main_sha,
                    "status_issue_number": status_issue_number,
                    "generated_at": "2026-01-01T00:00:00Z",
                }
            ),
            encoding="utf-8",
        )
        (snapshot_dir / "open-issues.json").write_text(
            json.dumps(open_issues or []), encoding="utf-8"
        )
        (snapshot_dir / "open-pull-requests.json").write_text(
            json.dumps(open_pull_requests or []), encoding="utf-8"
        )
        (snapshot_dir / "live-runs.json").write_text(
            json.dumps(live_runs or []), encoding="utf-8"
        )
        (snapshot_dir / "evidence-report.json").write_text(
            json.dumps(evidence_report if evidence_report is not None else {}),
            encoding="utf-8",
        )
        (snapshot_dir / "review-comments.json").write_text("[]", encoding="utf-8")
        if source_ask_inventory is not None:
            (snapshot_dir / "source-ask-inventory.json").write_text(
                json.dumps(source_ask_inventory), encoding="utf-8"
            )
        (snapshot_dir / "state-digest.txt").write_text(
            "sha256:" + "b" * 64, encoding="utf-8"
        )

    def _write_proposal(self, proposal: dict) -> None:
        (self.output_dir / "agent-result.json").write_text(
            json.dumps(proposal), encoding="utf-8"
        )

    def _write_status_issue(
        self, state: str = "open", is_pull_request: bool = False
    ) -> None:
        payload: dict[str, object] = {
            "number": STATUS_ISSUE,
            "state": state,
            "title": "status",
        }
        if is_pull_request:
            payload["pull_request"] = {"url": "x"}
        (self.fixtures / "status_issue.json").write_text(
            json.dumps(payload), encoding="utf-8"
        )

    def _run(self, **extra: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [host_tool.require_host_binary("bash"), str(SCRIPT)],
            cwd=self.target,
            env={**self.env, **extra},
            capture_output=True,
            text=True,
            check=False,
        )

    def _gh_log_text(self) -> str:
        return self.gh_log.read_text(encoding="utf-8")


class CoordinatorPostScriptTests(_CoordinatorPostScriptFixture):
    # -- happy path -----------------------------------------------------

    def test_empty_proposal_posts_only_the_status_comment(self) -> None:
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        log = self._gh_log_text()
        self.assertIn(f"repos/{REPO_SLUG}/issues/{STATUS_ISSUE}/comments", log)
        self.assertIn("protobot-coordinator:state-digest:sha256:" + "b" * 64, log)
        # No issue was created or relabeled when the proposal is empty.
        self.assertNotIn(f"POST repos/{REPO_SLUG}/issues ", log)

    def test_create_action_posts_a_new_issue(self) -> None:
        proposal = _valid_proposal(
            managed_issue_proposals=[
                {
                    "action": "create",
                    "issue": None,
                    "intent": "Cover REQ-API-00009",
                    "requirements": ["REQ-API-00009"],
                    "dependencies": [],
                    "coordination_label": "queued",
                    "evidence_links": [],
                    "rationale": "grounded",
                }
            ]
        )
        self._write_proposal(proposal)
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        log = self._gh_log_text()
        self.assertIn(f"POST repos/{REPO_SLUG}/issues ", log)
        self.assertIn("REQ-API-00009", log)

    # -- fail closed on schema/precondition errors ------------------------

    def test_invalid_schema_fails_closed_with_zero_mutations(self) -> None:
        self._write_proposal({"schema_version": 2})
        result = self._run()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("schema validation", result.stderr)
        log = self._gh_log_text()
        # The status issue's own live re-verification (a read) is allowed;
        # no mutating call may have happened.
        self.assertNotIn("POST ", log)
        self.assertNotIn("PATCH ", log)
        self.assertNotIn("DELETE ", log)
        self.assertNotIn(f"POST repos/{REPO_SLUG}/issues/123/comments", log)

    def test_proposal_targeting_status_issue_fails_closed_with_zero_mutations(
        self,
    ) -> None:
        proposal = _valid_proposal(
            managed_issue_proposals=[
                {
                    "action": "relabel",
                    "issue": STATUS_ISSUE,
                    "coordination_label": "needs-replan",
                    "rationale": "should never be allowed",
                }
            ]
        )
        self._write_proposal(proposal)
        result = self._run()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("precondition checks", result.stderr)
        log = self._gh_log_text()
        # The only calls made before precondition checking are the status
        # issue's own live re-verification GET -- never a mutation.
        self.assertNotIn("POST ", log)
        self.assertNotIn("PATCH ", log)
        self.assertNotIn("DELETE ", log)
        self.assertNotIn(f"POST repos/{REPO_SLUG}/issues/123/comments", log)

    def test_missing_proposal_file_fails_closed(self) -> None:
        (self.output_dir / "agent-result.json").unlink()
        result = self._run()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("No coordinator proposal found", result.stderr)

    # -- proposal resolution fallback (issue #971) -------------------------

    def test_proposal_resolved_from_validated_iteration_dir_when_output_dir_unset(
        self,
    ) -> None:
        env = dict(self.env)
        del env["FULLSEND_OUTPUT_DIR"]
        validated_dir = self.target / "validated-iteration"
        validated_dir.mkdir()
        (validated_dir / "agent-result.json").write_text(
            json.dumps(_valid_proposal()), encoding="utf-8"
        )
        env["FULLSEND_VALIDATED_ITERATION_DIR"] = str(validated_dir)
        result = subprocess.run(
            [host_tool.require_host_binary("bash"), str(SCRIPT)],
            cwd=self.target,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_validated_iteration_dir_missing_proposal_fails_closed_without_glob_fallback(
        self,
    ) -> None:
        # Step 2 is set but its agent-result.json is absent: this fails
        # closed immediately, even though a step-3 iteration-*/output
        # candidate exists under cwd -- a misconfigured
        # FULLSEND_VALIDATED_ITERATION_DIR must not be silently masked by an
        # unrelated iteration directory (see the resolution-order comment in
        # post-protobot-coordinator.sh).
        env = dict(self.env)
        del env["FULLSEND_OUTPUT_DIR"]
        env["FULLSEND_VALIDATED_ITERATION_DIR"] = str(self.target / "nonexistent")
        iteration_output = self.target / "iteration-1" / "output"
        iteration_output.mkdir(parents=True)
        (iteration_output / "agent-result.json").write_text(
            json.dumps(_valid_proposal()), encoding="utf-8"
        )
        result = subprocess.run(
            [host_tool.require_host_binary("bash"), str(SCRIPT)],
            cwd=self.target,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("No coordinator proposal found", result.stderr)

    def test_fallback_to_newest_iteration_output_glob_when_both_unset(self) -> None:
        env = dict(self.env)
        del env["FULLSEND_OUTPUT_DIR"]
        env.pop("FULLSEND_VALIDATED_ITERATION_DIR", None)
        iteration_output = self.target / "iteration-1" / "output"
        iteration_output.mkdir(parents=True)
        (iteration_output / "agent-result.json").write_text(
            json.dumps(_valid_proposal()), encoding="utf-8"
        )
        result = subprocess.run(
            [host_tool.require_host_binary("bash"), str(SCRIPT)],
            cwd=self.target,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_missing_proposal_in_all_search_locations_fails_closed(self) -> None:
        env = dict(self.env)
        del env["FULLSEND_OUTPUT_DIR"]
        env.pop("FULLSEND_VALIDATED_ITERATION_DIR", None)
        result = subprocess.run(
            [host_tool.require_host_binary("bash"), str(SCRIPT)],
            cwd=self.target,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("cannot locate", result.stderr.lower())

    def test_missing_token_fails_closed(self) -> None:
        env = dict(self.env)
        del env["GH_TOKEN"]
        result = subprocess.run(
            [host_tool.require_host_binary("bash"), str(SCRIPT)],
            cwd=self.target,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("write-privileged GitHub token", result.stderr)

    # -- status issue exclusion, re-verified live --------------------------

    def test_closed_status_issue_fails_closed(self) -> None:
        self._write_status_issue(state="closed")
        result = self._run()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("not open", result.stderr)

    def test_status_issue_that_is_a_pull_request_fails_closed(self) -> None:
        self._write_status_issue(is_pull_request=True)
        result = self._run()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("pull request", result.stderr)

    def test_malformed_status_issue_variable_fails_closed(self) -> None:
        result = self._run(FULLSEND_COORDINATOR_STATUS_ISSUE="owner/other#9")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("FULLSEND_COORDINATOR_STATUS_ISSUE", result.stderr)

    # -- restricted to issues; never pull requests -------------------------

    def test_gh_issue_api_rejects_a_pull_request_path(self) -> None:
        """The restricted API helper refuses anything outside the issues allowlist."""
        source = SCRIPT.read_text(encoding="utf-8")
        match = re.search(r"gh_issue_api\(\) \{.*?\n\}\n", source, re.DOTALL)
        self.assertIsNotNone(match, "could not find gh_issue_api() in the post-script")
        harness = (
            "#!/usr/bin/env bash\nset -euo pipefail\n"
            + 'log_error() { echo "error: $*" >&2; }\n'
            + match.group(0)
            + '\ngh_issue_api "$@"\n'
        )
        harness_path = self.target / "harness.sh"
        harness_path.write_text(harness, encoding="utf-8")
        harness_path.chmod(0o755)
        result = subprocess.run(
            [
                host_tool.require_host_binary("bash"),
                str(harness_path),
                "DELETE",
                f"repos/{REPO_SLUG}/pulls/5",
            ],
            cwd=self.target,
            env={**self.env, "PATH": self.env["PATH"]},
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("issues allowlist", result.stderr)

        allowed = subprocess.run(
            [
                host_tool.require_host_binary("bash"),
                str(harness_path),
                "POST",
                f"repos/{REPO_SLUG}/issues/{STATUS_ISSUE}/comments",
                "-f",
                "body=hi",
            ],
            cwd=self.target,
            env={**self.env, "PATH": self.env["PATH"]},
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(allowed.returncode, 0, allowed.stderr)

    # -- closure: main HEAD recheck and settled verification ---------------

    def test_supersede_closes_when_settled_and_main_unchanged(self) -> None:
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self._write_snapshot(
            snapshot_dir,
            open_issues=[
                {
                    "number": 42,
                    "title": "old",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": False,
                }
            ],
        )
        proposal = _valid_proposal(
            managed_issue_proposals=[
                {
                    "action": "supersede",
                    "issue": 42,
                    "coordination_label": "superseded",
                    "replacement_issues": [43],
                    "rationale": "replaced by #43",
                }
            ]
        )
        self._write_proposal(proposal)
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        log = self._gh_log_text()
        self.assertIn(f"PATCH repos/{REPO_SLUG}/issues/42 ", log)
        self.assertIn("state=closed", log)
        self.assertIn(f"repos/{REPO_SLUG}/issues/42/comments", log)
        self.assertIn(f"repos/{REPO_SLUG}/issues/42/labels", log)
        self.assertIn("superseded", log)
        self.assertIn(MAIN_SHA, log)

    def test_supersede_defers_when_main_advanced(self) -> None:
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self._write_snapshot(
            snapshot_dir,
            open_issues=[
                {
                    "number": 42,
                    "title": "old",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": False,
                }
            ],
        )
        proposal = _valid_proposal(
            managed_issue_proposals=[
                {
                    "action": "supersede",
                    "issue": 42,
                    "coordination_label": "superseded",
                    "replacement_issues": [43],
                    "rationale": "replaced by #43",
                }
            ]
        )
        self._write_proposal(proposal)
        (self.fixtures / "main_sha").write_text("f" * 40, encoding="utf-8")
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        log = self._gh_log_text()
        self.assertNotIn(f"PATCH repos/{REPO_SLUG}/issues/42 ", log)
        self.assertIn("main advanced", result.stdout)

    def test_supersede_defers_when_replacement_issue_missing(self) -> None:
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self._write_snapshot(
            snapshot_dir,
            open_issues=[
                {
                    "number": 42,
                    "title": "old",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": False,
                }
            ],
        )
        proposal = _valid_proposal(
            managed_issue_proposals=[
                {
                    "action": "supersede",
                    "issue": 42,
                    "coordination_label": "superseded",
                    "replacement_issues": [43],
                    "rationale": "replaced by #43",
                }
            ]
        )
        self._write_proposal(proposal)
        result = self._run(FAKE_GH_MISSING_ISSUES="43")
        self.assertEqual(result.returncode, 0, result.stderr)
        log = self._gh_log_text()
        self.assertNotIn(f"PATCH repos/{REPO_SLUG}/issues/42 ", log)
        self.assertIn("does not exist", result.stderr)
        # The relabel to 'superseded' must not apply when replacement issues are missing.
        self.assertNotIn(f"repos/{REPO_SLUG}/issues/42/labels", log)

    def test_apply_defers_with_zero_mutations_when_main_advanced(self) -> None:
        proposal = _valid_proposal(
            managed_issue_proposals=[
                {
                    "action": "create",
                    "issue": None,
                    "intent": "Cover REQ-API-00009",
                    "requirements": ["REQ-API-00009"],
                    "dependencies": [],
                    "coordination_label": "queued",
                    "evidence_links": [],
                    "rationale": "grounded",
                }
            ]
        )
        self._write_proposal(proposal)
        (self.fixtures / "main_sha").write_text("f" * 40, encoding="utf-8")
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("main advanced", result.stdout)
        log = self._gh_log_text()
        self.assertNotIn(f"POST repos/{REPO_SLUG}/issues ", log)

    def test_supersede_includes_reviewer_adequacy_link(self) -> None:
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self._write_snapshot(
            snapshot_dir,
            open_issues=[
                {
                    "number": 42,
                    "title": "old",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": False,
                },
                {
                    "number": 43,
                    "title": "new",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": False,
                },
            ],
        )
        proposal = _valid_proposal(
            managed_issue_proposals=[
                {
                    "action": "supersede",
                    "issue": 42,
                    "coordination_label": "superseded",
                    "replacement_issues": [43],
                    "rationale": "replaced by #43",
                }
            ],
            reviewer_routing=[
                {
                    "token": "review-bad-plan",
                    "pull_request": 778,
                    "review_comment_url": "https://example/review/adequacy-1",
                    "managed_issue": 42,
                    "replan_summary": "plan needs update",
                }
            ],
        )
        self._write_proposal(proposal)
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        log = self._gh_log_text()
        self.assertIn("Reviewer links: https://example/review/adequacy-1", log)

    def test_supersede_defers_when_main_advances_during_execution(self) -> None:
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self._write_snapshot(
            snapshot_dir,
            open_issues=[
                {
                    "number": 42,
                    "title": "old",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": False,
                }
            ],
        )
        proposal = _valid_proposal(
            managed_issue_proposals=[
                {
                    "action": "supersede",
                    "issue": 42,
                    "coordination_label": "superseded",
                    "replacement_issues": [43],
                    "rationale": "replaced by #43",
                }
            ]
        )
        self._write_proposal(proposal)
        advanced_sha = "f" * 40
        result = self._run(
            FAKE_GH_MAIN_SHA_LIST=f"{MAIN_SHA},{advanced_sha}",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        log = self._gh_log_text()
        self.assertNotIn(f"PATCH repos/{REPO_SLUG}/issues/42 ", log)
        self.assertIn("main advanced", result.stdout)

    def test_supersede_defers_when_live_pr_in_progress(self) -> None:
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self._write_snapshot(
            snapshot_dir,
            open_issues=[
                {
                    "number": 42,
                    "title": "old",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": False,
                }
            ],
        )
        proposal = _valid_proposal(
            managed_issue_proposals=[
                {
                    "action": "supersede",
                    "issue": 42,
                    "coordination_label": "superseded",
                    "replacement_issues": [43],
                    "rationale": "replaced by #43",
                }
            ]
        )
        self._write_proposal(proposal)
        prs_file = self.fixtures / "open_prs.json"
        prs_file.write_text(
            json.dumps([{"head": {"ref": "agent/42-fix"}}]),
            encoding="utf-8",
        )
        result = self._run(FAKE_GH_OPEN_PRS_FILE=str(prs_file))
        self.assertEqual(result.returncode, 0, result.stderr)
        log = self._gh_log_text()
        self.assertNotIn(f"PATCH repos/{REPO_SLUG}/issues/42 ", log)
        self.assertIn("unsettled", result.stdout)

    def test_supersede_defers_when_live_run_in_progress(self) -> None:
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self._write_snapshot(
            snapshot_dir,
            open_issues=[
                {
                    "number": 42,
                    "title": "old",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": False,
                }
            ],
        )
        proposal = _valid_proposal(
            managed_issue_proposals=[
                {
                    "action": "supersede",
                    "issue": 42,
                    "coordination_label": "superseded",
                    "replacement_issues": [43],
                    "rationale": "replaced by #43",
                }
            ]
        )
        self._write_proposal(proposal)
        runs_file = self.fixtures / "live_runs.json"
        runs_file.write_text(
            json.dumps({"workflow_runs": [{"id": 101, "head_branch": "agent/42-fix"}]}),
            encoding="utf-8",
        )
        result = self._run(FAKE_GH_LIVE_RUNS_FILE=str(runs_file))
        self.assertEqual(result.returncode, 0, result.stderr)
        log = self._gh_log_text()
        self.assertNotIn(f"PATCH repos/{REPO_SLUG}/issues/42 ", log)
        self.assertIn("unsettled", result.stdout)

    def test_supersede_defers_when_replacement_issue_has_live_run(self) -> None:
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self._write_snapshot(
            snapshot_dir,
            open_issues=[
                {
                    "number": 42,
                    "title": "old",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": False,
                }
            ],
        )
        proposal = _valid_proposal(
            managed_issue_proposals=[
                {
                    "action": "supersede",
                    "issue": 42,
                    "coordination_label": "superseded",
                    "replacement_issues": [43],
                    "rationale": "replaced by #43",
                }
            ]
        )
        self._write_proposal(proposal)
        runs_file = self.fixtures / "live_runs.json"
        runs_file.write_text(
            json.dumps({"workflow_runs": [{"id": 102, "head_branch": "agent/43-new"}]}),
            encoding="utf-8",
        )
        result = self._run(FAKE_GH_LIVE_RUNS_FILE=str(runs_file))
        self.assertEqual(result.returncode, 0, result.stderr)
        log = self._gh_log_text()
        self.assertNotIn(f"PATCH repos/{REPO_SLUG}/issues/42 ", log)
        self.assertIn("unsettled", result.stdout)

    def test_apply_defers_when_main_head_api_fails(self) -> None:
        proposal = _valid_proposal(
            managed_issue_proposals=[
                {
                    "action": "create",
                    "issue": None,
                    "intent": "Cover REQ-API-00009",
                    "requirements": ["REQ-API-00009"],
                    "dependencies": [],
                    "coordination_label": "queued",
                    "evidence_links": [],
                    "rationale": "needed",
                }
            ]
        )
        self._write_proposal(proposal)
        result = self._run(FAKE_GH_MAIN_FAIL="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        log = self._gh_log_text()
        self.assertNotIn(f"POST repos/{REPO_SLUG}/issues ", log)
        self.assertIn(
            "Could not verify current main HEAD before applying mutations",
            result.stderr,
        )

    def test_supersede_defers_when_candidate_main_head_api_fails(self) -> None:
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self._write_snapshot(
            snapshot_dir,
            open_issues=[
                {
                    "number": 42,
                    "title": "old",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": False,
                }
            ],
        )
        proposal = _valid_proposal(
            managed_issue_proposals=[
                {
                    "action": "supersede",
                    "issue": 42,
                    "coordination_label": "superseded",
                    "replacement_issues": [43],
                    "rationale": "replaced by #43",
                }
            ]
        )
        self._write_proposal(proposal)
        result = self._run(FAKE_GH_MAIN_FAIL_AFTER="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        log = self._gh_log_text()
        self.assertNotIn(f"PATCH repos/{REPO_SLUG}/issues/42 ", log)
        self.assertNotIn(f"repos/{REPO_SLUG}/issues/42/labels", log)
        self.assertIn("API verification failures", log)
        self.assertIn("Candidate #42: main HEAD verification API error", log)

    def test_supersede_defers_when_pulls_api_fails(self) -> None:
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self._write_snapshot(
            snapshot_dir,
            open_issues=[
                {
                    "number": 42,
                    "title": "old",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": False,
                }
            ],
        )
        proposal = _valid_proposal(
            managed_issue_proposals=[
                {
                    "action": "supersede",
                    "issue": 42,
                    "coordination_label": "superseded",
                    "replacement_issues": [43],
                    "rationale": "replaced by #43",
                }
            ]
        )
        self._write_proposal(proposal)
        result = self._run(FAKE_GH_PULLS_FAIL="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        log = self._gh_log_text()
        self.assertNotIn(f"PATCH repos/{REPO_SLUG}/issues/42 ", log)
        self.assertNotIn(f"repos/{REPO_SLUG}/issues/42/labels", log)
        self.assertIn("API verification failures", log)
        self.assertIn("open pull requests query failed", log)

    def test_supersede_defers_when_runs_api_fails(self) -> None:
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self._write_snapshot(
            snapshot_dir,
            open_issues=[
                {
                    "number": 42,
                    "title": "old",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": False,
                }
            ],
        )
        proposal = _valid_proposal(
            managed_issue_proposals=[
                {
                    "action": "supersede",
                    "issue": 42,
                    "coordination_label": "superseded",
                    "replacement_issues": [43],
                    "rationale": "replaced by #43",
                }
            ]
        )
        self._write_proposal(proposal)
        result = self._run(FAKE_GH_RUNS_FAIL="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        log = self._gh_log_text()
        self.assertNotIn(f"PATCH repos/{REPO_SLUG}/issues/42 ", log)
        self.assertNotIn(f"repos/{REPO_SLUG}/issues/42/labels", log)
        self.assertIn("API verification failures", log)
        self.assertIn("in-flight workflow runs query failed", log)

    def test_supersede_defers_when_open_pr_on_paginated_second_page(self) -> None:
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self._write_snapshot(
            snapshot_dir,
            open_issues=[
                {
                    "number": 42,
                    "title": "old",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": False,
                }
            ],
        )
        proposal = _valid_proposal(
            managed_issue_proposals=[
                {
                    "action": "supersede",
                    "issue": 42,
                    "coordination_label": "superseded",
                    "replacement_issues": [43],
                    "rationale": "replaced by #43",
                }
            ]
        )
        self._write_proposal(proposal)
        prs_file = self.fixtures / "prs_paginated.json"
        prs_file.write_text(
            json.dumps([{"number": 999, "head": {"ref": "agent/something"}}])
            + "\n"
            + json.dumps([{"number": 100, "head": {"ref": "agent/42-fix"}}]),
            encoding="utf-8",
        )
        result = self._run(FAKE_GH_OPEN_PRS_FILE=str(prs_file))
        self.assertEqual(result.returncode, 0, result.stderr)
        log = self._gh_log_text()
        self.assertNotIn(f"PATCH repos/{REPO_SLUG}/issues/42 ", log)
        self.assertNotIn(f"repos/{REPO_SLUG}/issues/42/labels", log)
        self.assertIn("Deferring closure of #42", result.stdout)

    def test_body_payload_contains_file_content_not_literal_path(self) -> None:
        proposal = _valid_proposal(
            managed_issue_proposals=[
                {
                    "action": "create",
                    "issue": None,
                    "intent": "Cover REQ-API-00009",
                    "requirements": ["REQ-API-00009"],
                    "dependencies": [],
                    "coordination_label": "queued",
                    "evidence_links": [],
                    "rationale": "grounded",
                }
            ]
        )
        self._write_proposal(proposal)
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        log = self._gh_log_text()
        self.assertIn("-F body=@", log)
        self.assertNotIn("-f body=@", log)
        self.assertIn("REQ-API-00009", log)
        self.assertIn("protobot-coordinator:state-digest", log)

    def test_log_error_sanitizes_ansi_escapes_and_workflow_commands(self) -> None:
        adversarial_err = (
            r"\x1b[31mSimulated Error\x1b[0m\n::error::injected workflow command"
        )
        result = self._run(FAKE_GH_ADVERSARIAL_ERR=adversarial_err)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("\x1b", result.stderr)
        self.assertNotIn("\n::error::", result.stderr)
        lines = [line.strip() for line in result.stderr.splitlines()]
        self.assertFalse(any(line.startswith("::error::injected") for line in lines))
        self.assertIn("Simulated Error", result.stderr)


class CoordinatorAdmissionIntegrationTests(_CoordinatorPostScriptFixture):
    """Exercises admission (issue #370) through the real post-script.

    Shares `setUp` and helpers with `CoordinatorPostScriptTests` via
    `_CoordinatorPostScriptFixture` so the fake `gh` CLI, hermetic checkout,
    and env plumbing are identical, without inheriting its test methods.
    """

    def test_queued_issue_is_admitted_with_an_empty_proposal(self) -> None:
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self._write_snapshot(
            snapshot_dir,
            open_issues=[_managed_issue(1, ["queued"], requirements=["REQ-AAA-00001"])],
        )
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        log = self._gh_log_text()
        self.assertIn(
            f"POST repos/{REPO_SLUG}/issues/1/labels -f labels[]=assignment-active",
            log,
        )
        self.assertIn(
            f"POST repos/{REPO_SLUG}/issues/1/labels -f labels[]=ready-to-code", log
        )

    def test_admission_does_not_dispatch_an_issue_the_proposal_also_targets(
        self,
    ) -> None:
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self._write_snapshot(
            snapshot_dir,
            open_issues=[
                _managed_issue(42, ["queued"], requirements=["REQ-AAA-00001"])
            ],
        )
        proposal = _valid_proposal(
            managed_issue_proposals=[
                {
                    "action": "relabel",
                    "issue": 42,
                    "coordination_label": "needs-replan",
                    "rationale": "replanning",
                }
            ]
        )
        self._write_proposal(proposal)
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        log = self._gh_log_text()
        self.assertNotIn("labels[]=ready-to-code", log)
        self.assertNotIn("labels[]=assignment-active", log)
        self.assertIn("labels[]=needs-replan", log)

    def test_schema_invalid_proposal_does_not_suppress_admission(self) -> None:
        """T1: the admission skip list is read only after schema validation.

        A proposal that fails the strict schema but targets #42 must not
        suppress admission of #42; admission acts on the staged GitHub
        state alone and the invalid proposal is not trusted for skipping.
        """
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self._write_snapshot(
            snapshot_dir,
            open_issues=[
                _managed_issue(42, ["queued"], requirements=["REQ-AAA-00001"])
            ],
        )
        self._write_proposal({"schema_version": 2})
        result = self._run()
        self.assertNotEqual(result.returncode, 0)
        log = self._gh_log_text()
        self.assertIn(
            f"POST repos/{REPO_SLUG}/issues/42/labels -f labels[]=assignment-active",
            log,
        )

    def test_dependency_cycle_is_relabeled_needs_replan_and_not_dispatched(
        self,
    ) -> None:
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self._write_snapshot(
            snapshot_dir,
            open_issues=[
                _managed_issue(
                    1, ["queued"], requirements=["REQ-AAA-00001"], dependencies=[2]
                ),
                _managed_issue(
                    2, ["queued"], requirements=["REQ-BBB-00001"], dependencies=[1]
                ),
            ],
        )
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        log = self._gh_log_text()
        self.assertNotIn("labels[]=ready-to-code", log)
        self.assertIn(
            f"repos/{REPO_SLUG}/issues/1/labels -f labels[]=needs-replan", log
        )
        self.assertIn(
            f"repos/{REPO_SLUG}/issues/2/labels -f labels[]=needs-replan", log
        )

    def test_red_main_halts_ordinary_dispatch_and_creates_repair_issue(self) -> None:
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self._write_snapshot(
            snapshot_dir,
            open_issues=[_managed_issue(1, ["queued"], requirements=["REQ-AAA-00001"])],
            evidence_report=_complete_evidence_report({"REQ-BBB-00001": "failing"}),
        )
        self._write_proposal(
            _valid_proposal(
                gap_accounting=[
                    {
                        "requirement_id": "REQ-BBB-00001",
                        "disposition": "unassigned",
                        "managed_issue": None,
                        "blocking_issue": None,
                        "note": "No managed issue holds this requirement yet.",
                    }
                ]
            )
        )
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        log = self._gh_log_text()
        self.assertNotIn("issues/1/labels", log)
        self.assertIn(f"POST repos/{REPO_SLUG}/issues ", log)
        self.assertIn("REQ-BBB-00001", log)
        self.assertIn("repair-assignment", log)

    def test_red_main_pauses_active_assignment_holding_failing_requirement(
        self,
    ) -> None:
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self._write_snapshot(
            snapshot_dir,
            open_issues=[
                _managed_issue(
                    7,
                    ["assignment-active", "ready-to-code"],
                    requirements=["REQ-AAA-00001"],
                )
            ],
            evidence_report=_complete_evidence_report({"REQ-AAA-00001": "failing"}),
        )
        self._write_proposal(
            _valid_proposal(
                gap_accounting=[
                    {
                        "requirement_id": "REQ-AAA-00001",
                        "disposition": "active",
                        "managed_issue": 7,
                        "blocking_issue": None,
                    }
                ]
            )
        )
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        log = self._gh_log_text()
        self.assertIn(
            f"repos/{REPO_SLUG}/issues/7/labels -f labels[]=needs-replan", log
        )

    def test_settled_paused_assignment_is_folded_into_repair_via_closure(
        self,
    ) -> None:
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self._write_snapshot(
            snapshot_dir,
            open_issues=[
                _managed_issue(
                    7,
                    ["assignment-active", "needs-replan"],
                    requirements=["REQ-AAA-00001"],
                ),
                _managed_issue(
                    9, ["repair-assignment", "queued"], admission_marker=True
                ),
            ],
            evidence_report=_complete_evidence_report({"REQ-AAA-00001": "failing"}),
        )
        self._write_proposal(
            _valid_proposal(
                gap_accounting=[
                    {
                        "requirement_id": "REQ-AAA-00001",
                        "disposition": "active",
                        "managed_issue": 7,
                        "blocking_issue": None,
                    }
                ]
            )
        )
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        log = self._gh_log_text()
        self.assertIn(f"PATCH repos/{REPO_SLUG}/issues/7 ", log)
        self.assertIn("state=closed", log)
        self.assertIn(f"repos/{REPO_SLUG}/issues/7/labels -f labels[]=superseded", log)

    # -- evidence-driven completion closure (REQ-COORD-00022, REQ-COORD-00023) --

    def test_completion_closes_an_active_assignment_whose_scope_fully_passes(
        self,
    ) -> None:
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self._write_snapshot(
            snapshot_dir,
            open_issues=[
                _managed_issue(
                    11,
                    ["assignment-active", "ready-to-code"],
                    requirements=["REQ-AAA-00001"],
                )
            ],
            evidence_report=_complete_evidence_report({"REQ-AAA-00001": "passing"}),
        )
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        log = self._gh_log_text()
        self.assertIn(f"PATCH repos/{REPO_SLUG}/issues/11 ", log)
        self.assertIn("state=closed", log)
        self.assertIn("state_reason=completed", log)
        self.assertNotIn("state_reason=not_planned", log)
        self.assertIn(
            f"DELETE repos/{REPO_SLUG}/issues/11/labels/assignment-active", log
        )
        for label in ("queued", "needs-replan", "superseded", "ready-to-code"):
            self.assertIn(f"DELETE repos/{REPO_SLUG}/issues/11/labels/{label}", log)
        # Completion closure applies no new coordination label -- unlike
        # `supersede`/`repair-fold`, it never adds `superseded`.
        self.assertNotIn(
            f"POST repos/{REPO_SLUG}/issues/11/labels -f labels[]=superseded", log
        )
        self.assertIn(f"repos/{REPO_SLUG}/issues/11/comments", log)
        self.assertIn(MAIN_SHA, log)

    def test_source_completion_closes_a_source_issue_as_completed(self) -> None:
        """A source issue whose asks all verify closes as `completed` (#983, REQ-COORD-00034 mechanics)."""
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self._write_snapshot(
            snapshot_dir,
            open_issues=[_managed_issue(77, [], requirements=None)],
            evidence_report=_complete_evidence_report({"REQ-AAA-00001": "passing"}),
            source_ask_inventory=[
                {
                    "kind": "requirements",
                    "source_issue": 77,
                    "pull_request": 34,
                    "ask_id": "ASK-2",
                    "ask_text": "Add bulk export",
                    "requirements": ["REQ-AAA-00001"],
                    "verified": True,
                    "reason": "",
                }
            ],
        )
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        log = self._gh_log_text()
        self.assertIn(f"PATCH repos/{REPO_SLUG}/issues/77 ", log)
        self.assertIn("state=closed", log)
        self.assertIn("state_reason=completed", log)
        self.assertNotIn("state_reason=not_planned", log)
        self.assertIn(
            f"DELETE repos/{REPO_SLUG}/issues/77/labels/assignment-active", log
        )
        # Source-completion closure applies no new coordination label.
        self.assertNotIn(
            f"POST repos/{REPO_SLUG}/issues/77/labels -f labels[]=superseded", log
        )
        self.assertIn(f"repos/{REPO_SLUG}/issues/77/comments", log)
        self.assertIn(MAIN_SHA, log)

    def test_source_completion_defers_when_a_requirement_ask_is_unverified(
        self,
    ) -> None:
        """An unverified approved ask keeps the source issue open (#983, REQ-COORD-00024)."""
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self._write_snapshot(
            snapshot_dir,
            open_issues=[_managed_issue(77, [], requirements=None)],
            evidence_report=_complete_evidence_report({"REQ-AAA-00001": "failing"}),
            source_ask_inventory=[
                {
                    "kind": "requirements",
                    "source_issue": 77,
                    "pull_request": 34,
                    "ask_id": "ASK-2",
                    "ask_text": "Add bulk export",
                    "requirements": ["REQ-AAA-00001"],
                    "verified": False,
                    "reason": "requirement(s) not passing in the latest-main evidence report: REQ-AAA-00001",
                }
            ],
        )
        self._write_proposal(
            _valid_proposal(
                gap_accounting=[
                    {
                        "requirement_id": "REQ-AAA-00001",
                        "disposition": "unassigned",
                        "managed_issue": None,
                        "blocking_issue": None,
                        "note": "failing fixture: no open assignment holds it",
                    }
                ]
            )
        )
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        log = self._gh_log_text()
        self.assertNotIn(f"PATCH repos/{REPO_SLUG}/issues/77 ", log)
        self.assertIn("keeping open", result.stdout)

    def test_completion_defers_when_an_open_pull_request_is_linked(self) -> None:
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self._write_snapshot(
            snapshot_dir,
            open_issues=[
                _managed_issue(
                    11,
                    ["assignment-active", "ready-to-code"],
                    requirements=["REQ-AAA-00001"],
                )
            ],
            open_pull_requests=[{"head": {"ref": "agent/11-finish-it"}}],
            evidence_report=_complete_evidence_report({"REQ-AAA-00001": "passing"}),
        )
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        log = self._gh_log_text()
        self.assertNotIn(f"PATCH repos/{REPO_SLUG}/issues/11 ", log)
        self.assertIn("deferring completion closure", result.stdout)

    def test_completion_defers_when_pull_request_opened_after_plan(self) -> None:
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self._write_snapshot(
            snapshot_dir,
            open_issues=[
                _managed_issue(
                    11,
                    ["assignment-active", "ready-to-code"],
                    requirements=["REQ-AAA-00001"],
                )
            ],
            evidence_report=_complete_evidence_report({"REQ-AAA-00001": "passing"}),
        )
        prs_file = self.fixtures / "open_prs.json"
        prs_file.write_text(
            json.dumps([{"head": {"ref": "agent/11-finish-it"}}]),
            encoding="utf-8",
        )
        result = self._run(FAKE_GH_OPEN_PRS_FILE=str(prs_file))
        self.assertEqual(result.returncode, 0, result.stderr)
        log = self._gh_log_text()
        self.assertNotIn(f"PATCH repos/{REPO_SLUG}/issues/11 ", log)
        self.assertIn("unsettled", result.stdout)


class CoordinatorRedispatchWiringTests(_CoordinatorPostScriptFixture):
    """Exercises the bounded re-dispatch and escalation pass (issue #1273)."""

    def _write_coder_run(
        self, run_id: int, conclusion: str, created_minutes_ago: float
    ) -> Path:
        path = self.fixtures / f"coder_run_{run_id}.json"
        path.write_text(
            json.dumps(_completed_coder_run(run_id, conclusion, created_minutes_ago)),
            encoding="utf-8",
        )
        return path

    def _comments_dir(self) -> Path:
        path = self.fixtures / "issue-comments"
        path.mkdir(exist_ok=True)
        return path

    def _events_dir(self) -> Path:
        path = self.fixtures / "issue-events"
        path.mkdir(exist_ok=True)
        return path

    def _write_issue_comments(self, issue: int, comments: list[dict]) -> Path:
        comments_dir = self._comments_dir()
        (comments_dir / f"comments_{issue}.json").write_text(
            json.dumps(comments), encoding="utf-8"
        )
        return comments_dir

    def _write_issue_events(self, issue: int, events: list[dict]) -> Path:
        events_dir = self._events_dir()
        (events_dir / f"events_{issue}.json").write_text(
            json.dumps(events), encoding="utf-8"
        )
        return events_dir

    def _write_open_prs(self, prs: list[dict]) -> Path:
        path = self.fixtures / "open_live_prs.json"
        path.write_text(json.dumps(prs), encoding="utf-8")
        return path

    def _write_active_snapshot(
        self,
        snapshot_dir: Path,
        evidence_report: dict | None = None,
        labels: list[str] | None = None,
        requirements: list[str] | None = None,
    ) -> None:
        # Evidence carries `untested` (not `passing`) for the scoped
        # requirement so admission's completion closure does not close the
        # issue mid-run; untested is also failure-free, so the re-dispatch
        # guard passes. The proposal gap-accounts the untested active
        # requirement so the mutation planner's completeness check passes.
        self._write_snapshot(
            snapshot_dir,
            open_issues=[
                _managed_issue_active(
                    123,
                    labels,
                    requirements=requirements or ["REQ-COORD-00099"],
                )
            ],
            evidence_report=(
                evidence_report
                if evidence_report is not None
                else _complete_evidence_report({"REQ-COORD-00099": "untested"})
            ),
        )
        self._write_proposal(
            _valid_proposal(
                gap_accounting=[
                    {
                        "requirement_id": "REQ-COORD-00099",
                        "disposition": "active",
                        "managed_issue": 123,
                        "blocking_issue": None,
                    }
                ]
            )
        )

    # -- re-dispatch of an ended failed run ---------------------------------

    def test_failed_run_redispatches_reapplying_ready_to_code(self) -> None:
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self._write_active_snapshot(snapshot_dir)
        comments_dir = self._write_issue_comments(
            123,
            [
                _coder_status_comment(9001, 90),
                _marker_comment(
                    "fullsend-ai[bot]", 0, 0, None, _iso(95), _iso(95), marker_id=777
                ),
            ],
        )
        run_file = self._write_coder_run(9001, "failure", 90)
        result = self._run(
            FAKE_GH_ISSUE_COMMENTS_DIR=str(comments_dir),
            FAKE_GH_CODER_RUN_FILE=str(run_file),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        log = self._gh_log_text()
        # The coder run is fetched by id from the run-by-id endpoint.
        self.assertIn("actions/runs/9001", log)
        self.assertIn(f"DELETE repos/{REPO_SLUG}/issues/123/labels/ready-to-code", log)
        self.assertIn(
            f"POST repos/{REPO_SLUG}/issues/123/labels -f labels[]=ready-to-code",
            log,
        )
        self.assertIn(f"PATCH repos/{REPO_SLUG}/issues/comments/777", log)
        self.assertIn('"preflight_retry_count":1', log)
        self.assertIn('"last_run_id":"9001"', log)
        self.assertIn(f"repos/{REPO_SLUG}/issues/{STATUS_ISSUE}/comments", log)

    def test_backoff_window_blocks_redispatch(self) -> None:
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self._write_active_snapshot(snapshot_dir)
        comments_dir = self._write_issue_comments(
            123,
            [
                _coder_status_comment(9001, 10),
                _marker_comment(
                    "fullsend-ai[bot]", 0, 0, None, _iso(95), _iso(95), marker_id=777
                ),
            ],
        )
        run_file = self._write_coder_run(9001, "failure", 10)
        result = self._run(
            FAKE_GH_ISSUE_COMMENTS_DIR=str(comments_dir),
            FAKE_GH_CODER_RUN_FILE=str(run_file),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("re-dispatch not eligible", result.stdout)
        log = self._gh_log_text()
        self.assertNotIn("issues/123/labels", log)
        self.assertNotIn("PATCH ", log)
        self.assertIn("fewer than 60 minutes", result.stdout)
        self.assertNotIn(f"POST repos/{REPO_SLUG}/issues/123/comments", log)

    def test_already_evaluated_run_is_not_reevaluated(self) -> None:
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self._write_active_snapshot(snapshot_dir)
        comments_dir = self._write_issue_comments(
            123,
            [
                _coder_status_comment(9001, 90),
                _marker_comment(
                    "fullsend-ai[bot]",
                    0,
                    0,
                    "9001",
                    _iso(95),
                    _iso(95),
                    marker_id=777,
                ),
            ],
        )
        run_file = self._write_coder_run(9001, "failure", 90)
        result = self._run(
            FAKE_GH_ISSUE_COMMENTS_DIR=str(comments_dir),
            FAKE_GH_CODER_RUN_FILE=str(run_file),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        log = self._gh_log_text()
        self.assertNotIn("issues/123/labels", log)
        self.assertNotIn("issues/comments/777", log)

        # -- escalation at the cap and on an unreadable marker ------------------
        self.assertNotIn(f"POST repos/{REPO_SLUG}/issues/123/comments", log)

    def test_cap_reached_escalates_removing_coordination_label(self) -> None:
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self._write_active_snapshot(snapshot_dir)
        comments_dir = self._write_issue_comments(
            123,
            [
                _coder_status_comment(9001, 90),
                _marker_comment(
                    "fullsend-ai[bot]", 3, 0, None, _iso(95), _iso(95), marker_id=888
                ),
            ],
        )
        run_file = self._write_coder_run(9001, "failure", 90)
        result = self._run(
            FAKE_GH_ISSUE_COMMENTS_DIR=str(comments_dir),
            FAKE_GH_CODER_RUN_FILE=str(run_file),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        log = self._gh_log_text()
        self.assertIn(
            f"POST repos/{REPO_SLUG}/issues/123/labels -f labels[]=needs-human", log
        )
        self.assertIn(f"DELETE repos/{REPO_SLUG}/issues/123/labels/ready-to-code", log)
        self.assertIn("retry count", log)
        self.assertIn("reached its cap", log)
        self.assertNotIn(
            f"POST repos/{REPO_SLUG}/issues/123/labels -f labels[]=ready-to-code",
            log,
        )
        self.assertNotIn("PATCH ", log)

    def test_malformed_trusted_marker_escalates_to_needs_human(self) -> None:
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self._write_active_snapshot(snapshot_dir)
        comments_dir = self._write_issue_comments(
            123,
            [
                _coder_status_comment(9001, 90),
                _raw_marker_comment(
                    "<!-- protobot-coordinator:retry-marker:this-is-not-json -->",
                    "fullsend-ai[bot]",
                    _iso(95),
                    _iso(95),
                    marker_id=889,
                ),
            ],
        )
        run_file = self._write_coder_run(9001, "failure", 90)
        result = self._run(
            FAKE_GH_ISSUE_COMMENTS_DIR=str(comments_dir),
            FAKE_GH_CODER_RUN_FILE=str(run_file),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        log = self._gh_log_text()
        self.assertIn(
            f"POST repos/{REPO_SLUG}/issues/123/labels -f labels[]=needs-human", log
        )
        self.assertIn("unreadable", log)
        self.assertNotIn(
            f"POST repos/{REPO_SLUG}/issues/123/labels -f labels[]=ready-to-code",
            log,
        )
        self.assertNotIn("PATCH ", log)

    def test_untrusted_author_marker_escalates_to_needs_human(self) -> None:
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self._write_active_snapshot(snapshot_dir)
        comments_dir = self._write_issue_comments(
            123,
            [
                _coder_status_comment(9001, 90),
                _marker_comment(
                    "rando[bot]", 0, 0, None, _iso(95), _iso(95), marker_id=890
                ),
            ],
        )
        run_file = self._write_coder_run(9001, "failure", 90)
        result = self._run(
            FAKE_GH_ISSUE_COMMENTS_DIR=str(comments_dir),
            FAKE_GH_CODER_RUN_FILE=str(run_file),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        log = self._gh_log_text()
        self.assertIn(
            f"POST repos/{REPO_SLUG}/issues/123/labels -f labels[]=needs-human", log
        )
        self.assertIn("unreadable", log)
        self.assertNotIn(
            f"POST repos/{REPO_SLUG}/issues/123/labels -f labels[]=ready-to-code",
            log,
        )
        self.assertNotIn("PATCH ", log)

    def test_absent_marker_migrates_and_redispatches(self) -> None:
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self._write_active_snapshot(snapshot_dir)
        comments_dir = self._write_issue_comments(
            123,
            [
                _coder_status_comment(9001, 90),
            ],
        )
        run_file = self._write_coder_run(9001, "failure", 90)
        result = self._run(
            FAKE_GH_ISSUE_COMMENTS_DIR=str(comments_dir),
            FAKE_GH_CODER_RUN_FILE=str(run_file),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        log = self._gh_log_text()
        self.assertIn(f"POST repos/{REPO_SLUG}/issues/123/comments", log)
        self.assertIn("protobot-coordinator:retry-marker", log)
        self.assertIn(f"DELETE repos/{REPO_SLUG}/issues/123/labels/ready-to-code", log)
        self.assertIn(
            f"POST repos/{REPO_SLUG}/issues/123/labels -f labels[]=ready-to-code",
            log,
        )
        # The fake's comments POST returns id 4242; the increment targets the
        # same comment in place.
        self.assertIn(f"PATCH repos/{REPO_SLUG}/issues/comments/4242", log)
        self.assertIn('"preflight_retry_count":1', log)
        self.assertIn("migration of a pre-marker admitted issue", result.stdout)
        self.assertNotIn("labels[]=needs-human", log)

    # -- reset triggers -------------------------------------------------------

    def test_human_fscode_comment_resets_marker(self) -> None:
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self._write_active_snapshot(snapshot_dir)
        marker = _marker_comment(
            "fullsend-ai[bot]", 2, 0, None, _iso(180), _iso(180), marker_id=891
        )
        comments = [
            _coder_status_comment(9001, 90),
            marker,
            {
                "id": 950,
                "body": "/fs-code please re-run this",
                "user": {"login": "human-user", "type": "User"},
                "created_at": _iso(5),
                "updated_at": _iso(5),
            },
        ]
        comments_dir = self._write_issue_comments(123, comments)
        run_file = self._write_coder_run(9001, "failure", 90)
        result = self._run(
            FAKE_GH_ISSUE_COMMENTS_DIR=str(comments_dir),
            FAKE_GH_CODER_RUN_FILE=str(run_file),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        log = self._gh_log_text()
        self.assertIn(f"PATCH repos/{REPO_SLUG}/issues/comments/891", log)
        self.assertIn('"preflight_retry_count":0', log)
        self.assertIn('"no_pr_retry_count":0', log)

    def test_human_label_event_resets_marker(self) -> None:
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self._write_active_snapshot(snapshot_dir)
        marker = _marker_comment(
            "fullsend-ai[bot]",
            2,
            0,
            None,
            _iso(180),
            _iso(180),
            marker_id=891,
        )
        comments_dir = self._write_issue_comments(
            123, [_coder_status_comment(9001, 90), marker]
        )
        events_file = self.fixtures / "events_123.json"
        events_file.write_text(
            json.dumps(
                [
                    {
                        "event": "unlabeled",
                        "label": {"name": "ready-to-code"},
                        "actor": {"login": "human", "type": "User"},
                        "created_at": _iso(5),
                    }
                ]
            ),
            encoding="utf-8",
        )
        run_file = self._write_coder_run(9001, "failure", 90)
        result = self._run(
            FAKE_GH_ISSUE_COMMENTS_DIR=str(comments_dir),
            FAKE_GH_ISSUE_EVENTS_FILE=str(events_file),
            FAKE_GH_CODER_RUN_FILE=str(run_file),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        log = self._gh_log_text()
        self.assertIn(f"PATCH repos/{REPO_SLUG}/issues/comments/891", log)
        self.assertIn('"preflight_retry_count":0', log)
        self.assertIn('"no_pr_retry_count":0', log)

    def test_coordinator_own_label_edit_does_not_reset(self) -> None:
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self._write_active_snapshot(snapshot_dir)
        marker = _marker_comment(
            "fullsend-ai[bot]", 2, 0, "9001", _iso(180), _iso(180), marker_id=892
        )
        comments_dir = self._write_issue_comments(
            123, [_coder_status_comment(9001, 90), marker]
        )
        events_file = self.fixtures / "events_123.json"
        events_file.write_text(
            json.dumps(
                [
                    {
                        "event": "labeled",
                        "label": {"name": "ready-to-code"},
                        "actor": {
                            "login": "fullsend-ai-retro[bot]",
                            "type": "Bot",
                        },
                        "created_at": _iso(5),
                    }
                ]
            ),
            encoding="utf-8",
        )
        run_file = self._write_coder_run(9001, "failure", 90)
        result = self._run(
            FAKE_GH_ISSUE_COMMENTS_DIR=str(comments_dir),
            FAKE_GH_ISSUE_EVENTS_FILE=str(events_file),
            FAKE_GH_CODER_RUN_FILE=str(run_file),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        log = self._gh_log_text()
        self.assertNotIn("PATCH ", log)
        self.assertNotIn(
            f"POST repos/{REPO_SLUG}/issues/123/labels -f labels[]=ready-to-code",
            log,
        )
        self.assertNotIn(f"POST repos/{REPO_SLUG}/issues/123/comments", log)

    def test_linked_coder_pr_open_resets_marker(self) -> None:
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self._write_active_snapshot(snapshot_dir)
        marker = _marker_comment(
            "fullsend-ai[bot]", 2, 0, None, _iso(180), _iso(180), marker_id=893
        )
        comments_dir = self._write_issue_comments(
            123, [_coder_status_comment(9001, 90), marker]
        )
        prs_file = self._write_open_prs(
            [
                {
                    "number": 55,
                    "head": {"ref": "agent/123-x"},
                    "user": {"login": "fullsend-ai-coder[bot]"},
                    "created_at": _iso(5),
                }
            ]
        )
        run_file = self._write_coder_run(9001, "failure", 90)
        result = self._run(
            FAKE_GH_ISSUE_COMMENTS_DIR=str(comments_dir),
            FAKE_GH_OPEN_PRS_FILE=str(prs_file),
            FAKE_GH_CODER_RUN_FILE=str(run_file),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        log = self._gh_log_text()
        self.assertIn(f"PATCH repos/{REPO_SLUG}/issues/comments/893", log)
        self.assertIn('"preflight_retry_count":0', log)
        # The open pull request blocks the re-dispatch; no label toggle.
        self.assertNotIn("issues/123/labels/ready-to-code", log)
        self.assertNotIn(
            f"POST repos/{REPO_SLUG}/issues/123/labels -f labels[]=ready-to-code",
            log,
        )

        # -- fail-closed and wiring plumbing ---------------------------------------
        self.assertNotIn(f"POST repos/{REPO_SLUG}/issues/123/comments", log)

    def test_coder_run_fetch_failure_fails_closed(self) -> None:
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self._write_active_snapshot(snapshot_dir)
        comments_dir = self._write_issue_comments(
            123,
            [
                _coder_status_comment(9001, 90),
                _marker_comment(
                    "fullsend-ai[bot]", 0, 0, None, _iso(95), _iso(95), marker_id=777
                ),
            ],
        )
        run_file = self._write_coder_run(9001, "failure", 90)
        # The coder run fetch fails: no writes for the issue at all.
        result = self._run(
            FAKE_GH_ISSUE_COMMENTS_DIR=str(comments_dir),
            FAKE_GH_CODER_RUN_FILE=str(run_file),
            FAKE_GH_RUN_FAIL="1",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        log = self._gh_log_text()
        self.assertNotIn("issues/123/labels", log)
        self.assertNotIn("needs-human", log)
        # No comment POST to the issue at all; only the status-issue
        # summary comment is allowed.
        self.assertNotIn(f"POST repos/{REPO_SLUG}/issues/123/comments", log)
        # No retry-marker writes may happen when the coder run fetch
        # failed: no comment POST whose logged file body carries the
        # marker prefix, and no PATCH of an existing marker comment.
        comment_bodies = re.findall(
            rf"POST repos/{REPO_SLUG}/issues/\d+/comments[^\n]*\n"
            r"--- file: \S+ ---\n(.*?)\n--- end file ---",
            log,
            re.DOTALL,
        )
        # The status comment POST proves the pattern captures comment
        # bodies, so the check above cannot pass vacuously.
        self.assertTrue(comment_bodies)
        self.assertEqual(
            [b for b in comment_bodies if "protobot-coordinator:retry-marker" in b],
            [],
        )
        self.assertNotIn(f"PATCH repos/{REPO_SLUG}/issues/comments/", log)
        self.assertIn("could not fetch coder run", result.stderr)
        self.assertIn(
            "coder run 9001 fetch failed",
            log,
        )
        self.assertIn(f"repos/{REPO_SLUG}/issues/{STATUS_ISSUE}/comments", log)

    def test_admission_initializes_retry_marker(self) -> None:
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self._write_snapshot(
            snapshot_dir,
            open_issues=[
                _managed_issue(40, ["queued"], requirements=["REQ-COORD-00098"])
            ],
            evidence_report=_complete_evidence_report({"REQ-COORD-00098": "passing"}),
        )
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        log = self._gh_log_text()
        self.assertIn(
            f"POST repos/{REPO_SLUG}/issues/40/labels -f labels[]=assignment-active",
            log,
        )
        # The zeroed retry marker is posted exactly once, with the expected
        # JSON payload (the marker body is compact, separators ","+":").
        bodies = re.findall(
            rf"POST repos/{REPO_SLUG}/issues/40/comments[^\n]*\n"
            rf"--- file: \S+ ---\n(.*?)\n--- end file ---",
            log,
            re.DOTALL,
        )
        self.assertEqual(len(bodies), 1)
        self.assertIn('"preflight_retry_count":0', bodies[0])
        self.assertIn('"no_pr_retry_count":0', bodies[0])
        self.assertIn('"last_run_id":null', bodies[0])

    def test_no_pr_success_untested_dispatches_and_reports_requirements(self) -> None:
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self._write_active_snapshot(
            snapshot_dir,
            evidence_report=_complete_evidence_report({"REQ-COORD-00099": "untested"}),
        )
        comments_dir = self._write_issue_comments(
            123,
            [
                _coder_status_comment(9003, 90),
                _marker_comment(
                    "fullsend-ai[bot]", 0, 0, None, _iso(95), _iso(95), marker_id=894
                ),
            ],
        )
        run_file = self._write_coder_run(9003, "success", 90)
        # An ancient closed PR on the branch (created and closed before
        # the run started) cannot be that run's linked PR; re-dispatch
        # must still fire.
        closed_prs_file = self.fixtures / "closed_prs.json"
        closed_prs_file.write_text(
            json.dumps(
                [
                    {
                        "number": 66,
                        "head": {"ref": "agent/123-x"},
                        "user": {"login": "fullsend-ai-coder[bot]"},
                        "created_at": _iso(200),
                        "closed_at": _iso(150),
                    }
                ]
            ),
            encoding="utf-8",
        )
        result = self._run(
            FAKE_GH_ISSUE_COMMENTS_DIR=str(comments_dir),
            FAKE_GH_CODER_RUN_FILE=str(run_file),
            FAKE_GH_CLOSED_PRS_FILE=str(closed_prs_file),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        log = self._gh_log_text()
        self.assertIn(f"DELETE repos/{REPO_SLUG}/issues/123/labels/ready-to-code", log)
        self.assertIn(
            f"POST repos/{REPO_SLUG}/issues/123/labels -f labels[]=ready-to-code",
            log,
        )
        self.assertIn("REQ-COORD-00099", log)
        self.assertIn("@req:", log)
        self.assertIn(f"PATCH repos/{REPO_SLUG}/issues/comments/894", log)
        self.assertIn('"no_pr_retry_count":1', log)

    def test_success_with_linked_pr_takes_no_action(self) -> None:
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self._write_active_snapshot(snapshot_dir)
        comments_dir = self._write_issue_comments(
            123,
            [
                _coder_status_comment(9004, 90),
                _marker_comment(
                    "fullsend-ai[bot]", 0, 0, None, _iso(5), _iso(5), marker_id=895
                ),
            ],
        )
        prs_file = self._write_open_prs(
            [
                {
                    "number": 77,
                    "head": {"ref": "agent/123-x"},
                    "user": {"login": "fullsend-ai-coder[bot]"},
                    # Created after the run started, so it counts as the
                    # run's linked PR (success_with_pr).
                    "created_at": _iso(30),
                }
            ]
        )
        run_file = self._write_coder_run(9004, "success", 90)
        result = self._run(
            FAKE_GH_ISSUE_COMMENTS_DIR=str(comments_dir),
            FAKE_GH_OPEN_PRS_FILE=str(prs_file),
            FAKE_GH_CODER_RUN_FILE=str(run_file),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        log = self._gh_log_text()
        self.assertNotIn("issues/123/labels/ready-to-code", log)
        self.assertNotIn(
            f"POST repos/{REPO_SLUG}/issues/123/labels -f labels[]=ready-to-code",
            log,
        )
        self.assertNotIn("PATCH ", log)
        self.assertNotIn("needs-human", log)
        self.assertNotIn(f"POST repos/{REPO_SLUG}/issues/123/comments", log)

    def test_redispatch_actions_defer_when_main_head_unverifiable(self) -> None:
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self._write_active_snapshot(snapshot_dir)
        comments_dir = self._write_issue_comments(
            123,
            [
                _coder_status_comment(9006, 90),
                _marker_comment(
                    "fullsend-ai[bot]", 0, 0, None, _iso(95), _iso(95), marker_id=897
                ),
            ],
        )
        run_file = self._write_coder_run(9006, "failure", 90)
        # Every commits/main lookup fails, so the up-front re-dispatch
        # HEAD gate must defer the whole pass: no marker writes, no label
        # toggles, nothing applied.
        result = self._run(
            FAKE_GH_ISSUE_COMMENTS_DIR=str(comments_dir),
            FAKE_GH_CODER_RUN_FILE=str(run_file),
            FAKE_GH_MAIN_FAIL_AFTER="0",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        log = self._gh_log_text()
        self.assertNotIn("issues/123/labels/ready-to-code", log)
        self.assertNotIn(
            f"POST repos/{REPO_SLUG}/issues/123/labels -f labels[]=ready-to-code",
            log,
        )
        self.assertNotIn("PATCH ", log)
        self.assertIn("main HEAD", result.stderr)
        self.assertNotIn(f"POST repos/{REPO_SLUG}/issues/123/comments", log)

    def test_events_query_failure_still_evaluates(self) -> None:
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self._write_active_snapshot(snapshot_dir)
        marker = _marker_comment(
            "fullsend-ai[bot]", 0, 0, None, _iso(180), _iso(180), marker_id=896
        )
        comments_dir = self._write_issue_comments(
            123,
            [_coder_status_comment(9005, 90), marker],
        )
        run_file = self._write_coder_run(9005, "failure", 90)
        # The label events cannot be read this run: the re-dispatch is
        # deferred (no marker increment) and only reset/migration-style
        # bookkeeping is still allowed.
        result = self._run(
            FAKE_GH_ISSUE_COMMENTS_DIR=str(comments_dir),
            FAKE_GH_ISSUE_EVENTS_DIR="/nonexistent/events-dir-1233",
            FAKE_GH_CODER_RUN_FILE=str(run_file),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("reset detection is skipped", result.stderr)
        self.assertIn(
            "re-dispatch deferred: the label events could not be read this run",
            result.stdout,
        )
        log = self._gh_log_text()
        self.assertNotIn(
            f"POST repos/{REPO_SLUG}/issues/123/labels -f labels[]=ready-to-code",
            log,
        )
        self.assertNotIn(
            f"DELETE repos/{REPO_SLUG}/issues/123/labels/ready-to-code", log
        )
        self.assertNotIn("PATCH ", log)

    # -- fail-closed paths hardened by the review findings ---------------------

    def test_comments_query_failure_skips_issue_without_writes(self) -> None:
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self._write_active_snapshot(snapshot_dir)
        run_file = self._write_coder_run(9010, "failure", 90)
        result = self._run(
            FAKE_GH_COMMENTS_FAIL="1",
            FAKE_GH_CODER_RUN_FILE=str(run_file),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Could not list comments for issue #123", result.stderr)
        log = self._gh_log_text()
        # No marker comment, no migration POST, no ready-to-code toggle, no
        # needs-human: the failed comments fetch must not read as an absent
        # marker. (The read itself is logged, so assert on the writes.)
        self.assertNotIn(f"POST repos/{REPO_SLUG}/issues/123/comments", log)
        self.assertNotIn(f"POST repos/{REPO_SLUG}/issues/123/labels", log)
        self.assertNotIn("issues/123/labels/ready-to-code", log)
        self.assertNotIn("needs-human", log)

    def test_live_run_at_apply_defers_redispatch(self) -> None:
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self._write_active_snapshot(snapshot_dir)
        comments_dir = self._write_issue_comments(
            123,
            [
                _coder_status_comment(9011, 90),
                _marker_comment(
                    "fullsend-ai[bot]", 0, 0, None, _iso(95), _iso(95), marker_id=777
                ),
            ],
        )
        run_file = self._write_coder_run(9011, "failure", 90)
        # The snapshot's live-runs view is empty, but a coder run is in
        # flight on the same branch series right now.
        live_runs_file = self.fixtures / "live_runs.json"
        live_runs_file.write_text(
            json.dumps(
                {
                    "workflow_runs": [
                        {
                            "id": 9100,
                            "name": "fullsend",
                            "status": "in_progress",
                            "conclusion": None,
                            "head_branch": "agent/123-x",
                            "head_repository": {"full_name": REPO_SLUG},
                            "created_at": _iso(10),
                            "updated_at": _iso(10),
                        }
                    ]
                }
            ),
            encoding="utf-8",
        )
        result = self._run(
            FAKE_GH_ISSUE_COMMENTS_DIR=str(comments_dir),
            FAKE_GH_CODER_RUN_FILE=str(run_file),
            FAKE_GH_LIVE_RUNS_FILE=str(live_runs_file),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            "Deferring re-dispatch of #123: a coder run is live", result.stdout
        )
        log = self._gh_log_text()
        # No toggle, no marker increment: ready-to-code stays untouched.
        self.assertNotIn("issues/123/labels/ready-to-code", log)
        self.assertNotIn(
            f"POST repos/{REPO_SLUG}/issues/123/labels -f labels[]=ready-to-code",
            log,
        )
        self.assertNotIn("PATCH ", log)
        self.assertNotIn(f"POST repos/{REPO_SLUG}/issues/123/comments", log)

    def test_marker_upsert_failure_skips_toggle_and_leaves_run_unconsumed(
        self,
    ) -> None:
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self._write_active_snapshot(snapshot_dir)
        comments_dir = self._write_issue_comments(
            123,
            [
                _coder_status_comment(9020, 90),
                _marker_comment(
                    "fullsend-ai[bot]", 0, 0, None, _iso(95), _iso(95), marker_id=777
                ),
            ],
        )
        run_file = self._write_coder_run(9020, "failure", 90)
        # The marker increment fails, so the re-dispatch must not be
        # applied at all: ready-to-code unchanged, the run stays
        # unconsumed for the next run to re-evaluate.
        result = self._run(
            FAKE_GH_ISSUE_COMMENTS_DIR=str(comments_dir),
            FAKE_GH_CODER_RUN_FILE=str(run_file),
            FAKE_GH_PATCH_FAIL="1",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            "could not update the retry marker after the re-dispatch", result.stderr
        )
        log = self._gh_log_text()
        self.assertNotIn("issues/123/labels/ready-to-code", log)
        self.assertNotIn(
            f"POST repos/{REPO_SLUG}/issues/123/labels -f labels[]=ready-to-code",
            log,
        )
        self.assertNotIn("needs-human", log)
        self.assertNotIn(f"POST repos/{REPO_SLUG}/issues/123/comments", log)

    def test_ready_to_code_delete_failure_with_label_present_reverts_marker(
        self,
    ) -> None:
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self._write_active_snapshot(snapshot_dir)
        comments_dir = self._write_issue_comments(
            123,
            [
                _coder_status_comment(9021, 90),
                _marker_comment(
                    "fullsend-ai[bot]",
                    0,
                    0,
                    "9001",
                    _iso(95),
                    _iso(95),
                    marker_id=902,
                ),
            ],
        )
        run_file = self._write_coder_run(9021, "failure", 90)
        # The ready-to-code DELETE fails and the live issue read still
        # carries the label: the POST must be skipped, the marker increment
        # reverted to the pre-toggle values, and no applied op recorded.
        result = self._run(
            FAKE_GH_ISSUE_COMMENTS_DIR=str(comments_dir),
            FAKE_GH_CODER_RUN_FILE=str(run_file),
            FAKE_GH_READY_TO_CODE_DELETE_FAIL="1",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            "could not remove ready-to-code and it is still present",
            result.stderr,
        )
        log = self._gh_log_text()
        self.assertNotIn(
            f"POST repos/{REPO_SLUG}/issues/123/labels -f labels[]=ready-to-code",
            log,
        )
        bodies = _patch_bodies(log, 902)
        # The incremented marker went up first; the revert restored the
        # pre-toggle counts and last_run_id.
        self.assertEqual(len(bodies), 2)
        self.assertIn('"preflight_retry_count":1', bodies[0])
        self.assertIn('"last_run_id":"9021"', bodies[0])
        self.assertIn('"preflight_retry_count":0', bodies[1])
        self.assertIn('"last_run_id":"9001"', bodies[1])
        # No redispatch_issue was applied; the status comment carries the
        # applied-op count and the API-error trail.
        self.assertIn("Mutations applied: 0", log)

        # Run the whole scenario again WITHOUT the failure knob: the issue
        # is re-dispatched and the marker increment persists. The retry
        # reads the rolled-back state: a single trusted marker comment
        # carries the revert body (comment id unchanged). (The gh log
        # accumulates across both runs, so the pass-2 PATCH is the third.)
        comments_dir = self._write_issue_comments(
            123,
            [
                _coder_status_comment(9021, 90),
                {
                    "id": 902,
                    "body": bodies[1],
                    "user": {"login": "fullsend-ai[bot]", "type": "Bot"},
                    "created_at": _iso(95),
                    "updated_at": _iso(95),
                },
            ],
        )
        result2 = self._run(
            FAKE_GH_ISSUE_COMMENTS_DIR=str(comments_dir),
            FAKE_GH_CODER_RUN_FILE=str(run_file),
            FAKE_GH_READY_TO_CODE_DELETE_FAIL="",
        )
        self.assertEqual(result2.returncode, 0, result2.stderr)
        self.assertIn("Re-dispatched issue #123", result2.stdout)
        log = self._gh_log_text()
        self.assertIn(
            f"POST repos/{REPO_SLUG}/issues/123/labels -f labels[]=ready-to-code",
            log,
        )
        bodies = _patch_bodies(log, 902)
        self.assertEqual(len(bodies), 3)
        self.assertIn('"preflight_retry_count":1', bodies[2])
        self.assertIn('"last_run_id":"9021"', bodies[2])
        self.assertIn("Mutations applied: 1", log)
        self.assertIn(
            "re-dispatch aborted: ready-to-code could not be removed (still present live)",
            log,
        )

    def test_ready_to_code_post_failure_after_delete_reverts_marker(self) -> None:
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self._write_active_snapshot(snapshot_dir)
        comments_dir = self._write_issue_comments(
            123,
            [
                _coder_status_comment(9026, 90),
                _marker_comment(
                    "fullsend-ai[bot]",
                    1,
                    0,
                    "9001",
                    _iso(95),
                    _iso(95),
                    marker_id=907,
                ),
            ],
        )
        run_file = self._write_coder_run(9026, "failure", 90)
        # The DELETE succeeds but the re-apply POST fails: the toggle is
        # incomplete, so the marker increment is reverted and no applied op
        # is recorded, but the DELETE itself stays in place.
        result = self._run(
            FAKE_GH_ISSUE_COMMENTS_DIR=str(comments_dir),
            FAKE_GH_CODER_RUN_FILE=str(run_file),
            FAKE_GH_READY_TO_CODE_POST_FAIL="1",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            "could not re-apply ready-to-code for the re-dispatch", result.stderr
        )
        log = self._gh_log_text()
        self.assertIn(f"DELETE repos/{REPO_SLUG}/issues/123/labels/ready-to-code", log)
        self.assertIn(
            f"POST repos/{REPO_SLUG}/issues/123/labels -f labels[]=ready-to-code",
            log,
        )
        bodies = re.findall(
            rf"PATCH repos/{REPO_SLUG}/issues/comments/907 -F body=@\S+\n"
            r"--- file: \S+ ---\n(.*?)\n--- end file ---",
            log,
            re.DOTALL,
        )
        self.assertEqual(len(bodies), 2)
        self.assertIn('"preflight_retry_count":2', bodies[0])
        self.assertIn('"last_run_id":"9026"', bodies[0])
        self.assertIn('"preflight_retry_count":1', bodies[1])
        self.assertIn('"last_run_id":"9001"', bodies[1])
        self.assertIn("Mutations applied: 0", log)
        self.assertIn(
            "re-dispatch failed to re-apply ready-to-code",
            log,
        )

    def test_marker_revert_failure_records_manual_recovery(self) -> None:
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self._write_active_snapshot(snapshot_dir)
        comments_dir = self._write_issue_comments(
            123,
            [
                _coder_status_comment(9024, 90),
                _marker_comment(
                    "fullsend-ai[bot]",
                    1,
                    0,
                    "9001",
                    _iso(95),
                    _iso(95),
                    marker_id=903,
                ),
            ],
        )
        run_file = self._write_coder_run(9024, "failure", 90)
        patch_calls_file = self.fixtures / "patch_calls.txt"
        # The first comment PATCH (the marker increment) succeeds; the
        # second (the revert) fails, so the manual-recovery note must name
        # the issue, the marker comment, and the source run.
        result = self._run(
            FAKE_GH_ISSUE_COMMENTS_DIR=str(comments_dir),
            FAKE_GH_CODER_RUN_FILE=str(run_file),
            FAKE_GH_READY_TO_CODE_DELETE_FAIL="1",
            FAKE_GH_PATCH_FAIL_AFTER="1",
            FAKE_GH_PATCH_CALLS_FILE=str(patch_calls_file),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("manual recovery", result.stderr)
        self.assertIn("marker comment id 903", result.stderr)
        self.assertIn("source run 9024", result.stderr)
        log = self._gh_log_text()
        self.assertNotIn(
            f"POST repos/{REPO_SLUG}/issues/123/labels -f labels[]=ready-to-code",
            log,
        )
        self.assertIn("Mutations applied: 0", log)
        self.assertIn("manual recovery needed", log)
        self.assertIn("source run 9024", log)

    def test_ci_workflow_live_run_in_snapshot_does_not_block_redispatch(self) -> None:
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        ci_live_run = {
            "id": 9101,
            "name": "CI Workflow",
            "status": "in_progress",
            "conclusion": None,
            "head_branch": "agent/123-x",
            "head_repository": {"full_name": REPO_SLUG},
            "created_at": _iso(10),
            "updated_at": _iso(10),
        }
        self._write_snapshot(
            snapshot_dir,
            open_issues=[_managed_issue_active(123, requirements=["REQ-COORD-00099"])],
            evidence_report=_complete_evidence_report({"REQ-COORD-00099": "untested"}),
            live_runs=[ci_live_run],
        )
        self._write_proposal(
            _valid_proposal(
                gap_accounting=[
                    {
                        "requirement_id": "REQ-COORD-00099",
                        "disposition": "active",
                        "managed_issue": 123,
                        "blocking_issue": None,
                    }
                ]
            )
        )
        comments_dir = self._write_issue_comments(
            123,
            [
                _coder_status_comment(9022, 90),
                _marker_comment(
                    "fullsend-ai[bot]", 0, 0, None, _iso(95), _iso(95), marker_id=904
                ),
            ],
        )
        run_file = self._write_coder_run(9022, "failure", 90)
        # The in-flight CI Workflow run is not the dispatched coder run, so
        # it does not block the re-dispatch's evaluate guard.
        result = self._run(
            FAKE_GH_ISSUE_COMMENTS_DIR=str(comments_dir),
            FAKE_GH_CODER_RUN_FILE=str(run_file),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Re-dispatched issue #123", result.stdout)
        log = self._gh_log_text()
        self.assertIn(
            f"POST repos/{REPO_SLUG}/issues/123/labels -f labels[]=ready-to-code",
            log,
        )
        self.assertIn(f"DELETE repos/{REPO_SLUG}/issues/123/labels/ready-to-code", log)

    def test_fullsend_live_run_in_snapshot_blocks_redispatch(self) -> None:
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        fullsend_live_run = {
            "id": 9102,
            "name": "fullsend",
            "status": "in_progress",
            "conclusion": None,
            "head_branch": "agent/123-x",
            "head_repository": {"full_name": REPO_SLUG},
            "created_at": _iso(10),
            "updated_at": _iso(10),
        }
        self._write_snapshot(
            snapshot_dir,
            open_issues=[_managed_issue_active(123, requirements=["REQ-COORD-00099"])],
            evidence_report=_complete_evidence_report({"REQ-COORD-00099": "untested"}),
            live_runs=[fullsend_live_run],
        )
        self._write_proposal(
            _valid_proposal(
                gap_accounting=[
                    {
                        "requirement_id": "REQ-COORD-00099",
                        "disposition": "active",
                        "managed_issue": 123,
                        "blocking_issue": None,
                    }
                ]
            )
        )
        comments_dir = self._write_issue_comments(
            123,
            [
                _coder_status_comment(9023, 90),
                _marker_comment(
                    "fullsend-ai[bot]", 0, 0, None, _iso(95), _iso(95), marker_id=905
                ),
            ],
        )
        run_file = self._write_coder_run(9023, "failure", 90)
        # The dispatched coder run is live; the evaluate guard blocks the
        # re-dispatch entirely.
        result = self._run(
            FAKE_GH_ISSUE_COMMENTS_DIR=str(comments_dir),
            FAKE_GH_CODER_RUN_FILE=str(run_file),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("Re-dispatched issue #123", result.stdout)
        log = self._gh_log_text()
        self.assertNotIn("issues/123/labels/ready-to-code", log)
        self.assertNotIn(
            f"POST repos/{REPO_SLUG}/issues/123/labels -f labels[]=ready-to-code",
            log,
        )
        self.assertNotIn("PATCH ", log)
        self.assertNotIn(f"POST repos/{REPO_SLUG}/issues/123/comments", log)

    def test_ci_workflow_live_run_at_apply_does_not_block_redispatch(self) -> None:
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self._write_active_snapshot(snapshot_dir)
        comments_dir = self._write_issue_comments(
            123,
            [
                _coder_status_comment(9025, 90),
                _marker_comment(
                    "fullsend-ai[bot]", 0, 0, None, _iso(95), _iso(95), marker_id=906
                ),
            ],
        )
        run_file = self._write_coder_run(9025, "failure", 90)
        # The snapshot's live-runs view is empty, but a CI Workflow run is
        # in flight on the coder branch right now; it is not the dispatched
        # coder run, so it must not block the re-dispatch at the apply gate.
        live_runs_file = self.fixtures / "live_runs.json"
        live_runs_file.write_text(
            json.dumps(
                {
                    "workflow_runs": [
                        {
                            "id": 9103,
                            "name": "CI Workflow",
                            "status": "in_progress",
                            "conclusion": None,
                            "head_branch": "agent/123-x",
                            "head_repository": {"full_name": REPO_SLUG},
                            "created_at": _iso(10),
                            "updated_at": _iso(10),
                        }
                    ]
                }
            ),
            encoding="utf-8",
        )
        result = self._run(
            FAKE_GH_ISSUE_COMMENTS_DIR=str(comments_dir),
            FAKE_GH_CODER_RUN_FILE=str(run_file),
            FAKE_GH_LIVE_RUNS_FILE=str(live_runs_file),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Re-dispatched issue #123", result.stdout)
        log = self._gh_log_text()
        self.assertIn(
            f"POST repos/{REPO_SLUG}/issues/123/labels -f labels[]=ready-to-code",
            log,
        )

    def test_issue_comment_coder_run_on_main_is_selected(self) -> None:
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self._write_active_snapshot(snapshot_dir)
        comments_dir = self._write_issue_comments(
            123,
            [
                _coder_status_comment(9035, 90),
                _marker_comment(
                    "fullsend-ai[bot]", 0, 0, None, _iso(95), _iso(95), marker_id=914
                ),
            ],
        )
        run_file = self._write_coder_run(9035, "failure", 90)
        # The production shape: head_branch main, event issue_comment; the
        # status comment alone ties the run to the issue.
        result = self._run(
            FAKE_GH_ISSUE_COMMENTS_DIR=str(comments_dir),
            FAKE_GH_CODER_RUN_FILE=str(run_file),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Re-dispatched issue #123", result.stdout)
        log = self._gh_log_text()
        self.assertIn("actions/runs/9035", log)

    def test_skipped_coder_conclusion_fails_the_evaluation(self) -> None:
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self._write_active_snapshot(snapshot_dir)
        comments_dir = self._write_issue_comments(
            123,
            [
                _coder_status_comment(9040, 90),
                _marker_comment(
                    "fullsend-ai[bot]", 0, 0, None, _iso(95), _iso(95), marker_id=920
                ),
            ],
        )
        run_file = self._write_coder_run(9040, "skipped", 90)
        # The module rejects the unrecognized conclusion
        # (classify_run_outcome raises), so evaluation fails closed: no
        # dispatch, no escalation, no writes.
        result = self._run(
            FAKE_GH_ISSUE_COMMENTS_DIR=str(comments_dir),
            FAKE_GH_CODER_RUN_FILE=str(run_file),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("re-dispatch evaluation failed", result.stderr)
        log = self._gh_log_text()
        self.assertNotIn("issues/123/labels/ready-to-code", log)
        self.assertNotIn("labels[]=needs-human", log)
        self.assertNotIn("PATCH ", log)
        self.assertNotIn(f"POST repos/{REPO_SLUG}/issues/123/comments", log)

    def test_non_terminal_coder_status_comment_blocks_redispatch(self) -> None:
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self._write_active_snapshot(snapshot_dir)
        comments_dir = self._write_issue_comments(
            123,
            [
                _coder_status_comment(9033, 10, terminal=False),
                _marker_comment(
                    "fullsend-ai[bot]", 0, 0, None, _iso(95), _iso(95), marker_id=913
                ),
            ],
        )
        run_file = self._write_coder_run(9033, "failure", 90)
        # The coder is still running: run_is_live blocks the dispatch.
        result = self._run(
            FAKE_GH_ISSUE_COMMENTS_DIR=str(comments_dir),
            FAKE_GH_CODER_RUN_FILE=str(run_file),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("Re-dispatched issue #123", result.stdout)
        self.assertIn("a run is live for this issue", result.stdout)
        log = self._gh_log_text()
        self.assertNotIn("issues/123/labels/ready-to-code", log)
        self.assertNotIn(
            f"POST repos/{REPO_SLUG}/issues/123/labels -f labels[]=ready-to-code",
            log,
        )
        self.assertNotIn("PATCH ", log)
        self.assertNotIn(f"POST repos/{REPO_SLUG}/issues/123/comments", log)

    def test_terminal_coder_status_comment_does_not_block_redispatch(self) -> None:
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self._write_active_snapshot(snapshot_dir)
        comments_dir = self._write_issue_comments(
            123,
            [
                _coder_status_comment(9034, 90),
                _marker_comment(
                    "fullsend-ai[bot]", 0, 0, None, _iso(95), _iso(95), marker_id=915
                ),
            ],
        )
        run_file = self._write_coder_run(9034, "failure", 90)
        result = self._run(
            FAKE_GH_ISSUE_COMMENTS_DIR=str(comments_dir),
            FAKE_GH_CODER_RUN_FILE=str(run_file),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Re-dispatched issue #123", result.stdout)

    def test_untrusted_closed_pr_on_branch_does_not_reset_marker(self) -> None:
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self._write_active_snapshot(snapshot_dir)
        marker = _marker_comment(
            "fullsend-ai[bot]", 2, 0, None, _iso(180), _iso(180), marker_id=912
        )
        comments_dir = self._write_issue_comments(
            123,
            [_coder_status_comment(9032, 90), marker],
        )
        run_file = self._write_coder_run(9032, "failure", 90)
        closed_prs_file = self.fixtures / "closed_prs.json"
        closed_prs_file.write_text(
            json.dumps(
                [
                    {
                        "number": 88,
                        "head": {"ref": "agent/123-x"},
                        "user": {"login": "rando[bot]"},
                        "created_at": _iso(30),
                        "closed_at": _iso(20),
                    }
                ]
            ),
            encoding="utf-8",
        )
        # The untrusted author's closed PR neither resets the marker nor
        # counts as the run's linked PR: the failure still re-dispatches.
        result = self._run(
            FAKE_GH_ISSUE_COMMENTS_DIR=str(comments_dir),
            FAKE_GH_CODER_RUN_FILE=str(run_file),
            FAKE_GH_CLOSED_PRS_FILE=str(closed_prs_file),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("Reset the coordinator retry marker", result.stdout)
        self.assertIn("Re-dispatched issue #123", result.stdout)
        log = self._gh_log_text()
        # The reset never happened; the re-dispatch increment persisted.
        self.assertIn('"preflight_retry_count":3', log)

    def test_untrusted_pr_author_never_links_and_never_resets(self) -> None:
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self._write_active_snapshot(snapshot_dir)
        marker = _marker_comment(
            "fullsend-ai[bot]", 0, 0, None, _iso(180), _iso(180), marker_id=916
        )
        comments_dir = self._write_issue_comments(
            123,
            [_coder_status_comment(9036, 90), marker],
        )
        run_file = self._write_coder_run(9036, "success", 90)
        closed_prs_file = self.fixtures / "closed_prs.json"
        closed_prs_file.write_text(
            json.dumps(
                [
                    {
                        "number": 89,
                        "head": {"ref": "agent/123-x"},
                        "user": {"login": "rando[bot]"},
                        "created_at": _iso(30),
                        "closed_at": _iso(20),
                    }
                ]
            ),
            encoding="utf-8",
        )
        # The non-trusted PR author links nothing: the successful run
        # classifies as no-PR success, the untested evidence still
        # dispatches, and the untrusted PR does not reset.
        result = self._run(
            FAKE_GH_ISSUE_COMMENTS_DIR=str(comments_dir),
            FAKE_GH_CODER_RUN_FILE=str(run_file),
            FAKE_GH_CLOSED_PRS_FILE=str(closed_prs_file),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("Reset the coordinator retry marker", result.stdout)
        self.assertIn("Re-dispatched issue #123", result.stdout)

    def test_unusable_marker_id_reads_as_malformed_and_escalates(self) -> None:
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self._write_active_snapshot(snapshot_dir)
        marker = _marker_comment(
            "fullsend-ai[bot]", 3, 0, None, _iso(95), _iso(95), marker_id=917
        )
        # An id that survives JSON but breaks int(): the marker becomes
        # unreadable-malformed, no marker is migrated or appended, and the
        # module escalates per REQ-COORD-00046.
        marker["id"] = "1e10"
        comments_dir = self._write_issue_comments(
            123,
            [_coder_status_comment(9037, 90), marker],
        )
        events_file = self.fixtures / "events_123.json"
        events_file.write_text("[]", encoding="utf-8")
        run_file = self._write_coder_run(9037, "failure", 90)
        result = self._run(
            FAKE_GH_ISSUE_COMMENTS_DIR=str(comments_dir),
            FAKE_GH_ISSUE_EVENTS_FILE=str(events_file),
            FAKE_GH_CODER_RUN_FILE=str(run_file),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        log = self._gh_log_text()
        self.assertIn(
            f"POST repos/{REPO_SLUG}/issues/123/labels -f labels[]=needs-human", log
        )
        # The malformed marker itself is never PATCHed and no new marker
        # comment is appended.
        self.assertNotIn(f"PATCH repos/{REPO_SLUG}/issues/comments/", log)
        bodies = re.findall(
            rf"POST repos/{REPO_SLUG}/issues/\d+/comments[^\n]*\n"
            r"--- file: \S+ ---\n(.*?)\n--- end file ---",
            log,
            re.DOTALL,
        )
        self.assertEqual(
            [b for b in bodies if "protobot-coordinator:retry-marker" in b],
            [],
        )

    def test_member_authored_open_pr_blocks_redispatch(self) -> None:
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self._write_active_snapshot(snapshot_dir)
        comments_dir = self._write_issue_comments(
            123,
            [
                _coder_status_comment(9038, 90),
                _marker_comment(
                    "fullsend-ai[bot]", 0, 0, None, _iso(95), _iso(95), marker_id=918
                ),
            ],
        )
        run_file = self._write_coder_run(9038, "failure", 90)
        prs_file = self.fixtures / "open_prs.json"
        prs_file.write_text(
            json.dumps(
                [
                    {
                        "number": 90,
                        "head": {"ref": "agent/123-x"},
                        "user": {"login": "human-reviewer"},
                        "author_association": "MEMBER",
                        "created_at": _iso(10),
                    }
                ]
            ),
            encoding="utf-8",
        )
        # A repository member's open pull request on the coder branch
        # holds the linked-PR guard.
        result = self._run(
            FAKE_GH_ISSUE_COMMENTS_DIR=str(comments_dir),
            FAKE_GH_CODER_RUN_FILE=str(run_file),
            FAKE_GH_OPEN_PRS_FILE=str(prs_file),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("Re-dispatched issue #123", result.stdout)
        log = self._gh_log_text()
        self.assertNotIn("issues/123/labels/ready-to-code", log)
        self.assertNotIn(
            f"POST repos/{REPO_SLUG}/issues/123/labels -f labels[]=ready-to-code",
            log,
        )
        self.assertNotIn(f"POST repos/{REPO_SLUG}/issues/123/comments", log)

    def test_fork_authored_open_pr_does_not_block_redispatch(self) -> None:
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self._write_active_snapshot(snapshot_dir)
        comments_dir = self._write_issue_comments(
            123,
            [
                _coder_status_comment(9039, 90),
                _marker_comment(
                    "fullsend-ai[bot]", 0, 0, None, _iso(95), _iso(95), marker_id=919
                ),
            ],
        )
        run_file = self._write_coder_run(9039, "failure", 90)
        prs_file = self.fixtures / "open_prs.json"
        prs_file.write_text(
            json.dumps(
                [
                    {
                        "number": 91,
                        "head": {"ref": "agent/123-x"},
                        "user": {"login": "fork-rando"},
                        "author_association": "NONE",
                        "created_at": _iso(10),
                    }
                ]
            ),
            encoding="utf-8",
        )
        # A fork pull request holds no guard; the failure still re-dispatches.
        result = self._run(
            FAKE_GH_ISSUE_COMMENTS_DIR=str(comments_dir),
            FAKE_GH_CODER_RUN_FILE=str(run_file),
            FAKE_GH_OPEN_PRS_FILE=str(prs_file),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Re-dispatched issue #123", result.stdout)

    def test_completed_run_with_unfinalized_status_comment_surfaces_it(self) -> None:
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self._write_active_snapshot(snapshot_dir)
        comments_dir = self._write_issue_comments(
            123,
            [
                _coder_status_comment(9081, 90, terminal=False),
                _marker_comment(
                    "fullsend-ai[bot]", 0, 0, None, _iso(95), _iso(95), marker_id=921
                ),
            ],
        )
        run_file = self._write_coder_run(9081, "failure", 90)
        # A completed run whose agent-status comment was never finalized:
        # zero re-dispatch (liveness holds), api_errors surfaces it, exit 0.
        result = self._run(
            FAKE_GH_ISSUE_COMMENTS_DIR=str(comments_dir),
            FAKE_GH_CODER_RUN_FILE=str(run_file),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            "coder run 9081 completed but its agent-status comment was never finalized",
            result.stderr,
        )
        self.assertIn(
            "coder run 9081 completed but its agent-status comment was never finalized",
            self._gh_log_text(),
        )
        log = self._gh_log_text()
        self.assertNotIn("PATCH ", log)
        self.assertNotIn("issues/123/labels", log)
        self.assertIn("Mutations applied: 0", log)

    def test_apply_phase_live_runs_query_failure_defers_redispatch(self) -> None:
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self._write_active_snapshot(snapshot_dir)
        comments_dir = self._write_issue_comments(
            123,
            [
                _coder_status_comment(9082, 90),
                _marker_comment(
                    "fullsend-ai[bot]", 0, 0, None, _iso(95), _iso(95), marker_id=922
                ),
            ],
        )
        run_file = self._write_coder_run(9082, "failure", 90)
        # The apply-phase live-runs list queries fail, so the collected
        # action is deferred: no label toggle, no marker PATCH, and the
        # failure shows up in the status comment.
        result = self._run(
            FAKE_GH_ISSUE_COMMENTS_DIR=str(comments_dir),
            FAKE_GH_CODER_RUN_FILE=str(run_file),
            FAKE_GH_RUNS_FAIL="1",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        log = self._gh_log_text()
        self.assertIn(
            "in-flight workflow runs query failed; re-dispatch actions deferred", log
        )
        self.assertNotIn("PATCH ", log)
        self.assertNotIn("issues/123/labels", log)
        self.assertIn("Mutations applied: 0", log)

    def test_second_redispatch_cycle_increments_again(self) -> None:
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self._write_active_snapshot(snapshot_dir)
        marker = _marker_comment(
            "fullsend-ai[bot]", 1, 0, "9001", _iso(95), _iso(95), marker_id=923
        )
        comments_v1 = self._write_issue_comments(
            123, [_coder_status_comment(9083, 90), marker]
        )
        run_file = self._write_coder_run(9083, "failure", 90)
        result = self._run(
            FAKE_GH_ISSUE_COMMENTS_DIR=str(comments_v1),
            FAKE_GH_CODER_RUN_FILE=str(run_file),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Re-dispatched issue #123", result.stdout)
        log = self._gh_log_text()
        first_bodies = _patch_bodies(log, 923)
        self.assertEqual(len(first_bodies), 1)
        self.assertIn('"preflight_retry_count":2', first_bodies[0])
        self.assertIn('"last_run_id":"9083"', first_bodies[0])
        # Second cycle: add the next coder status comment and its run with
        # a HIGHER id; the marker fixture carries the exact body this
        # coordinator wrote (count 2), so the retry increments to 3.
        comments_v2 = self._write_issue_comments(
            123,
            [
                _coder_status_comment(9083, 90),
                _coder_status_comment(9084, 85),
                {
                    "id": 923,
                    "body": first_bodies[0],
                    "user": {"login": "fullsend-ai[bot]", "type": "Bot"},
                    "created_at": _iso(95),
                    "updated_at": _iso(95),
                },
            ],
        )
        run_file_2 = self._write_coder_run(9084, "failure", 90)
        result2 = self._run(
            FAKE_GH_ISSUE_COMMENTS_DIR=str(comments_v2),
            FAKE_GH_CODER_RUN_FILE=str(run_file_2),
        )
        self.assertEqual(result2.returncode, 0, result2.stderr)
        self.assertIn("Re-dispatched issue #123", result2.stdout)
        log = self._gh_log_text()
        bodies = _patch_bodies(log, 923)
        self.assertEqual(len(bodies), 2)
        self.assertIn('"preflight_retry_count":3', bodies[1])
        self.assertIn('"last_run_id":"9084"', bodies[1])

    def test_in_progress_fetched_run_gets_no_evaluation(self) -> None:
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self._write_active_snapshot(snapshot_dir)
        comments_dir = self._write_issue_comments(
            123,
            [
                _coder_status_comment(9085, 10),
                _marker_comment(
                    "fullsend-ai[bot]", 0, 0, None, _iso(95), _iso(95), marker_id=924
                ),
            ],
        )
        # The fetched run is still in progress: no evaluation happens and
        # no writes occur for the issue.
        in_progress_run = {
            "id": 9085,
            "name": "fullsend",
            "event": "issue_comment",
            "head_branch": "main",
            "status": "in_progress",
            "conclusion": None,
            "created_at": _iso(10),
            "updated_at": _iso(10),
        }
        run_file = self.fixtures / "coder_run_9085.json"
        run_file.write_text(json.dumps(in_progress_run), encoding="utf-8")
        result = self._run(
            FAKE_GH_ISSUE_COMMENTS_DIR=str(comments_dir),
            FAKE_GH_CODER_RUN_FILE=str(run_file),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("No ended coder run for #123", result.stdout)
        log = self._gh_log_text()
        self.assertNotIn("PATCH ", log)
        self.assertNotIn("issues/123/labels", log)
        self.assertIn("Mutations applied: 0", log)

    def test_newer_coder_run_records_deferred_at_apply_time(self) -> None:
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self._write_active_snapshot(snapshot_dir)
        marker = _marker_comment(
            "fullsend-ai[bot]", 0, 0, None, _iso(95), _iso(95), marker_id=925
        )
        comments_dir = self._write_issue_comments(
            123,
            [_coder_status_comment(9017, 90), marker],
        )
        # Between the record loop and the apply phase a newer terminal
        # coder comment appears; the revalidation must defer the action.
        after_file = self.fixtures / "comments_after_123.json"
        after_file.write_text(
            json.dumps(
                [
                    _coder_status_comment(9017, 90),
                    _coder_status_comment(9018, 5),
                    marker,
                ]
            ),
            encoding="utf-8",
        )
        run_file = self._write_coder_run(9017, "failure", 90)
        result = self._run(
            FAKE_GH_ISSUE_COMMENTS_DIR=str(comments_dir),
            FAKE_GH_CODER_RUN_FILE=str(run_file),
            FAKE_GH_COMMENTS_AFTER_FILE=str(after_file),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("a newer coder run is recorded", result.stdout)
        log = self._gh_log_text()
        self.assertIn("a newer coder run is recorded", log)
        self.assertNotIn(
            f"POST repos/{REPO_SLUG}/issues/123/labels -f labels[]=ready-to-code",
            log,
        )
        self.assertNotIn(
            f"DELETE repos/{REPO_SLUG}/issues/123/labels/ready-to-code", log
        )
        self.assertNotIn("PATCH ", log)
        self.assertIn("Mutations applied: 0", log)

    def test_non_terminal_anchored_comment_deferred_at_apply_time(self) -> None:
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self._write_active_snapshot(snapshot_dir)
        marker = _marker_comment(
            "fullsend-ai[bot]", 0, 0, None, _iso(95), _iso(95), marker_id=926
        )
        comments_dir = self._write_issue_comments(
            123,
            [_coder_status_comment(9017, 90), marker],
        )
        # At apply time the anchored run's own status comment is
        # non-terminal: the dispatch would be live, so it is deferred.
        after_file = self.fixtures / "comments_after_123.json"
        after_file.write_text(
            json.dumps(
                [
                    _coder_status_comment(9017, 5, terminal=False),
                    marker,
                ]
            ),
            encoding="utf-8",
        )
        run_file = self._write_coder_run(9017, "failure", 90)
        result = self._run(
            FAKE_GH_ISSUE_COMMENTS_DIR=str(comments_dir),
            FAKE_GH_CODER_RUN_FILE=str(run_file),
            FAKE_GH_COMMENTS_AFTER_FILE=str(after_file),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("a coder run is live", result.stdout)
        log = self._gh_log_text()
        self.assertIn("a coder run is live", log)
        self.assertNotIn(
            f"POST repos/{REPO_SLUG}/issues/123/labels -f labels[]=ready-to-code",
            log,
        )
        self.assertNotIn("PATCH ", log)
        self.assertIn("Mutations applied: 0", log)

    def test_cap_escalation_deferred_when_human_fs_code_postdates_marker(self) -> None:
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self._write_active_snapshot(snapshot_dir)
        marker = _marker_comment(
            "fullsend-ai[bot]", 3, 0, None, _iso(95), _iso(95), marker_id=927
        )
        comments_dir = self._write_issue_comments(
            123,
            [_coder_status_comment(9017, 90), marker],
        )
        events_file = self.fixtures / "events_123.json"
        events_file.write_text("[]", encoding="utf-8")
        # The human /fs-code comment is only present at apply time, not at
        # evaluation time, so the escalation is collected but must be
        # deferred by the apply-time freshness revalidation.
        after_file = self.fixtures / "comments_after_123.json"
        after_file.write_text(
            json.dumps(
                [
                    _coder_status_comment(9017, 90),
                    marker,
                    {
                        "id": 970,
                        "body": "/fs-code please re-run this",
                        "user": {"login": "human-user", "type": "User"},
                        "created_at": _iso(0),
                        "updated_at": _iso(0),
                    },
                ]
            ),
            encoding="utf-8",
        )
        run_file = self._write_coder_run(9017, "failure", 90)
        result = self._run(
            FAKE_GH_ISSUE_COMMENTS_DIR=str(comments_dir),
            FAKE_GH_ISSUE_EVENTS_FILE=str(events_file),
            FAKE_GH_CODER_RUN_FILE=str(run_file),
            FAKE_GH_COMMENTS_AFTER_FILE=str(after_file),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("a fresh human intervention comment was posted", result.stdout)
        log = self._gh_log_text()
        self.assertNotIn("labels[]=needs-human", log)
        self.assertNotIn("Automatic re-dispatch is halted", log)
        self.assertIn("a fresh human intervention comment was posted", log)
        self.assertIn("Mutations applied: 0", log)

    def test_cap_escalation_deferred_when_issue_carries_needs_replan_at_apply(
        self,
    ) -> None:
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self._write_active_snapshot(snapshot_dir)
        marker = _marker_comment(
            "fullsend-ai[bot]", 3, 0, None, _iso(95), _iso(95), marker_id=928
        )
        comments_dir = self._write_issue_comments(
            123,
            [_coder_status_comment(9017, 90), marker],
        )
        events_file = self.fixtures / "events_123.json"
        events_file.write_text("[]", encoding="utf-8")
        run_file = self._write_coder_run(9017, "failure", 90)
        # The apply-phase issue GET sees needs-replan, a human gate the
        # evaluation could not see (it read the staged snapshot); the
        # escalation must defer.
        result = self._run(
            FAKE_GH_ISSUE_COMMENTS_DIR=str(comments_dir),
            FAKE_GH_ISSUE_EVENTS_FILE=str(events_file),
            FAKE_GH_CODER_RUN_FILE=str(run_file),
            FAKE_GH_ISSUE_LABELS="assignment-active,ready-to-code,needs-replan",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("the issue now carries needs-replan", result.stdout)
        log = self._gh_log_text()
        self.assertNotIn("labels[]=needs-human", log)
        self.assertNotIn("Automatic re-dispatch is halted", log)
        self.assertIn("the issue now carries needs-replan", log)
        self.assertIn("Mutations applied: 0", log)

    def test_fresh_fs_code_at_apply_time_defers_migrated_issue(self) -> None:
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self._write_active_snapshot(snapshot_dir)
        # Markerless issue: comments carry only the coder status comment.
        comments_dir = self._write_issue_comments(
            123,
            [_coder_status_comment(9017, 90)],
        )
        # At apply time a fresh human /fs-code comment appears. The
        # migration happens in this same run, so the comment must postdate
        # the zeroed marker's watermark for the deferral to fire; one
        # minute into the future models a comment posted after the marker
        # was created this run.
        after_file = self.fixtures / "comments_after_123.json"
        after_file.write_text(
            json.dumps(
                [
                    _coder_status_comment(9017, 90),
                    {
                        "id": 971,
                        "body": "/fs-code please re-run this",
                        "user": {"login": "human-user", "type": "User"},
                        "created_at": _iso(-1),
                        "updated_at": _iso(-1),
                    },
                ]
            ),
            encoding="utf-8",
        )
        run_file = self._write_coder_run(9017, "failure", 90)
        result = self._run(
            FAKE_GH_ISSUE_COMMENTS_DIR=str(comments_dir),
            FAKE_GH_CODER_RUN_FILE=str(run_file),
            FAKE_GH_COMMENTS_AFTER_FILE=str(after_file),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        log = self._gh_log_text()
        # The migration marker POST happened for the markerless issue.
        marker_posts = re.findall(
            rf"POST repos/{REPO_SLUG}/issues/123/comments[^\n]*\n"
            r"--- file: \S+ ---\n(.*?)\n--- end file ---",
            log,
            re.DOTALL,
        )
        self.assertTrue(
            any("protobot-coordinator:retry-marker" in body for body in marker_posts),
            "expected the migration's marker POST in the log",
        )
        # The deferral fired: no ready-to-code toggle and no marker PATCH
        # (increment), and the log carries the fresh-human-comment line.
        self.assertIn("a fresh human intervention comment was posted", result.stdout)
        self.assertIn("a fresh human intervention comment was posted", log)
        self.assertNotIn(
            f"POST repos/{REPO_SLUG}/issues/123/labels -f labels[]=ready-to-code",
            log,
        )
        self.assertNotIn(
            f"DELETE repos/{REPO_SLUG}/issues/123/labels/ready-to-code", log
        )
        self.assertNotIn("PATCH ", log)

    def test_fresh_fs_code_at_apply_time_defers_redispatch(self) -> None:
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self._write_active_snapshot(snapshot_dir)
        marker = _marker_comment(
            "fullsend-ai[bot]", 0, 0, None, _iso(95), _iso(95), marker_id=929
        )
        comments_dir = self._write_issue_comments(
            123,
            [_coder_status_comment(9017, 90), marker],
        )
        # The dispatch is collected at evaluation; at apply time a fresh
        # human /fs-code comment has appeared: the action must defer.
        after_file = self.fixtures / "comments_after_123.json"
        after_file.write_text(
            json.dumps(
                [
                    _coder_status_comment(9017, 90),
                    marker,
                    {
                        "id": 971,
                        "body": "/fs-code please re-run this",
                        "user": {"login": "human-user", "type": "User"},
                        "created_at": _iso(0),
                        "updated_at": _iso(0),
                    },
                ]
            ),
            encoding="utf-8",
        )
        run_file = self._write_coder_run(9017, "failure", 90)
        result = self._run(
            FAKE_GH_ISSUE_COMMENTS_DIR=str(comments_dir),
            FAKE_GH_CODER_RUN_FILE=str(run_file),
            FAKE_GH_COMMENTS_AFTER_FILE=str(after_file),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("a fresh human intervention comment was posted", result.stdout)
        log = self._gh_log_text()
        self.assertNotIn(
            f"POST repos/{REPO_SLUG}/issues/123/labels -f labels[]=ready-to-code",
            log,
        )
        self.assertNotIn(
            f"DELETE repos/{REPO_SLUG}/issues/123/labels/ready-to-code", log
        )
        self.assertNotIn("PATCH ", log)
        self.assertNotIn("labels[]=needs-human", log)

    def test_issue_read_failure_during_toggle_reverts_marker(self) -> None:
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self._write_active_snapshot(snapshot_dir)
        marker = _marker_comment(
            "fullsend-ai[bot]", 0, 0, "9001", _iso(95), _iso(95), marker_id=930
        )
        comments_dir = self._write_issue_comments(
            123,
            [_coder_status_comment(9021, 90), marker],
        )
        run_file = self._write_coder_run(9021, "failure", 90)
        # The ready-to-code DELETE fails; the fresh re-read of the issue
        # also fails, so the toggle is treated as failed: the POST is
        # skipped and the marker increment is reverted. The counter knob
        # fails the second #123 GET (the fresh re-read), leaving the
        # apply loop's liveness re-check alone.
        fail_counter = self.fixtures / "issue_get_count.txt"
        result = self._run(
            FAKE_GH_ISSUE_COMMENTS_DIR=str(comments_dir),
            FAKE_GH_CODER_RUN_FILE=str(run_file),
            FAKE_GH_READY_TO_CODE_DELETE_FAIL="1",
            FAKE_GH_ISSUE_FAIL_AFTER="1",
            FAKE_GH_ISSUE_FAIL_COUNT_FILE=str(fail_counter),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            "could not re-fetch the issue live",
            result.stderr,
        )
        log = self._gh_log_text()
        self.assertNotIn(
            f"POST repos/{REPO_SLUG}/issues/123/labels -f labels[]=ready-to-code",
            log,
        )
        bodies = _patch_bodies(log, 930)
        self.assertEqual(len(bodies), 2)
        self.assertIn('"preflight_retry_count":1', bodies[0])
        self.assertIn('"last_run_id":"9021"', bodies[0])
        self.assertIn('"preflight_retry_count":0', bodies[1])
        self.assertIn("Mutations applied: 0", log)

    def test_no_pr_comment_failure_aborts_action(self) -> None:
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self._write_active_snapshot(
            snapshot_dir,
            evidence_report=_complete_evidence_report({"REQ-COORD-00099": "untested"}),
        )
        comments_dir = self._write_issue_comments(
            123,
            [
                _coder_status_comment(9022, 90),
                _marker_comment(
                    "fullsend-ai[bot]", 0, 0, None, _iso(95), _iso(95), marker_id=931
                ),
            ],
        )
        run_file = self._write_coder_run(9022, "success", 90)
        # The no-PR notice comment POST fails: the action aborts before any
        # marker increment or label toggle; the run stays retryable.
        result = self._run(
            FAKE_GH_ISSUE_COMMENTS_DIR=str(comments_dir),
            FAKE_GH_CODER_RUN_FILE=str(run_file),
            FAKE_GH_ESCALATION_COMMENT_FAIL="1",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            "no-PR re-dispatch comment failed; action aborted (retryable)",
            result.stderr,
        )
        log = self._gh_log_text()
        self.assertNotIn(f"PATCH repos/{REPO_SLUG}/issues/comments/931", log)
        self.assertNotIn(
            f"POST repos/{REPO_SLUG}/issues/123/labels -f labels[]=ready-to-code",
            log,
        )
        self.assertNotIn(
            f"DELETE repos/{REPO_SLUG}/issues/123/labels/ready-to-code", log
        )
        self.assertIn("Mutations applied: 0", log)

    def test_deferral_suppresses_state_digest(self) -> None:
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self._write_active_snapshot(snapshot_dir)
        comments_dir = self._write_issue_comments(
            123,
            [
                _coder_status_comment(9011, 90),
                _marker_comment(
                    "fullsend-ai[bot]", 0, 0, None, _iso(95), _iso(95), marker_id=932
                ),
            ],
        )
        run_file = self._write_coder_run(9011, "failure", 90)
        # A live run holds the dispatch; the deferral must withhold the
        # state-digest marker so the next pass re-evaluates the issue.
        live_runs_file = self.fixtures / "live_runs.json"
        live_runs_file.write_text(
            json.dumps(
                {
                    "workflow_runs": [
                        {
                            "id": 9100,
                            "name": "fullsend",
                            "status": "in_progress",
                            "conclusion": None,
                            "head_branch": "agent/123-x",
                            "head_repository": {"full_name": REPO_SLUG},
                            "created_at": _iso(10),
                            "updated_at": _iso(10),
                        }
                    ]
                }
            ),
            encoding="utf-8",
        )
        result = self._run(
            FAKE_GH_ISSUE_COMMENTS_DIR=str(comments_dir),
            FAKE_GH_CODER_RUN_FILE=str(run_file),
            FAKE_GH_LIVE_RUNS_FILE=str(live_runs_file),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        log = self._gh_log_text()
        self.assertNotIn("protobot-coordinator:state-digest:", log)
        self.assertIn("the state-digest marker is withheld this run", result.stdout)

    def test_escalation_resume_applies_labels_without_duplicate_notice(self) -> None:
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self._write_active_snapshot(snapshot_dir)
        marker = _marker_comment(
            "fullsend-ai[bot]", 3, 0, None, _iso(95), _iso(95), marker_id=933
        )
        comments_dir = self._write_issue_comments(
            123,
            [_coder_status_comment(9013, 90), marker],
        )
        events_file = self.fixtures / "events_123.json"
        events_file.write_text("[]", encoding="utf-8")
        run_file = self._write_coder_run(9013, "failure", 90)
        # First pass: the notice comment posts, needs-human fails.
        result1 = self._run(
            FAKE_GH_ISSUE_COMMENTS_DIR=str(comments_dir),
            FAKE_GH_ISSUE_EVENTS_FILE=str(events_file),
            FAKE_GH_CODER_RUN_FILE=str(run_file),
            FAKE_GH_NEEDS_HUMAN_POST_FAIL="1",
        )
        self.assertEqual(result1.returncode, 0, result1.stderr)
        self.assertIn("could not apply needs-human", result1.stderr)
        log1 = self._gh_log_text()
        self.assertIn("Automatic re-dispatch is halted:", log1)
        self.assertNotIn("Escalated issue #123", result1.stdout)
        # Rebuild the fixture with the pass-1 notice comment added.
        notice_bodies = re.findall(
            r"POST repos/octo/example/issues/123/comments[^\n]*\n"
            r"--- file: \S+ ---\n(.*?)\n--- end file ---",
            log1,
            re.DOTALL,
        )
        self.assertEqual(len(notice_bodies), 1)
        events_dir2 = self.fixtures / "issue-comments2"
        events_dir2.mkdir(exist_ok=True)
        comments2 = [
            _coder_status_comment(9013, 90),
            marker,
            {
                "id": 972,
                "body": notice_bodies[0],
                "user": {"login": "fullsend-ai[bot]", "type": "Bot"},
                "created_at": _iso(10),
                "updated_at": _iso(10),
            },
        ]
        (events_dir2 / "comments_123.json").write_text(
            json.dumps(comments2), encoding="utf-8"
        )
        # Second pass: the notice already exists, so it is NOT posted
        # again; the label steps proceed directly.
        result2 = self._run(
            FAKE_GH_ISSUE_COMMENTS_DIR=str(events_dir2),
            FAKE_GH_ISSUE_EVENTS_FILE=str(events_file),
            FAKE_GH_CODER_RUN_FILE=str(run_file),
        )
        self.assertEqual(result2.returncode, 0, result2.stderr)
        self.assertIn("Escalated issue #123 to needs-human", result2.stdout)
        log = self._gh_log_text()
        # Exactly one escalation comment POST body in the whole log
        # (pass 1 only; pass 2 resumes without re-posting).
        self.assertEqual(log.count("Automatic re-dispatch is halted:"), 1)
        self.assertIn(
            f"POST repos/{REPO_SLUG}/issues/123/labels -f labels[]=needs-human", log
        )

    def test_unusable_marker_id_below_cap_escalates(self) -> None:
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self._write_active_snapshot(snapshot_dir)
        marker = _marker_comment(
            "fullsend-ai[bot]", 0, 0, None, _iso(95), _iso(95), marker_id=934
        )
        # The trusted marker's comment id survives JSON but breaks int().
        marker["id"] = "1e10"
        comments_dir = self._write_issue_comments(
            123,
            [_coder_status_comment(9014, 90), marker],
        )
        events_file = self.fixtures / "events_123.json"
        events_file.write_text("[]", encoding="utf-8")
        run_file = self._write_coder_run(9014, "failure", 90)
        # Below the retry cap: the unreadable marker still escalates to
        # needs-human; no toggle, no marker PATCH.
        result = self._run(
            FAKE_GH_ISSUE_COMMENTS_DIR=str(comments_dir),
            FAKE_GH_ISSUE_EVENTS_FILE=str(events_file),
            FAKE_GH_CODER_RUN_FILE=str(run_file),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Escalated issue #123 to needs-human", result.stdout)
        log = self._gh_log_text()
        self.assertIn(
            f"POST repos/{REPO_SLUG}/issues/123/labels -f labels[]=needs-human", log
        )
        self.assertNotIn(
            f"POST repos/{REPO_SLUG}/issues/123/labels -f labels[]=ready-to-code",
            log,
        )
        self.assertNotIn("PATCH ", log)
        self.assertIn("unusable", log)

    def test_events_failure_defers_cap_escalation(self) -> None:
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self._write_active_snapshot(snapshot_dir)
        comments_dir = self._write_issue_comments(
            123,
            [
                _coder_status_comment(9012, 90),
                _marker_comment(
                    "fullsend-ai[bot]", 3, 0, None, _iso(95), _iso(95), marker_id=888
                ),
            ],
        )
        run_file = self._write_coder_run(9012, "failure", 90)
        result = self._run(
            FAKE_GH_ISSUE_COMMENTS_DIR=str(comments_dir),
            FAKE_GH_ISSUE_EVENTS_FILE="/nonexistent/events_123.json",
            FAKE_GH_CODER_RUN_FILE=str(run_file),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            "Deferring the cap escalation of #123: the label events could not be read this run",
            result.stderr,
        )
        log = self._gh_log_text()
        self.assertNotIn("labels[]=needs-human", log)
        self.assertNotIn("PATCH ", log)
        self.assertNotIn("issues/123/labels/ready-to-code", log)
        self.assertNotIn(
            f"POST repos/{REPO_SLUG}/issues/123/labels -f labels[]=ready-to-code",
            log,
        )
        self.assertNotIn(f"POST repos/{REPO_SLUG}/issues/123/comments", log)

    def test_unreadable_marker_escalates_even_when_events_unreadable(self) -> None:
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self._write_active_snapshot(snapshot_dir)
        comments_dir = self._write_issue_comments(
            123,
            [
                _coder_status_comment(9013, 90),
                _raw_marker_comment(
                    "<!-- protobot-coordinator:retry-marker:this-is-not-json -->",
                    "fullsend-ai[bot]",
                    _iso(95),
                    _iso(95),
                    marker_id=889,
                ),
            ],
        )
        run_file = self._write_coder_run(9013, "failure", 90)
        result = self._run(
            FAKE_GH_ISSUE_COMMENTS_DIR=str(comments_dir),
            FAKE_GH_ISSUE_EVENTS_FILE="/nonexistent/events_123.json",
            FAKE_GH_CODER_RUN_FILE=str(run_file),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        log = self._gh_log_text()
        # An unreadable-marker escalation proceeds regardless of events_ok.
        self.assertIn(
            f"POST repos/{REPO_SLUG}/issues/123/labels -f labels[]=needs-human", log
        )

    def test_escalation_applies_needs_human_when_prior_label_removal_fails(
        self,
    ) -> None:
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self._write_active_snapshot(snapshot_dir)
        marker = _marker_comment(
            "fullsend-ai[bot]", 3, 0, None, _iso(95), _iso(95), marker_id=910
        )
        comments_dir = self._write_issue_comments(
            123, [_coder_status_comment(9030, 90), marker]
        )
        events_file = self.fixtures / "events_123.json"
        events_file.write_text("[]", encoding="utf-8")
        run_file = self._write_coder_run(9030, "failure", 90)
        # The cap escalation is collected; the DELETE of the prior
        # coordination label fails but is tolerated: the comment is posted
        # first, then needs-human is applied anyway, and the failure is
        # recorded in the run log.
        result = self._run(
            FAKE_GH_ISSUE_COMMENTS_DIR=str(comments_dir),
            FAKE_GH_ISSUE_EVENTS_FILE=str(events_file),
            FAKE_GH_CODER_RUN_FILE=str(run_file),
            FAKE_GH_ABSENT_LABELS="ready-to-code",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            "could not remove ready-to-code for the escalation",
            result.stderr,
        )
        log = self._gh_log_text()
        self.assertIn(
            f"POST repos/{REPO_SLUG}/issues/123/labels -f labels[]=needs-human", log
        )
        self.assertIn("Automatic re-dispatch is halted", log)
        self.assertIn("Mutations applied: 1", log)
        self.assertIn("escalation could not remove ready-to-code", log)

    def test_escalation_comment_failure_aborts_escalation(self) -> None:
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self._write_active_snapshot(snapshot_dir)
        marker = _marker_comment(
            "fullsend-ai[bot]", 3, 0, None, _iso(95), _iso(95), marker_id=911
        )
        comments_dir = self._write_issue_comments(
            123, [_coder_status_comment(9031, 90), marker]
        )
        events_file = self.fixtures / "events_123.json"
        events_file.write_text("[]", encoding="utf-8")
        run_file = self._write_coder_run(9031, "failure", 90)
        # The escalation comment POST fails: the escalation is aborted
        # entirely -- no label removal, no needs-human, no applied op.
        result = self._run(
            FAKE_GH_ISSUE_COMMENTS_DIR=str(comments_dir),
            FAKE_GH_ISSUE_EVENTS_FILE=str(events_file),
            FAKE_GH_CODER_RUN_FILE=str(run_file),
            FAKE_GH_ESCALATION_COMMENT_FAIL="1",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("the escalation is aborted this run", result.stderr)
        log = self._gh_log_text()
        self.assertNotIn("labels[]=needs-human", log)
        self.assertNotIn(
            f"DELETE repos/{REPO_SLUG}/issues/123/labels/ready-to-code", log
        )
        self.assertNotIn("Escalated issue #123", result.stdout)
        self.assertIn("Mutations applied: 0", log)

    def test_closed_issue_mid_run_gets_no_writes(self) -> None:
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self._write_active_snapshot(snapshot_dir)
        comments_dir = self._write_issue_comments(
            123,
            [
                _coder_status_comment(9014, 90),
                _marker_comment(
                    "fullsend-ai[bot]", 0, 0, None, _iso(95), _iso(95), marker_id=777
                ),
            ],
        )
        run_file = self._write_coder_run(9014, "failure", 90)
        # The issue closed (or lost assignment-active) after the snapshot.
        result = self._run(
            FAKE_GH_ISSUE_COMMENTS_DIR=str(comments_dir),
            FAKE_GH_CODER_RUN_FILE=str(run_file),
            FAKE_GH_CLOSED_ISSUES="123",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("closed or no longer carries assignment-active", result.stderr)
        log = self._gh_log_text()
        self.assertNotIn("issues/123/labels", log)
        self.assertNotIn("PATCH ", log)
        self.assertNotIn(f"POST repos/{REPO_SLUG}/issues/123/comments", log)

    def test_closed_pr_created_after_run_links_and_suppresses_redispatch(
        self,
    ) -> None:
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self._write_active_snapshot(snapshot_dir)
        comments_dir = self._write_issue_comments(
            123,
            [
                _coder_status_comment(9015, 90),
                _marker_comment(
                    "fullsend-ai[bot]", 0, 0, None, _iso(5), _iso(5), marker_id=899
                ),
            ],
        )
        run_file = self._write_coder_run(9015, "success", 90)
        # The PR was created after the run started, so it is that run's
        # linked PR: success_with_pr, no re-dispatch.
        closed_prs_file = self.fixtures / "closed_prs.json"
        closed_prs_file.write_text(
            json.dumps(
                [
                    {
                        "number": 67,
                        "head": {"ref": "agent/123-x"},
                        "user": {"login": "fullsend-ai-coder[bot]"},
                        "created_at": _iso(30),
                        "closed_at": _iso(20),
                    }
                ]
            ),
            encoding="utf-8",
        )
        result = self._run(
            FAKE_GH_ISSUE_COMMENTS_DIR=str(comments_dir),
            FAKE_GH_CODER_RUN_FILE=str(run_file),
            FAKE_GH_CLOSED_PRS_FILE=str(closed_prs_file),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        log = self._gh_log_text()
        self.assertNotIn("issues/123/labels/ready-to-code", log)
        self.assertNotIn(
            f"POST repos/{REPO_SLUG}/issues/123/labels -f labels[]=ready-to-code",
            log,
        )
        self.assertNotIn("PATCH ", log)
        self.assertNotIn("needs-human", log)
        self.assertNotIn(f"POST repos/{REPO_SLUG}/issues/123/comments", log)

    def test_main_head_mismatch_defers_reset_and_migration(self) -> None:
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        # A second managed assignment-active issue with no retry marker and
        # a failed run on its branch: a HEAD mismatch must defer its
        # migration too, not only the reset of #123.
        self._write_snapshot(
            snapshot_dir,
            open_issues=[
                _managed_issue_active(123, requirements=["REQ-COORD-00099"]),
                _managed_issue_active(124, requirements=["REQ-COORD-00097"]),
            ],
            evidence_report=_complete_evidence_report(
                {"REQ-COORD-00099": "untested", "REQ-COORD-00097": "untested"}
            ),
        )
        self._write_proposal(
            _valid_proposal(
                gap_accounting=[
                    {
                        "requirement_id": "REQ-COORD-00099",
                        "disposition": "active",
                        "managed_issue": 123,
                        "blocking_issue": None,
                    },
                    {
                        "requirement_id": "REQ-COORD-00097",
                        "disposition": "active",
                        "managed_issue": 124,
                        "blocking_issue": None,
                    },
                ]
            )
        )
        marker = _marker_comment(
            "fullsend-ai[bot]", 2, 0, None, _iso(180), _iso(180), marker_id=891
        )
        comments_dir = self._write_issue_comments(
            123,
            [
                _coder_status_comment(9016, 90),
                marker,
                {
                    "id": 951,
                    "body": "/fs-code please re-run this",
                    "user": {"login": "human-user", "type": "User"},
                    "created_at": _iso(5),
                    "updated_at": _iso(5),
                },
            ],
        )
        # Issue 124 also has a coder run and a status comment naming it,
        # so its migration marker would be posted if the pass were not
        # deferred. FAKE_GH_CODER_RUN_FILE stays unset so the fake
        # synthesizes a round-tripped run for each fetched id.
        self._write_issue_comments(124, [_coder_status_comment(9017, 80)])
        # main returned by every commits/main call differs from the
        # snapshot's evaluated sha: the up-front gate defers everything,
        # so even the pending marker reset is not written.
        result = self._run(
            FAKE_GH_ISSUE_COMMENTS_DIR=str(comments_dir),
            FAKE_GH_MAIN_SHA_LIST="d" * 40,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            "Deferring the re-dispatch and escalation pass: main advanced",
            result.stdout,
        )
        log = self._gh_log_text()
        self.assertNotIn("PATCH ", log)
        self.assertNotIn("issues/123/labels", log)
        self.assertNotIn("needs-human", log)
        # No retry-marker initialization may be posted to the second issue.
        self.assertNotIn(f"POST repos/{REPO_SLUG}/issues/124/comments", log)
        self.assertNotIn(f"POST repos/{REPO_SLUG}/issues/123/comments", log)

    def test_apply_phase_head_mismatch_defers_redispatch_but_keeps_reset(
        self,
    ) -> None:
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self._write_active_snapshot(snapshot_dir)
        marker = _marker_comment(
            "fullsend-ai[bot]", 2, 0, "9019", _iso(180), _iso(180), marker_id=908
        )
        comments_dir = self._write_issue_comments(
            123,
            [
                _coder_status_comment(9028, 90),
                marker,
                {
                    "id": 952,
                    "body": "/fs-code please re-run this",
                    "user": {"login": "human-user", "type": "User"},
                    "created_at": _iso(5),
                    "updated_at": _iso(5),
                },
            ],
        )
        run_file = self._write_coder_run(9028, "failure", 90)
        # The first commits/main call (the up-front gate) matches the
        # snapshot's sha, so the pass runs and the record loop writes the
        # reset; the second call (the apply-phase gate) mismatches, so the
        # collected redispatch action is deferred while the reset stays.
        result = self._run(
            FAKE_GH_ISSUE_COMMENTS_DIR=str(comments_dir),
            FAKE_GH_CODER_RUN_FILE=str(run_file),
            FAKE_GH_MAIN_SHA_LIST=f"{MAIN_SHA},{'d' * 40}",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Deferring the re-dispatch and escalation actions", result.stdout)
        log = self._gh_log_text()
        # The marker comment got exactly one PATCH: the reset (zeroed
        # counts, retained last_run_id). The deferred re-dispatch did not
        # consume the run.
        patch_bodies = re.findall(
            rf"PATCH repos/{REPO_SLUG}/issues/comments/908 -F body=@\S+\n"
            r"--- file: \S+ ---\n(.*?)\n--- end file ---",
            log,
            re.DOTALL,
        )
        self.assertEqual(len(patch_bodies), 1)
        self.assertIn('"preflight_retry_count":0', patch_bodies[0])
        self.assertIn('"no_pr_retry_count":0', patch_bodies[0])
        self.assertIn('"last_run_id":"9019"', patch_bodies[0])
        self.assertIn('"preflight_retry_count":0', log)
        # But the collected redispatch action was not applied.
        self.assertNotIn(
            f"POST repos/{REPO_SLUG}/issues/123/labels -f labels[]=ready-to-code",
            log,
        )
        self.assertNotIn(
            f"DELETE repos/{REPO_SLUG}/issues/123/labels/ready-to-code", log
        )

    def test_apply_phase_head_mismatch_defers_escalation(self) -> None:
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self._write_active_snapshot(snapshot_dir)
        marker = _marker_comment(
            "fullsend-ai[bot]", 3, 0, None, _iso(95), _iso(95), marker_id=909
        )
        comments_dir = self._write_issue_comments(
            123, [_coder_status_comment(9029, 90), marker]
        )
        events_file = self.fixtures / "events_123.json"
        events_file.write_text("[]", encoding="utf-8")
        run_file = self._write_coder_run(9029, "failure", 90)
        # The up-front gate matches; the apply-phase gate does not, so the
        # cap escalation (needs-human) is deferred too.
        result = self._run(
            FAKE_GH_ISSUE_COMMENTS_DIR=str(comments_dir),
            FAKE_GH_ISSUE_EVENTS_FILE=str(events_file),
            FAKE_GH_CODER_RUN_FILE=str(run_file),
            FAKE_GH_MAIN_SHA_LIST=f"{MAIN_SHA},{'d' * 40}",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Deferring the re-dispatch and escalation actions", result.stdout)
        log = self._gh_log_text()
        self.assertNotIn("labels[]=needs-human", log)
        self.assertNotIn("issues/123/labels", log)
        self.assertNotIn("PATCH ", log)
        self.assertNotIn(f"POST repos/{REPO_SLUG}/issues/123/comments", log)

    def test_coder_status_comment_beats_stale_branch_matched_reviewer_run(self) -> None:
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        # An in-progress fullsend pull_request reviewer run sits on the
        # coder branch in the staged live-runs view; the coder run named by
        # the fresh status comment remains the recorded run.
        reviewer_run = {
            "id": 9019,
            "name": "fullsend",
            "event": "pull_request",
            "head_branch": "agent/123-x",
            "status": "in_progress",
            "conclusion": None,
            "head_repository": {"full_name": REPO_SLUG},
            "created_at": _iso(10),
            "updated_at": _iso(10),
        }
        self._write_snapshot(
            snapshot_dir,
            open_issues=[_managed_issue_active(123, requirements=["REQ-COORD-00099"])],
            evidence_report=_complete_evidence_report({"REQ-COORD-00099": "untested"}),
            live_runs=[reviewer_run],
        )
        self._write_proposal(
            _valid_proposal(
                gap_accounting=[
                    {
                        "requirement_id": "REQ-COORD-00099",
                        "disposition": "active",
                        "managed_issue": 123,
                        "blocking_issue": None,
                    }
                ]
            )
        )
        comments_dir = self._write_issue_comments(
            123,
            [
                # Newest comment FIRST, carrying the LOWER run id: list
                # position is irrelevant; recency (created_at) decides.
                _coder_status_comment(9016, 5),
                # A stale coder status comment naming the previous run is
                # superseded by the fresher one; the fullsend pull_request
                # reviewer run above is present in live state and is never
                # requested or recorded.
                _coder_status_comment(9017, 200),
                _marker_comment(
                    "fullsend-ai[bot]", 0, 0, None, _iso(95), _iso(95), marker_id=777
                ),
            ],
        )
        run_file = self._write_coder_run(9016, "failure", 90)
        result = self._run(
            FAKE_GH_ISSUE_COMMENTS_DIR=str(comments_dir),
            FAKE_GH_CODER_RUN_FILE=str(run_file),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        log = self._gh_log_text()
        self.assertIn("actions/runs/9016", log)
        self.assertNotIn("actions/runs/9019", log)
        self.assertNotIn("actions/runs/9017", log)
        # The live reviewer run is present in the snapshot's live-runs view
        # and holds the liveness guard (any in-flight fullsend run on the
        # branch counts as live), so the dispatch is deferred this pass and
        # the marker stays untouched.
        self.assertNotIn("Re-dispatched issue #123", result.stdout)
        self.assertNotIn(f"PATCH repos/{REPO_SLUG}/issues/comments/777", log)
        self.assertIn("Mutations applied: 0", log)

    def test_pull_request_triggered_run_without_coder_status_comment_is_not_selected(
        self,
    ) -> None:
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        # An in-progress fullsend pull_request reviewer run sits on the
        # coder branch in the staged live-runs view: the branch-matched
        # reviewer run is present in live state yet is never selected
        # because there is no coder status comment.
        reviewer_run = {
            "id": 9019,
            "name": "fullsend",
            "event": "pull_request",
            "head_branch": "agent/123-x",
            "status": "in_progress",
            "conclusion": None,
            "head_repository": {"full_name": REPO_SLUG},
            "created_at": _iso(10),
            "updated_at": _iso(10),
        }
        self._write_snapshot(
            snapshot_dir,
            open_issues=[_managed_issue_active(123, requirements=["REQ-COORD-00099"])],
            evidence_report=_complete_evidence_report({"REQ-COORD-00099": "untested"}),
            live_runs=[reviewer_run],
        )
        self._write_proposal(
            _valid_proposal(
                gap_accounting=[
                    {
                        "requirement_id": "REQ-COORD-00099",
                        "disposition": "active",
                        "managed_issue": 123,
                        "blocking_issue": None,
                    }
                ]
            )
        )
        comments_dir = self._write_issue_comments(
            123,
            [
                _marker_comment(
                    "fullsend-ai[bot]", 0, 0, None, _iso(95), _iso(95), marker_id=777
                )
            ],
        )
        # The issue has no coder status comment naming any run: the
        # branch-matched reviewer run is never fetched and no evaluation
        # happens.
        result = self._run(
            FAKE_GH_ISSUE_COMMENTS_DIR=str(comments_dir),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        log = self._gh_log_text()
        # No run-by-id fetch may happen at all (the list endpoints are
        # `actions/runs?...`, not `actions/runs/<id>`).
        self.assertIsNone(re.search(r"actions/runs/\d+", log))
        self.assertIn("No ended coder run for #123", result.stdout)
        self.assertNotIn("issues/123/labels/ready-to-code", log)
        self.assertNotIn(
            f"POST repos/{REPO_SLUG}/issues/123/labels -f labels[]=ready-to-code",
            log,
        )
        self.assertNotIn("PATCH ", log)
        self.assertNotIn(f"POST repos/{REPO_SLUG}/issues/123/comments", log)


if __name__ == "__main__":
    unittest.main()
