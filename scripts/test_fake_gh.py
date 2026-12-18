"""Unit tests for scripts/fake_gh.py (issue #1022).

Exercises the shared hermetic fake ``gh`` CLI directly, independent of
any consuming test suite, so the canonical implementation's command
handling, filtering logic, and error injection are verified in
isolation. ``scripts/test_conflict_router.py`` and
``scripts/test_conflict_dispatch_workflow.py`` exercise the same
binary indirectly through the production scripts and workflow steps
they cover.
"""

from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from pathlib import Path

if __package__:
    from scripts import fake_gh, host_tool
else:
    import fake_gh
    import host_tool

COVERS = ("scripts/fake_gh.py",)

HOST_TOOLS = ("bash", "cat", "python3", "jq")


class FakeGhTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        tmp = Path(self._tmp.name)

        self.fixtures = tmp / "fixtures"
        self.fixtures.mkdir()
        bin_dir = tmp / "bin"
        bin_dir.mkdir()
        for tool in HOST_TOOLS:
            (bin_dir / tool).symlink_to(host_tool.require_host_binary(tool))
        self.gh = fake_gh.write(bin_dir)

        self.log = tmp / "gh.log"
        self.log.write_text("", encoding="utf-8")

        self.env = {
            "PATH": str(bin_dir),
            "HOME": str(tmp),
            "FAKE_GH_DIR": str(self.fixtures),
            "FAKE_GH_LOG": str(self.log),
        }

    def _write_json(self, name: str, obj: object) -> None:
        (self.fixtures / name).write_text(json.dumps(obj), encoding="utf-8")

    def _run(self, *args: str, **extra: str | None) -> subprocess.CompletedProcess[str]:
        env = {
            key: value
            for key, value in {**self.env, **extra}.items()
            if value is not None
        }
        return subprocess.run(
            [str(self.gh), *args],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    def _log(self) -> str:
        return self.log.read_text(encoding="utf-8")


class WriteTests(FakeGhTestCase):
    def test_write_creates_executable_file(self) -> None:
        self.assertTrue(self.gh.is_file())
        self.assertEqual(self.gh.name, "gh")
        self.assertTrue(self.gh.stat().st_mode & 0o111)

    def test_write_honors_custom_name(self) -> None:
        other = fake_gh.write(self.gh.parent, name="gh-other")
        self.assertEqual(other.name, "gh-other")
        self.assertTrue(other.is_file())


class GlobalFailureTests(FakeGhTestCase):
    def test_fake_gh_fail_forces_every_command_to_fail(self) -> None:
        result = self._run("pr", "view", "1", FAKE_GH_FAIL="1")
        self.assertNotEqual(result.returncode, 0)

    def test_unsupported_command_fails(self) -> None:
        result = self._run("nonsense")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("unsupported command", result.stderr)

    def test_invocation_is_logged(self) -> None:
        self._write_json("view_1.json", {"state": "OPEN"})
        self._run("pr", "view", "1")
        self.assertEqual(self._log(), "pr view 1\n")


class ApiGetTests(FakeGhTestCase):
    def test_pulls_listing(self) -> None:
        self._write_json("pulls.json", [{"number": 1}])
        result = self._run("api", "repos/o/r/pulls?state=open")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), [{"number": 1}])

    def test_commits_listing(self) -> None:
        self._write_json("commits_7.json", [{"sha": "a" * 40}])
        result = self._run("api", "repos/o/r/pulls/7/commits?per_page=100")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), [{"sha": "a" * 40}])

    def test_comments_prefer_pr_specific_fixture(self) -> None:
        self._write_json("comments_7.json", [{"id": 1}])
        self._write_json("comments.json", [{"id": 2}])
        result = self._run("api", "repos/o/r/issues/7/comments?per_page=100")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), [{"id": 1}])

    def test_comments_fall_back_to_generic_fixture(self) -> None:
        self._write_json("comments.json", [{"id": 2}])
        result = self._run("api", "repos/o/r/issues/42/comments?per_page=100")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), [{"id": 2}])

    def test_comments_default_to_empty_array(self) -> None:
        result = self._run("api", "repos/o/r/issues/42/comments?per_page=100")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), [])

    def test_paginate_comments_multipage_concatenates_pages(self) -> None:
        # issue #1191: --paginate with a comments_multipage fixture serves
        # each page's JSON array back to back, with no separator -- the
        # same raw stream shape `gh api --paginate` emits for a real
        # multi-page result without --jq.
        self._write_json(
            "comments_multipage.json",
            [[{"id": 1}], [{"id": 2}, {"id": 3}]],
        )
        result = self._run(
            "api", "--paginate", "repos/o/r/issues/42/comments?per_page=100"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, '[{"id": 1}][{"id": 2}, {"id": 3}]')

    def test_paginate_comments_multipage_prefers_pr_specific_fixture(self) -> None:
        self._write_json("comments_multipage_7.json", [[{"id": 1}]])
        self._write_json("comments_multipage.json", [[{"id": 2}]])
        result = self._run(
            "api", "--paginate", "repos/o/r/issues/7/comments?per_page=100"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, '[{"id": 1}]')

    def test_comments_multipage_fixture_requires_paginate(self) -> None:
        # Without --paginate, a real `gh api` call only ever returns the
        # first page, so the multipage fixture must not be consulted even
        # when present; the single-page fixture (or the empty-array
        # default) still applies.
        self._write_json("comments_multipage.json", [[{"id": 1}], [{"id": 2}]])
        result = self._run("api", "repos/o/r/issues/42/comments?per_page=100")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), [])

    def test_jq_filters_multipage_stream_across_documents(self) -> None:
        # jq applies the filter once per top-level JSON document in the
        # concatenated stream, so a selection filter piped through `wc -l`
        # (as the conflict-dispatch workflow does) naturally aggregates
        # matches from every page.
        self._write_json(
            "comments_multipage.json",
            [
                [
                    {
                        "id": 1,
                        "user": {"type": "Bot"},
                        "body": "<!-- protobot:fix-handoff --> one",
                    }
                ],
                [
                    {
                        "id": 2,
                        "user": {"type": "Bot"},
                        "body": "<!-- protobot:fix-handoff --> two",
                    },
                    {"id": 3, "user": {"type": "User"}, "body": "irrelevant"},
                ],
            ],
        )
        result = self._run(
            "api",
            "--paginate",
            "repos/o/r/issues/42/comments?per_page=100",
            "--jq",
            '.[] | select(.user.type == "Bot") | '
            'select(.body | startswith("<!-- protobot:fix-handoff -->")) | .id',
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "1\n2\n")

    def test_jq_filters_the_response_like_gh_api(self) -> None:
        self._write_json(
            "comments.json",
            [
                {
                    "id": 1,
                    "user": {"type": "Bot"},
                    "body": "<!-- protobot:fix-handoff --> one",
                },
                {"id": 2, "user": {"type": "User"}, "body": "irrelevant"},
            ],
        )
        result = self._run(
            "api",
            "--paginate",
            "repos/o/r/issues/42/comments?per_page=100",
            "--jq",
            '.[] | select(.user.type == "Bot") | '
            'select(.body | startswith("<!-- protobot:fix-handoff -->")) | .id',
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "1\n")

    def test_fail_comments_forces_every_comments_fetch_to_fail(self) -> None:
        self._write_json("comments.json", [])
        result = self._run(
            "api",
            "--paginate",
            "repos/o/r/issues/42/comments?per_page=100",
            FAKE_GH_FAIL_COMMENTS="1",
        )
        self.assertNotEqual(result.returncode, 0)

    def test_unhandled_api_path_fails(self) -> None:
        result = self._run("api", "repos/o/r/unknown")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("unhandled api path", result.stderr)

    def test_issue_prefers_issue_specific_fixture(self) -> None:
        self._write_json("issue_7.json", {"number": 7})
        self._write_json("issue.json", {"number": -1})
        result = self._run("api", "repos/o/r/issues/7")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {"number": 7})

    def test_issue_falls_back_to_generic_fixture(self) -> None:
        self._write_json("issue.json", {"number": 42})
        result = self._run("api", "repos/o/r/issues/42")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {"number": 42})

    def test_issue_does_not_match_the_comments_path(self) -> None:
        self._write_json("issue.json", {"number": 42})
        self._write_json("comments_42.json", [{"id": 1}])
        result = self._run("api", "repos/o/r/issues/42/comments?per_page=100")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), [{"id": 1}])

    def test_issue_rejects_multi_segment_subresource_paths(self) -> None:
        # A generic `issue.json` fallback fixture must not mask unhandled
        # multi-segment sub-resource paths falling through to the bare
        # `repos/*/issues/*` pattern, which also matches `/` (issue #1252).
        self._write_json("issue.json", {"number": 42})
        result = self._run("api", "repos/o/r/issues/42/timeline")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("unhandled api path", result.stderr)

        result_labels = self._run("api", "repos/o/r/issues/42/labels")
        self.assertEqual(result_labels.returncode, 0, result_labels.stderr)

    def test_permission_prefers_actor_specific_fixture(self) -> None:
        self._write_json("permission_alice.json", {"role_name": "admin"})
        self._write_json("permission.json", {"role_name": "none"})
        result = self._run(
            "api",
            "repos/o/r/collaborators/alice/permission",
            "--jq",
            ".role_name",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "admin\n")

    def test_permission_falls_back_to_generic_fixture(self) -> None:
        self._write_json("permission.json", {"role_name": "write"})
        result = self._run(
            "api",
            "repos/o/r/collaborators/mallory/permission",
            "--jq",
            ".role_name",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "write\n")


