#!/usr/bin/env python3
"""Unit tests for scripts/check_markdown_ol_prefix.py."""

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
    from scripts import check_markdown_ol_prefix as checker
else:
    import check_markdown_ol_prefix as checker


class FindViolationsNegativeTests(unittest.TestCase):
    """Lines that must be flagged as MD029 violations."""

    def test_isolated_non_one_prefix(self) -> None:
        text = "2. Should have started with 1\n"
        violations = checker.find_violations(text)
        self.assertEqual([(1, "2. Should have started with 1")], violations)

    def test_interrupted_ordered_list_by_paragraph(self) -> None:
        text = (
            "1. First step\n"
            "2. Second step\n"
            "\n"
            "Intervening explanatory paragraph.\n"
            "\n"
            "4. Fourth step\n"
        )
        violations = checker.find_violations(text)
        self.assertEqual([(6, "4. Fourth step")], violations)

    def test_non_consecutive_ordered_list(self) -> None:
        text = "1. a\n3. b\n5. c\n"
        violations = checker.find_violations(text)
        self.assertEqual([(2, "3. b"), (3, "5. c")], violations)

    def test_one_style_broken_by_later_increment(self) -> None:
        # Second item locks "one" style (both 1); a later item using 2
        # is still expected to be 1.
        text = "1. a\n1. b\n2. c\n"
        violations = checker.find_violations(text)
        self.assertEqual([(3, "2. c")], violations)

    def test_ordered_style_broken_by_repeated_one(self) -> None:
        # Second item locks "ordered" style (1, 2); a later item
        # repeating 1 is still expected to continue incrementing.
        text = "1. a\n2. b\n1. c\n"
        violations = checker.find_violations(text)
        self.assertEqual([(3, "1. c")], violations)

    def test_single_item_list_not_starting_at_one(self) -> None:
        text = "5. a\n"
        violations = checker.find_violations(text)
        self.assertEqual([(1, "5. a")], violations)

    def test_sole_item_wrong_both_items_flagged_with_ideal_sequence(self) -> None:
        text = "5. a\n6. b\n"
        violations = checker.find_violations(text)
        self.assertEqual([(1, "5. a"), (2, "6. b")], violations)

    def test_blockquote_interrupts_list_even_without_blank_line(self) -> None:
        text = "1. a\n2. b\n> quote\n3. c\n"
        violations = checker.find_violations(text)
        self.assertEqual([(4, "3. c")], violations)

    def test_heading_interrupts_list_even_without_blank_line(self) -> None:
        text = "# Heading\n5. right after heading\n"
        violations = checker.find_violations(text)
        self.assertEqual([(2, "5. right after heading")], violations)

    def test_thematic_break_interrupts_list_even_without_blank_line(self) -> None:
        text = "---\n5. right after break\n"
        violations = checker.find_violations(text)
        self.assertEqual([(2, "5. right after break")], violations)

    def test_bullet_item_followed_by_blank_line_requires_restart_at_one(self) -> None:
        text = "- bullet item\n\n5. right after blank line\n"
        violations = checker.find_violations(text)
        self.assertEqual([(3, "5. right after blank line")], violations)

    def test_bullet_item_interrupts_list_even_without_blank_line(self) -> None:
        text = "- bullet item\n5. right after bullet\n"
        violations = checker.find_violations(text)
        self.assertEqual([(2, "5. right after bullet")], violations)

    def test_ordered_item_after_bullet_marker_line_non_one_is_flagged(self) -> None:
        text = "- bullet item\n3. not one\n4. next\n"
        violations = checker.find_violations(text)
        self.assertEqual([(2, "3. not one"), (3, "4. next")], violations)

    def test_ordered_item_after_bullet_continuation_non_one_is_flagged(self) -> None:
        text = "- bullet item\n  continuation line\n3. not one\n4. next\n"
        violations = checker.find_violations(text)
        self.assertEqual([(3, "3. not one"), (4, "4. next")], violations)

    def test_nested_replace_preserves_outer_list_frame(self) -> None:
        text = (
            "1. Outer item one\n"
            "   - Nested bullet item\n"
            "   1. Nested ordered item\n"
            "5. Outer item two\n"
        )
        violations = checker.find_violations(text)
        self.assertEqual([(4, "5. Outer item two")], violations)

    def test_nested_list_closes_on_dedent_and_restarts_sequencing(self) -> None:
        text = "1. Parent one\n   1. Child one\n   5. Child two\n2. Parent two\n"
        violations = checker.find_violations(text)
        self.assertEqual([(3, "   5. Child two")], violations)

    def test_zero_start_repeated_flags_second_and_third(self) -> None:
        text = "0. a\n0. b\n0. c\n"
        self.assertEqual([(2, "0. b"), (3, "0. c")], checker.find_violations(text))

    def test_lone_zero_item_is_flagged(self) -> None:
        self.assertEqual([(1, "0. a")], checker.find_violations("0. a\n"))

    def test_zero_start_non_consecutive_second_item_flags_second_item(self) -> None:
        text = "0. a\n2. b\n"
        self.assertEqual([(2, "2. b")], checker.find_violations(text))

    def test_delimiter_change_between_dot_and_paren_mis_sequenced_is_flagged(
        self,
    ) -> None:
        text = "1. a\n4) b\n"
        self.assertEqual([(2, "4) b")], checker.find_violations(text))


