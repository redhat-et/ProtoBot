from __future__ import annotations

import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

if __package__:
    from scripts import check_skill_frontmatter as checker
else:
    import check_skill_frontmatter as checker

_VALID_SKILL = (
    "---\n"
    'name: "widget-triage"\n'
    "description: >\n"
    "  Use when triaging widgets. Inspects the gizmo and replaces the\n"
    "  sprocket.\n"
    "---\n"
    "\n"
    "# Widget triage\n"
)


class CheckSkillFileTests(unittest.TestCase):
    """Unit coverage for ``check_skill_file`` against in-memory fixtures.

    Each fixture uses the ``widget-triage`` skill name with a temporary
    ``REQUIRED_DESCRIPTION_TERMS`` entry patched in, so these tests do not
    depend on (or risk drifting from) the real table maintained for the
    repository's actual skills.
    """

    def _required_terms(self, terms: tuple[str, ...]):
        return patch.dict(
            checker.REQUIRED_DESCRIPTION_TERMS,
            {"widget-triage": terms},
            clear=False,
        )

    def test_valid_skill_frontmatter_passes(self) -> None:
        with self._required_terms(("gizmo", "sprocket")):
            self.assertEqual(
                [], checker.check_skill_file("widget-triage", _VALID_SKILL)
            )

    def test_missing_opening_delimiter_fails(self) -> None:
        text = "# Heading\nname: widget-triage\ndescription: x\n"
        with self._required_terms(()):
            errors = checker.check_skill_file("widget-triage", text)
        self.assertEqual(1, len(errors))
        self.assertIn("missing opening/closing '---'", errors[0])

    def test_missing_closing_delimiter_fails(self) -> None:
        text = '---\nname: "widget-triage"\ndescription: x\n'
        with self._required_terms(()):
            errors = checker.check_skill_file("widget-triage", text)
        self.assertEqual(1, len(errors))
        self.assertIn("missing opening/closing '---'", errors[0])

    def test_malformed_yaml_fails(self) -> None:
        text = "---\nname: [unterminated\n---\nbody\n"
        with self._required_terms(()):
            errors = checker.check_skill_file("widget-triage", text)
        self.assertEqual(1, len(errors))
        self.assertIn("malformed YAML frontmatter", errors[0])

    def test_non_mapping_frontmatter_fails(self) -> None:
        text = "---\n- just\n- a\n- list\n---\nbody\n"
        with self._required_terms(()):
            errors = checker.check_skill_file("widget-triage", text)
        self.assertEqual(1, len(errors))
        self.assertIn("must be a YAML mapping", errors[0])

    def test_disallowed_harness_specific_fields_fail(self) -> None:
        text = (
            "---\n"
            'name: "widget-triage"\n'
            "description: text mentioning gizmo and sprocket\n"
            "tools: [Read, Write]\n"
            "user-invocable: true\n"
            "---\n"
            "body\n"
        )
        with self._required_terms(("gizmo", "sprocket")):
            errors = checker.check_skill_file("widget-triage", text)
        self.assertEqual(1, len(errors))
        self.assertIn("disallowed harness-specific frontmatter field(s)", errors[0])
        self.assertIn("tools", errors[0])
        self.assertIn("user-invocable", errors[0])

    def test_name_mismatch_fails(self) -> None:
        text = '---\nname: "other-skill"\ndescription: text\n---\nbody\n'
        with self._required_terms(()):
            errors = checker.check_skill_file("widget-triage", text)
        self.assertEqual(1, len(errors))
        self.assertIn("does not match skill directory", errors[0])

    def test_missing_name_field_fails(self) -> None:
        text = "---\ndescription: text\n---\nbody\n"
        with self._required_terms(()):
            errors = checker.check_skill_file("widget-triage", text)
        self.assertEqual(1, len(errors))
        self.assertIn("missing required 'name' field", errors[0])

    def test_missing_description_field_fails(self) -> None:
        text = '---\nname: "widget-triage"\n---\nbody\n'
        with self._required_terms(()):
            errors = checker.check_skill_file("widget-triage", text)
        self.assertEqual(1, len(errors))
        self.assertIn("missing required 'description' field", errors[0])

    def test_empty_description_field_fails(self) -> None:
        text = '---\nname: "widget-triage"\ndescription: "   "\n---\nbody\n'
        with self._required_terms(()):
            errors = checker.check_skill_file("widget-triage", text)
        self.assertEqual(1, len(errors))
        self.assertIn("non-empty string", errors[0])

    def test_frontmatter_omitting_declared_operations_fails(self) -> None:
        text = (
            "---\n"
            'name: "widget-triage"\n'
            "description: >\n"
            "  Use when triaging widgets. Inspects the gizmo.\n"
            "---\n"
            "body\n"
        )
        with self._required_terms(("gizmo", "sprocket")):
            errors = checker.check_skill_file("widget-triage", text)
        self.assertEqual(1, len(errors))
        self.assertIn("omits required operation term(s)", errors[0])
        self.assertIn("sprocket", errors[0])

    def test_skill_without_table_entry_fails(self) -> None:
        text = '---\nname: "widget-triage"\ndescription: "some text"\n---\nbody\n'
        checker.REQUIRED_DESCRIPTION_TERMS.pop("widget-triage", None)
        errors = checker.check_skill_file("widget-triage", text)
        self.assertEqual(1, len(errors))
        self.assertIn("no declared REQUIRED_DESCRIPTION_TERMS entry", errors[0])

    def test_literal_block_scalar_with_wrapped_multiword_term_passes(self) -> None:
        # Literal block scalar ('|') preserves newlines. A multi-word required
        # term wrapped across lines must still match after whitespace normalization.
        text = (
            "---\n"
            'name: "widget-triage"\n'
            "description: |\n"
            "  Use when triaging\n"
            "  widgets. Inspects the gizmo.\n"
            "---\n"
            "body\n"
        )
        with self._required_terms(("triaging widgets", "gizmo")):
            self.assertEqual([], checker.check_skill_file("widget-triage", text))

    def test_embedded_sub_words_do_not_satisfy_required_terms(self) -> None:
        # A required term matching only as a substring of an unrelated
        # longer word ('ready' inside 'already', 'stale' inside
        # 'stalemate') must not satisfy the requirement (issue #803).
        text = (
            "---\n"
            'name: "widget-triage"\n'
            "description: Already dealing with a stalemate in widget triage.\n"
            "---\n"
            "body\n"
        )
        with self._required_terms(("ready", "stale")):
            errors = checker.check_skill_file("widget-triage", text)
        self.assertEqual(1, len(errors))
        self.assertIn("ready", errors[0])
        self.assertIn("stale", errors[0])

    def test_cli_flag_prefix_and_phrase_terms_still_match(self) -> None:
        # A term prefixed by CLI-flag dashes, a hyphenated term preceded
        # by '--', and a multi-word phrase must all still match cleanly.
        text = (
            "---\n"
            'name: "widget-triage"\n'
            "description: Runs with --check, applies --force-with-lease, "
            "and tracks project board.\n"
            "---\n"
            "body\n"
        )
        with self._required_terms(("--check", "force-with-lease", "project board")):
            self.assertEqual([], checker.check_skill_file("widget-triage", text))

    def test_plural_inflection_of_required_term_still_matches(self) -> None:
        # A required term like 'dry-run' must still match a pluralized
        # form in prose ('dry-runs'), as the real upgrade-fullsend skill
        # uses.
        text = (
            "---\n"
            'name: "widget-triage"\n'
            "description: Supports dry-runs of the deploy.\n"
            "---\n"
            "body\n"
        )
        with self._required_terms(("dry-run",)):
            self.assertEqual([], checker.check_skill_file("widget-triage", text))

    def test_non_shell_skills_pass_without_false_positives(self) -> None:
        # A prose-only skill declares an empty required-terms tuple: a
        # non-empty description with no operation terms must still pass.
        text = (
            "---\n"
            'name: "widget-triage"\n'
            "description: >\n"
            "  A purely descriptive skill with no shell operations at all.\n"
            "---\n"
            "Just prose, no code blocks.\n"
        )
        with self._required_terms(()):
            self.assertEqual([], checker.check_skill_file("widget-triage", text))


