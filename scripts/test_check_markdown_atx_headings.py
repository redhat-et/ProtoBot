#!/usr/bin/env python3
"""Unit tests for scripts/check_markdown_atx_headings.py."""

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
    from scripts import check_markdown_atx_headings as checker
else:
    import check_markdown_atx_headings as checker


class FindViolationsNegativeTests(unittest.TestCase):
    """Lines that must be flagged as MD018 violations."""

    def test_bare_issue_number_at_column_one(self) -> None:
        text = "some text\n#687 amendment above\nmore text\n"
        violations = checker.find_violations(text)
        self.assertEqual([(2, "#687 amendment above")], violations)

    def test_bare_issue_number_indented_one_to_three_spaces(self) -> None:
        for indent in (" ", "  ", "   "):
            with self.subTest(indent=indent):
                text = f"{indent}#380's text\n"
                violations = checker.find_violations(text)
                self.assertEqual([(1, f"{indent}#380's text")], violations)

    def test_hash_word_missing_space(self) -> None:
        text = "#hashtag\n"
        self.assertEqual([(1, "#hashtag")], checker.find_violations(text))

    def test_multi_hash_heading_missing_space(self) -> None:
        for level in range(1, 7):
            hashes = "#" * level
            with self.subTest(level=level):
                text = f"{hashes}Heading\n"
                violations = checker.find_violations(text)
                self.assertEqual([(1, f"{hashes}Heading")], violations)

    def test_multi_hash_heading_indented_one_to_three_spaces(self) -> None:
        for indent in (" ", "  ", "   "):
            with self.subTest(indent=indent):
                text = f"{indent}##Subheading\n"
                violations = checker.find_violations(text)
                self.assertEqual([(1, f"{indent}##Subheading")], violations)

    def test_bare_hash_inside_html_block_is_flagged(self) -> None:
        # Known divergence: markdownlint's MD018 ignores lines inside
        # htmlFlow blocks; this check does not mask them (see the module
        # docstring), so the line is flagged here.
        text = "<div>\n#687 inside html\n</div>\n"
        self.assertEqual([(2, "#687 inside html")], checker.find_violations(text))

    def test_multiple_violations_are_all_reported(self) -> None:
        text = "#687\ngood line\n#380's\n"
        violations = checker.find_violations(text)
        self.assertEqual([(1, "#687"), (3, "#380's")], violations)


class FindViolationsPositiveTests(unittest.TestCase):
    """Lines that must NOT be flagged."""

    def test_valid_atx_heading(self) -> None:
        self.assertEqual([], checker.find_violations("# Heading\n"))

    def test_valid_atx_subheading(self) -> None:
        self.assertEqual([], checker.find_violations("## Subheading\n"))

    def test_closed_atx_heading(self) -> None:
        self.assertEqual([], checker.find_violations("# Heading #\n"))

    def test_backticked_issue_reference_at_line_start(self) -> None:
        self.assertEqual([], checker.find_violations("`#687` was fixed\n"))

    def test_bare_hash_inside_backtick_fence_is_ignored(self) -> None:
        text = "```\n#687 example\n```\n"
        self.assertEqual([], checker.find_violations(text))

    def test_bare_hash_inside_tilde_fence_is_ignored(self) -> None:
        text = "~~~\n#687 example\n~~~\n"
        self.assertEqual([], checker.find_violations(text))

    def test_bare_hash_inside_indented_code_block_is_ignored(self) -> None:
        # Four or more leading spaces is an indented code block, not a
        # candidate ATX heading, so the column-1..3 pattern does not match.
        self.assertEqual([], checker.find_violations("    #687 example\n"))

    def test_non_hash_line_is_ignored(self) -> None:
        self.assertEqual([], checker.find_violations("plain text\n"))

    def test_empty_line_is_ignored(self) -> None:
        self.assertEqual([], checker.find_violations("\n"))

    def test_hash_followed_by_end_of_line_is_ignored(self) -> None:
        self.assertEqual([], checker.find_violations("#\n"))

    def test_more_than_six_hashes_is_ignored(self) -> None:
        # CommonMark ATX headings have at most 6 '#' characters.
        self.assertEqual([], checker.find_violations("#######SevenHashes\n"))

    def test_seven_hashes_followed_by_text_is_not_flagged(self) -> None:
        # Verified against markdownlint (MD018, v0.42.2): `####### text`
        # has a space after the hash run, so it is not a "missing space"
        # case and MD018 stays silent (MD041 still applies). Seven or
        # more hashes are not an ATX heading, but that is not MD018's
        # concern, so this check does not flag the line either.
        self.assertEqual([], checker.find_violations("####### text\n"))


