#!/usr/bin/env python3
"""Unit tests for scripts/check_markdown_emphasis_style.py."""

from __future__ import annotations

import contextlib
import io
import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

if __package__:
    from scripts import check_markdown_emphasis_style as checker
else:
    import check_markdown_emphasis_style as checker


class LineSpansNegativeTests(unittest.TestCase):
    """Spans that must be flagged as MD049 violations."""

    def test_simple_asterisk_emphasis(self) -> None:
        self.assertEqual(
            [(1, "*emphasis*", "_emphasis_")],
            checker._line_spans("*emphasis*"),
        )

    def test_mid_sentence_asterisk_emphasis(self) -> None:
        self.assertEqual(
            [(11, "*word*", "_word_")],
            checker._line_spans("Text with *word* emphasized"),
        )

    def test_multiple_spans_on_one_line(self) -> None:
        self.assertEqual(
            [(1, "*one*", "_one_"), (11, "*two*", "_two_")],
            checker._line_spans("*one* and *two*"),
        )

    def test_asterisk_across_punctuation(self) -> None:
        self.assertEqual(
            [(8, "*world*", "_world_")],
            checker._line_spans("Hello, *world*!"),
        )

    def test_emphasis_inside_heading(self) -> None:
        self.assertEqual(
            [(16, "*emphasis*", "_emphasis_")],
            checker._line_spans("# Heading with *emphasis*"),
        )

    def test_emphasis_inside_blockquote(self) -> None:
        self.assertEqual(
            [(3, "*quoted emphasis*", "_quoted emphasis_")],
            checker._line_spans("> *quoted emphasis*"),
        )

    def test_emphasis_inside_table_cell(self) -> None:
        # Unlike MD013, MD049 is not exempt inside a GFM table cell:
        # markdownlint still parses the cell content as inline Markdown.
        self.assertEqual(
            [(3, "*a*", "_a_")],
            checker._line_spans("| *a* | b |"),
        )

    def test_emphasis_inside_link_text(self) -> None:
        self.assertEqual(
            [(2, "*link text*", "_link text_")],
            checker._line_spans("[*link text*](https://example.com)"),
        )

    def test_emphasis_wrapping_nested_strong(self) -> None:
        # The outer single-asterisk pair is flagged; the nested
        # double-asterisk strong span is MD050's concern, not MD049's.
        line = "*emphasis with **strong** inside*"
        self.assertEqual(
            [(1, line, "_emphasis with **strong** inside_")],
            checker._line_spans(line),
        )

    def test_unmatched_lone_asterisk_before_emphasis_is_ignored(self) -> None:
        self.assertEqual(
            [(15, "*then*", "_then_")],
            checker._line_spans("2 * 3 = 6 and *then* more"),
        )


class LineSpansPositiveTests(unittest.TestCase):
    """Spans or lines that must NOT be flagged."""

    def test_underscore_emphasis_is_already_compliant(self) -> None:
        self.assertEqual([], checker._line_spans("_emphasis_"))

    def test_strong_emphasis_is_not_md049(self) -> None:
        self.assertEqual([], checker._line_spans("**strong text**"))

    def test_strong_emphasis_with_underscores_is_not_md049(self) -> None:
        self.assertEqual([], checker._line_spans("__strong text__"))

    def test_inline_code_span_asterisks_are_ignored(self) -> None:
        self.assertEqual([], checker._line_spans("`*test*` and `*`"))

    def test_list_bullet_asterisk_is_not_emphasis(self) -> None:
        # Followed by whitespace, so it cannot open emphasis -- no
        # special-case list-marker handling is needed.
        self.assertEqual([], checker._line_spans("* list item"))

    def test_escaped_asterisks_are_literal(self) -> None:
        self.assertEqual([], checker._line_spans(r"\*literal\*"))

    def test_intraword_asterisk_both_sides_is_exempt(self) -> None:
        self.assertEqual([], checker._line_spans("some*word*here"))

    def test_intraword_asterisk_left_side_only_is_exempt(self) -> None:
        self.assertEqual([], checker._line_spans("some*word* here"))

    def test_intraword_asterisk_right_side_only_is_exempt(self) -> None:
        self.assertEqual([], checker._line_spans("some *word*here"))

    def test_asterisk_followed_by_space_cannot_open(self) -> None:
        self.assertEqual([], checker._line_spans("* not emphasis *"))

    def test_underscore_intraword_is_not_emphasis_at_all(self) -> None:
        self.assertEqual([], checker._line_spans("words_like_this_one"))

    def test_lone_asterisk_surrounded_by_spaces_is_ignored(self) -> None:
        self.assertEqual([], checker._line_spans("Price is $5 * 3 = $15"))

    def test_triple_asterisk_is_a_known_difference_not_detected(self) -> None:
        # Documented known difference (module docstring): the combined
        # strong+emphasis triple-asterisk run is not detected here.
        self.assertEqual([], checker._line_spans("***strong emphasis***"))

    def test_plain_text_is_ignored(self) -> None:
        self.assertEqual([], checker._line_spans("plain text"))

    def test_empty_line_is_ignored(self) -> None:
        self.assertEqual([], checker._line_spans(""))