class IssueLabelsTests(FakeGhTestCase):
    """``repos/*/issues/<n>/labels`` (issue #1232)."""

    def test_prefers_issue_specific_fixture(self) -> None:
        self._write_json("issue_labels_7.json", [{"name": "bug"}])
        self._write_json("issue_labels.json", [{"name": "other"}])
        result = self._run(
            "api", "--paginate", "repos/o/r/issues/7/labels", "--jq", ".[].name"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "bug\n")

    def test_falls_back_to_generic_fixture(self) -> None:
        self._write_json("issue_labels.json", [{"name": "bug"}, {"name": "queued"}])
        result = self._run(
            "api", "--paginate", "repos/o/r/issues/42/labels", "--jq", ".[].name"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "bug\nqueued\n")

    def test_missing_fixture_defaults_to_empty_array(self) -> None:
        result = self._run(
            "api", "--paginate", "repos/o/r/issues/42/labels", "--jq", ".[].name"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "")

    def test_does_not_match_the_bare_issue_path(self) -> None:
        self._write_json("issue.json", {"number": 42})
        self._write_json("issue_labels.json", [{"name": "bug"}])
        result = self._run(
            "api", "--paginate", "repos/o/r/issues/42/labels", "--jq", ".[].name"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "bug\n")

    def test_fail_once_is_consumed(self) -> None:
        (self.fixtures / "issue_labels_fail_once").write_text("", encoding="utf-8")
        first = self._run("api", "repos/o/r/issues/42/labels")
        self.assertNotEqual(first.returncode, 0)
        second = self._run("api", "repos/o/r/issues/42/labels")
        self.assertEqual(second.returncode, 0, second.stderr)

    def test_fail_always_blocks_every_read(self) -> None:
        (self.fixtures / "issue_labels_fail").write_text(
            "labels unavailable", encoding="utf-8"
        )
        result = self._run("api", "repos/o/r/issues/42/labels")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("labels unavailable", result.stderr)


