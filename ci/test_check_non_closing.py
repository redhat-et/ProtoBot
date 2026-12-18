#!/usr/bin/env python3
"""Unit tests for ``ci/check_non_closing.py`` and the ``non-closing`` task.

The checker tests exercise the pure module; the task tests patch
``ci/run.py``'s ``subprocess.run`` and ``comparison_base``, so no real
Git repository and no GitHub are needed. Run from the repository root
with ``python3 ci/test_check_non_closing.py``.
"""

from __future__ import annotations

import io
import itertools
import sys
import unittest
from collections.abc import Sequence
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
    title: str = "", body: str = "", commits: Sequence[str] = ()
) -> check_non_closing.CheckResult:
    return check_non_closing.check_references(title=title, body=body, commits=commits)


class KeywordSweepTests(unittest.TestCase):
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


class ReferenceFormsTests(unittest.TestCase):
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


class WhitespaceHandlingTests(unittest.TestCase):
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
        # which the wide match still catches (no whitespace required).
        self.assertFalse(_check(body="fixes\u200b#1").is_valid)


class NoCodeSpanExemptionTests(unittest.TestCase):
    def test_closing_reference_in_backticks_rejected(self) -> None:
        self.assertFalse(_check(body="see `fixes #1` for details").is_valid)

    def test_closing_reference_in_fenced_block_rejected(self) -> None:
        body = "example:\n\n```\nfixes #1\n```\n"
        self.assertFalse(_check(body=body).is_valid)


class WordBoundaryTests(unittest.TestCase):
    def test_keyword_suffix_words_are_valid(self) -> None:
        for text in ("prefixes #1", "affixes #2", "closedown #3"):
            with self.subTest(text=text):
                self.assertTrue(_check(body=text).is_valid)


class PermittedReferencesTests(unittest.TestCase):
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

    def test_keyword_directly_attached_to_reference_is_rejected(self) -> None:
        # The wide match requires no whitespace after the keyword, the
        # same rule as the source-control manager's definition.
        self.assertFalse(_check(body="closes#1").is_valid)
        self.assertFalse(_check(body="fixes#12").is_valid)
        self.assertFalse(_check(body="fixes:#1").is_valid)


class ViolationReportingTests(unittest.TestCase):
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