class CheckTests(unittest.TestCase):
    def test_check_reports_violation_and_returns_1(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            md_path = Path(tmp) / "bad.md"
            md_path.write_text("#687 bad line\n", encoding="utf-8")
            with contextlib.redirect_stderr(io.StringIO()) as captured_err:
                exit_code = checker.check([str(md_path)])
            self.assertEqual(1, exit_code)
            self.assertIn("MD018", captured_err.getvalue())
            self.assertIn("#687", captured_err.getvalue())

    def test_check_passes_clean_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            md_path = Path(tmp) / "good.md"
            md_path.write_text("# Heading\n\nSome text.\n", encoding="utf-8")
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
                "# Heading\n\nSome text.\n", encoding="utf-8"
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
                excluded_path.write_text(
                    "#687 unescaped in excluded path\n", encoding="utf-8"
                )

            (tmp_path / "good.md").write_text(
                "# Heading\n\nSome text.\n", encoding="utf-8"
            )
            docs_dir = tmp_path / "docs"
            docs_dir.mkdir()
            bad_path = docs_dir / "bad.md"
            bad_path.write_text("#687 bad line\n", encoding="utf-8")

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

        The ``check-markdown-atx-headings`` hook's ``exclude:`` pattern in
        ``.pre-commit-config.yaml`` and ``_DEFAULT_EXCLUDE`` in
        ``check_markdown_atx_headings.py`` are two unlinked copies of the
        same regex. This test keeps them from drifting apart.
        """
        config_path = checker.REPO_ROOT / ".pre-commit-config.yaml"
        self.assertTrue(config_path.is_file(), f"{config_path} does not exist")
        text = config_path.read_text(encoding="utf-8")
        match = re.search(
            r"- id:\s*check-markdown-atx-headings\s*\n(?:(?!\s*- id:)[ \t]+[^\n]+\n)*?[ \t]+exclude:\s*(.+)$",
            text,
            re.MULTILINE,
        )
        self.assertIsNotNone(
            match,
            "Hook check-markdown-atx-headings or its exclude pattern not found in pre-commit config",
        )
        assert match is not None
        hook_exclude = match.group(1).strip().strip("'\"")
        self.assertEqual(checker._DEFAULT_EXCLUDE.pattern, hook_exclude)

    def test_check_with_mixed_violating_and_clean_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bad_path = Path(tmp) / "bad.md"
            bad_path.write_text("#687 bad line\n", encoding="utf-8")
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
            self.assertIn("MD018", captured_err.getvalue())
            self.assertIn("#687", captured_err.getvalue())
            self.assertEqual(2, mock_find.call_count)

    def test_check_with_relative_path_from_subdirectory_reports_repo_root_relative_path(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_repo = Path(tmp)
            subdir = tmp_repo / "docs" / "sub"
            subdir.mkdir(parents=True)
            bad_path = subdir / "bad.md"
            bad_path.write_text("#687 bad line\n", encoding="utf-8")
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

    def test_relative_posix_path_resolves_relative_to_repo_root_from_subdirectory(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_repo = Path(tmp)
            subdir = tmp_repo / "subdir"
            subdir.mkdir()
            orig_cwd = Path.cwd()
            try:
                os.chdir(subdir)
                with mock.patch.object(checker, "REPO_ROOT", tmp_repo):
                    self.assertEqual(
                        "subdir/file.md",
                        checker._relative_posix_path("file.md"),
                    )
            finally:
                os.chdir(orig_cwd)

    def test_find_repo_markdown_files_handles_symlink_cycle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_repo = Path(tmp)
            nested = tmp_repo / "nested"
            nested.mkdir()
            (nested / "doc.md").write_text("# Heading\n", encoding="utf-8")
            try:
                (nested / "loop").symlink_to(nested)
            except (OSError, NotImplementedError):
                self.skipTest("Symlinks not supported on this platform")
            files = checker._find_repo_markdown_files(tmp_repo)
            self.assertEqual([nested / "doc.md"], files)

    def test_find_repo_markdown_files_skips_symlinked_directories(self) -> None:
        with (
            tempfile.TemporaryDirectory() as tmp1,
            tempfile.TemporaryDirectory() as tmp2,
        ):
            tmp_repo = Path(tmp1)
            outside = Path(tmp2)
            (outside / "external.md").write_text("# External\n", encoding="utf-8")
            nested = tmp_repo / "nested"
            nested.mkdir()
            (nested / "local.md").write_text("# Local\n", encoding="utf-8")
            try:
                (nested / "link_dir").symlink_to(outside, target_is_directory=True)
            except (OSError, NotImplementedError):
                self.skipTest("Symlinks not supported on this platform")
            files = checker._find_repo_markdown_files(tmp_repo)
            self.assertEqual([nested / "local.md"], files)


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
