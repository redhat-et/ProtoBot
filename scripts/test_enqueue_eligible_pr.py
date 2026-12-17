"""Unit tests for scripts/enqueue_eligible_pr.py (issue #1181).

Hermetic tests: every GitHub API call goes through the shared fake
``gh`` CLI (scripts/fake_gh.py) backed by fixture files in
``FAKE_GH_DIR``. The split-gate classifier is stubbed by a helper
script (ENQUEUE_SPLITGATE_CMD) that serves a classification document
from ``classification.json`` in ``FAKE_GH_DIR``; two integration tests
exercise the real Go classifier (``go run ./validator/cmd/split-gate``).
The Go toolchain is required for them: ``host_tool.require_host_binary``
makes them fail loudly when it is missing.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

if __package__:
    from scripts import fake_gh, host_tool
else:
    import fake_gh
    import host_tool

COVERS = ("scripts/enqueue_eligible_pr.py",)

SCRIPT = Path(__file__).resolve().parent / "enqueue_eligible_pr.py"

HOST_TOOLS = ("bash", "cat", "python3", "jq")

PR = 7
HEAD_SHA = "deadbeef" * 5
OLD_SHA = "0" * 40
DEFAULT_BRANCH = "main"
REPO = "owner/repo"
CODER = "fullsend-ai-coder[bot]"
REVIEW_BOT = "fullsend-ai-review[bot]"
REQUIRED_CHECK = "CI Workflow - Success"
LABEL = "ready-for-merge"

HEAD_DATE = "2026-12-10T00:00:00Z"
AFTER_HEAD = "2026-12-11T00:00:00Z"
BEFORE_HEAD = "2026-12-09T00:00:00Z"

SPLITGATE_STUB = """#!/usr/bin/env python3
import json
import os
import sys

fixture = os.path.join(os.environ["FAKE_GH_DIR"], "classification.json")
with open(fixture, encoding="utf-8") as fh:
    doc = json.load(fh)