def _completed_bytes(
    returncode: int = 0, stdout: bytes = b"", stderr: bytes = b""
) -> task_runner.subprocess.CompletedProcess[bytes]:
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
        log = "clean subject\n\x00\nfix bug\n\nfixes #123\n\x00\n"
        with (
            patch.object(
                task_runner,
                "comparison_base",
                return_value=("base-sha", False, True),
            ),
            patch.object(
                task_runner.git_base,
                "resolve_revision_commit",
                return_value="resolved-sha",
            ),
            patch.object(
                task_runner.subprocess,
                "run",
                return_value=_completed_bytes(stdout=log.encode("utf-8")),
            ),
        ):
            code, stdout, _stderr = _run_non_closing(
                {"GITHUB_EVENT_NAME": "pull_request", "PR_TITLE": "clean"}
            )
        self.assertEqual(1, code)
        self.assertIn("::error::", stdout)
        self.assertIn("commit message 2", stdout)

    def test_git_log_preserves_embedded_rs_in_one_message(self) -> None:
        # Git permits RS (\\x1e) inside a commit message; NUL is the
        # record delimiter, so the RS must survive the split and the
        # keyword/reference pair must still be seen on one line after
        # normalization (RS normalizes to LF).
        log = "feat: subject\n\nfixes\x1e#123\n\x00\nsecond commit\n\x00\n"
        with (
            patch.object(
                task_runner,
                "comparison_base",
                return_value=("base-sha", False, True),
            ),
            patch.object(
                task_runner.git_base,
                "resolve_revision_commit",
                return_value="resolved-sha",
            ),
            patch.object(
                task_runner.subprocess,
                "run",
                return_value=_completed_bytes(stdout=log.encode("utf-8")),
            ),
        ):
            code, stdout, _stderr = _run_non_closing(
                {"GITHUB_EVENT_NAME": "pull_request", "PR_TITLE": "clean"}
            )
        self.assertEqual(1, code)
        self.assertIn("commit message 1", stdout)

    def test_git_log_nonzero_exit_exits_2(self) -> None:
        with (
            patch.object(
                task_runner,
                "comparison_base",
                return_value=("base-sha", False, True),
            ),
            patch.object(
                task_runner.git_base,
                "resolve_revision_commit",
                return_value="resolved-sha",
            ),
            patch.object(
                task_runner.subprocess,
                "run",
                return_value=_completed_bytes(
                    returncode=128, stderr=b"fatal: bad revision"
                ),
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
                task_runner.git_base,
                "resolve_revision_commit",
                return_value="resolved-sha",
            ),
            patch.object(
                task_runner.subprocess,
                "run",
                return_value=_completed_bytes(),
            ),
        ):
            code, stdout, _stderr = _run_non_closing(
                {"GITHUB_EVENT_NAME": "pull_request", "PR_TITLE": "clean"}
            )
        self.assertEqual(0, code)
        self.assertIn("no closing references found", stdout)

    def test_unresolvable_base_exits_2(self) -> None:
        # A leading-dash comparison base must not reach git log; the
        # task fails closed instead.
        with (
            patch.object(
                task_runner,
                "comparison_base",
                return_value=("--output=/tmp/pwned", False, False),
            ),
            patch.object(
                task_runner.git_base,
                "resolve_revision_commit",
                return_value=None,
            ) as resolve,
        ):
            code, _stdout, stderr = _run_non_closing(
                {"GITHUB_EVENT_NAME": "pull_request", "PR_TITLE": "clean"}
            )
        resolve.assert_called_once()
        self.assertEqual(2, code)
        self.assertIn("does not resolve to a commit", stderr)

    def test_merge_group_without_title_checks_commits(self) -> None:
        code, stdout, _stderr = _run_non_closing(
            {
                "GITHUB_EVENT_NAME": "merge_group",
                "COMMIT_MESSAGES": '["fixes #9"]',
            }
        )
        self.assertEqual(1, code)
        self.assertIn("::error::", stdout)

    def test_empty_commit_messages_array_exits_2(self) -> None:
        code, _stdout, stderr = _run_non_closing({"COMMIT_MESSAGES": "[]"})
        self.assertEqual(2, code)
        self.assertIn("empty array", stderr)

    def test_pr_title_violation_exits_1(self) -> None:
        code, stdout, _stderr = _run_non_closing(
            {
                "GITHUB_EVENT_NAME": "pull_request",
                "PR_TITLE": "fixes #12",
                "COMMIT_MESSAGES": '["related to #1"]',
            }
        )
        self.assertEqual(1, code)
        self.assertIn("PR title", stdout)
        self.assertIn("#12", stdout)

    def test_pr_body_violation_exits_1(self) -> None:
        code, stdout, _stderr = _run_non_closing(
            {
                "GITHUB_EVENT_NAME": "pull_request",
                "PR_TITLE": "clean",
                "PR_BODY": "Body text\n\nresolves #77\n",
                "COMMIT_MESSAGES": '["related to #1"]',
            }
        )
        self.assertEqual(1, code)
        self.assertIn("PR body", stdout)
        self.assertIn("#77", stdout)

    def test_comparison_base_failure_exits_2(self) -> None:
        with patch.object(
            task_runner,
            "comparison_base",
            side_effect=task_runner.TaskError("no comparison base resolved"),
        ):
            code, _stdout, stderr = _run_non_closing(
                {"GITHUB_EVENT_NAME": "pull_request", "PR_TITLE": "clean"}
            )
        self.assertEqual(2, code)
        self.assertIn("no comparison base", stderr)

    def test_non_utf8_commit_output_exits_2(self) -> None:
        with (
            patch.object(
                task_runner,
                "comparison_base",
                return_value=("base-sha", False, True),
            ),
            patch.object(
                task_runner.git_base,
                "resolve_revision_commit",
                return_value="resolved-sha",
            ),
            patch.object(
                task_runner.subprocess,
                "run",
                return_value=_completed_bytes(stdout=b"bad \xff\xfe bytes\x00"),
            ),
        ):
            code, _stdout, stderr = _run_non_closing(
                {"GITHUB_EVENT_NAME": "pull_request", "PR_TITLE": "clean"}
            )
        self.assertEqual(2, code)
        self.assertIn("UTF-8", stderr)