class RepositorySkillFilesTests(unittest.TestCase):
    """The repository's own skill files pass the check cleanly.

    Guards against a table entry drifting out of sync with a shipped
    skill's actual frontmatter (the same role
    ``HarnessOverlayTests.test_overlays_carry_no_retired_cache_bootstrap``
    plays for harness overlays in ``scripts/test_lint.py``).
    """

    def test_every_shipped_skill_has_a_table_entry_and_passes(self) -> None:
        skill_files = sorted(
            (checker.REPO_ROOT / ".agents" / "skills").glob("*/SKILL.md")
        )
        self.assertTrue(skill_files, "expected to find .agents/skills/*/SKILL.md files")
        for path in skill_files:
            skill_name = path.parent.name
            with self.subTest(skill=skill_name):
                text = path.read_text(encoding="utf-8")
                errors = checker.check_skill_file(skill_name, text)
                self.assertEqual([], errors)


class DiscoverAndCheckFixtureTests(unittest.TestCase):
    """Negative and positive fixtures exercised through ``check()``.

    Per ADR-0005 (``docs/decisions/0005-commit-hook-framework.md``), every
    repository checker carries a negative fixture that asserts the exact
    diagnostic a real violation produces. These fixtures write real files
    under a temporary ``checker.REPO_ROOT`` and run the real
    ``discover_skill_files``/``check`` code path, not a copy of the logic.
    """

    def setUp(self) -> None:
        temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(temporary_directory.cleanup)
        self.root = Path(temporary_directory.name).resolve()
        self.skills_dir = self.root / ".agents" / "skills"

    def _write_skill(self, name: str, text: str) -> Path:
        skill_dir = self.skills_dir / name
        skill_dir.mkdir(parents=True)
        path = skill_dir / "SKILL.md"
        path.write_text(text, encoding="utf-8")
        return path

    def test_negative_fixture_reports_the_named_diagnostic(self) -> None:
        # The fixture skill's description omits "sprocket", the required
        # term declared for it below; the check must fail and name the
        # omitted term and the skill in its diagnostic.
        self._write_skill(
            "widget-triage",
            (
                "---\n"
                'name: "widget-triage"\n'
                "description: >\n"
                "  Use when triaging widgets. Inspects the gizmo.\n"
                "---\n"
                "body\n"
            ),
        )
        with (
            patch.object(checker, "REPO_ROOT", self.root),
            patch.dict(
                checker.REQUIRED_DESCRIPTION_TERMS,
                {"widget-triage": ("gizmo", "sprocket")},
                clear=False,
            ),
        ):
            stdout = io.StringIO()
            stderr = io.StringIO()
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                exit_code = checker.check(None)
        self.assertEqual(1, exit_code)
        self.assertIn("widget-triage", stderr.getvalue())
        self.assertIn("omits required operation term(s)", stderr.getvalue())
        self.assertIn("sprocket", stderr.getvalue())

    def test_positive_fixture_passes(self) -> None:
        self._write_skill("widget-triage", _VALID_SKILL)
        with (
            patch.object(checker, "REPO_ROOT", self.root),
            patch.dict(
                checker.REQUIRED_DESCRIPTION_TERMS,
                {"widget-triage": ("gizmo", "sprocket")},
                clear=False,
            ),
        ):
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                exit_code = checker.check(None)
        self.assertEqual(0, exit_code)

    def test_explicit_files_filter_out_non_skill_paths(self) -> None:
        self._write_skill("widget-triage", _VALID_SKILL)
        with (
            patch.object(checker, "REPO_ROOT", self.root),
            patch.dict(
                checker.REQUIRED_DESCRIPTION_TERMS,
                {"widget-triage": ()},
                clear=False,
            ),
        ):
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                exit_code = checker.check(["dummy_file.txt", "README.md"])
        self.assertEqual(0, exit_code)
        self.assertIn("No .agents/skills", stdout.getvalue())


class CliCompatibilityTests(unittest.TestCase):
    """CLI contract required by ``scripts/test_lint.py`` (ADR-0005)."""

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

    def test_unknown_flag_is_rejected(self) -> None:
        with (
            self.assertRaises(SystemExit) as raised,
            contextlib.redirect_stderr(io.StringIO()),
        ):
            checker.main(["--bogus-flag"])
        self.assertEqual(2, raised.exception.code)


if __name__ == "__main__":
    unittest.main()