class IssueGetFailureGateTests(FakeGhTestCase):
    """The bare issue lookup (body vs. authoritative labels), issue #1232.

    ``repos/*/issues/<n>`` backs two distinct reads that differ only by
    ``--jq``, so each needs its own independent failure gate.
    """

    def test_body_read_fail_gate_does_not_block_labels_read(self) -> None:
        self._write_json("issue.json", {"body": "hi", "labels": [{"name": "bug"}]})
        (self.fixtures / "issue_body_fail").write_text("", encoding="utf-8")
        body_result = self._run("api", "repos/o/r/issues/42", "--jq", '.body // ""')
        self.assertNotEqual(body_result.returncode, 0)
        labels_result = self._run(
            "api", "repos/o/r/issues/42", "--jq", ".labels[].name"
        )
        self.assertEqual(labels_result.returncode, 0, labels_result.stderr)
        self.assertEqual(labels_result.stdout, "bug\n")

    def test_authoritative_labels_fail_gate_does_not_block_body_read(self) -> None:
        self._write_json("issue.json", {"body": "hi", "labels": [{"name": "bug"}]})
        (self.fixtures / "authoritative_labels_fail").write_text("", encoding="utf-8")
        labels_result = self._run(
            "api", "repos/o/r/issues/42", "--jq", ".labels[].name"
        )
        self.assertNotEqual(labels_result.returncode, 0)
        body_result = self._run("api", "repos/o/r/issues/42", "--jq", '.body // ""')
        self.assertEqual(body_result.returncode, 0, body_result.stderr)
        self.assertEqual(body_result.stdout, "hi\n")