class FindViolationsTests(unittest.TestCase):
    def test_fenced_code_block_asterisks_are_ignored(self) -> None:
        text = "```text\n*emphasis inside fence*\n```\n"
        self.assertEqual([], checker.find_violations(text))

    def test_tilde_fenced_code_block_asterisks_are_ignored(self) -> None:
        text = "~~~text\n*emphasis inside tilde fence*\n~~~\n"
        self.assertEqual([], checker.find_violations(text))

    def test_frontmatter_is_excluded(self) -> None:
        text = "---\ntags: [*anchor]\n---\n\n*real emphasis*\n"
        violations = checker.find_violations(text)
        self.assertEqual([(5, "*real emphasis*")], violations)

    def test_multiple_violating_lines_are_all_reported(self) -> None:
        text = "*first*\ngood line\n*second*\n"
        violations = checker.find_violations(text)
        self.assertEqual([(1, "*first*"), (3, "*second*")], violations)

    def test_non_violating_file_reports_no_violations(self) -> None:
        text = "# Heading\n\n_emphasis_ and **strong** text.\n"
        self.assertEqual([], checker.find_violations(text))


class CheckTests(unittest.TestCase):
    def test_check_reports_violation_with_column_and_replacement(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            md_path = Path(tmp) / "bad.md"
            md_path.write_text("Text with *word* emphasis.\n", encoding="utf-8")
            with contextlib.redirect_stderr(io.StringIO()) as captured_err:
                exit_code = checker.check([str(md_path)])
            self.assertEqual(1, exit_code)
            message = captured_err.getvalue()
            self.assertIn("MD049", message)
            self.assertIn("bad.md:1:11:", message)
            self.assertIn("'*word*'", message)
            self.assertIn("'_word_'", message)

    def test_check_passes_clean_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            md_path = Path(tmp) / "good.md"
            md_path.write_text(
                "# Heading\n\n_emphasis_ and **strong** text.\n", encoding="utf-8"
            )
            with contextlib.redirect_stdout(io.StringIO()):
                exit_code = checker.check([str(md_path)])
            self.assertEqual(0, exit_code)

    def test_check_ignores_non_markdown_files(self) -> None:
        with contextlib.redirect_stdout(io.StringIO()):
            exit_code = checker.check(["dummy_file.txt"])
        self.assertEqual(0, exit_code)

    def test_check_with_no_files_scans_repo_root(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            (tmp_path / "good.md").write_text(
                "# Heading\n\n_emphasis_ text.\n", encoding="utf-8"
            )
            with (
                mock.patch.object(checker, "REPO_ROOT", tmp_path),
                contextlib.redirect_stdout(io.StringIO()) as captured_out,
            ):
                exit_code = checker.check(None)
            self.assertEqual(0, exit_code)
            self.assertIn("1 Markdown file(s) OK.", captured_out.getvalue())

    def test_check_with_no_files_when_repo_has_no_markdown_reports_ok(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with (
                mock.patch.object(checker, "REPO_ROOT", Path(tmp)),
                contextlib.redirect_stdout(io.StringIO()) as captured_out,
            ):
                exit_code = checker.check(None)
            self.assertEqual(0, exit_code)
            self.assertIn("No Markdown files to check.", captured_out.getvalue())

    def test_check_reports_unreadable_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            missing_path = Path(tmp) / "missing.md"
            with contextlib.redirect_stderr(io.StringIO()) as captured_err:
                exit_code = checker.check([str(missing_path)])
            self.assertEqual(1, exit_code)
            self.assertIn("cannot read file", captured_err.getvalue())

    def test_check_reports_non_utf8_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bad_path = Path(tmp) / "invalid_utf8.md"
            bad_path.write_bytes(b"\xff\xfe\x00\x00")
            with contextlib.redirect_stderr(io.StringIO()) as captured_err:
                exit_code = checker.check([str(bad_path)])
            self.assertEqual(1, exit_code)
            self.assertIn("cannot read file", captured_err.getvalue())

    def test_check_with_no_files_ignores_excluded_paths(self) -> None:
        """All four ``_DEFAULT_EXCLUDE`` locations are skipped by check(None).

        Violating files under ``.agents/``, ``.claude/``,
        ``.github/pull_request_template.md``, and ``validator/vendor/`` are
        silently ignored, while a violation in a standard subdirectory is
        still reported.
        """
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            excluded_paths = [
                tmp_path / ".agents" / "skills" / "ignored.md",
                tmp_path / ".claude" / "ignored.md",
                tmp_path / ".github" / "pull_request_template.md",
                tmp_path / "validator" / "vendor" / "ignored.md",
            ]
            for excluded_path in excluded_paths:
                excluded_path.parent.mkdir(parents=True, exist_ok=True)
                excluded_path.write_text("*ignored*\n", encoding="utf-8")

            (tmp_path / "good.md").write_text(
                "# Heading\n\n_emphasis_ text.\n", encoding="utf-8"
            )
            docs_dir = tmp_path / "docs"
            docs_dir.mkdir()
            bad_path = docs_dir / "bad.md"
            bad_path.write_text("*bad emphasis*\n", encoding="utf-8")

            with (
                mock.patch.object(checker, "REPO_ROOT", tmp_path),
                contextlib.redirect_stderr(io.StringIO()) as captured_err,
            ):
                exit_code = checker.check(None)

            self.assertEqual(1, exit_code)
            self.assertIn("docs/bad.md:1:", captured_err.getvalue())
            for excluded_path in excluded_paths:
                relative = excluded_path.relative_to(tmp_path).as_posix()
                self.assertNotIn(relative, captured_err.getvalue())

    def test_default_exclude_matches_pre_commit_config(self) -> None:
        """``_DEFAULT_EXCLUDE`` must match the hook's ``exclude:`` regex.

        The ``check-markdown-emphasis-style`` hook's ``exclude:`` pattern
        in ``.pre-commit-config.yaml`` and ``_DEFAULT_EXCLUDE`` in
        ``check_markdown_emphasis_style.py`` are two unlinked copies of
        the same regex. This test keeps them from drifting apart.
        """
        config_path = checker.REPO_ROOT / ".pre-commit-config.yaml"
        self.assertTrue(config_path.is_file(), f"{config_path} does not exist")
        text = config_path.read_text(encoding="utf-8")
        match = re.search(
            r"- id:\s*check-markdown-emphasis-style\s*\n(?:(?!\s*- id:)[ \t]+[^\n]+\n)*?[ \t]+exclude:\s*(.+)$",
            text,
            re.MULTILINE,
        )
        self.assertIsNotNone(
            match,
            "Hook check-markdown-emphasis-style or its exclude pattern not "
            "found in pre-commit config",
        )
        assert match is not None
        hook_exclude = match.group(1).strip().strip("'\"")
        self.assertEqual(checker._DEFAULT_EXCLUDE.pattern, hook_exclude)

    def test_check_with_mixed_violating_and_clean_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bad_path = Path(tmp) / "bad.md"
            bad_path.write_text("*bad emphasis*\n", encoding="utf-8")
            good_path = Path(tmp) / "good.md"
            good_path.write_text("_clean_ text.\n", encoding="utf-8")

            with (
                mock.patch.object(
                    checker, "find_violations", wraps=checker.find_violations
                ) as mock_find,
                contextlib.redirect_stderr(io.StringIO()) as captured_err,
            ):
                exit_code = checker.check([str(bad_path), str(good_path)])

            self.assertEqual(1, exit_code)
            self.assertIn("MD049", captured_err.getvalue())
            self.assertEqual(2, mock_find.call_count)

    def test_check_with_relative_path_from_subdirectory_reports_repo_root_relative_path(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_repo = Path(tmp)
            subdir = tmp_repo / "docs" / "sub"
            subdir.mkdir(parents=True)
            bad_path = subdir / "bad.md"
            bad_path.write_text("*bad emphasis*\n", encoding="utf-8")
            orig_cwd = Path.cwd()
            try:
                os.chdir(subdir)
                with (
                    mock.patch.object(checker, "REPO_ROOT", tmp_repo),
                    contextlib.redirect_stderr(io.StringIO()) as captured_err,
                ):
                    exit_code = checker.check(["bad.md"])
            finally:
                os.chdir(orig_cwd)
            self.assertEqual(1, exit_code)
            self.assertIn("docs/sub/bad.md:1:", captured_err.getvalue())


class HelperTests(unittest.TestCase):
    """Direct tests of the module's internal helpers."""

    def test_escaped_mask_marks_character_after_backslash(self) -> None:
        self.assertEqual(
            [False, True, False],
            checker._escaped_mask(r"\*x"),
        )

    def test_escaped_mask_handles_double_backslash(self) -> None:
        # The second backslash is escaped (literal); the following '*'
        # is not escaped, so it remains a real delimiter candidate.
        self.assertEqual(
            [False, True, False],
            checker._escaped_mask("\\\\*"),
        )

    def test_code_span_mask_matches_equal_length_backtick_runs(self) -> None:
        line = "``a*b``"
        mask = checker._code_span_mask(line, checker._escaped_mask(line))
        self.assertTrue(all(mask))

    def test_code_span_mask_unmatched_backtick_is_not_masked(self) -> None:
        line = "`unterminated"
        mask = checker._code_span_mask(line, checker._escaped_mask(line))
        self.assertFalse(any(mask))

    def test_is_punctuation_covers_ascii_punctuation(self) -> None:
        for character in "!\"#%&'()*,-./:;?@[\\]_{}|":
            with self.subTest(character=character):
                self.assertTrue(checker._is_punctuation(character))

    def test_is_punctuation_false_for_letters_and_digits(self) -> None:
        for character in "aZ0":
            with self.subTest(character=character):
                self.assertFalse(checker._is_punctuation(character))

    def test_is_whitespace_true_for_boundary(self) -> None:
        self.assertTrue(checker._is_whitespace(None))


class MainTests(unittest.TestCase):
    def test_help_exits_zero(self) -> None:
        with (
            self.assertRaises(SystemExit) as raised,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            checker.main(["--help"])
        self.assertEqual(0, raised.exception.code)

    def test_positional_file_arguments_are_accepted(self) -> None:
        with contextlib.redirect_stdout(io.StringIO()):
            exit_code = checker.main(["dummy_file.txt"])
        self.assertEqual(0, exit_code)

    def test_main_with_no_arguments_invokes_check_none(self) -> None:
        with (
            mock.patch.object(checker, "check", return_value=0) as mock_check,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            exit_code = checker.main([])
        self.assertEqual(0, exit_code)
        mock_check.assert_called_once_with(None)

    def test_unknown_flag_is_rejected(self) -> None:
        with (
            self.assertRaises(SystemExit) as raised,
            contextlib.redirect_stderr(io.StringIO()),
        ):
            checker.main(["--bogus-flag"])
        self.assertEqual(2, raised.exception.code)


if __name__ == "__main__":
    unittest.main()
