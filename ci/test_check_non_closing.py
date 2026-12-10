#!/usr/bin/env python3
"""Unit tests for ``ci/check_non_closing.py`` and the ``non-closing`` task.

The checker tests exercise the pure module; the task tests patch
``ci/run.py``'s ``subprocess.run`` and ``comparison_base``, so no real
Git repository and no GitHub are needed. Run from the repository root
with ``python3 ci/test_check_non_closing.py``.
"""

from __future__ import annotations

import io
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

CI_DIR = Path(__file__).resolve().parent
REPO_ROOT = CI_DIR.parent
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(CI_DIR))

import check_non_closing
import run as task_runner

KEYWORDS = (
    "close",
    "closes",
    "closed",
    "fix",
    "fixes",
    "fixed",
    "resolve",
    "resolves",
    "resolved",
)


def _check(
    title: str = "", body: str = "", commits=()
) -> check_non_closing.CheckResult:
    return check_non_closing.check_references(title=title, body=body, commits=commits)


class TestKeywordSweep(unittest.TestCase):
    def test_all_nine_keywords_rejected_in_title(self) -> None:
        for keyword in KEYWORDS:
            with self.subTest(keyword=keyword):
                result = _check(title=f"{keyword} #1")
                self.assertFalse(result.is_valid)
                self.assertEqual(1, len(result.violations))

    def test_all_nine_keywords_rejected_in_body(self) -> None:
        for keyword in KEYWORDS:
            with self.subTest(keyword=keyword):
                result = _check(body=f"{keyword} #1")
                self.assertFalse(result.is_valid)
                self.assertEqual(1, len(result.violations))

    def test_all_nine_keywords_rejected_in_commit(self) -> None:
        for keyword in KEYWORDS:
            with self.subTest(keyword=keyword):
                result = _check(commits=[f"subject\n\n{keyword} #1"])
                self.assertFalse(result.is_valid)
                self.assertEqual(1, len(result.violations))

    def test_keyword_letter_case_variants_rejected(self) -> None:
        for text in ("FIXES #1", "Fixes #1", "fIxEs #1", "closed #2", "RESOLVED #3"):
            with self.subTest(text=text):
                self.assertFalse(_check(body=text).is_valid)

    def test_optional_colon_rejected(self) -> None:
        for text in ("closes: #1", "FIXES: #2", "Resolves: #3"):
            with self.subTest(text=text):
                self.assertFalse(_check(body=text).is_valid)


class TestReferenceForms(unittest.TestCase):
    def test_shorthand_reference_rejected(self) -> None:
        self.assertFalse(_check(body="fixes #12").is_valid)

    def test_gh_reference_rejected(self) -> None:
        self.assertFalse(_check(body="fixes GH-12").is_valid)

    def test_owner_repo_reference_rejected(self) -> None:
        self.assertFalse(_check(body="fixes octo-org/octo-repo#100").is_valid)

    def test_issue_url_rejected(self) -> None:
        url = "https://github.com/octo-org/octo-repo/issues/100"
        self.assertFalse(_check(body=f"fixes {url}").is_valid)

    def test_http_issue_url_rejected(self) -> None:
        url = "http://github.com/octo-org/octo-repo/issues/100"
        self.assertFalse(_check(body=f"fixes {url}").is_valid)

    def test_issue_url_with_trailing_suffix_rejected(self) -> None:
        url = "https://github.com/octo-org/octo-repo/issues/100#issuecomment-1"
        self.assertFalse(_check(body=f"fixes {url}").is_valid)


class TestWhitespaceHandling(unittest.TestCase):
    def test_multiple_spaces_between_keyword_and_reference_rejected(self) -> None:
        self.assertFalse(_check(body="FIXES  #1").is_valid)

    def test_tabs_between_keyword_and_reference_rejected(self) -> None:
        self.assertFalse(_check(body="fixes\t\t#1").is_valid)

    def test_newline_between_keyword_and_reference_rejected(self) -> None:
        # Wide match: a line break between the keyword and the reference
        # still closes the issue on GitHub, so it is rejected.
        self.assertFalse(_check(body="fixes\n#1").is_valid)

    def test_no_break_space_between_keyword_and_reference_rejected(self) -> None:
        self.assertFalse(_check(body="fixes\u00a0#1").is_valid)

    def test_zero_width_space_between_keyword_and_reference_rejected(self) -> None:
        # Zero-width space is an invisible format character and is dropped
        # before matching, so "fixes<ZWSP> #1" normalizes to "fixes #1".
        self.assertFalse(_check(body="fixes\u200b #1").is_valid)

    def test_zero_width_space_alone_collapses_to_no_whitespace(self) -> None:
        # Dropping Cf without a surrounding whitespace yields "fixes#1",
        # which has no whitespace after the keyword and does not match,
        # the same rule as "closes#1".
        self.assertTrue(_check(body="fixes\u200b#1").is_valid)