class PullsFailureTests(FakeGhTestCase):
    """``repos/*/pulls`` failure injection (issue #1232)."""

    def test_fail_once_is_consumed(self) -> None:
        self._write_json("pulls.json", [])
        (self.fixtures / "pulls_fail_once").write_text("", encoding="utf-8")
        first = self._run("api", "repos/o/r/pulls?state=open")
        self.assertNotEqual(first.returncode, 0)
        second = self._run("api", "repos/o/r/pulls?state=open")
        self.assertEqual(second.returncode, 0, second.stderr)


class ActionsRunsTests(FakeGhTestCase):
    """``repos/*/actions/runs?status=<status>`` (issue #1232)."""

    def test_missing_fixture_defaults_to_empty_workflow_runs(self) -> None:
        result = self._run(
            "api",
            "--paginate",
            "repos/o/r/actions/runs?status=queued&per_page=100",
            "--jq",
            ".workflow_runs[] | [.id, .head_branch] | @tsv",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "")

    def test_serves_the_status_specific_fixture(self) -> None:
        self._write_json(
            "runs_queued.json",
            {"workflow_runs": [{"id": 1, "head_branch": "agent/1-x"}]},
        )
        self._write_json(
            "runs_in_progress.json",
            {"workflow_runs": [{"id": 2, "head_branch": "agent/2-x"}]},
        )
        queued = self._run(
            "api",
            "repos/o/r/actions/runs?status=queued&per_page=100",
            "--jq",
            ".workflow_runs[] | [.id, .head_branch] | @tsv",
        )
        self.assertEqual(queued.stdout, "1\tagent/1-x\n")
        in_progress = self._run(
            "api",
            "repos/o/r/actions/runs?status=in_progress&per_page=100",
            "--jq",
            ".workflow_runs[] | [.id, .head_branch] | @tsv",
        )
        self.assertEqual(in_progress.stdout, "2\tagent/2-x\n")

    def test_transition_fixture_is_shared_across_both_statuses(self) -> None:
        run = {"workflow_runs": [{"id": 3, "head_branch": "agent/3-x"}]}
        self._write_json("run_transition.json", [run, {"workflow_runs": []}])
        first = self._run(
            "api",
            "repos/o/r/actions/runs?status=queued&per_page=100",
            "--jq",
            ".workflow_runs[] | [.id, .head_branch] | @tsv",
        )
        self.assertEqual(first.stdout, "3\tagent/3-x\n")
        second = self._run(
            "api",
            "repos/o/r/actions/runs?status=in_progress&per_page=100",
            "--jq",
            ".workflow_runs[] | [.id, .head_branch] | @tsv",
        )
        self.assertEqual(second.stdout, "")

    def test_fail_gate_blocks_both_statuses(self) -> None:
        (self.fixtures / "runs_fail").write_text("", encoding="utf-8")
        queued = self._run("api", "repos/o/r/actions/runs?status=queued&per_page=100")
        self.assertNotEqual(queued.returncode, 0)
        in_progress = self._run(
            "api", "repos/o/r/actions/runs?status=in_progress&per_page=100"
        )
        self.assertNotEqual(in_progress.returncode, 0)