class LineEndingsAndFormatCharactersTests(unittest.TestCase):
    def test_every_line_ending_normalizes(self) -> None:
        for ending in check_non_closing._LINE_ENDINGS:
            with self.subTest(ending=repr(ending)):
                text = f"fixes{ending}#1"
                result = check_non_closing.check_references(body=text)
                self.assertFalse(result.is_valid, repr(ending))

    def test_invisible_format_characters_drop_to_no_whitespace(self) -> None:
        # Cf characters are dropped, so keyword+Cf+reference normalizes
        # to keyword+reference, which the wide match still catches
        # (zero whitespace is allowed between keyword and reference).
        for char in ("\u00ad", "\u2060", "\u200b", "\ufeff"):
            with self.subTest(char=repr(char)):
                text = f"fixes{char}#1"
                result = check_non_closing.check_references(body=text)
                self.assertFalse(result.is_valid, repr(char))

    def test_invisible_format_character_with_real_space_still_matches(self) -> None:
        # An ASCII space remains after Cf chars drop, so the wide match
        # still fires between the keyword and the reference.
        for char in ("\u00ad", "\u2060", "\u200b", "\ufeff"):
            with self.subTest(char=repr(char)):
                text = f"fixes {char}#1"
                result = check_non_closing.check_references(body=text)
                self.assertFalse(result.is_valid, repr(char))