class TestNoCodeSpanExemption(unittest.TestCase):
    def test_closing_reference_in_backticks_rejected(self) -> None:
        self.assertFalse(_check(body="see `fixes #1` for details").is_valid)

    def test_closing_reference_in_fenced_block_rejected(self) -> None:
        body = "example:\n\n```\nfixes #1\n```\n"
        self.assertFalse(_check(body=body).is_valid)


class TestWordBoundary(unittest.TestCase):
    def test_keyword_suffix_words_are_valid(self) -> None:
        for text in ("prefixes #1", "affixes #2", "closedown #3"):
            with self.subTest(text=text):
                self.assertTrue(_check(body=text).is_valid)


class TestPermittedReferences(unittest.TestCase):
    def test_permitted_non_closing_references_are_valid(self) -> None:
        permitted = (
            "related to #1",
            "Related to #1",
            "issue #1",
            "issues #1",
            "refs #1",
            "part of #1",
            "see #1",
            "addresses #1",
        )
        for text in permitted:
            with self.subTest(text=text):
                self.assertTrue(_check(body=text).is_valid)

    def test_keyword_with_no_following_reference_is_valid(self) -> None:
        for text in ("this fixes the bug", "fixed the flaky test"):
            with self.subTest(text=text):
                self.assertTrue(_check(body=text).is_valid)

    def test_keyword_directly_attached_to_reference_is_valid(self) -> None:
        # No whitespace after the keyword, so GitHub does not act on it.
        self.assertTrue(_check(body="closes#1").is_valid)


class TestViolationReporting(unittest.TestCase):
    def test_multiple_violations_in_title_are_both_reported(self) -> None:
        result = _check(title="fixes #1 and closes #2")
        self.assertEqual(2, len(result.violations))

    def test_violations_name_the_field_and_matched_text(self) -> None:
        result = _check(
            title="fixes #1",
            body="closes #123",
            commits=["subject\n\nresolves #7", "clean subject"],
        )
        self.assertEqual(3, len(result.violations))
        title_violation = next(v for v in result.violations if v.startswith("PR title"))
        body_violation = next(v for v in result.violations if v.startswith("PR body"))
        commit_violation = next(
            v for v in result.violations if v.startswith("commit message 1")
        )
        self.assertIn("fixes", title_violation)
        self.assertIn("#1", title_violation)
        self.assertIn("PR body", body_violation)
        self.assertIn("closes", body_violation)
        self.assertIn("#123", body_violation)
        self.assertIn("commit message 1", commit_violation)
        self.assertIn("resolves", commit_violation)
        self.assertIn("#7", commit_violation)

    def test_commit_fields_use_one_based_indexes(self) -> None:
        result = _check(commits=["fixes #1", "fixes #2"])
        self.assertTrue(
            any(v.startswith("commit message 1") for v in result.violations)
        )
        self.assertTrue(
            any(v.startswith("commit message 2") for v in result.violations)
        )

    def test_empty_inputs_are_valid(self) -> None:
        self.assertTrue(_check().is_valid)

    def test_empty_commits_list_is_valid(self) -> None:
        self.assertTrue(_check(title="clean", body="clean", commits=[]).is_valid)


def _completed(
    returncode: int = 0, stdout: str = "", stderr: str = ""
) -> task_runner.subprocess.CompletedProcess[str]:
    return task_runner.subprocess.CompletedProcess(
        args=[], returncode=returncode, stdout=stdout, stderr=stderr
    )


def _run_non_closing(environ):
    stdout = io.StringIO()
    stderr = io.StringIO()
    code = task_runner.main(
        ["non-closing"], environ=environ, stdout=stdout, stderr=stderr
    )
    return code, stdout.getvalue(), stderr.getvalue()