class SequenceValueStructuredTests(FakeGhTestCase):
    """``sequence_value`` with object/array elements (issue #1232).

    The pr-view and graphql primitives only ever store string scalars;
    this exercises the structured (dict/list) element path the
    ``repos/*/actions/runs`` transition fixture above relies on.
    """

    def test_structured_element_is_json_serialized(self) -> None:
        self._write_json("run_transition.json", [{"a": 1}, [1, 2]])
        first = self._run(
            "api",
            "repos/o/r/actions/runs?status=queued&per_page=100",
        )
        self.assertEqual(json.loads(first.stdout), {"a": 1})
        second = self._run(
            "api",
            "repos/o/r/actions/runs?status=in_progress&per_page=100",
        )
        self.assertEqual(json.loads(second.stdout), [1, 2])


class ApiPostTests(FakeGhTestCase):
    def test_post_comment_appends_a_comment_record(self) -> None:
        result = self._run(
            "api",
            "-X",
            "POST",
            "repos/o/r/issues/7/comments",
            "-f",
            "body=hello",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        comments = json.loads((self.fixtures / "comments_7.json").read_text())
        self.assertEqual(
            comments,
            [
                {
                    "body": "hello",
                    "user": {"login": "github-actions[bot]", "type": "Bot"},
                }
            ],
        )

    def test_fail_comment_only_fails_dispatch_markers(self) -> None:
        ok = self._run(
            "api",
            "-X",
            "POST",
            "repos/o/r/issues/7/comments",
            "-f",
            "body=a router comment",
            FAKE_GH_FAIL_COMMENT="1",
        )
        self.assertEqual(ok.returncode, 0, ok.stderr)

        failed = self._run(
            "api",
            "-X",
            "POST",
            "repos/o/r/issues/7/comments",
            "-f",
            "body=conflict-dispatch marker",
            FAKE_GH_FAIL_COMMENT="1",
        )
        self.assertNotEqual(failed.returncode, 0)

    def test_post_dispatch_reads_payload_from_stdin(self) -> None:
        result = subprocess.run(
            [
                str(self.gh),
                "api",
                "-X",
                "POST",
                "repos/o/r/actions/workflows/x.yaml/dispatches",
                "--input",
                "-",
            ],
            input='{"ref": "refs/heads/main"}',
            env={**self.env, "GH_TOKEN": "tok"},  # pragma: allowlist secret
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        line = (self.fixtures / "dispatches.jsonl").read_text().strip()
        entry = json.loads(line)
        self.assertEqual(entry["payload"], {"ref": "refs/heads/main"})
        self.assertEqual(entry["gh_token"], "tok")

    def test_fail_dispatch_forces_failure(self) -> None:
        result = self._run(
            "api",
            "-X",
            "POST",
            "repos/o/r/actions/workflows/x.yaml/dispatches",
            "--input",
            "-",
            FAKE_GH_FAIL_DISPATCH="1",
        )
        self.assertNotEqual(result.returncode, 0)

    def test_unhandled_post_path_fails(self) -> None:
        result = self._run("api", "-X", "POST", "repos/o/r/unknown")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("unhandled POST path", result.stderr)


class PrViewTests(FakeGhTestCase):
    def test_serves_pr_specific_fixture(self) -> None:
        self._write_json("view_7.json", {"state": "OPEN"})
        result = self._run("pr", "view", "7")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {"state": "OPEN"})

    def test_falls_back_to_generic_fixture(self) -> None:
        self._write_json("view.json", {"state": "CLOSED"})
        result = self._run("pr", "view", "42")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {"state": "CLOSED"})

    def test_missing_fixture_fails(self) -> None:
        result = self._run("pr", "view", "7")
        self.assertNotEqual(result.returncode, 0)

    def test_fake_gh_fail_view_forces_failure(self) -> None:
        self._write_json("view.json", {"state": "OPEN"})
        result = self._run("pr", "view", "7", FAKE_GH_FAIL_VIEW="1")
        self.assertNotEqual(result.returncode, 0)