class RenderedTextPassTests(unittest.TestCase):
    def test_markup_hidden_adjacency_rejected(self) -> None:
        for text in (
            "fixes **#12**",
            "fixes _#12_",
            "fixes __#12__",
            "fixes ~~#12~~",
            "fixes `#12` for the thing",
            "fixes<br>#12",
            "fixes<b>#12</b>",
            "fixes**: #12**",
        ):
            with self.subTest(text=text):
                self.assertFalse(_check(body=text).is_valid, text)

    def test_multi_line_tags_rejected(self) -> None:
        for text in (
            "fixes <!--\nnote\n-->#123",
            "fixes <img\nsrc=x>#123",
            "fixes <span\nclass=x>#123</span>",
            "fixes <!-- multi\nline\ncomment --> #123",
        ):
            with self.subTest(text=repr(text)):
                self.assertFalse(_check(body=text).is_valid, repr(text))

    def test_tag_splitting_keyword_rejected(self) -> None:
        for text in (
            "fix<!-- -->es #1",
            "fixes #<wbr>1",
            "fixes #<span></span>1",
            "fix<b></b>es #1",
        ):
            with self.subTest(text=text):
                self.assertFalse(_check(body=text).is_valid, text)

    def test_link_and_autolink_references_rejected(self) -> None:
        for text in (
            "fixes [#1](https://example.com)",
            "fixes [#1](https://github.com/o/r/issues/1)",
            "fixes <https://github.com/o/r/issues/1>",
            "fixes <https://www.github.com:443/o/r/pull/9>",
        ):
            with self.subTest(text=text):
                self.assertFalse(_check(body=text).is_valid, text)

    def test_tag_removal_is_linear_on_adversarial_input(self) -> None:
        # A field of only "<" must not cause quadratic work.
        text = "fixes " + "<" * 20000
        self.assertTrue(_check(body=text).is_valid)

    def test_unmatched_less_than_does_not_hide_closing_reference(self) -> None:
        # An unmatched "<" must buffer the remainder of the text rather
        # than drop it, so a closing reference that follows (behind
        # Markdown emphasis or an HTML entity) is still recognized.
        # A subsequent closed tag or HTML comment must not retroactively
        # discard preceding buffered spans, and a stray "<" followed
        # later by a stray ">" must not treat the span between them as
        # a tag.
        for text in (
            "a < b\n\nfixes **#123**",
            "a < b\n\nfixes &#35;123",
            '<img alt="fixes &#35;123"',
            "a < b\n\nfixes **#123**\n\n<br>",
            "a < b\n\nfixes **#123**\n\n<code>...</code>",
            "a < b\n\nfixes **#123**\n\n<!-- -->",
            "a < b\n\nfixes &#35;123\n\n<br>",
            '<img alt="fixes &#35;123"\n\n<br>',
            "a < b fixes **#123** and x > y",
            "1 < 2 and fixes **#123** and 3 > 2",
        ):
            with self.subTest(text=text):
                self.assertFalse(_check(body=text).is_valid, text)

    def test_closed_tag_attribute_entity_references_rejected(self) -> None:
        # Validly-closed tags with entity-encoded closing references in
        # attribute text must not be dropped before entity unescaping runs.
        for text in (
            '<img alt="fixes &#35;123">',
            '<img alt="fixes &num;123">',
            '<img alt="fixes &#x23;123">',
            '<img alt="fixes **&#35;123**">',
            '<a href="https://example.com" title="fixes &#35;123">link</a>',
            "<img alt='fixes &#35;123'>",
            "<img alt=fixes&#35;123>",
            "<img alt=fixes&num;123>",
            "<img alt=fixes&#x23;123>",
            "<a href=https://example.com title=resolves&#35;456>link</a>",
            '<img alt=val"fixes&#35;123>',
            "<img alt=val'fixes&#35;123>",
            "<img alt=val=fixes&#35;123>",
            "<img alt=fixes`&#35;123>",
            '<img alt=fixes&#35;123"val>',
            "<img alt=fixes&#35;123'val>",
            "<img alt=fixes&#35;123=val>",
            "<img alt=fixes&#35;123`val>",
            '<img alt=x="fixes &#35;123">',
            "<img alt=x='fixes &#35;123'>",
            '<img alt=x="fixes &num;123">',
            "<img alt=x='fixes &num;123'>",
            '<img alt=x="fixes &#x23;123">',
            "<img alt=x='fixes &#x23;123'>",
        ):
            with self.subTest(text=text):
                self.assertFalse(_check(body=text).is_valid, text)

    def test_unquoted_attribute_embedded_less_than_closing_references_rejected(
        self,
    ) -> None:
        # An embedded "<" inside an unquoted attribute value must not
        # split off a trailing, attribute-free pseudo-tag that gets
        # silently discarded whole (finding N1 from the review of
        # PR #1062).
        for text in (
            "<img alt=x<fixes&#35;123>",
            "<img alt=x<fixes#123>",
            "<img alt=x<fixes&num;123>",
            "<img alt=x<fixes&#x23;123>",
            "<a href=https://example.com/item<closes&#35;456>link</a>",
            "<a href=https://example.com/item<resolves#789>link</a>",
            "<img alt=x<y<fixes&#35;123>>",
            "<img alt=x<a<fixes&#35;123>>",
            "<img alt=x<y<fixes#123>>",
            "<img alt=x<y<fixes&num;123>>",
            "<img alt=x<y<fixes&#x23;123>>",
            "<img alt=x<y<z<fixes&#35;123>>>",
            "<a href=https://example.com/item<sub<closes&#35;456>>link</a>",
            "<a href=https://example.com/item<sub<resolves#789>>link</a>",
            "<img alt=x<y>z<fixes&#35;123>>",
            "<img alt=x<y>z<fixes&#35;123>",
            "<img alt=x<y>z<fixes&#35;123 href=w>",
            "<img alt=x<y>z<fixes&num;123 href=w>",
            "<img alt=x<y>z<fixes&#x23;123 href=w>",
            "<img alt=x<y>z<fixes&#35;123 href='w'>",
            '<img alt=x<y>z<fixes&#35;123 href="w">',
            "<img alt=x<y>z<fixes#123>>",
            "<img alt=x<y>z<fixes&num;123>>",
            "<img alt=x<y>z<fixes&#x23;123>>",
            "<a href=https://example.com/item<tag>sub<closes&#35;456>>link</a>",
            "<a href=https://example.com/item<tag>sub<closes&#35;456>link</a>",
            "<a href=https://example.com/item<tag>sub<resolves#789>>link</a>",
            "<img alt=x<fixes&#35;123",
            "<img alt=x<fixes#123",
            "<img alt=x<fixes&num;123",
            "<img alt=x<fixes&#x23;123",
            "<img alt=x<y<fixes&#35;123",
            "<img alt=x<y<fixes#123",
            "<a href=https://example.com/item<closes&#35;456",
            "<a href=https://example.com/item<resolves#789",
        ):
            with self.subTest(text=text):
                self.assertFalse(_check(body=text).is_valid, text)

        # Content following the triggering span (plain text and subsequent
        # legitimate HTML tags) must resume normal tag stripping immediately
        # after the unmatched ">": the closing reference is still rejected,
        # and subsequent tags are correctly tag-stripped rather than leaked
        # as raw markup.
        for text in (
            "<img alt=x<fixes&#35;123> trailing text <p>legit</p>",
            "<img alt=x<fixes#123> trailing text <p>legit</p>",
            "<img alt=x<y<fixes&#35;123>> trailing text <p>legit</p>",
            "<a href=https://example.com/item<closes&#35;456>link <p>legit</p>",
        ):
            with self.subTest(trailing=text):
                self.assertFalse(_check(body=text).is_valid, text)
                stripped = check_non_closing._strip_tags(text)
                self.assertNotIn("<p>", stripped, text)
                self.assertNotIn("</p>", stripped, text)
                self.assertIn("legit", stripped, text)

    def test_unquoted_attribute_embedded_less_than_without_closing_reference_is_valid(
        self,
    ) -> None:
        # Benign content containing an embedded "<" inside an unquoted
        # attribute value without a closing reference must remain valid.
        # This exercises single embedded "<", multiple nested "<",
        # intervening closed tags, unbalanced bracket counts (locking
        # in suppression-state reset), and subsequent legitimate tags.
        for text in (
            "<img alt=x<y> some benign text",
            "<img alt=x<y> benign text <p>legit</p>",
            "<a href=https://example.com/item<param>link</a>",
            "<img alt=x<y<z>> some benign text",
            "<img alt=x<y<z>> benign text <p>legit</p>",
            "<img alt=x<y>z<w> benign text",
            "<img alt=x<y>z<w> benign text <p>legit</p>",
            "<img alt=x<y benign text",
            "<img alt=x<y<z> benign text",
            "<img alt=x<y>> benign text",
            "<img alt=x<y>> benign text <p>legit</p>",
            "<img alt=x<y> related to #123",
            "<img alt=x<y<z>> issue #456",
            "<img alt=x<y>z<benign&#35;token href=w>",
        ):
            with self.subTest(text=text):
                self.assertTrue(_check(body=text).is_valid, text)

        # For cases with subsequent legitimate tags, verify that tag
        # stripping still functions correctly once suppression terminates.
        for text in (
            "<img alt=x<y> trailing text <p>legit</p>",
            "<img alt=x<y<z>> trailing text <p>legit</p>",
            "<img alt=x<y>z<w> trailing text <p>legit</p>",
            "<img alt=x<y>> trailing text <p>legit</p>",
        ):
            with self.subTest(trailing=text):
                stripped = check_non_closing._strip_tags(text)
                self.assertNotIn("<p>", stripped, text)
                self.assertNotIn("</p>", stripped, text)
                self.assertIn("legit", stripped, text)

    def test_attribute_separator_markup_rejected(self) -> None:
        # A genuine separator tag that follows an embedded "<" inside an
        # unquoted attribute value (e.g. the "<b>" in
        # "<img alt=fixes<b>#123>") must still be recognized and
        # stripped as its own tag, rather than leaked into the rendered
        # text as literal markup that breaks adjacency between the
        # keyword and the reference (regression reported in #1184,
        # reintroduced by the embedded-"<" fix for #1077/PR #1091).
        # Similarly, a genuine separator tag that follows a word character
        # in an attribute value must not let the word character merge with
        # a subsequent keyword across the stripped tag (e.g.
        # "<img alt=x<b>fixes&#35;123>").
        for text in (
            "<img alt=fixes<b>&#35;123>",
            "<img alt=fixes<b>#123>",
            "<img alt=fixes<i>&#35;123>",
            "<img alt=closes<b>&#35;7>",
            "<img alt=fixes<span>#123>",
            "<img alt=fixes<br>#123>",
            '<img alt="fixes<b>#123">',
            "<img alt=x<b>fixes&#35;123>",
            "<img alt=x<b>fixes#123>",
            "<img alt=x<b>fixes&#35;123</b>>",
            "<img alt=x<b>fixes#123</b>>",
            "<img alt=x<i>fixes&#35;123>",
            "<img alt=x<br>fixes#123>",
            "<img alt=x<span>fixes&#35;123>",
        ):
            with self.subTest(text=text):
                self.assertFalse(_check(body=text).is_valid, text)

    def test_entity_hidden_adjacency_rejected(self) -> None:
        for text in (
            "fixes&nbsp;#12",
            "fixes&#32;#12",
            "fixes&#x20;#12",
            "fixes &#35;12",
        ):
            with self.subTest(text=text):
                self.assertFalse(_check(body=text).is_valid, text)

    def test_plain_permitted_text_still_passes_rendered_pass(self) -> None:
        for text in (
            "related to #1",
            "fixes the bug in the parser",
            "see [#1](https://example.com/nothing)",
            "<img alt=diagram src=https://example.com/arch.png>",
            '<img alt=x="diagram" src=https://example.com/arch.png>',
            "<img alt=x='diagram' src=https://example.com/arch.png>",
            "<a href=https://example.com>link</a>",
        ):
            with self.subTest(text=text):
                self.assertTrue(_check(body=text).is_valid, text)


