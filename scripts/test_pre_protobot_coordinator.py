"""Tests for the coordinator preflight pre-script (issue #367).

Exercises `.fullsend/scripts/pre-protobot-coordinator.sh` against a local
git checkout and a fake `gh` CLI that serves canned GitHub API responses,
following the hermetic-fake-tool pattern `test_pre_fix_branch_sync.py`
already uses for the sibling `fix` harness pre-script.

The fake `gh` is built by `scripts/fake_gh_file_map.py`'s per-endpoint
file-map mode (issue #1226): each endpoint below still reads the
fixture file named by its own `FAKE_GH_<NAME>_FILE` environment
variable, the embedded stub's original scheme, but the dispatch table
itself -- and the generic sequence/fail-once primitives it builds on --
now live in the shared helper instead of a copy embedded in this file.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path

if __package__:
    from scripts import (
        fake_gh_file_map,
        host_tool,
        rehearse_gate,
        verify_harness_digest,
    )
else:
    import fake_gh_file_map
    import host_tool
    import rehearse_gate
    import verify_harness_digest

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / ".fullsend" / "scripts" / "pre-protobot-coordinator.sh"
VERIFY_HARNESS_DIGEST = REPO_ROOT / "scripts" / "verify_harness_digest.py"
VERIFY_EVIDENCE_ARTIFACT = REPO_ROOT / "scripts" / "verify_evidence_artifact.py"
VERIFY_SOURCE_EXCLUSIONS = REPO_ROOT / "scripts" / "verify_source_exclusions.py"
VERIFY_SOURCE_REQUIREMENTS = REPO_ROOT / "scripts" / "verify_source_requirements.py"
VALIDATE_COORDINATOR_PROPOSAL = (
    REPO_ROOT / "scripts" / "validate_coordinator_proposal.py"
)
COORDINATOR_ADMISSION = REPO_ROOT / "scripts" / "coordinator_admission.py"
COORDINATOR_MUTATIONS = REPO_ROOT / "scripts" / "coordinator_mutations.py"
PARSE_MANAGED_ISSUE_SCOPE = REPO_ROOT / "scripts" / "parse_managed_issue_scope.py"

COVERS = (
    "scripts/verify_evidence_artifact.py",
    "scripts/verify_source_exclusions.py",
    "scripts/verify_source_requirements.py",
    # Copied into the fixture repo because verify_source_requirements.py
    # imports REQUIREMENT_ID_PATTERN from it at module import time.
    "scripts/validate_coordinator_proposal.py",
    # Copied because verify_source_requirements.py imports
    # passing_requirement_ids from coordinator_admission at module import
    # time, which in turn imports the sibling modules below the same way.
    "scripts/coordinator_admission.py",
    "scripts/coordinator_mutations.py",
    "scripts/parse_managed_issue_scope.py",
)

REPO_SLUG = "octo/example"
STATUS_ISSUE = "705"
COMMIT_SHA = "c" * 40

# Per-endpoint file-map dispatch table (issue #1226): each endpoint
# still reads the fixture file named by its own env var, the embedded
# stub's original scheme (see scripts/fake_gh_file_map.py for the row
# contract and scripts/fake_gh.py for the sequence/fail-once primitives
# it builds on). Order matters -- the first matching pattern wins, the
# same way a hand-written `case` statement would.
FAKE_GH_FILE_MAP_TABLE: tuple[fake_gh_file_map.FileMapEntry, ...] = (
    fake_gh_file_map.FileMapEntry("repos/*/commits/main", "FAKE_GH_MAIN_SHA_FILE"),
    fake_gh_file_map.FileMapEntry(
        r"repos/*/issues/*/comments\?*", "FAKE_GH_STATUS_COMMENTS_FILE"
    ),
    fake_gh_file_map.FileMapEntry("repos/*/issues/[0-9]*", "FAKE_GH_STATUS_ISSUE_FILE"),
    fake_gh_file_map.FileMapEntry(r"repos/*/issues\?*", "FAKE_GH_OPEN_ISSUES_FILE"),
    fake_gh_file_map.FileMapEntry(
        r"repos/*/pulls/comments\?*", "FAKE_GH_REVIEW_COMMENTS_FILE"
    ),
    fake_gh_file_map.FileMapEntry(
        "repos/*/pulls/comments/[0-9]*",
        "FAKE_GH_LINKED_REVIEW_COMMENT_FILE",
        empty_fails=True,
    ),
    fake_gh_file_map.FileMapEntry(
        "repos/*/issues/comments/[0-9]*",
        "FAKE_GH_LINKED_ISSUE_COMMENT_FILE",
        empty_fails=True,
    ),
    fake_gh_file_map.FileMapEntry(
        "repos/*/pulls/[0-9]*/reviews/[0-9]*",
        "FAKE_GH_LINKED_REVIEW_FILE",
        empty_fails=True,
    ),
    fake_gh_file_map.FileMapEntry(
        "repos/*/collaborators/*/permission", "FAKE_GH_COLLABORATOR_PERMISSION_FILE"
    ),
    fake_gh_file_map.FileMapEntry(r"repos/*/pulls\?*", "FAKE_GH_OPEN_PRS_FILE"),
    fake_gh_file_map.FileMapEntry(
        r"repos/*/actions/runs\?*status=in_progress*", "FAKE_GH_LIVE_RUNS_FILE"
    ),
    fake_gh_file_map.FileMapEntry(
        r"repos/*/actions/runs\?*status=queued*", "FAKE_GH_QUEUED_RUNS_FILE"
    ),
    fake_gh_file_map.FileMapEntry(r"repos/*/actions/runs\?*", "FAKE_GH_LIVE_RUNS_FILE"),
    fake_gh_file_map.FileMapEntry(
        r"repos/*/actions/workflows/*/runs\?*", "FAKE_GH_RUNS_FILE"
    ),
    fake_gh_file_map.FileMapEntry(
        "repos/*/actions/runs/*/artifacts", "FAKE_GH_ARTIFACTS_FILE"
    ),
    fake_gh_file_map.FileMapEntry(
        "repos/*/actions/artifacts/*/zip", "FAKE_GH_ARTIFACT_ZIP_FILE"
    ),
)

# `search/issues` computes its response (filtered/paginated by one of
# three independently gated fixtures) rather than serving one file
# verbatim, so it is not expressible as a file-map table row; spliced
# into the fake via `extra_cases` instead, ported verbatim from the
# former embedded stub. `field_value` (from fake_gh_file_map.py) reads
# this call's `-f q=...` / `-f page=...` fields.
FAKE_GH_SEARCH_ISSUES_CASE = r"""
  search/issues)
    search_page="$(field_value page || true)"
    search_page="${search_page:-1}"
    search_query="$(field_value q || true)"
    if [ -n "${FAKE_GH_MERGED_PRS_FAIL:-}" ]; then
      echo "fake gh: simulated merged pull request search failure" >&2
      exit 1
    fi
    if [ -n "${FAKE_GH_MERGED_PRS_DATED_FILE:-}" ]; then
      bound_date="$(printf '%s' "${search_query}" | grep -oE 'merged:>=[0-9]{4}-[0-9]{2}-[0-9]{2}' | cut -d= -f2)" || true
      jq -c --arg bound "${bound_date:-}" --argjson page "${search_page}" \
        '([.[] | select($bound == "" or (.merged_at // "") >= $bound)]) as $filtered
         | ($filtered | length) as $n
         | ($filtered[(($page - 1) * 100):($page * 100)] | map({number, body})) as $slice
         | {incomplete_results: false, total_count: $n, items: $slice}' \
        "${FAKE_GH_MERGED_PRS_DATED_FILE}"
      exit 0
    fi
    if [ -n "${FAKE_GH_MERGED_PRS_PAGES_FILE:-}" ]; then
      jq -c --argjson page "${search_page}" \
        '{incomplete_results: false, total_count: ([.pages[$page|tostring] // []] | add // [] | length), items: (.pages[$page|tostring] // [])}' \
        "${FAKE_GH_MERGED_PRS_PAGES_FILE}"
      exit 0
    fi
    if [ -f "${FAKE_GH_MERGED_PRS_FILE}" ]; then
      cat "${FAKE_GH_MERGED_PRS_FILE}"
    fi
    ;;
