"""Tests for the coordinator post-script (issue #369).

Exercises `.fullsend/scripts/post-protobot-coordinator.sh` against a local
git checkout and a fake `gh` CLI that serves canned GitHub API responses
and logs every call it receives, following the hermetic-fake-tool pattern
`scripts/test_pre_protobot_coordinator.py` already uses for the sibling
preflight pre-script.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import unittest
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
PARSE_MANAGED_ISSUE_SCOPE = REPO_ROOT / "scripts" / "parse_managed_issue_scope.py"
VERIFY_SOURCE_EXCLUSIONS = REPO_ROOT / "scripts" / "verify_source_exclusions.py"

COVERS = (
    "scripts/coordinator_mutations.py",
    "scripts/validate_coordinator_proposal.py",
    "scripts/coordinator_admission.py",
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
    if [ -n "${FAKE_GH_OPEN_PRS_FILE:-}" ] && [ -f "${FAKE_GH_OPEN_PRS_FILE}" ]; then
      cat "${FAKE_GH_OPEN_PRS_FILE}"
    else
      echo "[]"
    fi
    ;;
  repos/*/actions/runs*)
    if [ -n "${FAKE_GH_RUNS_FAIL:-}" ]; then
      echo "fake gh: simulated runs failure" >&2
      exit 1
    fi
    if [ -n "${FAKE_GH_LIVE_RUNS_FILE:-}" ] && [ -f "${FAKE_GH_LIVE_RUNS_FILE}" ]; then
      cat "${FAKE_GH_LIVE_RUNS_FILE}"
    else
      echo "{\"workflow_runs\": []}"
    fi
    ;;
  repos/*/issues/*/labels/*)
    label="${path##*/}"
    for missing in ${FAKE_GH_ABSENT_LABELS:-}; do
      if [ "${label}" = "${missing}" ]; then
        echo "fake gh: label not found: ${label}" >&2
        exit 1
      fi
    done
    echo "{}"
    ;;
  repos/*/issues/*/labels)
    echo "[]"
    ;;
  repos/*/issues/*/comments)
    echo "{}"
    ;;
  repos/*/issues/*)
    issue_number="${path##*/}"
    if [ "${issue_number}" = "${FAKE_GH_STATUS_ISSUE_NUMBER:-}" ] && [ "${method}" = "GET" ]; then
      cat "${FAKE_GH_STATUS_ISSUE_FILE}"
    else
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
      echo "{\"number\": ${issue_number}}"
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

HOST_TOOLS = ("bash", "cat", "git", "jq", "mktemp", "python3", "rm")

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


if __name__ == "__main__":
    unittest.main()