class NonClosingTaskTests(unittest.TestCase):
    def test_task_is_registered(self) -> None:
        self.assertIn("non-closing", task_runner.TASKS)

    def test_pull_request_without_pr_title_exits_2(self) -> None:
        code, _stdout, stderr = _run_non_closing({"GITHUB_EVENT_NAME": "pull_request"})
        self.assertEqual(2, code)
        self.assertIn("PR_TITLE is required", stderr)

    def test_push_event_exits_0_without_calling_git(self) -> None:
        with patch.object(task_runner.subprocess, "run") as run:
            code, stdout, _stderr = _run_non_closing({"GITHUB_EVENT_NAME": "push"})
        self.assertEqual(0, code)
        self.assertIn("nothing to check", stdout)
        run.assert_not_called()

    def test_invalid_commit_messages_json_exits_2(self) -> None:
        code, _stdout, stderr = _run_non_closing({"COMMIT_MESSAGES": "not json"})
        self.assertEqual(2, code)
        self.assertIn("COMMIT_MESSAGES must be a JSON array of strings", stderr)

    def test_commit_messages_json_with_non_string_items_exits_2(self) -> None:
        code, _stdout, stderr = _run_non_closing({"COMMIT_MESSAGES": "[1, 2]"})
        self.assertEqual(2, code)
        self.assertIn("COMMIT_MESSAGES must be a JSON array of strings", stderr)

    def test_commit_messages_with_closing_reference_exits_1(self) -> None:
        code, stdout, _stderr = _run_non_closing(
            {"COMMIT_MESSAGES": '["subject\\n\\nfixes #123"]'}
        )
        self.assertEqual(1, code)
        self.assertIn("::error::", stdout)
        self.assertIn("commit message 1", stdout)
        self.assertIn("#123", stdout)

    def test_commit_messages_with_permitted_references_exit_0(self) -> None:
        code, stdout, _stderr = _run_non_closing(
            {"COMMIT_MESSAGES": '["related to #1", "issue #2"]'}
        )
        self.assertEqual(0, code)
        self.assertIn("no closing references found", stdout)

    def test_git_log_output_with_closing_reference_exits_1(self) -> None:
        log = "clean subject\n\x1e\nfix bug\n\nfixes #123\n\x1e\n"
        with (
            patch.object(
                task_runner,
                "comparison_base",
                return_value=("base-sha", False, True),
            ),
            patch.object(
                task_runner.subprocess,
                "run",
                return_value=_completed(stdout=log),
            ),
        ):
            code, stdout, _stderr = _run_non_closing(
                {"GITHUB_EVENT_NAME": "pull_request", "PR_TITLE": "clean"}
            )
        self.assertEqual(1, code)
        self.assertIn("::error::", stdout)
        self.assertIn("commit message 2", stdout)

    def test_git_log_nonzero_exit_exits_2(self) -> None:
        with (
            patch.object(
                task_runner,
                "comparison_base",
                return_value=("base-sha", False, True),
            ),
            patch.object(
                task_runner.subprocess,
                "run",
                return_value=_completed(returncode=128, stderr="fatal: bad revision"),
            ),
        ):
            code, _stdout, stderr = _run_non_closing(
                {"GITHUB_EVENT_NAME": "pull_request", "PR_TITLE": "clean"}
            )
        self.assertEqual(2, code)
        self.assertIn("fatal: bad revision", stderr)

    def test_git_log_empty_range_exits_0(self) -> None:
        with (
            patch.object(
                task_runner,
                "comparison_base",
                return_value=("base-sha", False, True),
            ),
            patch.object(
                task_runner.subprocess,
                "run",
                return_value=_completed(stdout=""),
            ),
        ):
            code, stdout, _stderr = _run_non_closing(
                {"GITHUB_EVENT_NAME": "pull_request", "PR_TITLE": "clean"}
            )
        self.assertEqual(0, code)
        self.assertIn("no closing references found", stdout)

    def test_merge_group_without_title_checks_commits(self) -> None:
        code, stdout, _stderr = _run_non_closing(
            {
                "GITHUB_EVENT_NAME": "merge_group",
                "COMMIT_MESSAGES": '["fixes #9"]',
            }
        )
        self.assertEqual(1, code)
        self.assertIn("::error::", stdout)


if __name__ == "__main__":
    unittest.main()