class CombinatorialAttributeSeparatorMarkupTests(unittest.TestCase):
    """Generated matrix covering #1217's attribute/separator failure class.

    ``test_attribute_separator_markup_rejected`` above hand-picks a
    handful of strings that reproduce the #1184 regression (a genuine
    separator tag following a word character inside an attribute value
    must not let that word character merge with a keyword on the far
    side of the stripped tag, e.g. ``<img alt=x<b>fixes&#35;123>``).
    Each prior fix round patched one reported string while leaving
    neighboring container/separator/encoding combinations unverified,
    so a new failure mode could reappear on an untested combination.
    This class generates the Cartesian product of the same dimensions
    instead of hand-picking strings, so a future change to
    ``_strip_tags`` that reopens the merge on any one combination fails
    a generated case immediately.

    Every case embeds a ``<`` inside the ``alt`` attribute value to
    trigger ``_strip_tags``'s flush-and-reevaluate path (see its
    docstring): the attribute opens a tag span, a second ``<`` (the
    separator) arrives before that span closes, the buffered prefix is
    flushed, and the separator is then re-parsed as its own tag. Only
    genuine tag/comment separators are used here -- unlike
    ``PermittedReferencesTests`` and
    ``WideReferenceGrammarTests.test_non_matching_prefixes_still_valid``,
    an empty or whitespace-only separator never reaches that flush
    path: a word-character prefix glued directly to the keyword with no
    intervening ``<`` forms a different, longer word (e.g. ``xfixes``)
    and is correctly valid, not a bypass, so it is intentionally
    excluded from this matrix rather than asserted as a violation.
    """

    _CONTAINERS = (
        "<img alt={value}>",
        '<img alt="{value}">',
        "<img alt='{value}'>",
    )
    _PREFIXES = ("", "x", "x ")
    _KEYWORDS = ("fixes", "closes", "resolves")
    _SEPARATORS = (
        "<b>",
        "</b>",
        "<b></b>",
        "<i>",
        "<br>",
        "<span>",
        "<strong>",
        "<em>",
        "<!-- comment -->",
        "<img src=x>",
    )
    _REFERENCES = ("#123", "&#35;123", "&num;123", "&#x23;123")

    def test_combinatorial_attribute_separator_markup(self) -> None:
        count = 0
        for container, prefix, keyword, sep, ref in itertools.product(
            self._CONTAINERS,
            self._PREFIXES,
            self._KEYWORDS,
            self._SEPARATORS,
            self._REFERENCES,
        ):
            payload = container.format(value=f"{prefix}{sep}{keyword}{ref}")
            count += 1
            with self.subTest(payload=payload):
                self.assertFalse(
                    _check(body=payload).is_valid,
                    f"Expected non-closing check to reject adversarial "
                    f"payload: {payload!r}",
                )
        self.assertGreater(count, 1000)


