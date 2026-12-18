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

    def test_multi_rule_skill_requires_term_per_numbered_rule(self) -> None:
        # A skill body declaring 3 numbered rules under a "Rules" heading
        # must have at least 3 terms in its REQUIRED_DESCRIPTION_TERMS
        # entry (issue #885): a table with fewer terms than rules silently
        # drops coverage of the uncounted rules from frontmatter
        # enforcement, as happened to specification-hierarchy after pull
        # request #865.
        text = (
            "---\n"
            'name: "widget-triage"\n'
            "description: >\n"
            "  Use when triaging widgets. Inspects the gizmo and replaces\n"
            "  the sprocket.\n"
            "---\n"
            "\n"
            "## Rules for triaging widgets\n"
            "\n"
            "1. **Inspect the gizmo.** Look for cracks.\n"
            "2. **Replace the sprocket.** Use a new one.\n"
            "3. **Log the triage.** Record what was found.\n"
        )
        with self._required_terms(("gizmo", "sprocket")):
            errors = checker.check_skill_file("widget-triage", text)
        self.assertEqual(1, len(errors))
        self.assertIn("declares 3 numbered rule(s)", errors[0])
        self.assertIn("has only 2 term(s)", errors[0])

    def test_rule_count_matching_term_count_passes(self) -> None:
        # The same 3-rule body with 3 declared terms must pass: the
        # structural check only fails when the rule count exceeds the
        # term count.
        text = (
            "---\n"
            'name: "widget-triage"\n'
            "description: >\n"
            "  Use when triaging widgets. Inspects the gizmo, replaces\n"
            "  the sprocket, and logs the triage.\n"
            "---\n"
            "\n"
            "## Rules for triaging widgets\n"
            "\n"
            "1. **Inspect the gizmo.** Look for cracks.\n"
            "2. **Replace the sprocket.** Use a new one.\n"
            "3. **Log the triage.** Record what was found.\n"
        )
        with self._required_terms(("gizmo", "sprocket", "triage")):
            self.assertEqual([], checker.check_skill_file("widget-triage", text))

    def test_numbered_list_under_unrelated_heading_is_not_counted(self) -> None:
        # A numbered, bold-led list under a heading that does not mention
        # "rule"/"rules" (e.g. a procedural "Step 1" heading) must not
        # count toward the structural check, even with fewer declared
        # terms than list items.
        text = (
            "---\n"
            'name: "widget-triage"\n'
            "description: >\n"
            "  Use when triaging widgets. Inspects the gizmo.\n"
            "---\n"
            "\n"
            "## Step 1: Gather widgets\n"
            "\n"
            "1. **Find the gizmo.** Check the bin.\n"
            "2. **Find the sprocket.** Check the drawer.\n"
            "3. **Find the widget.** Check the shelf.\n"
        )
        with self._required_terms(("gizmo",)):
            self.assertEqual([], checker.check_skill_file("widget-triage", text))