class FindViolationsPositiveTests(unittest.TestCase):
    """Lines and documents that must NOT be flagged."""

    def test_zero_start_counting_up_is_clean(self) -> None:
        self.assertEqual([], checker.find_violations("0. a\n1. b\n2. c\n"))

    def test_sequential_ordered_list(self) -> None:
        self.assertEqual([], checker.find_violations("1. a\n2. b\n3. c\n"))

    def test_repeated_one_style(self) -> None:
        self.assertEqual([], checker.find_violations("1. a\n1. b\n1. c\n"))

    def test_empty_line_is_ignored(self) -> None:
        self.assertEqual([], checker.find_violations("\n"))

    def test_non_list_line_is_ignored(self) -> None:
        self.assertEqual([], checker.find_violations("plain text\n"))

    def test_nested_ordered_lists_have_independent_numbering(self) -> None:
        text = "1. Parent one\n   1. Child one\n   2. Child two\n2. Parent two\n"
        self.assertEqual([], checker.find_violations(text))

    def test_nested_bullet_inside_ordered_item_does_not_break_numbering(self) -> None:
        text = "1. a\n   - nested bullet\n2. b\n"
        self.assertEqual([], checker.find_violations(text))

    def test_bullet_then_ordered_list_are_independent(self) -> None:
        text = "- a\n- b\n\n1. c\n2. d\n"
        self.assertEqual([], checker.find_violations(text))

    def test_blank_line_separated_loose_list_continues_sequencing(self) -> None:
        text = "1. a\n2. b\n\n3. c\n"
        self.assertEqual([], checker.find_violations(text))

    def test_paragraph_continuation_indented_to_content_column(self) -> None:
        text = "1. a\n2. b\n\n   continuation text indented\n\n3. c\n"
        self.assertEqual([], checker.find_violations(text))

    def test_code_fence_and_html_comment_contents_are_ignored(self) -> None:
        text = "```markdown\n3. Not a real list item\n```\n\n<!--\n5. Also not a list item\n-->\n"
        self.assertEqual([], checker.find_violations(text))

    def test_single_line_html_comment_between_lists_separates_them(self) -> None:
        # Each list independently starts at 1; an HTML comment is itself
        # a block-level construct and closes the preceding list, so the
        # second list is not merged into the first's "one" style.
        text = "1. a\n1. b\n\n<!-- separator -->\n\n1. c\n2. d\n"
        self.assertEqual([], checker.find_violations(text))

    def test_bullet_continuation_text_not_interrupted_by_non_one_number(self) -> None:
        # Mirrors docs/decisions/0005-commit-hook-framework.md:728-730:
        # a bullet item's wrapped continuation text, immediately followed
        # (no blank line) by a number that is not 1, cannot interrupt
        # the open paragraph -- it is plain prose, not a new list.
        text = (
            "- Bullet item with wrapped continuation text immediately\n"
            "  followed, no blank line, by what looks like an ordered\n"
            "  item but cannot interrupt:\n"
            "  120000. Not a list item, just a number in prose.\n"
        )
        self.assertEqual([], checker.find_violations(text))

    def test_nested_list_can_start_at_one_without_blank_line(self) -> None:
        text = (
            "1. Parent item with inline text that continues onto\n"
            "   a second line of paragraph content, followed right away by\n"
            "   1. a nested item starting at one, no blank line before it.\n"
            "   2. a second nested item.\n"
            "2. Parent two.\n"
        )
        self.assertEqual([], checker.find_violations(text))

    def test_ordered_item_after_bullet_marker_line_can_start_fresh(self) -> None:
        # A bullet item's own marker line, at the SAME column as a
        # following ordered item (not nested within it), is replaced by
        # the new list rather than blocking it -- but the new list must
        # still start at 1.
        text = "- bullet item\n1. ok start\n2. next\n"
        self.assertEqual([], checker.find_violations(text))

    def test_nested_replace_with_correct_outer_sequencing(self) -> None:
        text = (
            "1. Outer item one\n"
            "   - Nested bullet item\n"
            "   1. Nested ordered item\n"
            "2. Outer item two\n"
        )
        self.assertEqual([], checker.find_violations(text))

    def test_closing_paren_delimiter_is_supported(self) -> None:
        self.assertEqual([], checker.find_violations("1) a\n2) b\n"))

    def test_empty_item_marker_with_no_trailing_content(self) -> None:
        self.assertEqual([], checker.find_violations("1.\n2.\n"))

    def test_delimiter_change_between_dot_and_paren_shares_numbering_sequence(
        self,
    ) -> None:
        text = "1. a\n2) b\n3. c\n"
        self.assertEqual([], checker.find_violations(text))

    def test_indented_four_space_code_block_at_top_level_is_not_treated_as_list(
        self,
    ) -> None:
        text = "    1. code sample\n    2. another code line\n"
        self.assertEqual([], checker.find_violations(text))

    def test_blockquote_internal_continuation_lines_do_not_create_list(self) -> None:
        text = (
            "1. First item\n"
            "> blockquote line 1\n"
            "> blockquote line 2 with 1. numbered text\n"
            "> blockquote line 3\n"
            "1. Fresh list after blockquote\n"
        )
        self.assertEqual([], checker.find_violations(text))

    def test_tab_indented_marker_is_ignored_as_not_matching_space_indent(
        self,
    ) -> None:
        text = "\t1. item with leading tab\n\t2. second item with tab\n"
        self.assertEqual([], checker.find_violations(text))

    def test_line_indented_between_marker_and_content_column_is_ambiguous_continuation(
        self,
    ) -> None:
        # Marker at indent 0, content indent at 3 ("1. ").
        # Indent 1 is strictly between 0 and 3, resolving to "ambiguous".
        text = "1. Item one\n 5. Ambiguously indented text, not a nested list\n"
        self.assertEqual([], checker.find_violations(text))