class CombinatorialPlainTextSeparatorMarkupTests(unittest.TestCase):
    """Generated matrix covering the gap recorded in #1249.

    ``CombinatorialAttributeSeparatorMarkupTests`` above wraps every
    payload in an attribute container (``<img alt=...>``), so the
    outer ``<img ...`` tag is always still open when the embedded
    separator tag's ``<`` arrives, which routes every case through
    ``_strip_tags``'s flush-and-reevaluate path and its unconditional
    separator. The plain-text form -- the same prefix, separator,
    keyword, and reference with no wrapping attribute container, for
    example ``x<b>fixes&#35;123`` -- never opens an outer span, so the
    separator tag is instead removed by the ordinary clean-close path.
    Before the ``separate_tags`` rendering pass was added to
    ``_strip_tags``/``_render_text``, that path dropped the tag with no
    separator, letting an entity-encoded reference's prefix merge into
    a non-matching word (e.g. ``xfixes#123``) while the literal-``#``
    form stayed caught by the raw-text pass, since the un-stripped
    separator tag's ``<``/``>`` are themselves non-word characters
    there. This class generates the same prefix/keyword/separator/
    reference Cartesian product without the attribute wrapper, so a
    regression that drops the ``separate_tags`` pass or narrows it back
    to only the nested flush case fails a generated case immediately.
    """

    _PREFIXES = CombinatorialAttributeSeparatorMarkupTests._PREFIXES
    _KEYWORDS = CombinatorialAttributeSeparatorMarkupTests._KEYWORDS
    _SEPARATORS = CombinatorialAttributeSeparatorMarkupTests._SEPARATORS
    _REFERENCES = CombinatorialAttributeSeparatorMarkupTests._REFERENCES

    def test_combinatorial_plain_text_separator_markup(self) -> None:
        count = 0
        for prefix, keyword, sep, ref in itertools.product(
            self._PREFIXES,
            self._KEYWORDS,
            self._SEPARATORS,
            self._REFERENCES,
        ):
            payload = f"{prefix}{sep}{keyword}{ref}"
            count += 1
            with self.subTest(payload=payload):
                self.assertFalse(
                    _check(body=payload).is_valid,
                    f"Expected non-closing check to reject adversarial "
                    f"payload: {payload!r}",
                )
        self.assertGreater(count, 300)


class WideReferenceGrammarTests(unittest.TestCase):
    def test_pull_request_urls_rejected(self) -> None:
        for text in (
            "fixes https://github.com/octo-org/octo-repo/pull/4",
            "fixes https://github.com/octo-org/octo-repo/pull/4#issuecomment-9",
            "fixes https://www.github.com/octo-org/octo-repo/issues/1",
            "fixes https://github.com:443/octo-org/octo-repo/issues/1",
            "closes#1",
            "closes:#1",
            "fixes : #1",
            "fixes :#1",
            "FIXES   #1",
        ):
            with self.subTest(text=text):
                self.assertFalse(_check(body=text).is_valid, text)

    def test_non_matching_prefixes_still_valid(self) -> None:
        for text in ("prefixes #1", "affixes #2", "closedown #3"):
            with self.subTest(text=text):
                self.assertTrue(_check(body=text).is_valid, text)


if __name__ == "__main__":
    unittest.main()
