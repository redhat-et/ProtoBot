#!/usr/bin/env python3
"""Unit tests for ``ci/run.py``.

The tests mock ``subprocess.run`` and the Git helpers, so they need no
real Git repository and no Go toolchain. Run from the repository root
with ``python3 ci/test_run.py``.
"""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

CI_DIR = Path(__file__).resolve().parent
REPO_ROOT = CI_DIR.parent
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(CI_DIR))

import run as task_runner


def _result(
    returncode: int = 0, stdout: str = "", stderr: str = ""
) -> task_runner.subprocess.CompletedProcess[str]:
    """Return a fake completed process."""
    return task_runner.subprocess.CompletedProcess(
        args=[], returncode=returncode, stdout=stdout, stderr=stderr
    )


def _document(profile: str, mixed: bool = False) -> str:
    """Return a split-gate JSON document."""
    return json.dumps(
        {
            "mixed": mixed,
            "profile": profile,
            "paths": {
                "specification": [],
                "process": ["ci/run.py"],
                "implementation": ["src/main.go"],
            },
        }
    )


def _mixed_document() -> str:
    """Return a mixed split-gate JSON document."""
    return json.dumps(
        {
            "mixed": True,
            "profile": "",
            "paths": {
                "specification": ["Vision.md"],
                "process": [],
                "implementation": ["src/main.go"],
            },
        }
    )


def _same_commit(_root, _ref):
    """Pretend every revision resolves to the same commit."""
    return "same-commit"


class MainTests(unittest.TestCase):
    def test_missing_task_name_exits_2(self) -> None:
        stderr = io.StringIO()
        self.assertEqual(2, task_runner.main([], environ={}, stderr=stderr))
        self.assertIn("task name is required", stderr.getvalue())

    def test_unknown_task_exits_2(self) -> None:
        stderr = io.StringIO()
        code = task_runner.main(["nope"], environ={}, stderr=stderr)
        self.assertEqual(2, code)
        self.assertIn("unknown task 'nope'", stderr.getvalue())

    def test_extra_arguments_exit_2(self) -> None:
        stderr = io.StringIO()
        code = task_runner.main(["lint", "extra"], environ={}, stderr=stderr)
        self.assertEqual(2, code)
        self.assertIn("unexpected arguments", stderr.getvalue())