"""

HOST_TOOLS = (
    "bash",
    "cat",
    "cp",
    "cut",
    "date",
    "git",
    "grep",
    "jq",
    "mkdir",
    "mktemp",
    "mv",
    "python3",
    "rm",
    "sha256sum",
    "tail",
)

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


def _git_env() -> dict[str, str]:
    env = {**rehearse_gate.without_untrusted_variables(os.environ), **HERMETIC_GIT}
    for key, value in IDENTITY.items():
        env.setdefault(key, value)
    return env


def _git(cwd: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=False,
        capture_output=True,
        text=True,
        env=_git_env(),
    )
    if result.returncode != 0:
        raise RuntimeError(
            f"git {' '.join(args)} failed ({result.returncode}): {result.stderr}"
        )
    return result.stdout.strip()


def _evidence_artifact_zip(report: dict) -> tuple[bytes, str]:
    """Return (zip bytes, digest) for a single-file evidence report artifact."""
    content = json.dumps(report).encode("utf-8")
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(f"evidence-report-{report['commit_sha']}.json", content)
    zip_bytes = buffer.getvalue()
    digest = f"sha256:{hashlib.sha256(zip_bytes).hexdigest()}"
    return zip_bytes, digest


def _complete_report(
    commit_sha: str = COMMIT_SHA, requirements: list[dict] | None = None
) -> dict:
    return {
        "schema_version": 1,
        "commit_sha": commit_sha,
        "status": "complete",
        "collection": {"status": "complete", "exit_code": 0},
        "summary": {
            "active_requirements": len(requirements or []),
            "passing": sum(
                1 for r in requirements or [] if r.get("status") == "passing"
            ),
            "failing": sum(
                1 for r in requirements or [] if r.get("status") == "failing"
            ),
            "skipped": 0,
            "untested": 0,
            "incomplete": 0,
        },
        "requirements": requirements if requirements is not None else [],
    }


class CoordinatorPreflightTests(unittest.TestCase):
    def setUp(self) -> None:
        """Build a target checkout, a fake `gh`, and default passing fixtures."""
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        tmp = Path(self._tmp.name)

        self.target = tmp / "target-repo"
        self.target.mkdir()
        _git(self.target, "init", "-q", "-b", "main")

        fullsend_dir = self.target / ".fullsend"
        (fullsend_dir / "harness").mkdir(parents=True)
        (fullsend_dir / "scripts").mkdir(parents=True)
        (self.target / "scripts").mkdir(parents=True)
        (fullsend_dir / "harness" / "protobot-coordinator.yaml").write_text(
            "role: retro\n", encoding="utf-8"
        )
        (fullsend_dir / "config.yaml").write_text('version: "1"\n', encoding="utf-8")
        shutil.copy(SCRIPT, fullsend_dir / "scripts" / "pre-protobot-coordinator.sh")
        shutil.copy(
            VERIFY_HARNESS_DIGEST, self.target / "scripts" / "verify_harness_digest.py"
        )
        shutil.copy(
            VERIFY_EVIDENCE_ARTIFACT,
            self.target / "scripts" / "verify_evidence_artifact.py",
        )
        shutil.copy(
            VERIFY_SOURCE_EXCLUSIONS,
            self.target / "scripts" / "verify_source_exclusions.py",
        )
        shutil.copy(
            VERIFY_SOURCE_REQUIREMENTS,
            self.target / "scripts" / "verify_source_requirements.py",
        )
        shutil.copy(
            VALIDATE_COORDINATOR_PROPOSAL,
            self.target / "scripts" / "validate_coordinator_proposal.py",
        )
        shutil.copy(
            COORDINATOR_ADMISSION,
            self.target / "scripts" / "coordinator_admission.py",
        )
        shutil.copy(
            COORDINATOR_MUTATIONS,
            self.target / "scripts" / "coordinator_mutations.py",
        )
        shutil.copy(
            PARSE_MANAGED_ISSUE_SCOPE,
            self.target / "scripts" / "parse_managed_issue_scope.py",
        )
        _git(self.target, "add", "-A")
        _git(self.target, "commit", "-q", "-m", "initial")
        self.commit_sha = _git(self.target, "rev-parse", "HEAD")

        bin_dir = tmp / "bin"
        bin_dir.mkdir()
        for tool in HOST_TOOLS:
            (bin_dir / tool).symlink_to(host_tool.require_host_binary(tool))
        fake_gh_file_map.write(
            bin_dir,
            FAKE_GH_FILE_MAP_TABLE,
            extra_cases=FAKE_GH_SEARCH_ISSUES_CASE,
        )

        self.fixtures = tmp / "fixtures"
        self.fixtures.mkdir()
        self.prescript_output = tmp / "prescript.out"
        self.prescript_output.write_text("")

        self._write_fixture("main_sha", self.commit_sha)
        self._write_json_fixture(
            "status_issue",
            {
                "number": int(STATUS_ISSUE),
                "state": "open",
                "title": "Coordinator status",
            },
        )
        self._write_json_fixture(
            "runs",
            {
                "workflow_runs": [
                    {
                        "id": 1,
                        "head_sha": self.commit_sha,
                        "head_branch": "main",
                        "repository": {"full_name": REPO_SLUG},
                    }
                ]
            },
        )
        report = _complete_report(self.commit_sha)
        artifact_zip, artifact_digest = _evidence_artifact_zip(report)
        self._write_json_fixture(
            "artifacts",
            {
                "artifacts": [
                    {
                        "id": 42,
                        "name": f"evidence-report-{self.commit_sha}",
                        "expired": False,
                        "digest": artifact_digest,
                    }
                ]
            },
        )
        (self.fixtures / "artifact.zip").write_bytes(artifact_zip)
        self._write_jq_stream_fixture("open_issues", [])
        self._write_jq_stream_fixture("open_prs", [])
        self._write_search_fixture("merged_prs", [])
        self._write_jq_stream_fixture("status_comments", [])
        self._write_jq_stream_fixture("live_runs", [])
        self._write_jq_stream_fixture("queued_runs", [])
        self._write_jq_stream_fixture("review_comments", [])
        self._write_json_fixture("linked_review_comment", {})
        self._write_json_fixture("linked_issue_comment", {})
        self._write_json_fixture("linked_review", {})
        self._write_json_fixture("collaborator_permission", {"permission": "none"})

        self.env = {
            **rehearse_gate.without_untrusted_variables(os.environ),
            **IDENTITY,
            **HERMETIC_GIT,
            "PATH": str(bin_dir),
            "REPO_DIR": str(self.target),
            "GITHUB_REPOSITORY": REPO_SLUG,
            "GITHUB_SHA": self.commit_sha,
            "FULLSEND_COORDINATOR_STATUS_ISSUE": STATUS_ISSUE,
            "FULLSEND_PRESCRIPT_OUTPUT": str(self.prescript_output),
            "FAKE_GH_MAIN_SHA_FILE": str(self.fixtures / "main_sha"),
            "FAKE_GH_STATUS_ISSUE_FILE": str(self.fixtures / "status_issue.json"),
            "FAKE_GH_RUNS_FILE": str(self.fixtures / "runs.json"),
            "FAKE_GH_ARTIFACTS_FILE": str(self.fixtures / "artifacts.json"),
            "FAKE_GH_ARTIFACT_ZIP_FILE": str(self.fixtures / "artifact.zip"),
            "FAKE_GH_OPEN_ISSUES_FILE": str(self.fixtures / "open_issues.jq"),
            "FAKE_GH_OPEN_PRS_FILE": str(self.fixtures / "open_prs.jq"),
            "FAKE_GH_MERGED_PRS_FILE": str(self.fixtures / "merged_prs.json"),
            "FAKE_GH_STATUS_COMMENTS_FILE": str(self.fixtures / "status_comments.jq"),
            "FAKE_GH_LIVE_RUNS_FILE": str(self.fixtures / "live_runs.jq"),
            "FAKE_GH_QUEUED_RUNS_FILE": str(self.fixtures / "queued_runs.jq"),
            "FAKE_GH_REVIEW_COMMENTS_FILE": str(self.fixtures / "review_comments.jq"),
            "FAKE_GH_LINKED_REVIEW_COMMENT_FILE": str(
                self.fixtures / "linked_review_comment.json"
            ),
            "FAKE_GH_LINKED_ISSUE_COMMENT_FILE": str(
                self.fixtures / "linked_issue_comment.json"
            ),
            "FAKE_GH_LINKED_REVIEW_FILE": str(self.fixtures / "linked_review.json"),
            "FAKE_GH_COLLABORATOR_PERMISSION_FILE": str(
                self.fixtures / "collaborator_permission.json"
            ),
        }
        for name in ("GITHUB_ACTIONS", "GH_TOKEN"):
            self.env.pop(name, None)

    def _write_fixture(self, name: str, content: str) -> None:
        (self.fixtures / name).write_text(content, encoding="utf-8")

    def _write_json_fixture(self, name: str, obj: object) -> None:
        (self.fixtures / f"{name}.json").write_text(json.dumps(obj), encoding="utf-8")

    def _write_search_fixture(
        self, name: str, items: list[object], incomplete: bool = False
    ) -> None:
        """Write a raw `search/issues` response: {incomplete_results, items}."""
        self._write_json_fixture(
            name,
            {
                "incomplete_results": incomplete,
                "total_count": len(items),
                "items": items,
            },
        )

    def _write_jq_stream_fixture(self, name: str, items: list[object]) -> None:
        """Write one JSON value per line, matching `gh api --jq '.[]'` output."""
        (self.fixtures / f"{name}.jq").write_text(
            "".join(json.dumps(item) + "\n" for item in items), encoding="utf-8"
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

    # -- happy path -----------------------------------------------------

    def test_happy_path_proceeds_and_stages_a_snapshot(self) -> None:
        """A fully-aligned, verified run exits 0 and writes the snapshot."""
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.prescript_output.read_text(), "")
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self.assertTrue((snapshot_dir / "evidence-report.json").exists())
        self.assertTrue((snapshot_dir / "open-issues.json").exists())
        self.assertTrue((snapshot_dir / "open-pull-requests.json").exists())
        self.assertTrue((snapshot_dir / "live-runs.json").exists())
        self.assertTrue((snapshot_dir / "review-comments.json").exists())
        self.assertEqual(
            json.loads(
                (snapshot_dir / "source-exclusions.json").read_text(encoding="utf-8")
            ),
            [],
        )
        self.assertTrue((snapshot_dir / "state-digest.txt").exists())
        digest = (snapshot_dir / "state-digest.txt").read_text().strip()
        self.assertRegex(digest, r"^sha256:[0-9a-f]{64}$")

    # -- SHA alignment ----------------------------------------------------

    def test_caller_sha_mismatch_defers(self) -> None:
        """A caller SHA that disagrees with checkout/main HEAD defers, not fails."""
        result = self._run(GITHUB_SHA="d" * 40)
        self.assertEqual(result.returncode, 0, result.stderr)
        output = self.prescript_output.read_text()
        self.assertIn("skipped=true", output)
        self.assertIn("mismatch", output)

    def test_main_advanced_defers(self) -> None:
        """A main tip the GitHub API reports ahead of the checkout defers."""
        self._write_fixture("main_sha", "e" * 40)
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("skipped=true", self.prescript_output.read_text())

    # -- status issue exclusion -------------------------------------------

    def test_missing_status_issue_variable_fails_closed(self) -> None:
        """An unset FULLSEND_COORDINATOR_STATUS_ISSUE is a hard failure."""
        env = dict(self.env)
        del env["FULLSEND_COORDINATOR_STATUS_ISSUE"]
        result = subprocess.run(
            [host_tool.require_host_binary("bash"), str(SCRIPT)],
            cwd=self.target,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("FULLSEND_COORDINATOR_STATUS_ISSUE", result.stderr)

    def test_malformed_status_issue_variable_fails_closed(self) -> None:
        """A non-numeric status issue value is a hard failure."""
        result = self._run(FULLSEND_COORDINATOR_STATUS_ISSUE="owner/other#9")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("FULLSEND_COORDINATOR_STATUS_ISSUE", result.stderr)

    def test_status_issue_zero_fails_closed(self) -> None:
        """A status issue of '0' fails closed as not a positive integer."""
        result = self._run(FULLSEND_COORDINATOR_STATUS_ISSUE="0")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("plain positive integer", result.stderr)

    def test_log_error_sanitizes_ansi_escapes_and_control_characters(self) -> None:
        """log_error strips ANSI escapes, C0 control characters, and line breaks."""
        result = self._run(
            GITHUB_ACTIONS="true",
            FULLSEND_COORDINATOR_STATUS_ISSUE="owner/other#9\x1b[31mBAD\x1b[0m\x01\x1f",
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("::error::", result.stderr)
        self.assertNotIn("\x1b[31m", result.stderr)
        self.assertNotIn("\x1b[0m", result.stderr)
        self.assertNotIn("\x01", result.stderr)
        self.assertNotIn("\x1f", result.stderr)
        self.assertIn("BAD", result.stderr)

    def test_closed_status_issue_fails_closed(self) -> None:
        """A status issue that resolves but is closed is a hard failure."""
        self._write_json_fixture(
            "status_issue",
            {"number": int(STATUS_ISSUE), "state": "closed", "title": "x"},
        )
        result = self._run()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("not open", result.stderr)

    def test_status_issue_that_is_a_pull_request_fails_closed(self) -> None:
        """A configured number that resolves to a pull request is rejected."""
        self._write_json_fixture(
            "status_issue",
            {
                "number": int(STATUS_ISSUE),
                "state": "open",
                "pull_request": {"url": "x"},
            },
        )
        result = self._run()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("pull request", result.stderr)

    # -- harness digest -----------------------------------------------------

    def test_unregistered_coordinator_agent_is_a_no_op(self) -> None:
        """No protobot-coordinator entry in config.yaml does not block the run."""
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("NO_AGENT", result.stdout)

    def test_harness_digest_mismatch_fails_closed(self) -> None:
        """A recorded harness_digest pin that does not match is a hard failure."""
        fullsend_dir = self.target / ".fullsend"
        (fullsend_dir / "agents").mkdir(parents=True, exist_ok=True)
        (fullsend_dir / "agents" / "protobot-coordinator.md").write_text(
            "# Coordinator agent\n", encoding="utf-8"
        )
        (fullsend_dir / "scripts" / "post-protobot-coordinator.sh").write_text(
            "#!/bin/sh\nexit 0\n", encoding="utf-8"
        )
        (fullsend_dir / "scripts" / "post-protobot-coordinator.sh").chmod(0o755)
        config = fullsend_dir / "config.yaml"
        config.write_text(
            'version: "1"\n'
            "agents:\n"
            "    - name: protobot-coordinator\n"
            "      runtime: pi\n"
            '      harness_digest: "sha256:' + "0" * 64 + '"\n',
            encoding="utf-8",
        )
        _git(self.target, "add", "-A")
        _git(self.target, "commit", "-q", "-m", "pin a harness digest")
        new_sha = _git(self.target, "rev-parse", "HEAD")
        self._write_fixture("main_sha", new_sha)
        self._write_json_fixture(
            "runs",
            {
                "workflow_runs": [
                    {
                        "id": 1,
                        "head_sha": new_sha,
                        "head_branch": "main",
                        "repository": {"full_name": REPO_SLUG},
                    }
                ]
            },
        )
        result = self._run(GITHUB_SHA=new_sha)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("MISMATCH", result.stderr)

    def test_matching_harness_digest_pin_proceeds(self) -> None:
        """A recorded harness_digest pin matching materialized files proceeds."""
        fullsend_dir = self.target / ".fullsend"
        (fullsend_dir / "agents").mkdir(parents=True, exist_ok=True)
        (fullsend_dir / "agents" / "protobot-coordinator.md").write_text(
            "# Coordinator agent\n", encoding="utf-8"
        )
        (fullsend_dir / "scripts" / "post-protobot-coordinator.sh").write_text(
            "#!/bin/sh\nexit 0\n", encoding="utf-8"
        )
        (fullsend_dir / "scripts" / "post-protobot-coordinator.sh").chmod(0o755)
        harness_files = [
            ".fullsend/harness/protobot-coordinator.yaml",
            ".fullsend/agents/protobot-coordinator.md",
            ".fullsend/scripts/pre-protobot-coordinator.sh",
            ".fullsend/scripts/post-protobot-coordinator.sh",
        ]
        matching_pin = verify_harness_digest.compute_harness_digest(
            self.target, harness_files
        )
        config = fullsend_dir / "config.yaml"
        config.write_text(
            'version: "1"\n'
            "agents:\n"
            "    - name: protobot-coordinator\n"
            "      runtime: pi\n"
            f'      harness_digest: "{matching_pin}"\n',
            encoding="utf-8",
        )
        _git(self.target, "add", "-A")
        _git(self.target, "commit", "-q", "-m", "pin matching harness digest")
        new_sha = _git(self.target, "rev-parse", "HEAD")
        self._write_fixture("main_sha", new_sha)
        self._write_json_fixture(
            "runs",
            {
                "workflow_runs": [
                    {
                        "id": 1,
                        "head_sha": new_sha,
                        "head_branch": "main",
                        "repository": {"full_name": REPO_SLUG},
                    }
                ]
            },
        )
        report = _complete_report(new_sha)
        artifact_zip, artifact_digest = _evidence_artifact_zip(report)
        self._write_json_fixture(
            "artifacts",
            {
                "artifacts": [
                    {
                        "id": 42,
                        "name": f"evidence-report-{new_sha}",
                        "expired": False,
                        "digest": artifact_digest,
                    }
                ]
            },
        )
        (self.fixtures / "artifact.zip").write_bytes(artifact_zip)
        result = self._run(GITHUB_SHA=new_sha)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Harness digest check: MATCH", result.stdout)
        self.assertNotIn("NO_AGENT", result.stdout)
        self.assertNotIn("NO_PIN", result.stdout)
        self.assertEqual(self.prescript_output.read_text(), "")
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self.assertTrue((snapshot_dir / "snapshot.json").is_file())

    # -- evidence run and report -------------------------------------------

    def test_no_completed_evidence_run_defers(self) -> None:
        """No completed CI Workflow run on main defers rather than fails."""
        self._write_json_fixture("runs", {"workflow_runs": []})
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("skipped=true", self.prescript_output.read_text())

    def test_no_matching_artifact_defers(self) -> None:
        """A run with no matching evidence artifact defers."""
        self._write_json_fixture("artifacts", {"artifacts": []})
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("skipped=true", self.prescript_output.read_text())

    def test_incomplete_report_defers(self) -> None:
        """A verified but incomplete evidence report defers, not fails."""
        report = _complete_report(self.commit_sha)
        report["status"] = "incomplete"
        artifact_zip, artifact_digest = _evidence_artifact_zip(report)
        (self.fixtures / "artifact.zip").write_bytes(artifact_zip)
        self._write_json_fixture(
            "artifacts",
            {
                "artifacts": [
                    {
                        "id": 42,
                        "name": f"evidence-report-{self.commit_sha}",
                        "expired": False,
                        "digest": artifact_digest,
                    }
                ]
            },
        )
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("skipped=true", self.prescript_output.read_text())

    def test_missing_artifact_digest_defers(self) -> None:
        """An evidence artifact with no reported digest defers instead of failing."""
        self._write_json_fixture(
            "artifacts",
            {
                "artifacts": [
                    {
                        "id": 42,
                        "name": f"evidence-report-{self.commit_sha}",
                        "expired": False,
                        "digest": None,
                    }
                ]
            },
        )
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("skipped=true", self.prescript_output.read_text())
        self.assertIn("no reported digest", self.prescript_output.read_text())

    def test_artifact_digest_mismatch_fails_closed(self) -> None:
        """A downloaded artifact that fails its API-reported digest check hard-fails."""
        self._write_json_fixture(
            "artifacts",
            {
                "artifacts": [
                    {
                        "id": 42,
                        "name": f"evidence-report-{self.commit_sha}",
                        "expired": False,
                        "digest": "sha256:" + "0" * 64,
                    }
                ]
            },
        )
        result = self._run()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("integrity", result.stderr.lower())

    # -- credential stripping ------------------------------------------------

    def test_persisted_extraheader_credential_is_stripped(self) -> None:
        """A persisted http.*.extraheader entry is removed before staging."""
        _git(
            self.target,
            "config",
            "http.https://github.com/.extraheader",
            "AUTHORIZATION: basic deadbeef",
        )
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        remaining = subprocess.run(
            [
                "git",
                "config",
                "--name-only",
                "--get-regexp",
                r"^http\..*\.extraheader$",
            ],
            cwd=self.target,
            check=False,
            capture_output=True,
            text=True,
            env=_git_env(),
        )
        self.assertNotEqual(remaining.returncode, 0, remaining.stdout)

    def test_git_credentials_file_is_removed(self) -> None:
        """A persisted .git-credentials file in the checkout is removed."""
        (self.target / ".git-credentials").write_text("https://x:y@github.com\n")
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.target / ".git-credentials").exists())

    def test_url_insteadof_rewrite_is_stripped(self) -> None:
        """A persisted url.*.insteadOf entry is removed before staging."""
        _git(
            self.target,
            "config",
            "url.https://token@github.com/.insteadOf",
            "https://github.com/",
        )
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        remaining = subprocess.run(
            [
                "git",
                "config",
                "--name-only",
                "--get-regexp",
                r"^url\..*\.(insteadOf|pushInsteadOf)$",
            ],
            cwd=self.target,
            check=False,
            capture_output=True,
            text=True,
            env=_git_env(),
        )
        self.assertNotEqual(remaining.returncode, 0, remaining.stdout)

    def test_embedded_remote_credentials_are_stripped(self) -> None:
        """Embedded credentials in remote URLs are sanitized before staging."""
        _git(
            self.target,
            "remote",
            "add",
            "upstream",
            "https://x-access-token:secret123@github.com/org/repo.git",  # pragma: allowlist secret
        )
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        sanitized = _git(self.target, "remote", "get-url", "upstream")
        self.assertEqual(sanitized, "https://github.com/org/repo.git")

    def test_netrc_and_host_credential_files_are_removed(self) -> None:
        """Persisted .netrc, _netrc, and .git/credentials are removed."""
        (self.target / ".netrc").write_text("machine github.com password secret\n")
        (self.target / "_netrc").write_text("machine github.com password secret\n")
        (self.target / ".git" / "credentials").write_text("https://x:y@github.com\n")
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.target / ".netrc").exists())
        self.assertFalse((self.target / "_netrc").exists())
        self.assertFalse((self.target / ".git" / "credentials").exists())

    # -- staged-state digest early exit --------------------------------------

    def test_matching_recorded_digest_defers(self) -> None:
        """An unchanged staged digest, already recorded on the status issue, defers."""
        first = self._run()
        self.assertEqual(first.returncode, 0, first.stderr)
        match = re.search(r"\(digest (sha256:[0-9a-f]{64})\)", first.stdout)
        self.assertIsNotNone(match, first.stdout)
        digest = match.group(1)

        self._write_jq_stream_fixture(
            "status_comments",
            [
                {
                    "created_at": "2026-01-01T00:00:00Z",
                    "author_association": "MEMBER",
                    "body": f"state recorded\n<!-- protobot-coordinator:state-digest:{digest} -->",
                }
            ],
        )
        second = self._run()
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertIn("skipped=true", self.prescript_output.read_text())
        self.assertIn("unchanged", self.prescript_output.read_text())

    def test_unprivileged_author_recorded_digest_ignored(self) -> None:
        """A state-digest marker from an unprivileged author is ignored and does not defer."""
        first = self._run()
        self.assertEqual(first.returncode, 0, first.stdout)
        match = re.search(r"\(digest (sha256:[0-9a-f]{64})\)", first.stdout)
        self.assertIsNotNone(match, first.stdout)
        digest = match.group(1)

        self._write_jq_stream_fixture(
            "status_comments",
            [
                {
                    "created_at": "2026-01-01T00:00:00Z",
                    "author_association": "NONE",
                    "user": {"login": "untrusted-user"},
                    "body": f"state recorded\n<!-- protobot-coordinator:state-digest:{digest} -->",
                }
            ],
        )
        second = self._run()
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(self.prescript_output.read_text(), "")

    def test_trusted_bot_recorded_digest_defers(self) -> None:
        """A state-digest marker posted by a trusted bot with unprivileged association defers."""
        first = self._run()
        self.assertEqual(first.returncode, 0, first.stdout)
        match = re.search(r"\(digest (sha256:[0-9a-f]{64})\)", first.stdout)
        self.assertIsNotNone(match, first.stdout)
        digest = match.group(1)

        self._write_jq_stream_fixture(
            "status_comments",
            [
                {
                    "created_at": "2026-01-01T00:00:00Z",
                    "author_association": "NONE",
                    "user": {"login": "fullsend-ai-retro[bot]"},
                    "body": f"state recorded\n<!-- protobot-coordinator:state-digest:{digest} -->",
                }
            ],
        )
        second = self._run()
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertIn("skipped=true", self.prescript_output.read_text())
        self.assertIn("unchanged", self.prescript_output.read_text())

    def test_configured_bot_recorded_digest_defers(self) -> None:
        """A state-digest marker posted by a configured bot login defers."""
        first = self._run(FULLSEND_COORDINATOR_BOT_LOGIN="custom-post-bot[bot]")
        self.assertEqual(first.returncode, 0, first.stdout)
        match = re.search(r"\(digest (sha256:[0-9a-f]{64})\)", first.stdout)
        self.assertIsNotNone(match, first.stdout)
        digest = match.group(1)

        self._write_jq_stream_fixture(
            "status_comments",
            [
                {
                    "created_at": "2026-01-01T00:00:00Z",
                    "author_association": "CONTRIBUTOR",
                    "user": {"login": "custom-post-bot[bot]"},
                    "body": f"state recorded\n<!-- protobot-coordinator:state-digest:{digest} -->",
                }
            ],
        )
        second = self._run(FULLSEND_COORDINATOR_BOT_LOGIN="custom-post-bot[bot]")
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertIn("skipped=true", self.prescript_output.read_text())
        self.assertIn("unchanged", self.prescript_output.read_text())

    def _stub_date_hour(self, bucket: str) -> None:
        """Replace the hermetic `date` symlink with a wrapper pinning the hour bucket.

        The staged digest rolls an hourly bucket when an assignment-active
        managed issue exists; pinning `date -u +%Y-%m-%dT%H` makes the bucket
        deterministic. All other `date` invocations delegate to the real binary.
        """
        bin_dir = Path(self.env["PATH"])
        date_link = bin_dir / "date"
        if date_link.is_symlink():
            real_date = os.readlink(date_link)
        else:
            real_date = shutil.which("date") or "/bin/date"
        date_link.unlink()
        date_link.write_text(
            "#!/bin/sh\n"
            'if [ "$*" = "-u +%Y-%m-%dT%H" ]; then\n'
            f'  echo "{bucket}"\n'
            "  exit 0\n"
            "fi\n"
            f'exec "{real_date}" "$@"\n',
            encoding="utf-8",
        )
        date_link.chmod(0o755)

    def _assignment_active_open_issues(self) -> list[dict]:
        return [
            {
                "number": 42,
                "title": "managed issue",
                "state": "open",
                "labels": [{"name": "assignment-active"}],
                "body": "",
            }
        ]

    def _record_digest_on_status_issue(self, digest: str) -> None:
        self._write_jq_stream_fixture(
            "status_comments",
            [
                {
                    "created_at": "2026-01-01T00:00:00Z",
                    "author_association": "MEMBER",
                    "body": f"state recorded\n<!-- protobot-coordinator:state-digest:{digest} -->",
                }
            ],
        )

    def test_assignment_active_issue_same_hour_defers(self) -> None:
        """An unchanged digest in the same hour bucket defers even with an assignment-active issue."""
        self._write_jq_stream_fixture(
            "open_issues", self._assignment_active_open_issues()
        )
        self._stub_date_hour("2026-01-01T00")
        first = self._run()
        self.assertEqual(first.returncode, 0, first.stderr)
        match = re.search(r"\(digest (sha256:[0-9a-f]{64})\)", first.stdout)
        self.assertIsNotNone(match, first.stdout)
        self._record_digest_on_status_issue(match.group(1))
        self.prescript_output.write_text("")
        second = self._run()
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertIn("skipped=true", self.prescript_output.read_text())
        self.assertIn("unchanged", self.prescript_output.read_text())

    def test_assignment_active_issue_hour_rollover_does_not_defer(self) -> None:
        """An elapsed hour bucket is a material digest change for an assignment-active issue."""
        self._write_jq_stream_fixture(
            "open_issues", self._assignment_active_open_issues()
        )
        self._stub_date_hour("2026-01-01T00")
        first = self._run()
        self.assertEqual(first.returncode, 0, first.stderr)
        match = re.search(r"\(digest (sha256:[0-9a-f]{64})\)", first.stdout)
        self.assertIsNotNone(match, first.stdout)
        first_digest = match.group(1)
        self._record_digest_on_status_issue(first_digest)
        self.prescript_output.write_text("")
        self._stub_date_hour("2026-01-01T01")
        second = self._run()
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertNotIn("skipped=true", self.prescript_output.read_text())
        match = re.search(r"\(digest (sha256:[0-9a-f]{64})\)", second.stdout)
        self.assertIsNotNone(match, second.stdout)
        self.assertNotEqual(match.group(1), first_digest)

    def test_quiescent_repository_hour_rollover_still_defers(self) -> None:
        """Without an assignment-active issue the digest does not roll with the hour."""
        self._stub_date_hour("2026-01-01T00")
        first = self._run()
        self.assertEqual(first.returncode, 0, first.stderr)
        match = re.search(r"\(digest (sha256:[0-9a-f]{64})\)", first.stdout)
        self.assertIsNotNone(match, first.stdout)
        self._record_digest_on_status_issue(match.group(1))
        self.prescript_output.write_text("")
        self._stub_date_hour("2026-01-01T01")
        second = self._run()
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertIn("skipped=true", self.prescript_output.read_text())
        self.assertIn("unchanged", self.prescript_output.read_text())

    def test_assignment_active_pull_request_does_not_roll_digest(self) -> None:
        """An assignment-active label on a pull request does not roll the digest."""
        self._write_jq_stream_fixture(
            "open_issues",
            [
                {
                    "number": 43,
                    "title": "managed pull request",
                    "state": "open",
                    "labels": [{"name": "assignment-active"}],
                    "pull_request": {
                        "url": "https://api.github.com/repos/octo/example/pulls/43"
                    },
                    "body": "",
                }
            ],
        )
        self._stub_date_hour("2026-01-01T00")
        first = self._run()
        self.assertEqual(first.returncode, 0, first.stderr)
        match = re.search(r"\(digest (sha256:[0-9a-f]{64})\)", first.stdout)
        self.assertIsNotNone(match, first.stdout)
        self._record_digest_on_status_issue(match.group(1))
        self.prescript_output.write_text("")
        self._stub_date_hour("2026-01-01T01")
        second = self._run()
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertIn("skipped=true", self.prescript_output.read_text())
        self.assertIn("unchanged", self.prescript_output.read_text())

    def test_snapshot_stages_live_runs_and_review_comments(self) -> None:
        """Live workflow runs and review comments (with author identity) are staged."""
        self._write_jq_stream_fixture(
            "live_runs",
            [
                {
                    "id": 101,
                    "name": "fullsend",
                    "status": "in_progress",
                    "conclusion": None,
                    "workflow_id": 55,
                    "head_branch": "agent/100-work",
                    "head_sha": "abc1234",
                    "created_at": "2026-01-01T00:00:00Z",
                    "updated_at": "2026-01-01T00:05:00Z",
                    "html_url": "https://example.com/runs/101",
                }
            ],
        )
        self._write_jq_stream_fixture(
            "queued_runs",
            [
                {
                    "id": 102,
                    "name": "fullsend",
                    "status": "queued",
                    "conclusion": None,
                    "workflow_id": 55,
                    "head_branch": "agent/101-work",
                    "head_sha": "def5678",
                    "created_at": "2026-01-01T00:01:00Z",
                    "updated_at": "2026-01-01T00:01:00Z",
                    "html_url": "https://example.com/runs/102",
                }
            ],
        )
        self._write_jq_stream_fixture(
            "review_comments",
            [
                {
                    "id": 201,
                    "pull_request_url": "https://api.github.com/repos/octo/example/pulls/42",
                    "path": "docs/architecture.md",
                    "line": 50,
                    "user": {"login": "fullsend-ai-review[bot]"},
                    "author_association": "NONE",
                    "body": "review-intent-gap requirement needs revision",
                    "created_at": "2026-01-01T00:02:00Z",
                    "updated_at": "2026-01-01T00:02:00Z",
                    "html_url": "https://example.com/pull/42#discussion_r201",
                }
            ],
        )
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)

        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        live_runs = json.loads(
            (snapshot_dir / "live-runs.json").read_text(encoding="utf-8")
        )
        self.assertEqual(len(live_runs), 2)
        self.assertEqual(live_runs[0]["id"], 101)
        self.assertEqual(live_runs[0]["status"], "in_progress")
        self.assertEqual(live_runs[1]["id"], 102)
        self.assertEqual(live_runs[1]["status"], "queued")

        review_comments = json.loads(
            (snapshot_dir / "review-comments.json").read_text(encoding="utf-8")
        )
        self.assertEqual(len(review_comments), 1)
        comment = review_comments[0]
        self.assertEqual(comment["id"], 201)
        self.assertEqual(comment["pull_request_number"], 42)
        self.assertEqual(comment["author"], "fullsend-ai-review[bot]")
        self.assertEqual(comment["user"], "fullsend-ai-review[bot]")
        self.assertEqual(comment["author_association"], "NONE")
        self.assertEqual(
            comment["body"], "review-intent-gap requirement needs revision"
        )

    # -- source-ask exclusion verification (#733) -------------------------

    def _write_checklist_pr(self, body: str, number: int = 12) -> None:
        self._write_jq_stream_fixture(
            "open_prs",
            [
                {
                    "number": number,
                    "title": "feat(spec): add thing",
                    "state": "open",
                    "head": {"ref": "spec/thing"},
                    "base": {"ref": "main"},
                    "draft": False,
                    "body": body,
                    "author_association": "MEMBER",
                }
            ],
        )

    def _write_merged_checklist_pr(self, body: str, number: int = 34) -> None:
        """Stage a merged pull request as the raw search/issues response."""
        self._write_search_fixture("merged_prs", [{"number": number, "body": body}])

    def _restage_report(self, report: dict) -> None:
        """Replace the evidence artifact fixture with one carrying *report*."""
        artifact_zip, artifact_digest = _evidence_artifact_zip(report)
        self._write_json_fixture(
            "artifacts",
            {
                "artifacts": [
                    {
                        "id": 42,
                        "name": f"evidence-report-{report['commit_sha']}",
                        "expired": False,
                        "digest": artifact_digest,
                    }
                ]
            },
        )
        (self.fixtures / "artifact.zip").write_bytes(artifact_zip)

    def test_verified_source_exclusion_is_staged(self) -> None:
        """A checklist exclusion with a verified human write-level reviewer is staged."""
        self._write_checklist_pr(
            "Closes #99\n\n"
            "- [ ] ASK-3: Support bulk import \u2014 exclusion: "
            f"https://github.com/{REPO_SLUG}/pull/12#issuecomment-4567\n"
        )
        self._write_json_fixture(
            "linked_issue_comment",
            {
                "id": 4567,
                "html_url": f"https://github.com/{REPO_SLUG}/pull/12#issuecomment-4567",
                "body": "Confirmed: ASK-3 is excluded from this work.",
                "user": {"login": "maintainer", "type": "User"},
            },
        )
        self._write_json_fixture("collaborator_permission", {"permission": "write"})
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        exclusions = json.loads(
            (snapshot_dir / "source-exclusions.json").read_text(encoding="utf-8")
        )
        self.assertEqual(
            exclusions,
            [
                {
                    "source_issue": 99,
                    "pull_request": 12,
                    "ask_id": "ASK-3",
                    "ask_text": "Support bulk import",
                    "link": f"https://github.com/{REPO_SLUG}/pull/12#issuecomment-4567",
                    "reviewer": "maintainer",
                }
            ],
        )

    def test_verified_source_exclusion_review_comment_is_staged(self) -> None:
        """A checklist exclusion linking a review comment (#discussion_r) is staged."""
        self._write_checklist_pr(
            "Closes #99\n\n"
            "- [ ] ASK-3: Support bulk import \u2014 exclusion: "
            f"https://github.com/{REPO_SLUG}/pull/12#discussion_r4567\n"
        )
        self._write_json_fixture(
            "linked_review_comment",
            {
                "id": 4567,
                "html_url": f"https://github.com/{REPO_SLUG}/pull/12#discussion_r4567",
                "body": "Confirmed: ASK-3 is excluded from this work.",
                "user": {"login": "maintainer", "type": "User"},
            },
        )
        self._write_json_fixture("collaborator_permission", {"permission": "write"})
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        exclusions = json.loads(
            (snapshot_dir / "source-exclusions.json").read_text(encoding="utf-8")
        )
        self.assertEqual(
            exclusions,
            [
                {
                    "source_issue": 99,
                    "pull_request": 12,
                    "ask_id": "ASK-3",
                    "ask_text": "Support bulk import",
                    "link": f"https://github.com/{REPO_SLUG}/pull/12#discussion_r4567",
                    "reviewer": "maintainer",
                }
            ],
        )

    def test_verified_source_exclusion_review_is_staged(self) -> None:
        """A checklist exclusion linking a review (#pullrequestreview) is staged."""
        self._write_checklist_pr(
            "Closes #99\n\n"
            "- [ ] ASK-3: Support bulk import \u2014 exclusion: "
            f"https://github.com/{REPO_SLUG}/pull/12#pullrequestreview-4567\n"
        )
        self._write_json_fixture(
            "linked_review",
            {
                "id": 4567,
                "html_url": f"https://github.com/{REPO_SLUG}/pull/12#pullrequestreview-4567",
                "body": "Confirmed: ASK-3 is excluded from this work.",
                "user": {"login": "maintainer", "type": "User"},
            },
        )
        self._write_json_fixture("collaborator_permission", {"permission": "admin"})
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        exclusions = json.loads(
            (snapshot_dir / "source-exclusions.json").read_text(encoding="utf-8")
        )
        self.assertEqual(
            exclusions,
            [
                {
                    "source_issue": 99,
                    "pull_request": 12,
                    "ask_id": "ASK-3",
                    "ask_text": "Support bulk import",
                    "link": f"https://github.com/{REPO_SLUG}/pull/12#pullrequestreview-4567",
                    "reviewer": "maintainer",
                }
            ],
        )

    def test_exclusion_link_to_a_different_pull_request_is_not_staged(self) -> None:
        """An exclusion link that points to a different pull request number is rejected."""
        self._write_checklist_pr(
            "- [ ] ASK-3: Support bulk import \u2014 exclusion: "
            f"https://github.com/{REPO_SLUG}/pull/13#issuecomment-4567\n",
            number=12,
        )
        self._write_json_fixture(
            "linked_issue_comment",
            {
                "id": 4567,
                "html_url": f"https://github.com/{REPO_SLUG}/pull/13#issuecomment-4567",
                "body": "Confirmed: ASK-3 is excluded.",
                "user": {"login": "maintainer", "type": "User"},
            },
        )
        self._write_json_fixture("collaborator_permission", {"permission": "write"})
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        exclusions = json.loads(
            (snapshot_dir / "source-exclusions.json").read_text(encoding="utf-8")
        )
        self.assertEqual(exclusions, [])

    def test_bot_reviewer_exclusion_is_not_staged(self) -> None:
        """A linked comment from a bot author is rejected, not staged."""
        self._write_checklist_pr(
            "- [ ] ASK-3: Support bulk import \u2014 exclusion: "
            f"https://github.com/{REPO_SLUG}/pull/12#issuecomment-4567\n"
        )
        self._write_json_fixture(
            "linked_issue_comment",
            {
                "id": 4567,
                "html_url": f"https://github.com/{REPO_SLUG}/pull/12#issuecomment-4567",
                "body": "Confirmed: ASK-3 is excluded.",
                "user": {"login": "some-bot[bot]", "type": "Bot"},
            },
        )
        self._write_json_fixture("collaborator_permission", {"permission": "write"})
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        exclusions = json.loads(
            (snapshot_dir / "source-exclusions.json").read_text(encoding="utf-8")
        )
        self.assertEqual(exclusions, [])
        self.assertIn("source-ask exclusion claim", result.stderr)

    def test_insufficient_permission_exclusion_is_not_staged(self) -> None:
        """A human reviewer without write/maintain/admin permission is rejected."""
        self._write_checklist_pr(
            "- [ ] ASK-3: Support bulk import \u2014 exclusion: "
            f"https://github.com/{REPO_SLUG}/pull/12#issuecomment-4567\n"
        )
        self._write_json_fixture(
            "linked_issue_comment",
            {
                "id": 4567,
                "html_url": f"https://github.com/{REPO_SLUG}/pull/12#issuecomment-4567",
                "body": "Confirmed: ASK-3 is excluded.",
                "user": {"login": "rando", "type": "User"},
            },
        )
        self._write_json_fixture("collaborator_permission", {"permission": "read"})
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        exclusions = json.loads(
            (snapshot_dir / "source-exclusions.json").read_text(encoding="utf-8")
        )
        self.assertEqual(exclusions, [])

    def test_claim_not_naming_the_exact_ask_is_not_staged(self) -> None:
        """An author's claim or quoted approval alone is not sufficient."""
        self._write_checklist_pr(
            "- [ ] ASK-3: Support bulk import \u2014 exclusion: "
            f"https://github.com/{REPO_SLUG}/pull/12#issuecomment-4567\n"
        )
        self._write_json_fixture(
            "linked_issue_comment",
            {
                "id": 4567,
                "html_url": f"https://github.com/{REPO_SLUG}/pull/12#issuecomment-4567",
                "body": "Sounds fine, approved.",
                "user": {"login": "maintainer", "type": "User"},
            },
        )
        self._write_json_fixture("collaborator_permission", {"permission": "admin"})
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        exclusions = json.loads(
            (snapshot_dir / "source-exclusions.json").read_text(encoding="utf-8")
        )
        self.assertEqual(exclusions, [])

    def test_exclusion_link_to_a_different_repository_is_not_staged(self) -> None:
        """An exclusion link that does not point at this repository is rejected."""
        self._write_checklist_pr(
            "- [ ] ASK-3: Support bulk import \u2014 exclusion: "
            "https://github.com/someone-else/other/pull/5#issuecomment-4567\n"
        )
        self._write_json_fixture(
            "linked_issue_comment",
            {
                "id": 4567,
                "html_url": "https://github.com/someone-else/other/pull/5#issuecomment-4567",
                "body": "Confirmed: ASK-3 is excluded.",
                "user": {"login": "maintainer", "type": "User"},
            },
        )
        self._write_json_fixture("collaborator_permission", {"permission": "write"})
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        exclusions = json.loads(
            (snapshot_dir / "source-exclusions.json").read_text(encoding="utf-8")
        )
        self.assertEqual(exclusions, [])

    def test_unfetchable_linked_comment_is_rejected_and_not_staged(self) -> None:
        """When gh api fails to fetch a linked comment, the exclusion is rejected and unstaged."""
        self._write_checklist_pr(
            "- [ ] ASK-3: Support bulk import \u2014 exclusion: "
            f"https://github.com/{REPO_SLUG}/pull/12#issuecomment-4567\n"
        )
        (self.fixtures / "linked_issue_comment.json").unlink()
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        exclusions = json.loads(
            (snapshot_dir / "source-exclusions.json").read_text(encoding="utf-8")
        )
        self.assertEqual(exclusions, [])
        self.assertIn("could not be fetched", result.stdout)
        self.assertIn("source-ask exclusion claim", result.stderr)

    def test_exclusion_link_with_spoofed_fetched_comment_is_rejected(self) -> None:
        """When the fetched comment actually belongs to a different PR than claimed, it is rejected."""
        self._write_checklist_pr(
            "- [ ] ASK-3: Support bulk import \u2014 exclusion: "
            f"https://github.com/{REPO_SLUG}/pull/12#issuecomment-4567\n"
        )
        self._write_json_fixture(
            "linked_issue_comment",
            {
                "id": 4567,
                "html_url": f"https://github.com/{REPO_SLUG}/pull/13#issuecomment-4567",
                "body": "Confirmed: ASK-3 is excluded.",
                "user": {"login": "maintainer", "type": "User"},
            },
        )
        self._write_json_fixture("collaborator_permission", {"permission": "write"})
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        exclusions = json.loads(
            (snapshot_dir / "source-exclusions.json").read_text(encoding="utf-8")
        )
        self.assertEqual(exclusions, [])
        self.assertIn("does not belong to the claiming pull request", result.stdout)

    def test_requirement_mapped_ask_is_staged_when_its_requirements_pass(self) -> None:
        """An ask naming only passing requirement IDs is staged as verified."""
        self._write_merged_checklist_pr(
            "Closes #99\n\n"
            "- [ ] ASK-2: Add bulk export — requirements: REQ-COORD-00022\n"
        )
        self._restage_report(
            _complete_report(
                self.commit_sha,
                requirements=[
                    {"requirement_id": "REQ-COORD-00022", "status": "passing"}
                ],
            )
        )
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        requirements = json.loads(
            (snapshot_dir / "source-requirements.json").read_text(encoding="utf-8")
        )
        self.assertEqual(
            requirements,
            [
                {
                    "source_issue": 99,
                    "pull_request": 34,
                    "ask_id": "ASK-2",
                    "ask_text": "Add bulk export",
                    "kind": "requirements",
                    "requirements": ["REQ-COORD-00022"],
                    "verified": True,
                    "reason": "",
                }
            ],
        )
        inventory = json.loads(
            (snapshot_dir / "source-ask-inventory.json").read_text(encoding="utf-8")
        )
        self.assertEqual(len(inventory), 1)
        self.assertIs(inventory[0]["verified"], True)
        self.assertEqual(inventory[0]["kind"], "requirements")

    def test_open_pr_unmapped_ask_is_preserved_in_inventory(self) -> None:
        """An open PR's approved-but-unmapped ask reaches the inventory as unverified.

        Regression: open PRs are scanned for preservation only; their asks
        are never verified, but an uncovered ask must not vanish from the
        inventory while the PR contributes exclusion claims.
        """
        self._write_checklist_pr(
            "Closes #99\n\n"
            "- [ ] ASK-3: Support bulk import — exclusion: "
            f"https://github.com/{REPO_SLUG}/pull/12#issuecomment-4567\n"
            "- [ ] ASK-9: Approved but unmapped\n"
        )
        self._restage_report(
            _complete_report(
                self.commit_sha,
                requirements=[
                    {"requirement_id": "REQ-COORD-00022", "status": "passing"}
                ],
            )
        )
        self._write_json_fixture(
            "linked_issue_comment",
            {
                "id": 4567,
                "html_url": f"https://github.com/{REPO_SLUG}/pull/12#issuecomment-4567",
                "body": "Confirmed: ASK-3 is excluded from this work.",
                "user": {"login": "maintainer", "type": "User"},
            },
        )
        self._write_json_fixture("collaborator_permission", {"permission": "write"})
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        inventory = json.loads(
            (snapshot_dir / "source-ask-inventory.json").read_text(encoding="utf-8")
        )
        verdicts = {
            (entry["ask_id"], entry["kind"]): entry["verified"] for entry in inventory
        }
        self.assertEqual(verdicts.get(("ASK-3", "exclusion")), True)
        self.assertEqual(verdicts.get(("ASK-9", "requirements")), False)

    def test_open_pr_requirement_claim_is_unverified_but_inventory_keeps_it(
        self,
    ) -> None:
        """An open PR's requirements-mapped claim is never verified, but is enumerated."""
        self._write_checklist_pr(
            "Closes #99\n\n"
            "- [ ] ASK-2: Add bulk export — requirements: REQ-COORD-00022\n"
        )
        self._restage_report(
            _complete_report(
                self.commit_sha,
                requirements=[
                    {"requirement_id": "REQ-COORD-00022", "status": "passing"}
                ],
            )
        )
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        requirements = json.loads(
            (snapshot_dir / "source-requirements.json").read_text(encoding="utf-8")
        )
        self.assertEqual(requirements, [])
        inventory = json.loads(
            (snapshot_dir / "source-ask-inventory.json").read_text(encoding="utf-8")
        )
        self.assertEqual(len(inventory), 1)
        self.assertIs(inventory[0]["verified"], False)
        self.assertIn("open pull request", inventory[0]["reason"])

    def test_requirement_ask_from_a_merged_pull_request_is_discovered(self) -> None:
        """A merged specification pull request's checklist also feeds discovery."""
        self._write_merged_checklist_pr(
            "Closes #77\n\n"
            "- [ ] ASK-2: Add bulk export — requirements: REQ-COORD-00022\n",
            number=34,
        )
        self._restage_report(
            _complete_report(
                self.commit_sha,
                requirements=[
                    {"requirement_id": "REQ-COORD-00022", "status": "passing"}
                ],
            )
        )
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        requirements = json.loads(
            (snapshot_dir / "source-requirements.json").read_text(encoding="utf-8")
        )
        self.assertEqual([entry["source_issue"] for entry in requirements], [77])
        self.assertEqual([entry["pull_request"] for entry in requirements], [34])

    def test_open_pull_request_requirement_claim_is_not_discovered(self) -> None:
        """A requirements-mapped claim from an open pull request is not accepted.

        Unlike exclusion claims, a requirements-mapped claim carries no
        human-approval artifact; accepting one from an attacker-controlled
        open PR body would let an unprivileged contributor attribute asks
        to an arbitrary source issue and close it. Attribution requires
        merge authority, so only merged pull requests feed requirements
        discovery.
        """
        self._write_checklist_pr(
            "Closes #99\n\n"
            "- [ ] ASK-2: Add bulk export — requirements: REQ-COORD-00022\n"
        )
        self._restage_report(
            _complete_report(
                self.commit_sha,
                requirements=[
                    {"requirement_id": "REQ-COORD-00022", "status": "passing"}
                ],
            )
        )
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        requirements = json.loads(
            (snapshot_dir / "source-requirements.json").read_text(encoding="utf-8")
        )
        self.assertEqual(requirements, [])
        inventory = json.loads(
            (snapshot_dir / "source-ask-inventory.json").read_text(encoding="utf-8")
        )
        self.assertEqual(len(inventory), 1)
        self.assertIs(inventory[0]["verified"], False)
        self.assertIn("open pull request", inventory[0]["reason"])

    def test_requirement_ask_is_not_staged_when_a_requirement_is_not_passing(
        self,
    ) -> None:
        """A failing named requirement keeps the ask unverified; the run still succeeds."""
        self._write_merged_checklist_pr(
            "Closes #99\n\n"
            "- [ ] ASK-2: Add bulk export — requirements: REQ-COORD-00022\n"
        )
        self._restage_report(
            _complete_report(
                self.commit_sha,
                requirements=[
                    {"requirement_id": "REQ-COORD-00022", "status": "failing"}
                ],
            )
        )
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("failed verification", result.stderr)
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        requirements = json.loads(
            (snapshot_dir / "source-requirements.json").read_text(encoding="utf-8")
        )
        self.assertEqual(requirements, [])
        inventory = json.loads(
            (snapshot_dir / "source-ask-inventory.json").read_text(encoding="utf-8")
        )
        self.assertEqual(len(inventory), 1)
        self.assertIs(inventory[0]["verified"], False)
        self.assertIn("REQ-COORD-00022", inventory[0]["reason"])

    def test_inventory_is_not_staged_when_the_merged_pr_search_fails(self) -> None:
        """A failed merged-PR search stages no inventory (fails closed), and does not fail the run."""
        self._write_checklist_pr(
            "Closes #99\n\n"
            "- [ ] ASK-2: Add bulk export — requirements: REQ-COORD-00022\n"
        )
        result = self._run(FAKE_GH_MERGED_PRS_FAIL="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("merged pull request search failed", result.stderr)
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self.assertTrue((snapshot_dir / "source-exclusions.json").exists())
        self.assertTrue((snapshot_dir / "source-requirements.json").exists())
        self.assertFalse((snapshot_dir / "source-ask-inventory.json").exists())

    def test_incomplete_results_stages_no_inventory(self) -> None:
        """incomplete_results=true must not produce an inventory (fail closed)."""
        self._write_checklist_pr(
            "Closes #99\n\n"
            "- [ ] ASK-2: Add bulk export — requirements: REQ-COORD-00022\n"
        )
        self._write_search_fixture("merged_prs", [], incomplete=True)
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("incomplete", result.stderr)
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self.assertFalse((snapshot_dir / "source-ask-inventory.json").exists())

    def test_full_first_page_requests_second_page(self) -> None:
        """A full first page (100 items) triggers a second-page request."""
        page_one = [
            {"number": 1000 + i, "body": "no checklist here"} for i in range(100)
        ]
        page_two = [
            {
                "number": 4242,
                "body": (
                    "Closes #99\n\n"
                    "- [ ] ASK-2: Add bulk export — requirements: REQ-COORD-00022\n"
                ),
            }
        ]
        pages_file = self.fixtures / "merged_prs_pages.json"
        pages_file.write_text(
            json.dumps({"pages": {"1": page_one, "2": page_two}}), encoding="utf-8"
        )
        result = self._run(FAKE_GH_MERGED_PRS_PAGES_FILE=str(pages_file))
        self.assertEqual(result.returncode, 0, result.stderr)
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        inventory = snapshot_dir / "source-ask-inventory.json"
        self.assertTrue(inventory.exists())
        # 100 page-one PRs with no ASK- lines plus the one merged checklist PR.
        items = json.loads(inventory.read_text(encoding="utf-8"))
        self.assertEqual(len(items), 1)

    def test_exclusion_and_requirement_items_merge_into_one_inventory(self) -> None:
        """The staged inventory carries both kinds with their verdicts."""
        self._write_checklist_pr(
            "Closes #99\n\n"
            "- [ ] ASK-3: Support bulk import — exclusion: "
            f"https://github.com/{REPO_SLUG}/pull/12#issuecomment-4567\n"
        )
        self._write_merged_checklist_pr(
            "Closes #99\n\n"
            "- [ ] ASK-2: Add bulk export — requirements: REQ-COORD-00022\n"
        )
        self._restage_report(
            _complete_report(
                self.commit_sha,
                requirements=[
                    {"requirement_id": "REQ-COORD-00022", "status": "passing"}
                ],
            )
        )
        self._write_json_fixture(
            "linked_issue_comment",
            {
                "id": 4567,
                "html_url": f"https://github.com/{REPO_SLUG}/pull/12#issuecomment-4567",
                "body": "Confirmed: ASK-3 is excluded from this work.",
                "user": {"login": "maintainer", "type": "User"},
            },
        )
        self._write_json_fixture("collaborator_permission", {"permission": "write"})
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        inventory = json.loads(
            (snapshot_dir / "source-ask-inventory.json").read_text(encoding="utf-8")
        )
        kinds = {entry["kind"] for entry in inventory}
        self.assertEqual(kinds, {"exclusion", "requirements"})
        self.assertTrue(all(entry["verified"] for entry in inventory))

    def test_recorded_digest_with_trailing_sha_extracts_marker_digest(self) -> None:
        """A comment containing subsequent sha256 hashes still extracts the marker digest."""
        first = self._run()
        self.assertEqual(first.returncode, 0, first.stdout)
        match = re.search(r"\(digest (sha256:[0-9a-f]{64})\)", first.stdout)
        self.assertIsNotNone(match, first.stdout)
        digest = match.group(1)

        trailing_hash = "sha256:" + "f" * 64
        self._write_jq_stream_fixture(
            "status_comments",
            [
                {
                    "created_at": "2026-01-01T00:00:00Z",
                    "author_association": "MEMBER",
                    "body": f"state recorded\n<!-- protobot-coordinator:state-digest:{digest} -->\nsome other hash {trailing_hash}",
                }
            ],
        )
        second = self._run()
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertIn("skipped=true", self.prescript_output.read_text())
        self.assertIn("unchanged", self.prescript_output.read_text())

    def test_different_recorded_digest_proceeds(self) -> None:
        """A recorded digest that does not match the current state proceeds."""
        self._write_jq_stream_fixture(
            "status_comments",
            [
                {
                    "created_at": "2026-01-01T00:00:00Z",
                    "author_association": "MEMBER",
                    "body": "state recorded\n<!-- protobot-coordinator:state-digest:sha256:"
                    + "0" * 64
                    + " -->",
                }
            ],
        )
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.prescript_output.read_text(), "")

    def _checklist_pr(self) -> None:
        self._write_checklist_pr(
            "Closes #99\n\n"
            "- [ ] ASK-2: Add bulk export — requirements: REQ-COORD-00022\n"
        )

    def test_page_two_asks_reach_the_inventory(self) -> None:
        """An ask from a full page 2 reaches the merged inventory."""
        self._checklist_pr()
        page_one = [
            {"number": 1000 + i, "body": "no checklist here"} for i in range(100)
        ]
        page_two = [
            {
                "number": 4242,
                "body": (
                    "Closes #98\n\n"
                    "- [ ] ASK-9: Late-discovered ask — requirements: REQ-COORD-00023\n"
                ),
            }
        ]
        pages_file = self.fixtures / "merged_prs_pages.json"
        pages_file.write_text(
            json.dumps({"pages": {"1": page_one, "2": page_two}}), encoding="utf-8"
        )
        result = self._run(FAKE_GH_MERGED_PRS_PAGES_FILE=str(pages_file))
        self.assertEqual(result.returncode, 0, result.stderr)
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        inventory = json.loads(
            (snapshot_dir / "source-ask-inventory.json").read_text(encoding="utf-8")
        )
        ask_ids = {item["ask_id"] for item in inventory}
        self.assertIn("ASK-9", ask_ids)

    def test_ten_full_pages_stage_no_inventory(self) -> None:
        """Ten pages of 100 items hit the bound and stage no inventory."""
        self._checklist_pr()
        full = [{"number": 5000 + i, "body": "no checklist here"} for i in range(100)]
        pages_file = self.fixtures / "merged_prs_pages.json"
        pages_file.write_text(
            json.dumps({"pages": {str(page): full for page in range(1, 12)}}),
            encoding="utf-8",
        )
        result = self._run(FAKE_GH_MERGED_PRS_PAGES_FILE=str(pages_file))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("page bound", result.stderr)
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self.assertFalse((snapshot_dir / "source-ask-inventory.json").exists())

    def test_unparseable_page_stage_no_inventory(self) -> None:
        """A search response that is not JSON stages no inventory."""
        self._checklist_pr()
        bad_file = self.fixtures / "merged_prs_bad.json"
        bad_file.write_text("this is not json\n", encoding="utf-8")
        result = self._run(FAKE_GH_MERGED_PRS_FILE=str(bad_file))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("unreadable", result.stderr)
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self.assertFalse((snapshot_dir / "source-ask-inventory.json").exists())


class MergedPrSearchWindowTests(CoordinatorPreflightTests):
    """The merged-PR search is windowed by the oldest open issue (issue #1054).

    GitHub Search API hard-caps any query at 1,000 total results. An
    unbounded `ASK-` search over the repository's entire history grows
    past that cap as merged pull requests accumulate. The query is
    windowed to `merged:>=<oldest open source issue's creation date>`
    because a source-ask claim can only ever bind a currently open source
    issue, and a pull request cannot reference an issue before that issue
    was created.
    """

    def _write_dated_merged_prs_fixture(self, items: list[object]) -> Path:
        path = self.fixtures / "merged_prs_dated.json"
        path.write_text(json.dumps(items), encoding="utf-8")
        return path

    def test_search_query_includes_merged_date_bound_from_oldest_open_issue(
        self,
    ) -> None:
        """The search query carries `merged:>=` the oldest open issue's date."""
        self._write_jq_stream_fixture(
            "open_issues",
            [
                {
                    "number": 10,
                    "title": "older",
                    "state": "open",
                    "labels": [],
                    "created_at": "2024-03-15T10:00:00Z",
                    "body": "",
                },
                {
                    "number": 11,
                    "title": "newer",
                    "state": "open",
                    "labels": [],
                    "created_at": "2024-06-01T00:00:00Z",
                    "body": "",
                },
                {
                    "number": 12,
                    "title": "an open pull request, not a source issue",
                    "state": "open",
                    "labels": [],
                    "created_at": "2020-01-01T00:00:00Z",
                    "body": "",
                    "pull_request": {"url": "https://example.invalid/pulls/12"},
                },
            ],
        )
        gh_log = self.fixtures / "gh.log"
        result = self._run(FAKE_GH_LOG=str(gh_log))
        self.assertEqual(result.returncode, 0, result.stderr)
        log_text = gh_log.read_text(encoding="utf-8")
        self.assertIn("q=repo:", log_text)
        self.assertIn("merged:>=2024-03-15", log_text)
        # The open pull request masquerading as an issue (2020-01-01) must
        # not pull the bound earlier than the oldest real source issue.
        self.assertNotIn("merged:>=2020-01-01", log_text)

    def test_search_query_omits_date_bound_with_no_open_issues(self) -> None:
        """With no open source issues, the search is left unbounded."""
        gh_log = self.fixtures / "gh.log"
        result = self._run(FAKE_GH_LOG=str(gh_log))
        self.assertEqual(result.returncode, 0, result.stderr)
        log_text = gh_log.read_text(encoding="utf-8")
        self.assertIn("q=repo:", log_text)
        self.assertNotIn("merged:>=", log_text)

    def test_search_query_pins_bound_to_oldest_when_long_lived_issue_present(
        self,
    ) -> None:
        """A long-lived open issue pins the bound to its date (known limitation)."""
        self._write_jq_stream_fixture(
            "open_issues",
            [
                {
                    "number": 5,
                    "title": "ancient open epic",
                    "state": "open",
                    "labels": [],
                    "created_at": "2018-05-10T08:00:00Z",
                    "body": "",
                },
                {
                    "number": 42,
                    "title": "recent issue",
                    "state": "open",
                    "labels": [],
                    "created_at": "2026-01-15T12:00:00Z",
                    "body": "",
                },
            ],
        )
        gh_log = self.fixtures / "gh.log"
        result = self._run(FAKE_GH_LOG=str(gh_log))
        self.assertEqual(result.returncode, 0, result.stderr)
        log_text = gh_log.read_text(encoding="utf-8")
        self.assertIn("q=repo:", log_text)
        self.assertIn("merged:>=2018-05-10", log_text)

    def test_search_query_omits_date_bound_when_only_status_issue_is_open(
        self,
    ) -> None:
        """When the only open issue is the coordinator status issue, the bound is omitted."""
        self._write_jq_stream_fixture(
            "open_issues",
            [
                {
                    "number": int(STATUS_ISSUE),
                    "title": "Coordinator status",
                    "state": "open",
                    "labels": [],
                    "created_at": "2024-01-01T00:00:00Z",
                    "body": "",
                },
            ],
        )
        gh_log = self.fixtures / "gh.log"
        result = self._run(FAKE_GH_LOG=str(gh_log))
        self.assertEqual(result.returncode, 0, result.stderr)
        log_text = gh_log.read_text(encoding="utf-8")
        self.assertIn("q=repo:", log_text)
        self.assertNotIn("merged:>=", log_text)

    def test_search_query_ignores_open_issue_with_null_or_missing_created_at(
        self,
    ) -> None:
        """Issues lacking created_at or with created_at null are ignored for windowing."""
        self._write_jq_stream_fixture(
            "open_issues",
            [
                {
                    "number": 10,
                    "title": "missing created_at",
                    "state": "open",
                    "labels": [],
                    "body": "",
                },
                {
                    "number": 11,
                    "title": "null created_at",
                    "state": "open",
                    "labels": [],
                    "created_at": None,
                    "body": "",
                },
                {
                    "number": 12,
                    "title": "valid created_at",
                    "state": "open",
                    "labels": [],
                    "created_at": "2025-06-01T12:00:00Z",
                    "body": "",
                },
            ],
        )
        gh_log = self.fixtures / "gh.log"
        result = self._run(FAKE_GH_LOG=str(gh_log))
        self.assertEqual(result.returncode, 0, result.stderr)
        log_text = gh_log.read_text(encoding="utf-8")
        self.assertIn("q=repo:", log_text)
        self.assertIn("merged:>=2025-06-01", log_text)

    def test_search_query_ignores_open_issue_with_empty_string_created_at(
        self,
    ) -> None:
        """Issues with an empty-string created_at are ignored when computing the date bound."""
        self._write_jq_stream_fixture(
            "open_issues",
            [
                {
                    "number": 10,
                    "title": "empty string created_at",
                    "state": "open",
                    "labels": [],
                    "created_at": "",
                    "body": "",
                },
                {
                    "number": 11,
                    "title": "valid created_at",
                    "state": "open",
                    "labels": [],
                    "created_at": "2025-06-01T12:00:00Z",
                    "body": "",
                },
            ],
        )
        gh_log = self.fixtures / "gh.log"
        result = self._run(FAKE_GH_LOG=str(gh_log))
        self.assertEqual(result.returncode, 0, result.stderr)
        log_text = gh_log.read_text(encoding="utf-8")
        self.assertIn("q=repo:", log_text)
        self.assertIn("merged:>=2025-06-01", log_text)

    def test_search_query_omits_date_bound_when_created_at_is_empty_string(
        self,
    ) -> None:
        """When every open issue's created_at is unusable, the merged-PR search is skipped entirely (fail-closed)."""
        self._write_jq_stream_fixture(
            "open_issues",
            [
                {
                    "number": 10,
                    "title": "empty string created_at",
                    "state": "open",
                    "labels": [],
                    "created_at": "",
                    "body": "",
                },
            ],
        )
        gh_log = self.fixtures / "gh.log"
        result = self._run(FAKE_GH_LOG=str(gh_log))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            "source-issue closure disabled this run",
            result.stderr,
        )
        log_text = gh_log.read_text(encoding="utf-8")
        self.assertNotIn("search/issues", log_text)
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        inventory_file = snapshot_dir / "source-ask-inventory.json"
        self.assertFalse(inventory_file.exists())

    def test_search_query_omits_window_when_created_at_is_malformed(
        self,
    ) -> None:
        """When created_at is a non-ISO string, the merged-PR search is skipped entirely (fail-closed)."""
        self._write_jq_stream_fixture(
            "open_issues",
            [
                {
                    "number": 20,
                    "title": "non-ISO created_at",
                    "state": "open",
                    "labels": [],
                    "created_at": "not-an-iso-date",
                    "body": "",
                },
            ],
        )
        gh_log = self.fixtures / "gh.log"
        result = self._run(FAKE_GH_LOG=str(gh_log))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            "source-issue closure disabled this run",
            result.stderr,
        )
        log_text = gh_log.read_text(encoding="utf-8")
        self.assertNotIn("search/issues", log_text)

    def test_preflight_disables_closure_when_created_at_is_non_string_json_value(
        self,
    ) -> None:
        """A non-string created_at on one open issue is skipped when computing the bound.

        The bound degrades to the next-valid date or is omitted; if EVERY open
        issue's created_at is malformed (or jq fails), the preflight logs the
        condition, omits the bound, and exits 0 with source-issue closure
        disabled for the run.
        """
        self._write_jq_stream_fixture(
            "open_issues",
            [
                {
                    "number": 30,
                    "title": "numeric created_at",
                    "state": "open",
                    "labels": [],
                    "created_at": 1718000000,
                    "body": "",
                },
            ],
        )
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            "source-issue closure disabled this run",
            result.stderr,
        )

    def test_window_disabled_when_min_date_computation_fails_skips_search(
        self,
    ) -> None:
        """A min-date computation failure skips the merged-PR search entirely (fail-closed)."""
        self._write_jq_stream_fixture(
            "open_issues",
            [
                {
                    "number": 31,
                    "title": "numeric created_at",
                    "state": "open",
                    "labels": [],
                    "created_at": 1718000000,
                    "body": "",
                },
            ],
        )
        gh_log = self.fixtures / "gh.log"
        result = self._run(FAKE_GH_LOG=str(gh_log))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            "source-issue closure disabled this run",
            result.stderr,
        )
        log_text = gh_log.read_text(encoding="utf-8")
        self.assertNotIn("search/issues", log_text)

    def test_window_uses_valid_date_when_another_created_at_is_empty_string(
        self,
    ) -> None:
        """An empty-string created_at is skipped; the valid date still bounds the search."""
        self._write_jq_stream_fixture(
            "open_issues",
            [
                {
                    "number": 40,
                    "title": "empty created_at",
                    "state": "open",
                    "labels": [],
                    "created_at": "",
                    "body": "",
                },
                {
                    "number": 41,
                    "title": "valid created_at",
                    "state": "open",
                    "labels": [],
                    "created_at": "2026-03-01T10:00:00Z",
                    "body": "",
                },
            ],
        )
        gh_log = self.fixtures / "gh.log"
        result = self._run(FAKE_GH_LOG=str(gh_log))
        self.assertEqual(result.returncode, 0, result.stderr)
        log_text = gh_log.read_text(encoding="utf-8")
        self.assertIn("q=repo:", log_text)
        self.assertIn("merged:>=2026-03-01", log_text)

    def test_window_disabled_when_all_created_at_are_malformed(
        self,
    ) -> None:
        """When every open issue's created_at is malformed, the merged-PR search is skipped entirely (fail-closed)."""
        self._write_jq_stream_fixture(
            "open_issues",
            [
                {
                    "number": 50,
                    "title": "non-ISO created_at",
                    "state": "open",
                    "labels": [],
                    "created_at": "not-a-date",
                    "body": "",
                },
                {
                    "number": 51,
                    "title": "empty created_at",
                    "state": "open",
                    "labels": [],
                    "created_at": "",
                    "body": "",
                },
            ],
        )
        gh_log = self.fixtures / "gh.log"
        result = self._run(FAKE_GH_LOG=str(gh_log))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            "source-issue closure disabled this run",
            result.stderr,
        )
        log_text = gh_log.read_text(encoding="utf-8")
        self.assertNotIn("search/issues", log_text)
        self.assertNotIn("merged:>=", log_text)

    def test_window_retains_merged_pr_on_exact_boundary_date(
        self,
    ) -> None:
        """A merged PR on the exact boundary date of the oldest open issue is retained."""
        self._write_jq_stream_fixture(
            "open_issues",
            [
                {
                    "number": 99,
                    "title": "source issue",
                    "state": "open",
                    "labels": [],
                    "created_at": "2026-03-01T10:00:00Z",
                    "body": "",
                }
            ],
        )
        # Note: `merged:>=` boundary semantics (date granularity, inclusive
        # of the full boundary day) are assumed to match GitHub's real API
        # behavior; they are not independently verified by this fake-gh
        # harness, which reimplements the comparison.
        items = [
            {
                "number": 100,
                "body": (
                    "Closes #50\n\n"
                    "- [ ] ASK-1: pre-window ask — requirements: REQ-COORD-00099\n"
                ),
                "merged_at": "2026-02-28T23:59:59Z",
            },
            {
                "number": 101,
                "body": (
                    "Closes #99\n\n"
                    "- [ ] ASK-2: boundary-date ask — requirements: REQ-COORD-00022\n"
                ),
                "merged_at": "2026-03-01T00:00:00Z",
            },
        ]
        self._write_dated_merged_prs_fixture(items)
        self._restage_report(
            _complete_report(
                self.commit_sha,
                requirements=[
                    {"requirement_id": "REQ-COORD-00022", "status": "passing"}
                ],
            )
        )
        gh_log = self.fixtures / "gh.log"
        result = self._run(
            FAKE_GH_LOG=str(gh_log),
            FAKE_GH_MERGED_PRS_DATED_FILE=str(self.fixtures / "merged_prs_dated.json"),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        log_text = gh_log.read_text(encoding="utf-8")
        self.assertIn("merged:>=2026-03-01", log_text)
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        inventory_file = snapshot_dir / "source-ask-inventory.json"
        self.assertTrue(inventory_file.exists())
        inventory = json.loads(inventory_file.read_text(encoding="utf-8"))
        ask_ids = {entry["ask_id"] for entry in inventory}
        self.assertNotIn("ASK-1", ask_ids)
        self.assertIn("ASK-2", ask_ids)
        self.assertTrue(
            next(e for e in inventory if e["ask_id"] == "ASK-2")["verified"]
        )

    def test_window_excludes_historical_prs_beyond_the_1000_result_cliff(
        self,
    ) -> None:
        """Over 1,000 historical merged PRs outside the window do not trip the bound."""
        self._write_jq_stream_fixture(
            "open_issues",
            [
                {
                    "number": 99,
                    "title": "source issue",
                    "state": "open",
                    "labels": [],
                    "created_at": "2026-01-01T00:00:00Z",
                    "body": "",
                }
            ],
        )
        old_items = [
            {
                "number": 1000 + i,
                "body": (
                    "Closes #50\n\n"
                    "- [ ] ASK-1: stale ask — requirements: REQ-COORD-00099\n"
                ),
                "merged_at": "2020-01-01T00:00:00Z",
            }
            for i in range(1200)
        ]
        new_items = [
            {
                "number": 4242,
                "body": (
                    "Closes #99\n\n"
                    "- [ ] ASK-2: Add bulk export — requirements: REQ-COORD-00022\n"
                ),
                "merged_at": "2026-02-01T00:00:00Z",
            }
        ]
        self._write_dated_merged_prs_fixture(old_items + new_items)
        self._restage_report(
            _complete_report(
                self.commit_sha,
                requirements=[
                    {"requirement_id": "REQ-COORD-00022", "status": "passing"}
                ],
            )
        )
        result = self._run(
            FAKE_GH_MERGED_PRS_DATED_FILE=str(self.fixtures / "merged_prs_dated.json")
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("page bound", result.stderr)
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        inventory_file = snapshot_dir / "source-ask-inventory.json"
        self.assertTrue(inventory_file.exists())
        inventory = json.loads(inventory_file.read_text(encoding="utf-8"))
        ask_ids = {entry["ask_id"] for entry in inventory}
        # The stale, pre-window ask for an already-closed source issue (#50)
        # must not surface; the in-window, verified ask for the open source
        # issue (#99) must.
        self.assertNotIn("ASK-1", ask_ids)
        self.assertIn("ASK-2", ask_ids)
        self.assertTrue(
            next(e for e in inventory if e["ask_id"] == "ASK-2")["verified"]
        )

    def test_warns_when_search_approaches_the_result_boundary(self) -> None:
        """A warning is emitted once the search nears the 1,000-result cap."""
        self._checklist_pr()
        full = [{"number": 5000 + i, "body": "no checklist here"} for i in range(100)]
        short = [{"number": 6000, "body": "no checklist here"}]
        pages_file = self.fixtures / "merged_prs_pages.json"
        pages = {str(page): full for page in range(1, 9)}
        pages["9"] = short
        pages_file.write_text(json.dumps({"pages": pages}), encoding="utf-8")
        result = self._run(FAKE_GH_MERGED_PRS_PAGES_FILE=str(pages_file))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("approaching", result.stderr)
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        self.assertTrue((snapshot_dir / "source-ask-inventory.json").exists())

    def test_windowed_search_fails_closed_when_ancient_issue_exceeds_1000_results(
        self,
    ) -> None:
        """When an ancient open issue pins the bound and >1,000 items match, preflight fails closed."""
        self._write_jq_stream_fixture(
            "open_issues",
            [
                {
                    "number": 5,
                    "title": "ancient open issue",
                    "state": "open",
                    "labels": [],
                    "created_at": "2018-05-10T08:00:00Z",
                    "body": "",
                }
            ],
        )
        items = [
            {
                "number": 1000 + i,
                "body": (
                    "Closes #5\n\n"
                    "- [ ] ASK-1: old ask — requirements: REQ-COORD-00022\n"
                ),
                "merged_at": "2020-01-01T00:00:00Z",
            }
            for i in range(1100)
        ]
        self._write_dated_merged_prs_fixture(items)
        result = self._run(
            FAKE_GH_MERGED_PRS_DATED_FILE=str(self.fixtures / "merged_prs_dated.json")
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("exceeded the page bound", result.stderr)
        self.assertIn("source-ask inventory not staged", result.stderr)
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        inventory_file = snapshot_dir / "source-ask-inventory.json"
        self.assertFalse(inventory_file.exists())


class UntrustedAuthorTests(CoordinatorPreflightTests):
    """Asks from pull requests by unaffiliated authors carry no authority."""

    def test_open_pr_from_untrusted_author_is_ignored(self) -> None:
        """A fork pull request from an unaffiliated author carries no authority."""
        self._write_jq_stream_fixture(
            "open_prs",
            [
                {
                    "number": 55,
                    "title": "untrusted",
                    "state": "open",
                    "head": {"ref": "fork/thing"},
                    "base": {"ref": "main"},
                    "draft": False,
                    "body": "- [ ] ASK-2: x — exclusion: https://github.com/o/r/pull/55#issuecomment-1\n",
                    "author_association": "NONE",
                }
            ],
        )
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("carry no source-ask authority", result.stderr)
        snapshot_dir = self.target / ".fullsend-coordinator-snapshot"
        inventory = json.loads(
            (snapshot_dir / "source-ask-inventory.json").read_text(encoding="utf-8")
        )
        self.assertEqual(inventory, [])
        requirements = json.loads(
            (snapshot_dir / "source-requirements.json").read_text(encoding="utf-8")
        )
        self.assertEqual(requirements, [])


if __name__ == "__main__":
    unittest.main()