class CountNumberedRuleItemsTests(unittest.TestCase):
    """Unit coverage for ``count_numbered_rule_items`` in isolation."""

    def test_counts_items_under_a_rules_heading(self) -> None:
        body = (
            "## Rules for widgets\n\n"
            "1. **First rule.** Text.\n"
            "2. **Second rule.** Text.\n"
        )
        self.assertEqual(2, checker.count_numbered_rule_items(body))

    def test_ignores_bullet_list_under_a_rules_heading(self) -> None:
        body = "## Rules for the content\n\n- A bullet, not a numbered rule.\n"
        self.assertEqual(0, checker.count_numbered_rule_items(body))

    def test_ignores_numbered_list_under_an_unrelated_heading(self) -> None:
        body = (
            "## Step 1: Gather context\n\n"
            "1. **First step.** Text.\n"
            "2. **Second step.** Text.\n"
        )
        self.assertEqual(0, checker.count_numbered_rule_items(body))

    def test_stops_counting_at_the_next_same_level_heading(self) -> None:
        body = (
            "## Rules for widgets\n\n"
            "1. **First rule.** Text.\n"
            "## Unrelated section\n\n"
            "1. **Not a rule.** Text.\n"
        )
        self.assertEqual(1, checker.count_numbered_rule_items(body))

    def test_no_headings_returns_zero(self) -> None:
        self.assertEqual(0, checker.count_numbered_rule_items("Just prose.\n"))

    def test_counts_unbolded_items_under_a_rules_heading(self) -> None:
        body = (
            "## Operating Rules\n\n"
            "1. Preserve the user's intended behavior.\n"
            "2. Treat goals, rationale, and assumptions as different kinds.\n"
        )
        self.assertEqual(2, checker.count_numbered_rule_items(body))

    def test_counts_mixed_bold_and_unbolded_items_under_a_rules_heading(
        self,
    ) -> None:
        body = (
            "## Rules for widgets\n\n"
            "1. **First rule.** Text.\n"
            "2. Second rule, with no bold lead.\n"
        )
        self.assertEqual(2, checker.count_numbered_rule_items(body))

    def test_nested_rule_headings_are_counted_once(self) -> None:
        body = (
            "## Rules for widgets\n\n"
            "1. **First rule.** Text.\n\n"
            "### Rules for sub-widgets\n\n"
            "1. **Sub-rule one.** Text.\n"
            "2. **Sub-rule two.** Text.\n"
        )
        self.assertEqual(3, checker.count_numbered_rule_items(body))

    def test_non_rule_subheadings_before_and_after_nested_rule_heading(
        self,
    ) -> None:
        body = (
            "## Rules for widgets\n\n"
            "1. **Rule one.** Text.\n\n"
            "### Notes for widgets\n\n"
            "1. **Note one.** Text.\n\n"
            "#### Rules for sub-widgets\n\n"
            "1. **Sub-rule one.** Text.\n"
            "2. **Sub-rule two.** Text.\n\n"
            "### More notes for widgets\n\n"
            "1. **Note two.** Text.\n"
        )
        self.assertEqual(5, checker.count_numbered_rule_items(body))