class PrEditTests(FakeGhTestCase):
    def test_add_label_appends_once(self) -> None:
        self._run("pr", "edit", "7", "--add-label", "merge-conflict")
        self._run("pr", "edit", "7", "--add-label", "merge-conflict")
        labels = (self.fixtures / "labels_7").read_text().split()
        self.assertEqual(labels, ["merge-conflict"])

    def test_remove_label(self) -> None:
        self._run("pr", "edit", "7", "--add-label", "a,b")
        self._run("pr", "edit", "7", "--remove-label", "a")
        labels = (self.fixtures / "labels_7").read_text().split()
        self.assertEqual(labels, ["b"])

    def test_fail_once_blocks_the_edit_then_clears(self) -> None:
        (self.fixtures / "label_edit_fail_once").write_text("", encoding="utf-8")
        first = self._run("pr", "edit", "7", "--add-label", "merge-conflict")
        self.assertNotEqual(first.returncode, 0)
        self.assertFalse((self.fixtures / "labels_7").exists())
        second = self._run("pr", "edit", "7", "--add-label", "merge-conflict")
        self.assertEqual(second.returncode, 0, second.stderr)
        labels = (self.fixtures / "labels_7").read_text().split()
        self.assertEqual(labels, ["merge-conflict"])

    def test_fail_always_blocks_every_edit(self) -> None:
        (self.fixtures / "label_edit_fail").write_text(
            "edit disabled", encoding="utf-8"
        )
        result = self._run("pr", "edit", "7", "--add-label", "merge-conflict")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("edit disabled", result.stderr)


class CommentPostFailureTests(FakeGhTestCase):
    def test_fail_primitive_fails_regardless_of_body(self) -> None:
        """The generic comment_post gate is independent of the body marker."""
        (self.fixtures / "comment_post_fail").write_text("", encoding="utf-8")
        result = self._run(
            "api",
            "-X",
            "POST",
            "repos/o/r/issues/7/comments",
            "-f",
            "body=a router comment",
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.fixtures / "comments_7.json").exists())

    def test_fail_once_is_consumed(self) -> None:
        (self.fixtures / "comment_post_fail_once").write_text("", encoding="utf-8")
        first = self._run(
            "api",
            "-X",
            "POST",
            "repos/o/r/issues/7/comments",
            "-f",
            "body=hello",
        )
        self.assertNotEqual(first.returncode, 0)
        second = self._run(
            "api",
            "-X",
            "POST",
            "repos/o/r/issues/7/comments",
            "-f",
            "body=hello",
        )
        self.assertEqual(second.returncode, 0, second.stderr)


class PrViewJsonTests(FakeGhTestCase):
    def test_mergeable_and_base_ref_name_default(self) -> None:
        result = self._run(
            "pr",
            "view",
            "123",
            "--json",
            "mergeable,baseRefName",
            "--jq",
            r'"\(.mergeable) \(.baseRefName)"',
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "CONFLICTING main")

    def test_mergeable_scalar_fixture_is_static(self) -> None:
        self._write_json("mergeable_123.json", "MERGEABLE")
        first = self._run("pr", "view", "123", "--json", "mergeable")
        second = self._run("pr", "view", "123", "--json", "mergeable")
        self.assertEqual(json.loads(first.stdout), {"mergeable": "MERGEABLE"})
        self.assertEqual(json.loads(second.stdout), {"mergeable": "MERGEABLE"})

    def test_mergeable_sequence_fixture_advances_and_then_repeats(self) -> None:
        self._write_json("mergeable_123.json", ["CONFLICTING", "MERGEABLE"])
        values = [
            json.loads(self._run("pr", "view", "123", "--json", "mergeable").stdout)[
                "mergeable"
            ]
            for _ in range(3)
        ]
        self.assertEqual(values, ["CONFLICTING", "MERGEABLE", "MERGEABLE"])

    def test_mergeable_view_fail_once_is_consumed(self) -> None:
        (self.fixtures / "mergeable_view_fail_once").write_text("", encoding="utf-8")
        first = self._run("pr", "view", "123", "--json", "mergeable")
        self.assertNotEqual(first.returncode, 0)
        second = self._run("pr", "view", "123", "--json", "mergeable")
        self.assertEqual(second.returncode, 0, second.stderr)

    def test_labels_json_reads_the_labels_fixture(self) -> None:
        self._run("pr", "edit", "123", "--add-label", "needs-human")
        result = self._run(
            "pr",
            "view",
            "123",
            "--json",
            "labels",
            "--jq",
            '[.labels[].name] | join(",")',
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "needs-human")

    def test_labels_view_fail_blocks_the_read(self) -> None:
        (self.fixtures / "labels_view_fail").write_text(
            "labels unavailable", encoding="utf-8"
        )
        result = self._run("pr", "view", "123", "--json", "labels")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("labels unavailable", result.stderr)

    def test_other_json_field_lists_fall_back_to_the_whole_fixture(self) -> None:
        """A field list outside the structured ones serves view_<n>.json raw.

        ``scripts/test_conflict_router.py`` and others pass arbitrary
        ``--json`` field lists and expect the whole fixture back,
        unfiltered, as they did before issue #1225 added structured
        ``mergeable``/``labels`` support.
        """
        self._write_json("view_123.json", {"state": "OPEN", "mergeable": "X"})
        result = self._run("pr", "view", "123", "--json", "state,mergeable")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {"state": "OPEN", "mergeable": "X"})

    def test_other_json_field_lists_still_fail_without_a_fixture(self) -> None:
        result = self._run("pr", "view", "123", "--json", "state")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("no view fixture", result.stderr)