class CheckTests(unittest.TestCase):
    def test_check_reports_violation_and_returns_1(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            md_path = Path(tmp) / "bad.md"
            md_path.write_text("2. bad start\n", encoding="utf-8")
            with contextlib.redirect_stderr(io.StringIO()) as captured_err:
                exit_code = checker.check([str(md_path)])
            self.assertEqual(1, exit_code)
            self.assertIn("MD029", captured_err.getvalue())
            self.assertIn("2. bad start", captured_err.getvalue())

    def test_check_passes_clean_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            md_path = Path(tmp) / "good.md"
            md_path.write_text("1. a\n2. b\n", encoding="utf-8")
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
            (tmp_path / "good.md").write_text("1. a\n2. b\n", encoding="utf-8")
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
        """All four ``_DEFAULT_EXCLUDE`` locations are skipped by check(None)."""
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
                excluded_path.write_text(
                    "2. bad start in excluded path\n", encoding="utf-8"
                )

            (tmp_path / "good.md").write_text("1. a\n2. b\n", encoding="utf-8")
            docs_dir = tmp_path / "docs"
            docs_dir.mkdir()
            bad_path = docs_dir / "bad.md"
            bad_path.write_text("2. bad start\n", encoding="utf-8")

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
        """``_DEFAULT_EXCLUDE`` must match the hook's ``exclude:`` regex."""
        config_path = checker.REPO_ROOT / ".pre-commit-config.yaml"
        self.assertTrue(config_path.is_file(), f"{config_path} does not exist")
        text = config_path.read_text(encoding="utf-8")
        match = re.search(
            r"- id:\s*check-markdown-ol-prefix\s*\n(?:(?!\s*- id:)[ \t]+[^\n]+\n)*?[ \t]+exclude:\s*(.+)$",
            text,
            re.MULTILINE,
        )
        self.assertIsNotNone(
            match,
            "Hook check-markdown-ol-prefix or its exclude pattern not found in pre-commit config",
        )
        assert match is not None
        hook_exclude = match.group(1).strip().strip("'\"")
        self.assertEqual(checker._DEFAULT_EXCLUDE.pattern, hook_exclude)

    def test_check_with_mixed_violating_and_clean_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bad_path = Path(tmp) / "bad.md"
            bad_path.write_text("2. bad start\n", encoding="utf-8")
            good_path = Path(tmp) / "good.md"
            good_path.write_text("1. a\n2. b\n", encoding="utf-8")

            with (
                mock.patch.object(
                    checker, "find_violations", wraps=checker.find_violations
                ) as mock_find,
                contextlib.redirect_stderr(io.StringIO()) as captured_err,
            ):
                exit_code = checker.check([str(bad_path), str(good_path)])

            self.assertEqual(1, exit_code)
            self.assertIn("MD029", captured_err.getvalue())
            self.assertEqual(2, mock_find.call_count)

    def test_check_with_relative_path_from_subdirectory_reports_repo_root_relative_path(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_repo = Path(tmp)
            subdir = tmp_repo / "docs" / "sub"
            subdir.mkdir(parents=True)
            bad_path = subdir / "bad.md"
            bad_path.write_text("2. bad start\n", encoding="utf-8")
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

    def test_ordered_item_after_fenced_code_block_without_preceding_blank_line(
        self,
    ) -> None:
        # In CommonMark, an opening fence closes any open paragraph, so an
        # ordered item following a code fence is not blocked from starting a
        # list even if there is no blank line between the prose and the fence.
        text_invalid = "prose paragraph\n```text\ncode\n```\n3. after fence\n"
        self.assertEqual([(5, "3. after fence")], checker.find_violations(text_invalid))
        text_valid = "prose paragraph\n```text\ncode\n```\n1. after fence\n"
        self.assertEqual([], checker.find_violations(text_valid))

    def test_ordered_item_inside_list_with_fenced_code_block(self) -> None:
        # An indented code block inside a list item preserves the open list frame.
        text_valid = "1. item one\n   ```text\n   code\n   ```\n2. item two\n"
        self.assertEqual([], checker.find_violations(text_valid))
        text_invalid = "1. item one\n   ```text\n   code\n   ```\n3. item three\n"
        self.assertEqual([(5, "3. item three")], checker.find_violations(text_invalid))

    def test_yaml_frontmatter_is_skipped(self) -> None:
        # YAML frontmatter is excluded matching markdownlint.
        text_valid = "---\ntitle: x\n---\n1. first\n2. second\n"
        self.assertEqual([], checker.find_violations(text_valid))
        text_invalid = "---\ntitle: x\n---\n2. bad first\n"
        self.assertEqual([(4, "2. bad first")], checker.find_violations(text_invalid))
        text_yaml_numbers = "---\n2. in yaml\n3. also yaml\n---\n1. first\n2. second\n"
        self.assertEqual([], checker.find_violations(text_yaml_numbers))


if __name__ == "__main__":
    unittest.main()