class RepositorySkillFilesTests(unittest.TestCase):
    """The repository's own skill files pass the check cleanly.

    Guards against a table entry drifting out of sync with a shipped
    skill's actual frontmatter (the same role
    ``HarnessOverlayTests.test_overlays_carry_no_retired_cache_bootstrap``
    plays for harness overlays in ``scripts/test_lint.py``).
    """

    def test_required_description_terms_keys_are_alphabetized(self) -> None:
        # REQUIRED_DESCRIPTION_TERMS is hand-maintained in alphabetical
        # key order by convention (see the module docstring's "Maintaining
        # the table"), but nothing enforced it: a new entry inserted out
        # of order passed every gate check silently (issue #1133) and
        # only surfaced as a review-agent style finding, costing a full
        # fix-review cycle for a one-line reorder.
        keys = list(checker.REQUIRED_DESCRIPTION_TERMS.keys())
        self.assertEqual(
            sorted(keys),
            keys,
            "REQUIRED_DESCRIPTION_TERMS keys must be sorted in alphabetical order",
        )

    def test_upgrade_fullsend_requires_branch_sync_term(self) -> None:
        # Registering "branch-sync" for the upgrade-fullsend skill keeps
        # its frontmatter coverage from silently regressing now that the
        # pin updater also rewrites the pre-fix-branch-sync.sh wrapper
        # pins (issue #970).
        self.assertIn(
            "branch-sync", checker.REQUIRED_DESCRIPTION_TERMS["upgrade-fullsend"]
        )

    def test_review_pr_requires_check_spec_validator_term(self) -> None:
        # Registering "check_spec_validator.py" for the review-pr skill
        # keeps its frontmatter coverage from silently regressing now that
        # the skill body mandates running the validator freshness check
        # before detailed specification analysis (issue #1095).
        self.assertIn(
            "check_spec_validator.py",
            checker.REQUIRED_DESCRIPTION_TERMS["review-pr"],
        )

    def test_review_pr_requires_remaining_operation_terms(self) -> None:
        # Registering the remaining review-pr body operations keeps its
        # frontmatter coverage from silently regressing now that the skill
        # body also mandates checking CI with `gh pr checks`, treating an
        # unresolved base or merge base as a blocking freshness finding,
        # checking sibling-entry terminology (issue #1162),
        # and writing the local review document to `review-<PR number>.md`
        # (issue #1124, review finding N1 on PR #1107).
        for term in (
            "gh pr checks",
            "unresolved base",
            "sibling-entry terminology",
            "review-<PR number>.md",
        ):
            with self.subTest(term=term):
                self.assertIn(
                    term,
                    checker.REQUIRED_DESCRIPTION_TERMS["review-pr"],
                )

    def test_review_pr_requires_skill_frontmatter_completeness_term(self) -> None:
        # Registering "skill frontmatter completeness" for the review-pr
        # skill keeps its frontmatter coverage from silently regressing
        # now that the skill body's diff-specific checks also
        # operationalize skill-authoring Rule 3 and Rule 5 for diffs
        # adding or modifying `.agents/skills/*/SKILL.md` (issue #1219).
        self.assertIn(
            "skill frontmatter completeness",
            checker.REQUIRED_DESCRIPTION_TERMS["review-pr"],
        )

    def test_review_pr_requires_split_gate_workflow_validity_term(self) -> None:
        # Registering "split-gate workflow validity" for the review-pr
        # skill keeps its frontmatter coverage from silently regressing
        # now that the skill body's diff-specific checks also verify that
        # a documented multi-step procedure spanning Specification-class
        # and Implementation-class paths mandates separate PRs instead
        # of a single PR violating the split gate (issue #1238).
        self.assertIn(
            "split-gate workflow validity",
            checker.REQUIRED_DESCRIPTION_TERMS["review-pr"],
        )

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

    def test_negative_fixture_reports_rule_coverage_diagnostic(self) -> None:
        # The fixture skill's body declares 2 numbered rules under a
        # "Rules" heading, but its table entry has only 1 term; the check
        # must fail and name the rule/term counts (issue #885).
        self._write_skill(
            "widget-triage",
            (
                "---\n"
                'name: "widget-triage"\n'
                "description: >\n"
                "  Use when triaging widgets. Inspects the gizmo.\n"
                "---\n"
                "\n"
                "## Rules for triaging widgets\n"
                "\n"
                "1. **Inspect the gizmo.** Look for cracks.\n"
                "2. **Replace the sprocket.** Use a new one.\n"
            ),
        )
        with (
            patch.object(checker, "REPO_ROOT", self.root),
            patch.dict(
                checker.REQUIRED_DESCRIPTION_TERMS,
                {"widget-triage": ("gizmo",)},
                clear=False,
            ),
        ):
            stdout = io.StringIO()
            stderr = io.StringIO()
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                exit_code = checker.check(None)
        self.assertEqual(1, exit_code)
        self.assertIn("widget-triage", stderr.getvalue())
        self.assertIn("declares 2 numbered rule(s)", stderr.getvalue())
        self.assertIn("has only 1 term(s)", stderr.getvalue())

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

    def test_negative_fixture_reports_undecodable_skill_file(self) -> None:
        # A SKILL.md containing invalid UTF-8 bytes must fail closed with
        # a clean diagnostic naming the decode error, not crash with an
        # unhandled traceback (issue #855).
        skill_dir = self.skills_dir / "widget-triage"
        skill_dir.mkdir(parents=True)
        path = skill_dir / "SKILL.md"
        path.write_bytes(b"\xff\xfe\x00\x00")
        with patch.object(checker, "REPO_ROOT", self.root):
            stdout = io.StringIO()
            stderr = io.StringIO()
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                exit_code = checker.check(None)
        self.assertEqual(1, exit_code)
        self.assertIn("cannot read file", stderr.getvalue())
        self.assertIn("UnicodeDecodeError", stderr.getvalue())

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
