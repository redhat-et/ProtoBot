#!/usr/bin/env python3
"""Unit tests for scripts/check_markdown_links.py."""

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
    from scripts import check_markdown_links as checker
else:
    import check_markdown_links as checker


class FindViolationsNegativeTests(unittest.TestCase):
    """Links that must be flagged as broken."""

    def test_missing_relative_target_detected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "docs" / "spec.md"
            source.parent.mkdir(parents=True)
            text = "See [Missing Doc](nonexistent.md)\n"
            violations = checker.find_violations(text, source)
            self.assertEqual([(1, "nonexistent.md")], violations)

    def test_missing_target_with_anchor_fragment_detected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "docs" / "spec.md"
            source.parent.mkdir(parents=True)
            text = "[File Section](other.md#detail)\n"
            violations = checker.find_violations(text, source)
            self.assertEqual([(1, "other.md")], violations)

    def test_missing_target_in_parent_directory_detected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "docs" / "spec.md"
            source.parent.mkdir(parents=True)
            text = "[Parent Doc](../MISSING.md)\n"
            violations = checker.find_violations(text, source)
            self.assertEqual([(1, "../MISSING.md")], violations)

    def test_multiple_violations_are_all_reported(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "docs" / "spec.md"
            source.parent.mkdir(parents=True)
            text = "[One](missing-one.md)\ngood line\n[Two](missing-two.md)\n"
            violations = checker.find_violations(text, source)
            self.assertEqual([(1, "missing-one.md"), (3, "missing-two.md")], violations)

    def test_broken_image_link_detected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "docs" / "spec.md"
            source.parent.mkdir(parents=True)
            text = "![Missing Image](missing.png)\n"
            violations = checker.find_violations(text, source)
            self.assertEqual([(1, "missing.png")], violations)

    def test_unwrapped_destination_with_space_truncates_at_first_space(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "docs" / "spec.md"
            source.parent.mkdir(parents=True)
            text = "[Doc](missing doc.md)\n"
            violations = checker.find_violations(text, source)
            self.assertEqual([(1, "missing")], violations)

    def test_missing_reference_link_definition_detected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "docs" / "spec.md"
            source.parent.mkdir(parents=True)
            text = "[ref-label]: missing.md\n"
            violations = checker.find_violations(text, source)
            self.assertEqual([(1, "missing.md")], violations)

    def test_missing_reference_link_definition_with_anchor_detected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "docs" / "spec.md"
            source.parent.mkdir(parents=True)
            text = "[ref-label]: ../missing.md#anchor\n"
            violations = checker.find_violations(text, source)
            self.assertEqual([(1, "../missing.md")], violations)

    def test_missing_angle_bracket_reference_link_definition_detected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "docs" / "spec.md"
            source.parent.mkdir(parents=True)
            text = "[ref-label]: <missing space.md>\n"
            violations = checker.find_violations(text, source)
            self.assertEqual([(1, "missing space.md")], violations)

    def test_missing_reference_link_definition_with_title_detected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "docs" / "spec.md"
            source.parent.mkdir(parents=True)
            text = (
                '[ref-dq]: missing.md "Double quoted title"\n'
                "[ref-sq]: missing.md 'Single quoted title'\n"
                "[ref-paren]: <missing space.md> (Paren title)\n"
            )
            violations = checker.find_violations(text, source)
            self.assertEqual(
                [
                    (1, "missing.md"),
                    (2, "missing.md"),
                    (3, "missing space.md"),
                ],
                violations,
            )


class FindViolationsPositiveTests(unittest.TestCase):
    """Links that must NOT be flagged."""

    def test_valid_relative_links_pass(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            (tmp_path / "docs").mkdir()
            (tmp_path / "docs" / "other.md").write_text("content\n", encoding="utf-8")
            (tmp_path / "README.md").write_text("content\n", encoding="utf-8")
            source = tmp_path / "docs" / "spec.md"
            text = "[Valid Doc](other.md) and [Parent Doc](../README.md)\n"
            violations = checker.find_violations(text, source)
            self.assertEqual([], violations)

    def test_anchor_only_link_is_ignored(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "docs" / "spec.md"
            source.parent.mkdir(parents=True)
            text = "[Section](#overview)\n"
            self.assertEqual([], checker.find_violations(text, source))

    def test_existing_target_with_anchor_fragment_passes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            (tmp_path / "docs").mkdir()
            (tmp_path / "docs" / "other.md").write_text("content\n", encoding="utf-8")
            source = tmp_path / "docs" / "spec.md"
            text = "[File Section](other.md#detail)\n"
            self.assertEqual([], checker.find_violations(text, source))

    def test_external_schemes_ignored(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "docs" / "spec.md"
            source.parent.mkdir(parents=True)
            text = (
                "[Web](https://external-site.invalid/path) and "
                "[Mail](mailto:test@example.com) and "
                "[FTP](ftp://files.invalid/x)\n"
            )
            self.assertEqual([], checker.find_violations(text, source))

    def test_root_relative_link_is_ignored(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "docs" / "spec.md"
            source.parent.mkdir(parents=True)
            text = "[Root](/not/checked.md)\n"
            self.assertEqual([], checker.find_violations(text, source))

    def test_fenced_code_blocks_masked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "docs" / "spec.md"
            source.parent.mkdir(parents=True)
            text = "```markdown\n[Broken link](does_not_exist.md)\n```\n"
            self.assertEqual([], checker.find_violations(text, source))

    def test_inline_code_span_notation_example_is_masked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "docs" / "spec.md"
            source.parent.mkdir(parents=True)
            text = "Use notation like `**[text](url)**` for emphasis-wrapped links.\n"
            self.assertEqual([], checker.find_violations(text, source))

    def test_percent_encoded_target_is_decoded(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            (tmp_path / "docs").mkdir()
            (tmp_path / "docs" / "my doc.md").write_text("content\n", encoding="utf-8")
            source = tmp_path / "docs" / "spec.md"
            text = "[Doc](my%20doc.md)\n"
            self.assertEqual([], checker.find_violations(text, source))

    def test_angle_bracket_target_with_spaces_passes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            (tmp_path / "docs").mkdir()
            (tmp_path / "docs" / "my doc.md").write_text("content\n", encoding="utf-8")
            source = tmp_path / "docs" / "spec.md"
            text = "[Doc](<my doc.md>)\n"
            self.assertEqual([], checker.find_violations(text, source))

    def test_valid_reference_link_definitions_pass(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            (tmp_path / "target.md").write_text("content\n", encoding="utf-8")
            source = tmp_path / "docs" / "spec.md"
            source.parent.mkdir(parents=True)
            text = (
                "[local]: ../target.md\n"
                "[bracketed]: <../target.md>\n"
                "[anchor]: #section\n"
            )
            self.assertEqual([], checker.find_violations(text, source))

    def test_external_scheme_reference_link_definitions_ignored(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "docs" / "spec.md"
            source.parent.mkdir(parents=True)
            text = (
                "[web]: https://external-site.invalid/path\n"
                "[mail]: mailto:test@example.com\n"
            )
            self.assertEqual([], checker.find_violations(text, source))

    def test_reference_link_definition_in_fenced_code_block_masked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "docs" / "spec.md"
            source.parent.mkdir(parents=True)
            text = "```markdown\n[ref]: does_not_exist.md\n```\n"
            self.assertEqual([], checker.find_violations(text, source))

    def test_valid_reference_link_definitions_with_titles_pass(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            (tmp_path / "target.md").write_text("content\n", encoding="utf-8")
            source = tmp_path / "docs" / "spec.md"
            source.parent.mkdir(parents=True)
            text = (
                '[local]: ../target.md "Double quoted title"\n'
                "[bracketed]: <../target.md> 'Single quoted title'\n"
                "[paren]: ../target.md (Parenthesized title)\n"
            )
            self.assertEqual([], checker.find_violations(text, source))

    def test_footnote_definitions_ignored(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "docs" / "spec.md"
            source.parent.mkdir(parents=True)
            text = (
                "[^1]: This is a footnote explaining something important here.\n"
                "[^note]: A single-word note: note\n"
            )
            self.assertEqual([], checker.find_violations(text, source))

    def test_bracket_colon_prose_ignored(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "docs" / "spec.md"
            source.parent.mkdir(parents=True)
            text = (
                "[glossary]: A term defined inline without being a real link target\n"
                "[TODO]: Review this section before release\n"
            )
            self.assertEqual([], checker.find_violations(text, source))

    def test_unwrapped_reference_link_definition_with_space_ignored(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "docs" / "spec.md"
            source.parent.mkdir(parents=True)
            text = "[ref]: missing file.md\n"
            self.assertEqual([], checker.find_violations(text, source))


class CheckTests(unittest.TestCase):
    def test_check_reports_violation_and_returns_1(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            md_path = Path(tmp) / "bad.md"
            md_path.write_text("[Broken](missing.md)\n", encoding="utf-8")
            with contextlib.redirect_stderr(io.StringIO()) as captured_err:
                exit_code = checker.check([str(md_path)])
            self.assertEqual(1, exit_code)
            self.assertIn("missing.md", captured_err.getvalue())
            self.assertIn(f"{md_path}:1:", captured_err.getvalue())

    def test_check_passes_clean_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            (tmp_path / "other.md").write_text("content\n", encoding="utf-8")
            md_path = tmp_path / "good.md"
            md_path.write_text("[Good](other.md)\n", encoding="utf-8")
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
            (tmp_path / "other.md").write_text("content\n", encoding="utf-8")
            (tmp_path / "good.md").write_text("[Good](other.md)\n", encoding="utf-8")
            with (
                mock.patch.object(checker, "REPO_ROOT", tmp_path),
                contextlib.redirect_stdout(io.StringIO()) as captured_out,
            ):
                exit_code = checker.check(None)
            self.assertEqual(0, exit_code)
            self.assertIn("2 Markdown file(s) OK.", captured_out.getvalue())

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
        """All five ``_DEFAULT_EXCLUDE`` locations are skipped by check(None).

        A broken link under ``.agents/``, ``.claude/``,
        ``.github/pull_request_template.md``, ``validator/vendor/``, and
        ``docs/decisions/`` is silently ignored, while a violation in a
        standard subdirectory is still reported.
        """
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            excluded_paths = [
                tmp_path / ".agents" / "skills" / "ignored.md",
                tmp_path / ".claude" / "ignored.md",
                tmp_path / ".github" / "pull_request_template.md",
                tmp_path / "validator" / "vendor" / "ignored.md",
                tmp_path / "docs" / "decisions" / "ignored.md",
            ]
            for excluded_path in excluded_paths:
                excluded_path.parent.mkdir(parents=True, exist_ok=True)
                excluded_path.write_text("[Broken](missing.md)\n", encoding="utf-8")

            docs_dir = tmp_path / "docs"
            docs_dir.mkdir(exist_ok=True)
            bad_path = docs_dir / "bad.md"
            bad_path.write_text("[Broken](missing.md)\n", encoding="utf-8")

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

    def test_check_with_explicit_decisions_path_is_still_checked(self) -> None:
        """An explicit ``docs/decisions/`` file argument is still checked.

        Only the no-argument, repository-wide scan excludes
        ``docs/decisions/``; a caller naming the file explicitly (as a
        reviewer verifying a new, not-yet-accepted ADR might) still gets
        a violation report.
        """
        with tempfile.TemporaryDirectory() as tmp:
            decisions_dir = Path(tmp) / "docs" / "decisions"
            decisions_dir.mkdir(parents=True)
            bad_path = decisions_dir / "0099-example.md"
            bad_path.write_text("[Broken](missing.md)\n", encoding="utf-8")
            with contextlib.redirect_stderr(io.StringIO()) as captured_err:
                exit_code = checker.check([str(bad_path)])
            self.assertEqual(1, exit_code)
            self.assertIn("missing.md", captured_err.getvalue())

    def test_default_exclude_matches_pre_commit_config(self) -> None:
        """``_DEFAULT_EXCLUDE`` must match the hook's ``exclude:`` regex.

        The ``check-markdown-links`` hook's ``exclude:`` pattern in
        ``.pre-commit-config.yaml`` and ``_DEFAULT_EXCLUDE`` in
        ``check_markdown_links.py`` are two unlinked copies of the same
        regex. This test keeps them from drifting apart.
        """
        config_path = checker.REPO_ROOT / ".pre-commit-config.yaml"
        self.assertTrue(config_path.is_file(), f"{config_path} does not exist")
        text = config_path.read_text(encoding="utf-8")
        match = re.search(
            r"- id:\s*check-markdown-links\s*\n(?:(?!\s*- id:)[ \t]+[^\n]+\n)*?[ \t]+exclude:\s*(.+)$",
            text,
            re.MULTILINE,
        )
        self.assertIsNotNone(
            match,
            "Hook check-markdown-links or its exclude pattern not found in pre-commit config",
        )
        assert match is not None
        hook_exclude = match.group(1).strip().strip("'\"")
        self.assertEqual(checker._DEFAULT_EXCLUDE.pattern, hook_exclude)

    def test_check_with_mixed_violating_and_clean_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            (tmp_path / "other.md").write_text("content\n", encoding="utf-8")
            bad_path = tmp_path / "bad.md"
            bad_path.write_text("[Broken](missing.md)\n", encoding="utf-8")
            good_path = tmp_path / "good.md"
            good_path.write_text("[Good](other.md)\n", encoding="utf-8")

            with (
                mock.patch.object(
                    checker, "find_violations", wraps=checker.find_violations
                ) as mock_find,
                contextlib.redirect_stderr(io.StringIO()) as captured_err,
            ):
                exit_code = checker.check([str(bad_path), str(good_path)])

            self.assertEqual(1, exit_code)
            self.assertIn("missing.md", captured_err.getvalue())
            self.assertEqual(2, mock_find.call_count)

    def test_check_with_relative_path_from_subdirectory_reports_repo_root_relative_path(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_repo = Path(tmp)
            subdir = tmp_repo / "docs" / "sub"
            subdir.mkdir(parents=True)
            bad_path = subdir / "bad.md"
            bad_path.write_text("[Broken](missing.md)\n", encoding="utf-8")
            orig_cwd = Path.cwd()
            try:
                os.chdir(tmp_repo)
                with (
                    mock.patch.object(checker, "REPO_ROOT", tmp_repo),
                    contextlib.redirect_stderr(io.StringIO()) as captured_err,
                ):
                    exit_code = checker.check([str(bad_path.relative_to(tmp_repo))])
            finally:
                os.chdir(orig_cwd)
            self.assertEqual(1, exit_code)
            self.assertIn("docs/sub/bad.md:1:", captured_err.getvalue())


class ExtractDestinationTests(unittest.TestCase):
    """Destination extraction and title stripping."""

    def test_extract_destination_truncates_unwrapped_spaces(self) -> None:
        """An unwrapped destination with spaces is truncated at the first space."""
        self.assertEqual("path", checker._extract_destination("path with spaces.md"))
        self.assertEqual("path.md", checker._extract_destination('path.md "Title"'))
        self.assertEqual(
            "path with spaces.md",
            checker._extract_destination("<path with spaces.md>"),
        )


if __name__ == "__main__":
    unittest.main()
