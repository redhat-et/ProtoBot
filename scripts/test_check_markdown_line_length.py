#!/usr/bin/env python3
"""Unit tests for scripts/check_markdown_line_length.py."""

from __future__ import annotations

import contextlib
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

if __package__:
    from scripts import check_markdown_line_length as checker
else:
    import check_markdown_line_length as checker


_LONG_LINE = "x" * 81
assert len(_LONG_LINE) == 81


class FindViolationsNegativeTests(unittest.TestCase):
    """Lines that must be flagged as MD013 violations."""

    def test_prose_line_just_over_limit(self) -> None:
        line = ("a " * 40) + "end"  # 83 chars, has spaces
        self.assertGreater(len(line), 80)
        violations = checker.find_violations(f"short line\n{line}\n")
        self.assertEqual([(2, line)], violations)

    def test_indented_list_item_over_limit(self) -> None:
        line = "  - " + ("word " * 20)
        self.assertGreater(len(line), 80)
        violations = checker.find_violations(f"{line}\n")
        self.assertEqual([(1, line)], violations)

    def test_blockquote_line_over_limit(self) -> None:
        line = "> " + ("word " * 20)
        self.assertGreater(len(line), 80)
        violations = checker.find_violations(f"{line}\n")
        self.assertEqual([(1, line)], violations)

    def test_multiple_violations_are_all_reported(self) -> None:
        long_a = "a" * 41 + " " + "b" * 41
        long_b = "c" * 41 + " " + "d" * 41
        text = f"{long_a}\nshort\n{long_b}\n"
        violations = checker.find_violations(text)
        self.assertEqual([(1, long_a), (3, long_b)], violations)

    def test_line_with_internal_whitespace_after_marker_strip_is_flagged(self) -> None:
        # Unlike the unbreakable-token exception, this line has a space
        # once the list marker is stripped, so it must still be flagged.
        line = "- " + "a" * 41 + " " + "b" * 40
        self.assertGreater(len(line), 80)
        self.assertEqual([(1, line)], checker.find_violations(f"{line}\n"))

    def test_list_marker_unbreakable_token_shapes_are_flagged(self) -> None:
        # markdownlint's notWrappableRe permits only '#', '>', and
        # whitespace before the final run of non-whitespace; a list marker
        # never qualifies, so each of these lines is flagged by
        # markdownlint's MD013 and must be flagged here too.
        token = "a" * 92
        code_span = "`" + "c" * 92 + "`"
        shapes = [
            "- " + token,
            "* " + token,
            "+ " + token,
            "1. " + token,
            "1) " + token,
            "10. " + token,
            "  - " + token,
            "> - " + token,
            "- " + code_span,
        ]
        for line in shapes:
            with self.subTest(line=line[:12]):
                self.assertGreater(len(line), 80)
                self.assertEqual([(1, line)], checker.find_violations(f"{line}\n"))