print(json.dumps(doc))
sys.exit(1 if doc.get("mixed") else 0)
"""


def slug(text: str) -> str:
    return re.sub(r"[^0-9A-Za-z]", "_", text)


def classification(
    specification: list[str] | None = None,
    process: list[str] | None = None,
    implementation: list[str] | None = None,
    mixed: bool = False,
) -> dict[str, object]:
    return {
        "mixed": mixed,
        "profile": "implementation",
        "paths": {
            "specification": specification or [],
            "process": process or [],
            "implementation": implementation or [],
        },
    }


class EnqueueTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        tmp = Path(self._tmp.name)

        self.fixtures = tmp / "fixtures"
        self.fixtures.mkdir()
        self.bin_dir = tmp / "bin"
        self.bin_dir.mkdir()
        for tool in HOST_TOOLS:
            (self.bin_dir / tool).symlink_to(host_tool.require_host_binary(tool))
        self.gh = fake_gh.write(self.bin_dir)

        self.splitgate_stub = tmp / "splitgate_stub.py"
        self.splitgate_stub.write_text(SPLITGATE_STUB, encoding="utf-8")
        self.splitgate_stub.chmod(0o755)

        self.log = tmp / "gh.log"
        self.log.write_text("", encoding="utf-8")

        self.env = {
            "PATH": str(self.bin_dir),
            "HOME": str(tmp),
            "FAKE_GH_DIR": str(self.fixtures),
            "FAKE_GH_LOG": str(self.log),
            "REPO": REPO,
            "GH_TOKEN_READ": "test-read-token",
            "ENQUEUE_SPLITGATE_CMD": str(self.splitgate_stub),
        }
        self._write_eligible_fixtures()

    def _write_json(self, name: str, obj: object) -> None:
        (self.fixtures / name).write_text(json.dumps(obj), encoding="utf-8")

    def _touch(self, name: str, content: str = "") -> None:
        (self.fixtures / name).write_text(content, encoding="utf-8")

    def _pull_fixture(self, name: str = f"pull_{PR}.json") -> dict[str, object]:
        obj = json.loads((self.fixtures / name).read_text(encoding="utf-8"))
        assert isinstance(obj, dict)
        return obj

    def _run(
        self, *args: str, **env_overrides: str | None
    ) -> subprocess.CompletedProcess[str]:
        env = dict(self.env)
        for key, value in env_overrides.items():
            if value is None:
                env.pop(key, None)
            else:
                env[key] = value
        return subprocess.run(
            [sys.executable, str(SCRIPT), *args],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    def _run_enqueue(
        self, **env_overrides: str | None
    ) -> subprocess.CompletedProcess[str]:
        env = {"GH_TOKEN_ENQUEUE": "test-enqueue-token"}
        env.update(env_overrides)
        return self._run("--pr", str(PR), "--enqueue", **env)

    def _report(self, result: subprocess.CompletedProcess[str]) -> dict[str, object]:
        return json.loads(result.stdout)

    def _reasons(self, result: subprocess.CompletedProcess[str]) -> str:
        report = self._report(result)
        reasons = report.get("reasons")
        assert isinstance(reasons, list)
        return " ; ".join(str(reason) for reason in reasons)

    def _assert_no_enqueue(
        self, result: subprocess.CompletedProcess[str], needle: str
    ) -> None:
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertFalse((self.fixtures / "enqueued.jsonl").exists())
        self.assertIn(needle, self._reasons(result))

    def _compare_fixture_name(self) -> str:
        return f"compare_{slug(f'{DEFAULT_BRANCH}...{HEAD_SHA}')}.json"

    def _write_eligible_fixtures(self) -> None:
        self._write_json("repo.json", {"default_branch": DEFAULT_BRANCH})
        self._write_json(
            f"pull_{PR}.json",
            {
                "user": {"login": CODER, "type": "Bot"},
                "state": "open",
                "draft": False,
                "node_id": "PR_kwFakeNodeId",
                "head": {"sha": HEAD_SHA, "repo": {"full_name": REPO}},
                "base": {"ref": DEFAULT_BRANCH, "repo": {"full_name": REPO}},
            },
        )
        self._write_json(
            self._compare_fixture_name(),
            {
                "merge_base_commit": {"sha": "mergebase123"},
                "files": [{"filename": "scripts/foo.py", "status": "modified"}],
            },
        )
        self._write_json(
            "classification.json",
            classification(implementation=["scripts/foo.py"]),
        )
        self._write_json(
            f"reviews_{PR}.json",
            [
                {
                    "user": {"login": REVIEW_BOT},
                    "state": "APPROVED",
                    "commit_id": HEAD_SHA,
                    "submitted_at": AFTER_HEAD,
                }
            ],
        )
        self._write_json(f"issue_labels_{PR}.json", [{"name": LABEL}])
        self._write_json(
            f"timeline_{PR}.json",
            [
                {
                    "event": "labeled",
                    "label": {"name": LABEL},
                    "created_at": AFTER_HEAD,
                    "actor": {"login": REVIEW_BOT},
                }
            ],
        )
        self._write_json(
            f"commit_{HEAD_SHA}.json",
            {"commit": {"committer": {"date": HEAD_DATE}}},
        )
        self._write_json(
            f"check_runs_{HEAD_SHA}.json",
            {
                "check_runs": [
                    {
                        "name": REQUIRED_CHECK,
                        "status": "completed",
                        "conclusion": "success",
                        "app": {"slug": "github-actions"},
                        "started_at": AFTER_HEAD,
                        "completed_at": "2026-12-12T00:00:00Z",
                    }
                ]
            },
        )

    def _rewrite_pull(self, **updates: object) -> None:
        pr = self._pull_fixture()
        pr.update(updates)
        self._write_json(f"pull_{PR}.json", pr)


class PositiveTests(EnqueueTestCase):
    def test_eligible_pr_enqueues(self) -> None:
        result = self._run_enqueue()
        report = self._report(result)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(report["eligible"])
        self.assertTrue(report["enqueued"])
        self.assertFalse(report["already_in_queue"])
        self.assertEqual(report["head_sha"], HEAD_SHA)
        self.assertEqual(report["reasons"], [])
        enqueued = (
            (self.fixtures / "enqueued.jsonl").read_text(encoding="utf-8").strip()
        )
        self.assertEqual(json.loads(enqueued)["expectedHeadOid"], HEAD_SHA)

    def test_eligible_check_only_mode_mutates_nothing(self) -> None:
        result = self._run("--pr", str(PR))
        report = self._report(result)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(report["eligible"])
        self.assertFalse(report["enqueued"])
        self.assertFalse(report["already_in_queue"])
        self.assertFalse((self.fixtures / "enqueued.jsonl").exists())
        self.assertNotIn("enqueuePullRequest", self.log.read_text(encoding="utf-8"))

    def test_already_in_queue_is_idempotent(self) -> None:
        self._write_json(f"merge_queue_{PR}.json", "true")
        result = self._run_enqueue()
        report = self._report(result)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(report["already_in_queue"])
        self.assertFalse(report["enqueued"])
        self.assertFalse((self.fixtures / "enqueued.jsonl").exists())


class PullRequestTests(EnqueueTestCase):
    def test_human_author_is_ineligible(self) -> None:
        self._rewrite_pull(user={"login": "octocat", "type": "User"})
        self._assert_no_enqueue(self._run_enqueue(), "author")

    def test_non_bot_coder_login_is_ineligible(self) -> None:
        self._rewrite_pull(user={"login": CODER, "type": "User"})
        self._assert_no_enqueue(self._run_enqueue(), "Bot")

    def test_fork_head_repo_is_ineligible(self) -> None:
        self._rewrite_pull(
            head={"sha": HEAD_SHA, "repo": {"full_name": "forkowner/repo"}}
        )
        self._assert_no_enqueue(self._run_enqueue(), "same-repo")

    def test_draft_pr_is_ineligible(self) -> None:
        self._rewrite_pull(draft=True)
        self._assert_no_enqueue(self._run_enqueue(), "draft")

    def test_base_not_default_branch_is_ineligible(self) -> None:
        self._rewrite_pull(base={"ref": "release", "repo": {"full_name": REPO}})
        self._assert_no_enqueue(self._run_enqueue(), "base ref")

    def test_closed_pr_is_ineligible(self) -> None:
        self._rewrite_pull(state="closed")
        self._assert_no_enqueue(self._run_enqueue(), "state")


class ClassificationTests(EnqueueTestCase):
    def test_specification_class_path_is_ineligible(self) -> None:
        self._write_json(
            "classification.json",
            classification(
                specification=["spec/foo.md"],
                implementation=["scripts/foo.py"],
                mixed=True,
            ),
        )
        self._assert_no_enqueue(self._run_enqueue(), "Specification")

    def test_vision_md_is_specification_class_ineligible(self) -> None:
        self._write_json(
            "classification.json",
            classification(
                specification=["Vision.md"],
                implementation=["scripts/foo.py"],
                mixed=True,
            ),
        )
        self._assert_no_enqueue(self._run_enqueue(), "Vision.md")

    def test_process_class_path_is_ineligible(self) -> None:
        self._write_json(
            "classification.json",
            classification(
                process=[".github/workflows/ci-workflow.yaml"],
                implementation=["scripts/foo.py"],
            ),
        )
        self._assert_no_enqueue(self._run_enqueue(), "Process")

    def test_mixed_diff_is_ineligible(self) -> None:
        self._write_json(
            "classification.json",
            classification(
                specification=["Vision.md"],
                process=["ci/run.py"],
                implementation=["scripts/foo.py"],
                mixed=True,
            ),
        )
        self._assert_no_enqueue(self._run_enqueue(), "Specification")

    def test_empty_diff_is_ineligible(self) -> None:
        self._write_json(
            self._compare_fixture_name(),
            {"merge_base_commit": {"sha": "mergebase123"}, "files": []},
        )
        self._assert_no_enqueue(self._run_enqueue(), "empty")

    def test_exactly_300_files_is_ineligible(self) -> None:
        files = [
            {"filename": f"scripts/f{i}.py", "status": "modified"} for i in range(300)
        ]
        self._write_json(
            self._compare_fixture_name(),
            {"merge_base_commit": {"sha": "mergebase123"}, "files": files},
        )
        self._assert_no_enqueue(self._run_enqueue(), "diff cannot be classified safely")

    def test_compare_api_failure_is_ineligible(self) -> None:
        self._touch("compare_fail", "compare exploded")
        self._assert_no_enqueue(self._run_enqueue(), "diff cannot be classified safely")

    def _run_with_go(self, *args: str) -> subprocess.CompletedProcess[str]:
        # Extend the hermetic PATH with the real Go toolchain directory;
        # the fake gh CLI must stay the same binary. go is a required
        # host binary for these tests: require_host_binary fails loudly
        # when it is missing (never skips).
        go = host_tool.require_host_binary(
            "go",
            candidates=("/usr/local/go/bin/go", "/usr/lib/go/bin/go", "/snap/bin/go"),
        )
        return self._run(
            *args,
            PATH=f"{self.bin_dir}:{os.path.dirname(go)}",
            ENQUEUE_SPLITGATE_CMD=None,
        )

    def test_real_go_classifier_process_path_ineligible(self) -> None:
        (self.fixtures / "classification.json").unlink()
        self._write_json(
            self._compare_fixture_name(),
            {
                "merge_base_commit": {"sha": "mergebase123"},
                "files": [{"filename": ".github/workflows/x.yml", "status": "added"}],
            },
        )
        result = self._run_with_go("--pr", str(PR))
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("Process", self._reasons(result))

    def test_real_go_classifier_implementation_path_eligible(self) -> None:
        (self.fixtures / "classification.json").unlink()
        self._write_json(
            self._compare_fixture_name(),
            {
                "merge_base_commit": {"sha": "mergebase123"},
                "files": [{"filename": "scripts/foo.py", "status": "modified"}],
            },
        )
        result = self._run_with_go("--pr", str(PR))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


class LabelTests(EnqueueTestCase):
    def test_missing_ready_for_merge_label_is_ineligible(self) -> None:
        self._write_json(f"issue_labels_{PR}.json", [])
        self._assert_no_enqueue(self._run_enqueue(), LABEL)

    def test_stale_label_before_head_push_is_ineligible(self) -> None:
        self._write_json(
            f"timeline_{PR}.json",
            [
                {
                    "event": "labeled",
                    "label": {"name": LABEL},
                    "created_at": BEFORE_HEAD,
                    "actor": {"login": REVIEW_BOT},
                }
            ],
        )
        self._assert_no_enqueue(self._run_enqueue(), "stale")

    def test_no_labeled_event_is_ineligible(self) -> None:
        self._write_json(f"timeline_{PR}.json", [])
        self._assert_no_enqueue(self._run_enqueue(), "labeled")

    def test_timeline_api_failure_is_ineligible(self) -> None:
        self._touch("timeline_fail", "timeline exploded")
        self._assert_no_enqueue(self._run_enqueue(), "timeline")


class CheckRunTests(EnqueueTestCase):
    def _set_check_runs(self, check_runs: list[object]) -> None:
        self._write_json(f"check_runs_{HEAD_SHA}.json", {"check_runs": check_runs})

    def test_missing_required_check_is_ineligible(self) -> None:
        self._set_check_runs([])
        self._assert_no_enqueue(self._run_enqueue(), REQUIRED_CHECK)

    def test_required_check_failure_conclusion_is_ineligible(self) -> None:
        self._set_check_runs(
            [
                {
                    "name": REQUIRED_CHECK,
                    "status": "completed",
                    "conclusion": "failure",
                    "app": {"slug": "github-actions"},
                    "started_at": AFTER_HEAD,
                    "completed_at": "2026-12-12T00:00:00Z",
                }
            ]
        )
        self._assert_no_enqueue(self._run_enqueue(), "failure")

    def test_required_check_from_wrong_app_is_ineligible(self) -> None:
        self._set_check_runs(
            [
                {
                    "name": REQUIRED_CHECK,
                    "status": "completed",
                    "conclusion": "success",
                    "app": {"slug": "some-other-app"},
                    "started_at": AFTER_HEAD,
                    "completed_at": "2026-12-12T00:00:00Z",
                }
            ]
        )
        self._assert_no_enqueue(self._run_enqueue(), "github-actions")

    def test_required_check_wrong_name_only_is_ineligible(self) -> None:
        self._set_check_runs(
            [
                {
                    "name": "CI Workflow",
                    "status": "completed",
                    "conclusion": "success",
                    "app": {"slug": "github-actions"},
                    "started_at": AFTER_HEAD,
                    "completed_at": "2026-12-12T00:00:00Z",
                }
            ]
        )
        self._assert_no_enqueue(self._run_enqueue(), REQUIRED_CHECK)

    def test_check_runs_api_failure_is_ineligible(self) -> None:
        self._touch("check_runs_fail", "check runs exploded")
        self._assert_no_enqueue(self._run_enqueue(), "check runs")


class ReviewTests(EnqueueTestCase):
    def _set_reviews(self, reviews: list[object]) -> None:
        self._write_json(f"reviews_{PR}.json", reviews)

    def test_approval_on_older_sha_is_stale(self) -> None:
        self._set_reviews(
            [
                {
                    "user": {"login": REVIEW_BOT},
                    "state": "APPROVED",
                    "commit_id": OLD_SHA,
                    "submitted_at": AFTER_HEAD,
                }
            ]
        )
        self._assert_no_enqueue(self._run_enqueue(), "APPROVED")

    def test_no_review_at_all_is_ineligible(self) -> None:
        self._set_reviews([])
        self._assert_no_enqueue(self._run_enqueue(), "APPROVED")

    def test_changes_requested_by_another_reviewer_blocks(self) -> None:
        self._set_reviews(
            [
                {
                    "user": {"login": REVIEW_BOT},
                    "state": "APPROVED",
                    "commit_id": HEAD_SHA,
                    "submitted_at": AFTER_HEAD,
                },
                {
                    "user": {"login": "human-reviewer"},
                    "state": "CHANGES_REQUESTED",
                    "commit_id": HEAD_SHA,
                    "submitted_at": "2026-12-11T01:00:00Z",
                },
            ]
        )
        result = self._run_enqueue()
        self._assert_no_enqueue(result, "CHANGES_REQUESTED")
        self.assertIn("human-reviewer", self._reasons(result))

    def test_changes_requested_by_review_bot_blocks(self) -> None:
        self._set_reviews(
            [
                {
                    "user": {"login": REVIEW_BOT},
                    "state": "APPROVED",
                    "commit_id": HEAD_SHA,
                    "submitted_at": AFTER_HEAD,
                },
                {
                    "user": {"login": REVIEW_BOT},
                    "state": "CHANGES_REQUESTED",
                    "commit_id": HEAD_SHA,
                    "submitted_at": "2026-12-11T01:00:00Z",
                },
            ]
        )
        result = self._run_enqueue()
        self._assert_no_enqueue(result, "CHANGES_REQUESTED")
        self.assertIn(REVIEW_BOT, self._reasons(result))


class EnqueueMutationTests(EnqueueTestCase):
    def test_missing_enqueue_token_is_ineligible(self) -> None:
        result = self._run_enqueue(GH_TOKEN_ENQUEUE=None)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertFalse((self.fixtures / "enqueued.jsonl").exists())
        self.assertIn("GH_TOKEN_ENQUEUE", self._reasons(result))

    def test_enqueue_graphql_error_is_reported_without_secrets(self) -> None:
        self._touch("enqueue_fail", "merge queue unavailable")
        result = self._run_enqueue()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("merge queue unavailable", self._reasons(result))
        self.assertFalse((self.fixtures / "enqueued.jsonl").exists())
        self.assertNotIn("test-enqueue-token", result.stdout)
        self.assertNotIn("test-read-token", result.stdout)


class ApiFailureTests(EnqueueTestCase):
    def test_commit_api_failure_is_ineligible(self) -> None:
        self._touch("commit_fail", "commit exploded")
        self._assert_no_enqueue(self._run_enqueue(), "commit")

    def test_reviews_api_failure_is_ineligible(self) -> None:
        self._touch("reviews_fail", "reviews exploded")
        self._assert_no_enqueue(self._run_enqueue(), "reviews")


if __name__ == "__main__":
    unittest.main()