class GraphqlTests(FakeGhTestCase):
    def _graphql(
        self, *extra_args: str, **env: str
    ) -> subprocess.CompletedProcess[str]:
        return self._run(
            "api",
            "graphql",
            "-F",
            "owner=o",
            "-F",
            "repo=r",
            "-F",
            "pr=123",
            "-f",
            "query=unused",
            *extra_args,
            **env,
        )

    def test_default_response_is_open_and_not_queued(self) -> None:
        result = self._graphql(
            "--jq",
            '"\\(.data.repository.pullRequest.state) '
            '\\(.data.repository.pullRequest.isInMergeQueue)"',
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "OPEN false")

    def test_sequence_fixture_advances_across_calls(self) -> None:
        # Native JSON booleans (not string literals): isInMergeQueue is a
        # Boolean! scalar in GitHub's GraphQL schema, and a string-seeded
        # fixture here would mask a str(bool) -> "True"/"False" regression
        # instead of exercising it.
        self._write_json("merge_queue_123.json", [False, True])
        jq_expr = "[.data.repository.pullRequest.isInMergeQueue]"
        first = json.loads(self._graphql("--jq", jq_expr).stdout)
        second = json.loads(self._graphql("--jq", jq_expr).stdout)
        self.assertEqual(first, [False])
        self.assertEqual(second, [True])

    def test_merge_queue_boolean_schema_fidelity(self) -> None:
        """isInMergeQueue is a JSON boolean scalar, not a quoted string."""
        default_resp = json.loads(self._graphql().stdout)
        default_in_queue = default_resp["data"]["repository"]["pullRequest"][
            "isInMergeQueue"
        ]
        self.assertIsInstance(default_in_queue, bool)
        self.assertFalse(default_in_queue)

        self._write_json("merge_queue_123.json", [False, True])
        first = json.loads(self._graphql().stdout)
        second = json.loads(self._graphql().stdout)
        first_in_queue = first["data"]["repository"]["pullRequest"]["isInMergeQueue"]
        second_in_queue = second["data"]["repository"]["pullRequest"]["isInMergeQueue"]
        self.assertIsInstance(first_in_queue, bool)
        self.assertFalse(first_in_queue)
        self.assertIsInstance(second_in_queue, bool)
        self.assertTrue(second_in_queue)

        # --jq interpolation produces the lowercase string shell consumers
        # compare against (e.g. `.fullsend/scripts/pre-fix-branch-sync.sh`'s
        # `[ "${queue_in_merge_queue}" = "true" ]`), not Python's "True".
        jq_result = self._graphql(
            "--jq", '"\\(.data.repository.pullRequest.isInMergeQueue)"'
        )
        self.assertEqual(jq_result.stdout.strip(), "true")

    def test_raw_fixture_bypasses_json_and_jq(self) -> None:
        (self.fixtures / "graphql_raw_123").write_text("OPEN", encoding="utf-8")
        result = self._graphql("--jq", ".data")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "OPEN")

    def test_fail_once_is_consumed(self) -> None:
        (self.fixtures / "graphql_fail_once").write_text("", encoding="utf-8")
        first = self._graphql()
        self.assertNotEqual(first.returncode, 0)
        second = self._graphql()
        self.assertEqual(second.returncode, 0, second.stderr)

    def test_fail_persists_while_fixture_present(self) -> None:
        (self.fixtures / "graphql_fail").write_text(
            "graphql disabled", encoding="utf-8"
        )
        result = self._graphql()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("graphql disabled", result.stderr)