class FindViolationsPositiveTests(unittest.TestCase):
    """Lines that must NOT be flagged."""

    def test_short_line_is_ignored(self) -> None:
        self.assertEqual([], checker.find_violations("a short line\n"))

    def test_exactly_at_limit_is_ignored(self) -> None:
        line = "a" * 78 + " b"
        self.assertEqual(80, len(line))
        self.assertEqual([], checker.find_violations(f"{line}\n"))

    def test_long_line_inside_backtick_fence_is_ignored(self) -> None:
        text = f"```\n{_LONG_LINE} with spaces too\n```\n"
        self.assertEqual([], checker.find_violations(text))

    def test_long_line_inside_tilde_fence_is_ignored(self) -> None:
        text = f"~~~\n{_LONG_LINE} with spaces too\n~~~\n"
        self.assertEqual([], checker.find_violations(text))

    def test_long_table_row_is_ignored(self) -> None:
        row = "| " + ("cell " * 20) + "|"
        self.assertGreater(len(row), 80)
        text = "| h1 | h2 |\n| --- | --- |\n" + row + "\n"
        self.assertEqual([], checker.find_violations(text))

    def test_long_table_header_and_delimiter_are_ignored(self) -> None:
        header = "| " + ("a" * 90) + " | b |"
        self.assertGreater(len(header), 80)
        text = header + "\n| --- | --- |\n| a | b |\n"
        self.assertEqual([], checker.find_violations(text))

    def test_lone_table_row_over_limit_is_flagged(self) -> None:
        # No header or delimiter row: markdownlint reports MD013 for this
        # line, so this check must flag it too.
        row = "| " + ("cell " * 20) + "|"
        self.assertGreater(len(row), 80)
        self.assertEqual([(1, row)], checker.find_violations(f"{row}\n"))

    def test_lone_delimiter_row_over_limit_is_flagged(self) -> None:
        row = "| " + ("-" * 9) + " | " + "-" * 9 + " | " + "-" * 70 + " |"
        self.assertGreater(len(row), 80)
        self.assertEqual([(1, row)], checker.find_violations(f"{row}\n"))

    def test_table_header_delimiter_cell_mismatch_flags_body(self) -> None:
        # The header and delimiter disagree on cell count, so no table is
        # recognized and the body line is prose.
        row = "| " + ("cell " * 20) + "|"
        text = "| h1 | h2 | h3 |\n| --- | --- |\n" + row + "\n"
        self.assertEqual([(3, row)], checker.find_violations(text))

    def test_table_body_ends_at_atx_heading(self) -> None:
        prose = "a" * 41 + " " + "b" * 41
        text = "| h |\n| --- |\n| a |\n## " + "t" * 90 + "\n" + prose + "\n"
        self.assertEqual([(5, prose)], checker.find_violations(text))

    def test_table_body_ends_at_list_marker(self) -> None:
        prose = "a" * 41 + " " + "b" * 41
        text = "| h |\n| --- |\n| a |\n- item\n" + prose + "\n"
        self.assertEqual([(5, prose)], checker.find_violations(text))

    def test_long_link_reference_definition_is_ignored(self) -> None:
        line = "[some-label]: https://example.com/" + ("a" * 60)
        self.assertGreater(len(line), 80)
        self.assertEqual([], checker.find_violations(f"{line}\n"))

    def test_long_link_reference_definition_with_title_is_ignored(self) -> None:
        line = '[some-label]: https://example.com/x "' + ("t" * 70) + '"'
        self.assertGreater(len(line), 80)
        self.assertEqual([], checker.find_violations(f"{line}\n"))

    def test_reference_definition_with_non_url_destination_is_ignored(self) -> None:
        line = "[some-label]: /" + ("a" * 90)
        self.assertGreater(len(line), 80)
        self.assertEqual([], checker.find_violations(f"{line}\n"))

    def test_line_opening_like_a_reference_definition_is_flagged(self) -> None:
        # Not a valid reference definition: the trailing words are not a
        # destination or a title. markdownlint reports MD013 for this.
        line = (
            "[label]: this is not a url but the line definitely goes on "
            "and on and on past eighty characters"
        )
        self.assertGreater(len(line), 80)
        self.assertEqual([(1, line)], checker.find_violations(f"{line}\n"))

    def test_indented_code_block_line_over_limit_is_ignored(self) -> None:
        line = "    " + "code " * 30
        self.assertGreater(len(line), 80)
        text = "Intro paragraph.\n\n" + line + "\n"
        self.assertEqual([], checker.find_violations(text))

    def test_indented_line_after_paragraph_is_flagged(self) -> None:
        # Indented code cannot interrupt a paragraph, so this is a
        # paragraph continuation line and MD013 applies.
        line = "    " + "code " * 30
        self.assertGreater(len(line), 80)
        text = "Some paragraph text that stays under eighty chars.\n" + line + "\n"
        self.assertEqual([(2, line)], checker.find_violations(text))

    def test_indented_line_after_blank_following_list_is_ignored(self) -> None:
        line = "    " + "code " * 30
        self.assertGreater(len(line), 80)
        text = "- item\n\n" + line + "\n"
        self.assertEqual([], checker.find_violations(text))

    def test_heading_with_unbreakable_token_over_limit_is_ignored(self) -> None:
        # A heading whose text is a single token cannot be wrapped;
        # markdownlint's stern mode allows it.
        line = "## " + "a" * 90
        self.assertGreater(len(line), 80)
        self.assertEqual([], checker.find_violations(f"{line}\n"))

    def test_heading_with_words_over_limit_is_flagged(self) -> None:
        line = "## " + "word " * 30
        self.assertGreater(len(line), 80)
        self.assertEqual([(1, line)], checker.find_violations(f"{line}\n"))

    def test_long_sole_inline_link_line_is_ignored(self) -> None:
        line = "[" + ("word " * 10) + "](https://example.com/" + ("a" * 40) + ")"
        self.assertGreater(len(line), 80)
        self.assertEqual([], checker.find_violations(f"{line}\n"))

    def test_long_sole_link_in_list_item_is_ignored(self) -> None:
        line = "- [" + ("word " * 10) + "](https://example.com/" + ("a" * 40) + ")"
        self.assertGreater(len(line), 80)
        self.assertEqual([], checker.find_violations(f"{line}\n"))

    def test_long_autolink_line_is_ignored(self) -> None:
        line = "<https://example.com/" + ("a" * 65) + ">"
        self.assertGreater(len(line), 80)
        self.assertEqual([], checker.find_violations(f"{line}\n"))

    def test_long_unbreakable_token_is_ignored(self) -> None:
        # A single long token (e.g. a URL) with no internal whitespace
        # cannot be wrapped, matching markdownlint's MD013 exception.
        line = "a" * 95
        self.assertEqual([], checker.find_violations(f"{line}\n"))

    def test_link_only_list_item_lines_are_ignored(self) -> None:
        # markdownlint exempts a stand-alone line that is only a link,
        # including a bare (GFM literal) autolink and an emphasis-wrapped
        # inline link, after a list marker.
        url = "https://example.com/" + "b" * 72
        lines = [
            "- " + url,
            "- **[text](" + url + ")**",
        ]
        for line in lines:
            with self.subTest(line=line[:20]):
                self.assertGreater(len(line), 80)
                self.assertEqual([], checker.find_violations(f"{line}\n"))

    def test_frontmatter_value_is_ignored(self) -> None:
        text = f"---\ndescription: {_LONG_LINE} has spaces in it too\nmode: primary\n---\n\nBody text.\n"
        self.assertEqual([], checker.find_violations(text))

    def test_frontmatter_line_numbers_offset_into_body(self) -> None:
        long_line = "a" * 41 + " " + "b" * 41
        text = f"---\ndescription: short\n---\n{long_line}\n"
        violations = checker.find_violations(text)
        self.assertEqual([(4, long_line)], violations)

    def test_empty_line_is_ignored(self) -> None:
        self.assertEqual([], checker.find_violations("\n"))

    def test_mixed_content_flags_only_prose(self) -> None:
        prose = "a" * 41 + " " + "b" * 41
        table_row = "| " + ("cell " * 20) + "|"
        # The blank line after the table closes it; without it, GFM
        # consumes the prose line as a single-cell table body row.
        text = (
            f"```\n{_LONG_LINE} fenced\n```\n"
            f"| h1 | h2 |\n| --- | --- |\n{table_row}\n\n{prose}\nshort\n"
        )
        self.assertEqual([(8, prose)], checker.find_violations(text))