class ComparisonBaseTests(unittest.TestCase):
    def test_explicit_split_gate_base_wins(self) -> None:
        with patch.object(task_runner.git_base, "git_commit_sha", return_value=None):
            base, is_head, pull_request = task_runner.comparison_base(
                {
                    task_runner.SPLIT_GATE_BASE_ENV: "upstream/main",
                    task_runner.GITHUB_BASE_ENV: "other",
                }
            )
        self.assertEqual("upstream/main", base)
        self.assertFalse(is_head)
        self.assertFalse(pull_request)

    def test_pull_request_merge_commit_replaces_base_with_first_parent(self) -> None:
        with (
            patch.object(
                task_runner, "_pull_request_first_parent", return_value="first-parent"
            ),
            patch.object(task_runner.git_base, "git_commit_sha", return_value=None),
            patch.object(task_runner.git_base, "is_ancestor", return_value=True),
        ):
            base, is_head, pull_request = task_runner.comparison_base(
                {
                    "GITHUB_EVENT_NAME": "pull_request",
                    task_runner.GITHUB_BASE_ENV: "fork-point",
                }
            )
        self.assertEqual("first-parent", base)
        self.assertFalse(is_head)
        self.assertTrue(pull_request)

    def test_explicit_split_gate_base_wins_over_pull_request_isolation(self) -> None:
        with (
            patch.object(
                task_runner, "_pull_request_first_parent", return_value="first-parent"
            ) as first_parent,
            patch.object(task_runner.git_base, "git_commit_sha", return_value=None),
        ):
            base, is_head, pull_request = task_runner.comparison_base(
                {
                    "GITHUB_EVENT_NAME": "pull_request",
                    task_runner.SPLIT_GATE_BASE_ENV: "explicit-base",
                    task_runner.GITHUB_BASE_ENV: "workflow-base",
                }
            )
        self.assertEqual("explicit-base", base)
        self.assertFalse(is_head)
        self.assertFalse(pull_request)
        first_parent.assert_called_once()

    def test_pull_request_merge_commit_fails_closed_when_base_not_ancestor(
        self,
    ) -> None:
        with (
            patch.object(
                task_runner, "_pull_request_first_parent", return_value="first-parent"
            ),
            patch.object(task_runner.git_base, "git_commit_sha", return_value=None),
            patch.object(task_runner.git_base, "is_ancestor", return_value=False),
            self.assertRaises(task_runner.TaskError) as raised,
        ):
            task_runner.comparison_base(
                {
                    "GITHUB_EVENT_NAME": "pull_request",
                    task_runner.GITHUB_BASE_ENV: "fork-point",
                }
            )
        self.assertIn("not an ancestor", str(raised.exception))

    def test_pull_request_non_merge_head_keeps_the_base(self) -> None:
        with (
            patch.object(task_runner, "_pull_request_first_parent", return_value=None),
            patch.object(task_runner.git_base, "git_commit_sha", return_value=None),
        ):
            base, is_head, pull_request = task_runner.comparison_base(
                {
                    "GITHUB_EVENT_NAME": "pull_request",
                    task_runner.GITHUB_BASE_ENV: "fork-point",
                }
            )
        self.assertEqual("fork-point", base)
        self.assertFalse(is_head)
        self.assertFalse(pull_request)

    def test_github_base_sha_equal_to_first_parent_is_allowed(self) -> None:
        with (
            patch.object(
                task_runner, "_pull_request_first_parent", return_value="first-parent"
            ),
            patch.object(task_runner.git_base, "git_commit_sha", return_value=None),
            patch.object(task_runner.git_base, "is_ancestor", return_value=True),
        ):
            base, is_head, pull_request = task_runner.comparison_base(
                {
                    "GITHUB_EVENT_NAME": "pull_request",
                    task_runner.GITHUB_BASE_ENV: "first-parent",
                }
            )
        self.assertEqual("first-parent", base)
        self.assertFalse(is_head)
        self.assertTrue(pull_request)

    def test_explicit_split_gate_base_equal_to_first_parent_enables_pull_request(
        self,
    ) -> None:
        # The workflow binds PROTOBOT_SPLIT_GATE_BASE to the selector
        # output, which is HEAD^1 on a pull request merge commit.
        parents = {
            "HEAD^2": "second-parent",
            "HEAD^1": "first-parent-sha",
            "first-parent-sha": "first-parent-sha",
        }
        with (
            patch.object(task_runner.git_base, "git_commit_sha", return_value=None),
            patch.object(
                task_runner.git_base,
                "resolve_revision_commit",
                side_effect=lambda _root, ref: parents.get(ref),
            ),
        ):
            base, is_head, pull_request = task_runner.comparison_base(
                {
                    "GITHUB_EVENT_NAME": "pull_request",
                    task_runner.SPLIT_GATE_BASE_ENV: "first-parent-sha",
                }
            )
        self.assertEqual("first-parent-sha", base)
        self.assertFalse(is_head)
        self.assertTrue(pull_request)

    def test_explicit_split_gate_base_different_from_first_parent_stays_unisolated(
        self,
    ) -> None:
        parents = {
            "HEAD^2": "second-parent",
            "HEAD^1": "first-parent-sha",
            "another-explicit-base": "some-other-sha",
        }
        with (
            patch.object(task_runner.git_base, "git_commit_sha", return_value=None),
            patch.object(
                task_runner.git_base,
                "resolve_revision_commit",
                side_effect=lambda _root, ref: parents.get(ref),
            ),
        ):
            base, is_head, pull_request = task_runner.comparison_base(
                {
                    "GITHUB_EVENT_NAME": "pull_request",
                    task_runner.SPLIT_GATE_BASE_ENV: "another-explicit-base",
                }
            )
        self.assertEqual("another-explicit-base", base)
        self.assertFalse(is_head)
        self.assertFalse(pull_request)

    def test_pull_request_first_parent_reads_a_merge_commit(self) -> None:
        parents = {"HEAD^2": "second-parent", "HEAD^1": "first-parent"}
        with patch.object(
            task_runner.git_base,
            "resolve_revision_commit",
            side_effect=lambda _root, ref: parents.get(ref),
        ):
            self.assertEqual(
                "first-parent", task_runner._pull_request_first_parent(REPO_ROOT)
            )

    def test_pull_request_first_parent_is_none_for_a_non_merge_head(self) -> None:
        with patch.object(
            task_runner.git_base, "resolve_revision_commit", return_value=None
        ):
            self.assertIsNone(task_runner._pull_request_first_parent(REPO_ROOT))

    def test_pull_request_first_parent_raises_when_first_parent_is_missing(
        self,
    ) -> None:
        parents = {"HEAD^2": "second-parent"}
        with (
            patch.object(
                task_runner.git_base,
                "resolve_revision_commit",
                side_effect=lambda _root, ref: parents.get(ref),
            ),
            self.assertRaises(task_runner.TaskError),
        ):
            task_runner._pull_request_first_parent(REPO_ROOT)

    def test_github_base_sha_is_the_second_choice(self) -> None:
        with patch.object(task_runner.git_base, "git_commit_sha", return_value=None):
            base, is_head, pull_request = task_runner.comparison_base(
                {task_runner.GITHUB_BASE_ENV: "merge-base-sha"}
            )
        self.assertEqual("merge-base-sha", base)
        self.assertFalse(is_head)
        self.assertFalse(pull_request)

    def test_local_run_falls_back_to_the_shared_resolver(self) -> None:
        with patch.object(
            task_runner.git_base,
            "resolve_comparison_base",
            return_value=("origin/main", False),
        ) as resolve:
            base, is_head, pull_request = task_runner.comparison_base({})
        self.assertEqual("origin/main", base)
        self.assertFalse(is_head)
        self.assertFalse(pull_request)
        resolve.assert_called_once()

    def test_ci_self_comparison_base_fails_closed(self) -> None:
        with (
            patch.object(
                task_runner.git_base, "git_commit_sha", return_value="same-sha"
            ),
            self.assertRaises(task_runner.TaskError) as raised,
        ):
            task_runner.comparison_base(
                {"CI": "true", task_runner.GITHUB_BASE_ENV: "head-sha"}
            )
        self.assertIn("equals HEAD", str(raised.exception))

    def test_ci_without_a_base_fails_closed(self) -> None:
        with (
            patch.object(task_runner.git_base, "resolve_comparison_base") as resolve,
            patch.object(task_runner.subprocess, "run") as run,
        ):
            stderr = io.StringIO()
            code = task_runner.main(
                ["profile"],
                environ={"CI": "true"},
                stdout=io.StringIO(),
                stderr=stderr,
            )
        self.assertEqual(2, code)
        self.assertIn("no comparison base resolved", stderr.getvalue())
        resolve.assert_not_called()
        run.assert_not_called()