class LabelCreateTests(FakeGhTestCase):
    def test_succeeds_by_default(self) -> None:
        result = self._run("label", "create", "merge-conflict")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_fail_once_is_consumed(self) -> None:
        (self.fixtures / "label_create_fail_once").write_text("", encoding="utf-8")
        first = self._run("label", "create", "merge-conflict")
        self.assertNotEqual(first.returncode, 0)
        second = self._run("label", "create", "merge-conflict")
        self.assertEqual(second.returncode, 0, second.stderr)

    def test_fail_reports_fixture_stderr(self) -> None:
        (self.fixtures / "label_create_fail").write_text(
            "already exists", encoding="utf-8"
        )
        result = self._run("label", "create", "merge-conflict")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("already exists", result.stderr)


class RunListTests(FakeGhTestCase):
    def _run_list(self, **kwargs: str) -> subprocess.CompletedProcess[str]:
        args = ["run", "list", "--repo", "o/r"]
        for flag in ("workflow", "branch", "status"):
            if flag in kwargs:
                args.extend([f"--{flag}", kwargs[flag]])
        return self._run(*args)

    def test_no_fixture_returns_empty_array(self) -> None:
        result = self._run_list(workflow="fullsend.yaml", status="queued")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), [])

    def test_branch_filter_matches_head_branch(self) -> None:
        self._write_json(
            "runs_fullsend.yaml_in_progress.json",
            [
                {"status": "in_progress", "head_branch": "agent/7-fix"},
                {"status": "in_progress", "head_branch": "agent/9-fix"},
            ],
        )
        result = self._run_list(
            workflow="fullsend.yaml", status="in_progress", branch="agent/7-fix"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            json.loads(result.stdout),
            [{"status": "in_progress", "head_branch": "agent/7-fix"}],
        )

    def test_branch_filter_retains_entries_missing_head_branch(self) -> None:
        self._write_json(
            "runs_fullsend.yaml_in_progress.json",
            [{"status": "in_progress"}],
        )
        result = self._run_list(
            workflow="fullsend.yaml", status="in_progress", branch="agent/other"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), [{"status": "in_progress"}])

    def test_branch_filter_excludes_non_matching_entries(self) -> None:
        self._write_json(
            "runs_fullsend.yaml_in_progress.json",
            [{"status": "in_progress", "head_branch": "agent/9-fix"}],
        )
        result = self._run_list(
            workflow="fullsend.yaml", status="in_progress", branch="agent/other"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), [])

    def test_branch_filter_on_workflow_dispatch_only_workflow_is_empty(self) -> None:
        self._write_json(
            "runs_conflict-dispatch.yaml_in_progress.json",
            [{"status": "in_progress", "displayTitle": "conflict-dispatch #7"}],
        )
        result = self._run_list(
            workflow="conflict-dispatch.yaml", status="in_progress", branch="main"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), [])

    def test_fake_gh_fail_runlist_forces_failure(self) -> None:
        result = self._run("run", "list", "--repo", "o/r", FAKE_GH_FAIL_RUNLIST="1")
        self.assertNotEqual(result.returncode, 0)

    def test_unsupported_run_subcommand_fails(self) -> None:
        result = self._run("run", "cancel")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("unsupported run subcommand", result.stderr)


class WorkflowRunTests(FakeGhTestCase):
    def test_succeeds_by_default(self) -> None:
        result = self._run("workflow", "run", "fullsend.yaml", "--ref", "main")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_fake_gh_fail_workflow_run_forces_failure(self) -> None:
        result = self._run(
            "workflow", "run", "fullsend.yaml", FAKE_GH_FAIL_WORKFLOW_RUN="1"
        )
        self.assertNotEqual(result.returncode, 0)

    def test_unsupported_workflow_subcommand_fails(self) -> None:
        result = self._run("workflow", "list")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("unsupported workflow subcommand", result.stderr)


if __name__ == "__main__":
    unittest.main()