class DirectiveMaskTests(unittest.TestCase):
    """``<!-- markdownlint-disable -->`` and friends mask MD013.

    Expectations below were cross-checked against a live
    ``markdownlint-cli2 v0.24.2`` run with
    ``.github/markdownlint-cli2.yaml`` (issue #949).
    """

    def test_block_disable_enable_masks_only_the_block(self) -> None:
        over_80 = "a" * 41 + " " + "b" * 41
        text = (
            f"{over_80}\n"
            "<!-- markdownlint-disable MD013 -->\n"
            f"{over_80}\n"
            "<!-- markdownlint-enable MD013 -->\n"
            f"{over_80}\n"
        )
        self.assertEqual([(1, over_80), (5, over_80)], checker.find_violations(text))

    def test_disable_line_masks_only_its_own_line(self) -> None:
        over_80 = "a" * 41 + " " + "b" * 41
        text = f"{over_80} <!-- markdownlint-disable-line MD013 -->\n{over_80}\n"
        self.assertEqual([(2, over_80)], checker.find_violations(text))

    def test_disable_next_line_masks_only_the_following_line(self) -> None:
        over_80 = "a" * 41 + " " + "b" * 41
        text = f"<!-- markdownlint-disable-next-line MD013 -->\n{over_80}\n{over_80}\n"
        self.assertEqual([(3, over_80)], checker.find_violations(text))

    def test_disable_for_a_different_rule_does_not_mask_md013(self) -> None:
        over_80 = "a" * 41 + " " + "b" * 41
        text = (
            "<!-- markdownlint-disable MD018 -->\n"
            f"{over_80}\n"
            "<!-- markdownlint-enable MD018 -->\n"
        )
        self.assertEqual([(2, over_80)], checker.find_violations(text))

    def test_bare_disable_masks_md013_too(self) -> None:
        over_80 = "a" * 41 + " " + "b" * 41
        text = (
            f"<!-- markdownlint-disable -->\n{over_80}\n<!-- markdownlint-enable -->\n"
        )
        self.assertEqual([], checker.find_violations(text))

    def test_multi_rule_disable_list_masks_md013(self) -> None:
        over_80 = "a" * 41 + " " + "b" * 41
        text = (
            "<!-- markdownlint-disable MD018 MD013 -->\n"
            f"{over_80}\n"
            "<!-- markdownlint-enable MD018 MD013 -->\n"
        )
        self.assertEqual([], checker.find_violations(text))

    def test_line_length_alias_masks_md013(self) -> None:
        over_80 = "a" * 41 + " " + "b" * 41
        text = (
            "<!-- markdownlint-disable line-length -->\n"
            f"{over_80}\n"
            "<!-- markdownlint-enable line-length -->\n"
        )
        self.assertEqual([], checker.find_violations(text))

    def test_directive_is_case_insensitive(self) -> None:
        over_80 = "a" * 41 + " " + "b" * 41
        text = (
            "<!-- MARKDOWNLINT-DISABLE md013 -->\n"
            f"{over_80}\n"
            "<!-- MARKDOWNLINT-ENABLE md013 -->\n"
        )
        self.assertEqual([], checker.find_violations(text))

    def test_disable_line_cannot_be_reversed_by_enable_on_the_same_line(
        self,
    ) -> None:
        # markdownlint applies disable-line/disable-next-line as a later
        # pass over the already-computed toggle state, so a same-line
        # enable comment does not win.
        over_80 = "a" * 41 + " " + "b" * 41
        text = (
            f"{over_80} <!-- markdownlint-disable-line MD013 -->"
            " <!-- markdownlint-enable MD013 -->\n"
        )
        self.assertEqual([], checker.find_violations(text))

    def test_directive_inside_fenced_code_block_still_takes_effect(self) -> None:
        # markdownlint scans directives as raw text, independent of the
        # parsed document tree, so a directive inside a fence still
        # toggles state for lines outside the fence.
        over_80 = "a" * 41 + " " + "b" * 41
        text = f"```text\n<!-- markdownlint-disable MD013 -->\n```\n{over_80}\n"
        self.assertEqual([], checker.find_violations(text))

    def test_directive_split_across_lines_is_not_recognized(self) -> None:
        over_80 = "a" * 41 + " " + "b" * 41
        text = "<!-- markdownlint-disable\nMD013 -->\n" + over_80 + "\n"
        self.assertEqual([(3, over_80)], checker.find_violations(text))

    def test_unsupported_action_is_inert(self) -> None:
        # capture/restore and disable-file/enable-file are out of scope;
        # this check never masks a line because of them.
        over_80 = "a" * 41 + " " + "b" * 41
        text = f"<!-- markdownlint-disable-file MD013 -->\n{over_80}\n"
        self.assertEqual([(2, over_80)], checker.find_violations(text))

    def test_unrecognized_hyphen_suffixed_action_is_inert(self) -> None:
        # An unrecognized action sharing a prefix with a valid action
        # (e.g. disable-something) must not match as a generic disable
        # directive with the suffix leaking into the parameter.
        over_80 = "a" * 41 + " " + "b" * 41
        text = f"<!-- markdownlint-disable-something MD013 -->\n{over_80}\n"
        self.assertEqual([(2, over_80)], checker.find_violations(text))