class ProfileTests(unittest.TestCase):
    def _run_profile(self, environ, result):
        stdout = io.StringIO()
        stderr = io.StringIO()
        with (
            patch.object(task_runner.subprocess, "run", return_value=result) as run,
            patch.object(
                task_runner.git_base,
                "git_commit_sha",
                side_effect=lambda _root, ref: "base" if ref != "HEAD" else "head",
            ),
        ):
            code = task_runner.main(
                ["profile"], environ=environ, stdout=stdout, stderr=stderr
            )
        return code, stdout.getvalue(), stderr.getvalue(), run

    def test_profile_prints_and_writes_github_output(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "github-output"
            environ = {
                task_runner.SPLIT_GATE_BASE_ENV: "upstream/main",
                "GITHUB_OUTPUT": str(output),
            }
            code, stdout, stderr, run = self._run_profile(
                environ, _result(stdout=_document("implementation"))
            )

            self.assertEqual(0, code)
            self.assertIn("profile=implementation", stdout)
            self.assertEqual("profile=implementation\n", output.read_text())
            self.assertEqual("", stderr)

            command = run.call_args.args[0]
            self.assertEqual("go", command[0:1][0])
            self.assertIn("run", command)
            self.assertIn("-mod=vendor", command)
            self.assertIn("--base", command)
            self.assertIn("upstream/main", command)
            self.assertNotIn("--allow-self-comparison", command)
            self.assertEqual(
                str(task_runner.VALIDATOR_MODULE), run.call_args.kwargs["cwd"]
            )
            self.assertEqual("off", run.call_args.kwargs["env"]["GOWORK"])

    def test_profile_allows_self_comparison_only_for_the_same_commit(self) -> None:
        stdout = io.StringIO()
        with (
            patch.object(
                task_runner.subprocess,
                "run",
                return_value=_result(stdout=_document("specification")),
            ) as run,
            patch.object(
                task_runner.git_base, "git_commit_sha", side_effect=_same_commit
            ),
        ):
            code = task_runner.main(
                ["profile"],
                environ={task_runner.SPLIT_GATE_BASE_ENV: "HEAD"},
                stdout=stdout,
                stderr=io.StringIO(),
            )

        self.assertEqual(0, code)
        self.assertIn("--allow-self-comparison", run.call_args.args[0])

    def test_profile_passes_pull_request_flag_for_pull_request_events(self) -> None:
        parents = {"HEAD^2": "second-parent", "HEAD^1": "first-parent"}
        with (
            patch.object(
                task_runner.subprocess,
                "run",
                return_value=_result(stdout=_document("specification")),
            ) as run,
            patch.object(task_runner.git_base, "git_commit_sha", return_value=None),
            patch.object(
                task_runner.git_base,
                "resolve_revision_commit",
                side_effect=lambda _root, ref: parents.get(ref),
            ),
            patch.object(task_runner.git_base, "is_ancestor", return_value=True),
        ):
            code = task_runner.main(
                ["profile"],
                environ={
                    task_runner.GITHUB_BASE_ENV: "upstream/main",
                    "GITHUB_EVENT_NAME": "pull_request",
                },
                stdout=io.StringIO(),
                stderr=io.StringIO(),
            )

        self.assertEqual(0, code)
        self.assertIn("--pull-request", run.call_args.args[0])

    def test_profile_passes_pull_request_flag_for_the_workflow_binding(self) -> None:
        # The workflow binds PROTOBOT_SPLIT_GATE_BASE to the selector
        # output (HEAD^1 on a pull request merge commit), so the
        # split-gate job must still receive --pull-request.
        parents = {
            "HEAD^2": "second-parent",
            "HEAD^1": "first-parent-sha",
            "first-parent-sha": "first-parent-sha",
        }
        with (
            patch.object(
                task_runner.subprocess,
                "run",
                return_value=_result(stdout=_document("specification")),
            ) as run,
            patch.object(task_runner.git_base, "git_commit_sha", return_value=None),
            patch.object(
                task_runner.git_base,
                "resolve_revision_commit",
                side_effect=lambda _root, ref: parents.get(ref),
            ),
        ):
            code = task_runner.main(
                ["profile"],
                environ={
                    task_runner.SPLIT_GATE_BASE_ENV: "first-parent-sha",
                    "GITHUB_EVENT_NAME": "pull_request",
                },
                stdout=io.StringIO(),
                stderr=io.StringIO(),
            )

        self.assertEqual(0, code)
        command = run.call_args.args[0]
        self.assertIn("--pull-request", command)
        self.assertIn("first-parent-sha", command)

    def test_profile_omits_pull_request_flag_for_explicit_split_gate_base(self) -> None:
        with (
            patch.object(
                task_runner.subprocess,
                "run",
                return_value=_result(stdout=_document("specification")),
            ) as run,
            patch.object(task_runner.git_base, "git_commit_sha", return_value=None),
            patch.object(
                task_runner.git_base, "resolve_revision_commit", return_value=None
            ),
        ):
            code = task_runner.main(
                ["profile"],
                environ={
                    task_runner.SPLIT_GATE_BASE_ENV: "upstream/main",
                    "GITHUB_EVENT_NAME": "pull_request",
                },
                stdout=io.StringIO(),
                stderr=io.StringIO(),
            )

        self.assertEqual(0, code)
        self.assertNotIn("--pull-request", run.call_args.args[0])

    def test_profile_omits_pull_request_flag_for_other_events(self) -> None:
        with (
            patch.object(
                task_runner.subprocess,
                "run",
                return_value=_result(stdout=_document("specification")),
            ) as run,
            patch.object(task_runner.git_base, "git_commit_sha", return_value=None),
        ):
            code = task_runner.main(
                ["profile"],
                environ={task_runner.SPLIT_GATE_BASE_ENV: "upstream/main"},
                stdout=io.StringIO(),
                stderr=io.StringIO(),
            )

        self.assertEqual(0, code)
        self.assertNotIn("--pull-request", run.call_args.args[0])

    def test_profile_passes_batch_flag_for_push_events(self) -> None:
        with (
            patch.object(
                task_runner.subprocess,
                "run",
                return_value=_result(stdout=_document("implementation")),
            ) as run,
            patch.object(task_runner.git_base, "git_commit_sha", return_value=None),
        ):
            code = task_runner.main(
                ["profile"],
                environ={
                    task_runner.SPLIT_GATE_BASE_ENV: "upstream/main",
                    "GITHUB_EVENT_NAME": "push",
                },
                stdout=io.StringIO(),
                stderr=io.StringIO(),
            )

        self.assertEqual(0, code)
        self.assertIn("--batch", run.call_args.args[0])

    def test_profile_omits_batch_flag_for_other_events(self) -> None:
        with (
            patch.object(
                task_runner.subprocess,
                "run",
                return_value=_result(stdout=_document("specification")),
            ) as run,
            patch.object(task_runner.git_base, "git_commit_sha", return_value=None),
        ):
            code = task_runner.main(
                ["profile"],
                environ={task_runner.SPLIT_GATE_BASE_ENV: "upstream/main"},
                stdout=io.StringIO(),
                stderr=io.StringIO(),
            )

        self.assertEqual(0, code)
        self.assertNotIn("--batch", run.call_args.args[0])

    def test_profile_fails_on_a_mixed_diff_without_writing_output(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "github-output"
            environ = {
                task_runner.SPLIT_GATE_BASE_ENV: "upstream/main",
                "GITHUB_OUTPUT": str(output),
            }
            code, stdout, stderr, _run = self._run_profile(
                environ,
                _result(
                    returncode=1,
                    stdout=_mixed_document(),
                    stderr="split-gate: mixed\n",
                ),
            )

            self.assertEqual(1, code)
            self.assertEqual(
                "specification:\n"
                "  Vision.md\n"
                "process:\n"
                "implementation:\n"
                "  src/main.go\n",
                stdout,
            )
            self.assertIn("split-gate: mixed", stderr)
            self.assertFalse(output.exists())

    def test_profile_fails_on_a_non_mixed_gate_error(self) -> None:
        code, stdout, stderr, _run = self._run_profile(
            {task_runner.SPLIT_GATE_BASE_ENV: "upstream/main"},
            _result(returncode=1, stdout="", stderr="split-gate: bad base\n"),
        )

        self.assertEqual(2, code)
        self.assertEqual("", stdout)
        self.assertIn("split-gate: bad base", stderr)

    def test_profile_reports_the_gate_error_instead_of_a_decode_error(self) -> None:
        code, stdout, stderr, _run = self._run_profile(
            {task_runner.SPLIT_GATE_BASE_ENV: "upstream/main"},
            _result(
                returncode=1,
                stdout="",
                stderr="split-gate: comparison base is not a commit\n",
            ),
        )

        self.assertEqual(2, code)
        self.assertEqual("", stdout)
        self.assertIn("comparison base is not a commit", stderr)
        self.assertNotIn("cannot decode", stderr)

    def test_profile_without_github_output_writes_only_stdout(self) -> None:
        code, stdout, _stderr, _run = self._run_profile(
            {task_runner.SPLIT_GATE_BASE_ENV: "upstream/main"},
            _result(stdout=_document("implementation")),
        )
        self.assertEqual(0, code)
        self.assertEqual("profile=implementation\n", stdout)


class ClassifyTests(unittest.TestCase):
    def test_classify_groups_paths_by_class(self) -> None:
        stdout = io.StringIO()
        stderr = io.StringIO()
        with (
            patch.object(
                task_runner.subprocess,
                "run",
                return_value=_result(stdout=_document("implementation")),
            ),
            patch.object(
                task_runner.git_base,
                "git_commit_sha",
                side_effect=lambda _root, ref: "base" if ref != "HEAD" else "head",
            ),
        ):
            code = task_runner.main(
                ["classify"],
                environ={task_runner.SPLIT_GATE_BASE_ENV: "upstream/main"},
                stdout=stdout,
                stderr=stderr,
            )

        self.assertEqual(0, code)
        self.assertEqual(
            "specification:\nprocess:\n  ci/run.py\nimplementation:\n  src/main.go\n",
            stdout.getvalue(),
        )

    def test_classify_rejects_a_non_mapping_paths_value(self) -> None:
        stdout = io.StringIO()
        stderr = io.StringIO()
        document = json.dumps(
            {"mixed": False, "profile": "implementation", "paths": []}
        )
        with (
            patch.object(
                task_runner.subprocess,
                "run",
                return_value=_result(stdout=document),
            ),
            patch.object(
                task_runner.git_base,
                "git_commit_sha",
                side_effect=lambda _root, ref: "base" if ref != "HEAD" else "head",
            ),
        ):
            code = task_runner.main(
                ["classify"],
                environ={task_runner.SPLIT_GATE_BASE_ENV: "upstream/main"},
                stdout=stdout,
                stderr=stderr,
            )

        self.assertEqual(2, code)
        self.assertEqual("", stdout.getvalue())
        self.assertIn("paths is not a mapping", stderr.getvalue())

    def test_classify_reports_a_mixed_diff_after_printing_groups(self) -> None:
        stdout = io.StringIO()
        stderr = io.StringIO()
        with (
            patch.object(
                task_runner.subprocess,
                "run",
                return_value=_result(
                    returncode=1,
                    stdout=_mixed_document(),
                    stderr="split-gate: mixed\n",
                ),
            ),
            patch.object(
                task_runner.git_base,
                "git_commit_sha",
                side_effect=lambda _root, ref: "base" if ref != "HEAD" else "head",
            ),
        ):
            code = task_runner.main(
                ["classify"],
                environ={task_runner.SPLIT_GATE_BASE_ENV: "upstream/main"},
                stdout=stdout,
                stderr=stderr,
            )

        self.assertEqual(1, code)
        self.assertEqual(
            "specification:\n  Vision.md\nprocess:\nimplementation:\n  src/main.go\n",
            stdout.getvalue(),
        )
        self.assertIn("split-gate: mixed", stderr.getvalue())


class ScriptTaskTests(unittest.TestCase):
    def _run_task(self, task: str, environ=None):
        with patch.object(task_runner.subprocess, "run", return_value=_result()) as run:
            code = task_runner.main(
                [task],
                environ={} if environ is None else environ,
                stdout=io.StringIO(),
                stderr=io.StringIO(),
            )
        return code, run

    def test_lint_command(self) -> None:
        code, run = self._run_task("lint", {"CI": "true"})
        self.assertEqual(0, code)
        self.assertEqual(
            [
                sys.executable,
                "scripts/lint.py",
                "--all-files",
                "--online-if-ci",
            ],
            run.call_args.args[0],
        )

    def test_validate_command(self) -> None:
        code, run = self._run_task("validate", {"CI": "true"})
        self.assertEqual(0, code)
        self.assertEqual(
            [sys.executable, "scripts/check_spec_validator.py"],
            run.call_args.args[0],
        )

    def test_lint_and_validate_keep_the_base_environment(self) -> None:
        environ = {
            "CI": "true",
            "GITHUB_BASE_SHA": "merge-base-sha",
            "PROTOBOT_VALIDATOR_BASE": "exact-base-sha",
        }
        _code, run = self._run_task("validate", environ)
        env = run.call_args.kwargs["env"]
        self.assertEqual("merge-base-sha", env["GITHUB_BASE_SHA"])
        self.assertEqual("exact-base-sha", env["PROTOBOT_VALIDATOR_BASE"])

    def test_test_command_without_report(self) -> None:
        code, run = self._run_task("test")
        self.assertEqual(0, code)
        self.assertEqual(
            [sys.executable, "scripts/run_gherkin_tests.py"],
            run.call_args.args[0],
        )

    def test_test_command_with_report(self) -> None:
        code, run = self._run_task("test", {"GHERKIN_REPORT": "/tmp/report.json"})
        self.assertEqual(0, code)
        self.assertEqual(
            [
                sys.executable,
                "scripts/run_gherkin_tests.py",
                "--out",
                "/tmp/report.json",
            ],
            run.call_args.args[0],
        )

    def test_evidence_uses_the_default_output(self) -> None:
        code, run = self._run_task("evidence")
        self.assertEqual(0, code)
        self.assertEqual(
            [
                sys.executable,
                "scripts/generate_evidence_report.py",
                "--out",
                "evidence-report.json",
            ],
            run.call_args.args[0],
        )

    def test_evidence_uses_the_configured_output(self) -> None:
        code, run = self._run_task(
            "evidence", {"EVIDENCE_REPORT": "/tmp/evidence.json"}
        )
        self.assertEqual(0, code)
        self.assertIn("/tmp/evidence.json", run.call_args.args[0])


class RehearseGateTests(unittest.TestCase):
    def test_runs_the_invariant_before_the_rehearsal(self) -> None:
        with patch.object(task_runner.subprocess, "run", return_value=_result()) as run:
            code = task_runner.main(
                ["rehearse-gate"],
                environ={
                    "GATE_PYTHON": "/gate/python3",
                    "GATE_PRE_COMMIT": "/gate/pre-commit",
                },
                stdout=io.StringIO(),
                stderr=io.StringIO(),
            )

        self.assertEqual(0, code)
        commands = [call.args[0] for call in run.call_args_list]
        self.assertEqual(
            [
                ["/gate/python3", "scripts/check_gate_invariant.py"],
                [
                    "/gate/python3",
                    "scripts/rehearse_gate.py",
                    "--pre-commit",
                    "/gate/pre-commit",
                    "--python",
                    "/gate/python3",
                ],
            ],
            commands,
        )

    def test_defaults_resolve_python3_and_pre_commit_through_path(self) -> None:
        with (
            patch.object(task_runner.subprocess, "run", return_value=_result()) as run,
            patch.object(
                task_runner.shutil,
                "which",
                side_effect=lambda name, path=None: {
                    "python3": "/usr/bin/python3",
                    "pre-commit": "/usr/bin/pre-commit",
                }[name],
            ),
        ):
            task_runner.main(
                ["rehearse-gate"],
                environ={},
                stdout=io.StringIO(),
                stderr=io.StringIO(),
            )

        commands = [call.args[0] for call in run.call_args_list]
        self.assertEqual(
            ["/usr/bin/python3", "scripts/check_gate_invariant.py"], commands[0]
        )
        self.assertEqual(
            ["/usr/bin/python3", "scripts/rehearse_gate.py"],
            commands[1],
        )

    def test_resolves_tools_from_the_supplied_environment_path(self) -> None:
        with (
            tempfile.TemporaryDirectory() as host_tmp,
            tempfile.TemporaryDirectory() as task_tmp,
        ):
            host_bin = Path(host_tmp) / "bin"
            task_bin = Path(task_tmp) / "bin"
            host_bin.mkdir()
            task_bin.mkdir()
            for directory in (host_bin, task_bin):
                for name in ("python3", "pre-commit"):
                    executable = directory / name
                    executable.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
                    executable.chmod(0o755)

            with (
                patch.object(
                    task_runner.subprocess, "run", return_value=_result()
                ) as run,
                patch.dict(os.environ, {"PATH": str(host_bin)}),
            ):
                task_runner.main(
                    ["rehearse-gate"],
                    environ={"PATH": str(task_bin)},
                    stdout=io.StringIO(),
                    stderr=io.StringIO(),
                )

        commands = [call.args[0] for call in run.call_args_list]
        self.assertEqual(
            [str(task_bin / "python3"), "scripts/check_gate_invariant.py"],
            commands[0],
        )
        self.assertEqual(
            [str(task_bin / "python3"), "scripts/rehearse_gate.py"],
            commands[1],
        )

    def test_keeps_explicit_absolute_tool_paths(self) -> None:
        with (
            patch.object(task_runner.subprocess, "run", return_value=_result()) as run,
            patch.object(
                task_runner.shutil,
                "which",
                side_effect=lambda value, path=None: value,
            ),
        ):
            task_runner.main(
                ["rehearse-gate"],
                environ={
                    "GATE_PYTHON": "/gate/python3",
                    "GATE_PRE_COMMIT": "/gate/pre-commit",
                },
                stdout=io.StringIO(),
                stderr=io.StringIO(),
            )

        commands = [call.args[0] for call in run.call_args_list]
        self.assertEqual(
            [
                "/gate/python3",
                "scripts/rehearse_gate.py",
                "--pre-commit",
                "/gate/pre-commit",
                "--python",
                "/gate/python3",
            ],
            commands[1],
        )

    def test_forwards_only_the_pre_commit_override(self) -> None:
        with (
            patch.object(task_runner.subprocess, "run", return_value=_result()) as run,
            patch.object(
                task_runner.shutil,
                "which",
                side_effect=lambda value, path=None: value,
            ),
        ):
            task_runner.main(
                ["rehearse-gate"],
                environ={"GATE_PRE_COMMIT": "/gate/pre-commit"},
                stdout=io.StringIO(),
                stderr=io.StringIO(),
            )

        commands = [call.args[0] for call in run.call_args_list]
        self.assertEqual(
            [
                "python3",
                "scripts/rehearse_gate.py",
                "--pre-commit",
                "/gate/pre-commit",
            ],
            commands[1],
        )

    def test_invariant_failure_stops_before_the_rehearsal(self) -> None:
        with patch.object(
            task_runner.subprocess, "run", return_value=_result(returncode=1)
        ) as run:
            code = task_runner.main(
                ["rehearse-gate"],
                environ={},
                stdout=io.StringIO(),
                stderr=io.StringIO(),
            )

        self.assertEqual(1, code)
        self.assertEqual(1, run.call_count)


class DiscoverTaskTests(unittest.TestCase):
    def test_writes_the_modules_line_to_stdout(self) -> None:
        stdout = io.StringIO()
        with patch.object(
            task_runner.subprocess,
            "run",
            return_value=_result(stdout='["validator","source-control-manager"]\n'),
        ):
            code = task_runner.main(
                ["discover"], environ={}, stdout=stdout, stderr=io.StringIO()
            )

        self.assertEqual(0, code)
        self.assertEqual(
            'modules=["validator","source-control-manager"]\n', stdout.getvalue()
        )

    def test_writes_the_modules_line_to_github_output(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "github-output"
            stdout = io.StringIO()
            with patch.object(
                task_runner.subprocess,
                "run",
                return_value=_result(stdout='["validator"]\n'),
            ):
                code = task_runner.main(
                    ["discover"],
                    environ={"GITHUB_OUTPUT": str(output)},
                    stdout=stdout,
                    stderr=io.StringIO(),
                )

            self.assertEqual(0, code)
            self.assertEqual("", stdout.getvalue())
            self.assertEqual('modules=["validator"]\n', output.read_text())

    def test_propagates_a_script_failure(self) -> None:
        stderr = io.StringIO()
        with patch.object(
            task_runner.subprocess,
            "run",
            return_value=_result(returncode=1, stderr="no modules found\n"),
        ):
            code = task_runner.main(
                ["discover"],
                environ={},
                stdout=io.StringIO(),
                stderr=stderr,
            )

        self.assertEqual(1, code)
        self.assertIn("no modules found", stderr.getvalue())

    def test_failed_output_write_exits_2(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "missing" / "github-output"
            stderr = io.StringIO()
            with patch.object(
                task_runner.subprocess,
                "run",
                return_value=_result(stdout='["validator"]\n'),
            ):
                code = task_runner.main(
                    ["discover"],
                    environ={"GITHUB_OUTPUT": str(output)},
                    stdout=io.StringIO(),
                    stderr=stderr,
                )

        self.assertEqual(2, code)
        self.assertIn("cannot write", stderr.getvalue())


class GoModuleTaskTests(unittest.TestCase):
    def test_requires_the_module_variable(self) -> None:
        stdout = io.StringIO()
        stderr = io.StringIO()
        with patch.object(task_runner.go_module, "run_checks") as run_checks:
            code = task_runner.main(
                ["go-module"], environ={}, stdout=stdout, stderr=stderr
            )

        self.assertEqual(2, code)
        self.assertIn("PROTOBOT_GO_MODULE is required", stderr.getvalue())
        run_checks.assert_not_called()

    def test_delegates_to_the_module_checks(self) -> None:
        stdout = io.StringIO()
        stderr = io.StringIO()
        with patch.object(
            task_runner.go_module, "run_checks", return_value=0
        ) as run_checks:
            code = task_runner.main(
                ["go-module"],
                environ={"PROTOBOT_GO_MODULE": "validator"},
                stdout=stdout,
                stderr=stderr,
            )

        self.assertEqual(0, code)
        self.assertEqual(
            (task_runner.REPO_ROOT, "validator"), run_checks.call_args.args
        )
        self.assertIs(stdout, run_checks.call_args.kwargs["stdout"])
        self.assertIs(stderr, run_checks.call_args.kwargs["stderr"])
        self.assertEqual(
            {"PROTOBOT_GO_MODULE": "validator"},
            run_checks.call_args.kwargs["environ"],
        )

    def test_preserves_module_whitespace(self) -> None:
        with patch.object(
            task_runner.go_module, "run_checks", return_value=0
        ) as run_checks:
            code = task_runner.main(
                ["go-module"],
                environ={"PROTOBOT_GO_MODULE": "validator "},
                stdout=io.StringIO(),
                stderr=io.StringIO(),
            )

        self.assertEqual(0, code)
        self.assertEqual(
            (task_runner.REPO_ROOT, "validator "), run_checks.call_args.args
        )

    def test_maps_module_input_errors_to_exit_2(self) -> None:
        stderr = io.StringIO()
        with patch.object(
            task_runner.go_module,
            "run_checks",
            side_effect=task_runner.go_module.ModuleError("bad module"),
        ):
            code = task_runner.main(
                ["go-module"],
                environ={"PROTOBOT_GO_MODULE": "../bad"},
                stdout=io.StringIO(),
                stderr=stderr,
            )

        self.assertEqual(2, code)
        self.assertIn("bad module", stderr.getvalue())


class AggregateTaskTests(unittest.TestCase):
    def test_delegates_to_the_aggregate_module(self) -> None:
        stdout = io.StringIO()
        environ = {"NEEDS_JSON": "{}"}
        with patch.object(
            task_runner.aggregate, "evaluate", return_value=0
        ) as evaluate:
            code = task_runner.main(
                ["aggregate"], environ=environ, stdout=stdout, stderr=io.StringIO()
            )

        self.assertEqual(0, code)
        self.assertEqual((environ, stdout), evaluate.call_args.args)

    def test_maps_configuration_errors_to_exit_2(self) -> None:
        stderr = io.StringIO()
        with patch.object(
            task_runner.aggregate,
            "evaluate",
            side_effect=task_runner.aggregate.AggregateError("bad config"),
        ):
            code = task_runner.main(
                ["aggregate"],
                environ={},
                stdout=io.StringIO(),
                stderr=stderr,
            )

        self.assertEqual(2, code)
        self.assertIn("bad config", stderr.getvalue())


class MakefileContractTests(unittest.TestCase):
    def test_makefile_exports_the_aggregate_event_inputs(self) -> None:
        # The aggregate task reads EVENT_NAME and BEFORE to accept
        # the expected gate skips on a tag push and on a new
        # non-default branch push.
        text = (REPO_ROOT / "ci" / "Makefile").read_text(encoding="utf-8")
        self.assertIn("export EVENT_NAME", text)
        self.assertIn("export BEFORE", text)


if __name__ == "__main__":
    unittest.main()