class CheckTests(unittest.TestCase):
    def test_check_reports_violation_and_returns_1(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            md_path = Path(tmp) / "bad.md"
            line = "a" * 41 + " " + "b" * 41
            md_path.write_text(f"{line}\n", encoding="utf-8")
            with contextlib.redirect_stderr(io.StringIO()) as captured_err:
                exit_code = checker.check([str(md_path)])
            self.assertEqual(1, exit_code)
            self.assertIn("MD013", captured_err.getvalue())
            self.assertIn("line length", captured_err.getvalue())

    def test_check_passes_clean_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            md_path = Path(tmp) / "good.md"
            md_path.write_text("# Heading\n\nSome short text.\n", encoding="utf-8")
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
                "# Heading\n\nSome short text.\n", encoding="utf-8"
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
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            agent_skill_dir = tmp_path / ".agents" / "skills"
            agent_skill_dir.mkdir(parents=True)
            long_line = "a" * 41 + " " + "b" * 41
            (agent_skill_dir / "ignored.md").write_text(
                f"{long_line}\n", encoding="utf-8"
            )
            (tmp_path / "good.md").write_text(
                "# Heading\n\nSome short text.\n", encoding="utf-8"
            )
            with (
                mock.patch.object(checker, "REPO_ROOT", tmp_path),
                contextlib.redirect_stdout(io.StringIO()) as captured_out,
            ):
                exit_code = checker.check(None)
            self.assertEqual(0, exit_code)
            self.assertIn("1 Markdown file(s) OK.", captured_out.getvalue())

    def test_check_with_mixed_violating_and_clean_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            long_line = "a" * 41 + " " + "b" * 41
            bad_path = Path(tmp) / "bad.md"
            bad_path.write_text(f"{long_line}\n", encoding="utf-8")
            good_path = Path(tmp) / "good.md"
            good_path.write_text("# Heading\n\nClean text.\n", encoding="utf-8")

            with (
                mock.patch.object(
                    checker, "find_violations", wraps=checker.find_violations
                ) as mock_find,
                contextlib.redirect_stderr(io.StringIO()) as captured_err,
            ):
                exit_code = checker.check([str(bad_path), str(good_path)])

            self.assertEqual(1, exit_code)
            self.assertIn("MD013", captured_err.getvalue())
            self.assertEqual(2, mock_find.call_count)

    def test_check_with_relative_path_from_subdirectory_reports_repo_root_relative_path(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_repo = Path(tmp)
            subdir = tmp_repo / "docs" / "sub"
            subdir.mkdir(parents=True)
            long_line = "a" * 41 + " " + "b" * 41
            bad_path = subdir / "bad.md"
            bad_path.write_text(f"{long_line}\n", encoding="utf-8")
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


if __name__ == "__main__":
    unittest.main()
