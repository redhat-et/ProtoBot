#!/usr/bin/env python3
"""Unit tests for scripts/check_agents_governance.py."""

from __future__ import annotations

import contextlib
import io
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

if __package__:
    from scripts import check_agents_governance as checker
else:
    import check_agents_governance as checker

# Issue #1167 restored six declared phrases sourced from AGENTS.md
# itself, guarding the EARS/specification-integrity clause, the
# non-closing reference rule, and the worktree convention against
# lossy consolidation. Issue #1241 added two more AGENTS.md-sourced
# phrases guarding the gate-reporting bullet's destination clause and
# its fallback grammatical referents, for a total of eight. Issue
# #1315 added two more, guarding the requirement replacement
# retirement and test retagging timing clauses restored by PR #1157
# against lossy consolidation under the agents-md token ceiling, for
# a total of ten. The other seven declared phrases source from skill
# files: five moved to the specification-hierarchy skill (four by
# issue #840, a fifth, 'Accepted risks require authorization', added
# there directly by issue #843) and two source from the
# skill-authoring skill: the Rule 4 grammatical referent, moved there
# by issue #389, and the Rule 3 declared-term check name, added there
# directly by issue #1259.
_VALID_AGENTS_MD = """# AGENTS

See the skill-authoring skill for skill-file rules.

## EARS and specification integrity

An approved requirement's parsed text is immutable. Replace an
obligation with a new ID carrying supersedes and
retire the old record in the same specification PR;
retag tests in the implementation PR that follows.
A replacement's semantic correctness — retagged or removed tests,
no active requirement losing coverage unnoticed — is a human and
independent Fullsend reviewer duty, not a mechanical one.

## Non-closing issue references and worktree conventions

Never follow a GitHub closing keyword with an issue reference; use
Related to #<N> instead.

An isolated checkout for rebasing or review validation uses a local
Git worktree under `.worktrees/<name>`; remove it when done.

## Gate reporting

Do not claim gate or CI-configuration checks passed unless they ran;
list the CI configuration skipped in the PR body.
"""

# The two declared phrases whose ``source`` is the skill-authoring skill:
# the Rule 4 grammatical referent (moved out of AGENTS.md by issue #389)
# and the Rule 3 declared-term check name (issue #1259, restoring
# sibling-terminology parity with the module docstring of
# scripts/check_skill_frontmatter.py after PR #1255 introduced the
# undeclared alias 'frontmatter terms check').
_VALID_SKILL_AUTHORING_SKILL = """---
name: "skill-authoring"
description: test fixture
---

3. **Keep frontmatter descriptions complete.** That hand-maintained
   table is the declared-term check's sole target: exit code 0
   confirms declared terms match, not that a new operation gained a
   term in either place.

4. **Review agents must check for a linked issue or
   justification.** When reviewing a PR creating or modifying a skill
   file, verify the PR meets Rule 2's issue-or-justification requirement;
   reject comments.
"""

# The five declared phrases whose ``source`` is the specification-hierarchy
# skill (four moved out of AGENTS.md by issue #840; a fifth,
# 'Accepted risks require authorization', was added there directly by
# issue #843).
_VALID_SPEC_HIERARCHY_SKILL = """---
name: "specification-hierarchy"
description: test fixture
---

5. **Preserve accepted and superseded architecture decision records.**
   Accepted and superseded records under `docs/decisions/` are
   immutable: never rewritten or replaced in place, deleted, or
   renamed.

4. **Review agents must check for staleness introduced
   elsewhere.** When a PR changes a contract, search
   every other governed `docs/` document for
   prose describing that behavior.

Keep interaction contract for the first local Drafting Table.

6. **Accepted risks require authorization; verification tables state
   executed methods only.** Flag an unauthorized risk or unverified
   live-validation claim as a blocking governance violation.
"""

_VALID_ADR_AMENDMENTS = '''
def _report_mutations(rel_posix, mutations):
    """Print a diagnostic for rewritten, deleted, or unauthorized text."""
    print(
        f"{rel_posix}: accepted or superseded decision text was rewritten "
        "or replaced in place"
    )
'''

_DRIFTED_ADR_AMENDMENTS = '''
def _report_mutations(rel_posix, mutations):
    """Print a diagnostic for rewritten, deleted, or unauthorized text."""
    print(f"{rel_posix}: accepted or superseded decision text was changed")
'''


def _write_fixture_repo(
    tmp_path: Path,
    agents_md: str = _VALID_AGENTS_MD,
    adr_amendments: str = _VALID_ADR_AMENDMENTS,
    spec_hierarchy_skill: str = _VALID_SPEC_HIERARCHY_SKILL,
    skill_authoring_skill: str = _VALID_SKILL_AUTHORING_SKILL,
) -> Path:
    """Write a minimal repo tree with AGENTS.md, the specification-hierarchy
    skill, the skill-authoring skill, and the ADR checker."""
    (tmp_path / "AGENTS.md").write_text(agents_md, encoding="utf-8")
    scripts_dir = tmp_path / "scripts"
    scripts_dir.mkdir()
    (scripts_dir / "check_adr_amendments.py").write_text(
        adr_amendments, encoding="utf-8"
    )
    skill_dir = tmp_path / ".agents" / "skills" / "specification-hierarchy"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(spec_hierarchy_skill, encoding="utf-8")
    skill_authoring_dir = tmp_path / ".agents" / "skills" / "skill-authoring"
    skill_authoring_dir.mkdir(parents=True)
    (skill_authoring_dir / "SKILL.md").write_text(
        skill_authoring_skill, encoding="utf-8"
    )
    return tmp_path


class NormalizeTests(unittest.TestCase):
    def test_strips_backticks(self) -> None:
        self.assertEqual("docs/ document", checker._normalize("`docs/` document"))

    def test_collapses_wrapped_lines(self) -> None:
        wrapped = "search\n   every other governed\n   docs/ document"
        self.assertEqual(
            "search every other governed docs/ document",
            checker._normalize(wrapped),
        )


class MissingInAgentsMdTests(unittest.TestCase):
    """Phrases whose ``source`` is AGENTS.md itself (issue #1167)."""

    def test_valid_file_has_no_missing_phrases(self) -> None:
        self.assertEqual([], checker.missing_in_agents_md(_VALID_AGENTS_MD))

    def test_ten_declared_phrases_source_from_agents_md(self) -> None:
        """Issue #1167 restored six AGENTS.md-sourced phrases after issue #389
        left zero: the PR #1165 consolidation dropped 'GitHub' and the
        worktree sentence's subject and referent undetected, and review
        findings on PR #1208 added guards for the EARS/specification-integrity
        clause. Issue #1241 added two more, guarding the gate-reporting
        bullet's destination clause and fallback grammatical referents
        against the PR #1211 lossy-consolidation regression, for a total
        of eight. Issue #1315 added two more, guarding the requirement
        replacement retirement and test retagging timing clauses restored
        by PR #1157 against lossy consolidation, for a total of ten."""
        self.assertEqual(
            10, len(checker.phrases_for_source(checker.AGENTS_MD_RELATIVE))
        )

    def test_dropped_retire_in_specification_pr_is_detected(self) -> None:
        """Dropping the retirement timing clause is the PR #1114 / issue #411 regression
        (restored by PR #1157) this check now guards against under agents-md
        token ceiling pressure."""
        corrupted = _VALID_AGENTS_MD.replace(
            "retire the old record in the same specification PR",
            "retire the old record",
        )
        missing = checker.missing_in_agents_md(corrupted)
        self.assertEqual(
            ["retire the old record in the same specification PR"],
            [p.phrase for p in missing],
        )

    def test_dropped_retag_in_implementation_pr_is_detected(self) -> None:
        """Dropping the test retagging timing clause is the PR #1114 / issue #411
        regression (restored by PR #1157) this check now guards against under
        agents-md token ceiling pressure."""
        corrupted = _VALID_AGENTS_MD.replace(
            "retag tests in the implementation PR that follows",
            "retag tests",
        )
        missing = checker.missing_in_agents_md(corrupted)
        self.assertEqual(
            ["retag tests in the implementation PR that follows"],
            [p.phrase for p in missing],
        )

    def test_dropped_gate_reporting_destination_is_detected(self) -> None:
        """Dropping the destination clause is the PR #1211 finding B1 regression."""
        corrupted = _VALID_AGENTS_MD.replace(
            "list the CI configuration skipped in the PR body",
            "",
        )
        missing = checker.missing_in_agents_md(corrupted)
        self.assertEqual(
            ["list the CI configuration skipped in the PR body"],
            [p.phrase for p in missing],
        )

    def test_dropped_gate_reporting_referents_is_detected(self) -> None:
        """Replacing the fallback referents with 'claim neither passed' is
        the PR #1211 finding f_5bf9f47292e76cbd regression."""
        corrupted = _VALID_AGENTS_MD.replace(
            "Do not claim gate or CI-configuration checks passed",
            "Do not claim neither passed",
        )
        missing = checker.missing_in_agents_md(corrupted)
        self.assertEqual(
            ["Do not claim gate or CI-configuration checks passed"],
            [p.phrase for p in missing],
        )

    def test_dropped_github_qualifier_is_detected(self) -> None:
        """Dropping 'GitHub' from the closing-keyword rule is the PR #1165 regression."""
        corrupted = _VALID_AGENTS_MD.replace(
            "GitHub closing keyword", "closing keyword"
        )
        missing = checker.missing_in_agents_md(corrupted)
        self.assertEqual(["GitHub closing keyword"], [p.phrase for p in missing])

    def test_dropped_related_to_instead_is_detected(self) -> None:
        corrupted = _VALID_AGENTS_MD.replace(
            "Related to #<N> instead", "Related to #<N>"
        )
        missing = checker.missing_in_agents_md(corrupted)
        self.assertEqual(["Related to #<N> instead"], [p.phrase for p in missing])

    def test_dropped_worktree_subject_is_detected(self) -> None:
        """Dropping the subject from the worktree sentence is the PR #1165 regression."""
        corrupted = _VALID_AGENTS_MD.replace(
            "An isolated checkout for rebasing or review validation",
            "Rebasing or review validation",
        )
        missing = checker.missing_in_agents_md(corrupted)
        self.assertEqual(
            ["An isolated checkout for rebasing or review validation"],
            [p.phrase for p in missing],
        )

    def test_dropped_worktree_referent_is_detected(self) -> None:
        """Dropping 'it' from 'remove it when done' is the PR #1165 B1 regression."""
        corrupted = _VALID_AGENTS_MD.replace("remove it when done", "remove when done")
        missing = checker.missing_in_agents_md(corrupted)
        self.assertEqual(["remove it when done"], [p.phrase for p in missing])

    def test_dropped_coverage_unnoticed_is_detected(self) -> None:
        """Dropping 'unnoticed' from 'coverage unnoticed' is a lossy consolidation."""
        corrupted = _VALID_AGENTS_MD.replace("coverage unnoticed", "coverage")
        missing = checker.missing_in_agents_md(corrupted)
        self.assertEqual(["coverage unnoticed"], [p.phrase for p in missing])

    def test_dropped_independent_reviewer_is_detected(self) -> None:
        """Dropping 'independent' from 'independent Fullsend reviewer' is a lossy consolidation."""
        corrupted = _VALID_AGENTS_MD.replace(
            "independent Fullsend reviewer", "Fullsend reviewer"
        )
        missing = checker.missing_in_agents_md(corrupted)
        self.assertEqual(["independent Fullsend reviewer"], [p.phrase for p in missing])


class MissingInSkillAuthoringSkillTests(unittest.TestCase):
    """The two phrases whose ``source`` is the skill-authoring skill
    (the Rule 4 grammatical referent, issue #389; the Rule 3
    declared-term check name, issue #1259)."""

    def _missing(self, text: str) -> list[checker.GovernancePhrase]:
        return checker.missing_phrases_in_text(
            text, checker.phrases_for_source(checker.SKILL_AUTHORING_SKILL_RELATIVE)
        )

    def test_valid_file_has_no_missing_phrases(self) -> None:
        self.assertEqual([], self._missing(_VALID_SKILL_AUTHORING_SKILL))

    def test_dropped_rule_referent_is_detected(self) -> None:
        """Dropping 'the PR meets' from Rule 4 is the issue #761 regression."""
        corrupted = _VALID_SKILL_AUTHORING_SKILL.replace(
            "the PR meets ",
            "",
        )
        missing = self._missing(corrupted)
        self.assertEqual(
            ["verify the PR meets Rule 2's issue-or-justification requirement"],
            [p.phrase for p in missing],
        )

    def test_dropped_declared_term_check_name_is_detected(self) -> None:
        """Reverting Rule 3's name to the undeclared 'frontmatter terms
        check' alias (PR #1255) is the issue #1259 regression."""
        corrupted = _VALID_SKILL_AUTHORING_SKILL.replace(
            "declared-term check",
            "frontmatter terms check",
        )
        missing = self._missing(corrupted)
        self.assertEqual(
            ["declared-term check"],
            [p.phrase for p in missing],
        )


class MissingInSpecHierarchySkillTests(unittest.TestCase):
    """Phrases whose ``source`` moved to the specification-hierarchy skill (issue #840)."""

    def _missing(self, text: str) -> list[checker.GovernancePhrase]:
        return checker.missing_phrases_in_text(
            text, checker.phrases_for_source(checker.SPEC_HIERARCHY_SKILL_RELATIVE)
        )

    def test_valid_file_has_no_missing_phrases(self) -> None:
        self.assertEqual([], self._missing(_VALID_SPEC_HIERARCHY_SKILL))

    def test_dropped_or_replaced_is_detected(self) -> None:
        """Dropping 'or replaced' from Rule 5 is the issue #761 regression."""
        corrupted = _VALID_SPEC_HIERARCHY_SKILL.replace(
            "never rewritten or replaced in place", "never rewritten in place"
        )
        missing = self._missing(corrupted)
        self.assertEqual(1, len(missing))
        self.assertEqual("rewritten or replaced in place", missing[0].phrase)

    def test_dropped_every_is_detected(self) -> None:
        corrupted = _VALID_SPEC_HIERARCHY_SKILL.replace(
            "search\n   every other governed", "search\n   other governed"
        )
        missing = self._missing(corrupted)
        self.assertEqual(
            ["search every other governed docs/ document"],
            [p.phrase for p in missing],
        )

    def test_dropped_local_is_detected(self) -> None:
        corrupted = _VALID_SPEC_HIERARCHY_SKILL.replace(
            "first local Drafting Table", "first Drafting Table"
        )
        missing = self._missing(corrupted)
        self.assertEqual(["first local Drafting Table"], [p.phrase for p in missing])

    def test_dropped_executed_methods_only_is_detected(self) -> None:
        """Dropping 'executed methods only' from Rule 6 is issue #827."""
        corrupted = _VALID_SPEC_HIERARCHY_SKILL.replace(
            "verification tables state\n   executed methods only",
            "verification tables state\n   validated results",
        )
        missing = self._missing(corrupted)
        self.assertEqual(["executed methods only"], [p.phrase for p in missing])

    def test_dropped_accepted_risks_require_authorization_is_detected(self) -> None:
        """Dropping 'Accepted risks require authorization' from Rule 6 is issue #843."""
        corrupted = _VALID_SPEC_HIERARCHY_SKILL.replace(
            "Accepted risks require authorization;",
            "Risks require authorization;",
        )
        missing = self._missing(corrupted)
        self.assertEqual(
            ["Accepted risks require authorization"], [p.phrase for p in missing]
        )


class MissingPhraseErrorsTests(unittest.TestCase):
    def test_custom_phrases_supported(self) -> None:
        """missing_phrase_errors accepts custom phrases and filters per source."""
        custom_source_1 = Path("source1.txt")
        custom_source_2 = Path("source2.txt")
        phrases = (
            checker.GovernancePhrase(
                phrase="alpha phrase",
                rationale="test source 1",
                source=custom_source_1,
            ),
            checker.GovernancePhrase(
                phrase="beta phrase",
                rationale="test source 2",
                source=custom_source_2,
            ),
        )
        with tempfile.TemporaryDirectory() as tmp:
            repo_root = Path(tmp)
            (repo_root / custom_source_1).write_text(
                "alpha phrase is here", encoding="utf-8"
            )
            (repo_root / custom_source_2).write_text("nothing here", encoding="utf-8")
            errors = checker.missing_phrase_errors(repo_root, phrases=phrases)
        self.assertEqual(1, len(errors))
        self.assertIn("beta phrase", errors[0])
        self.assertIn("source2.txt", errors[0])

    def test_non_utf8_source_fails_closed(self) -> None:
        """Fail closed with a clean diagnostic on invalid UTF-8 (issue #855)."""
        custom_source = Path("source1.txt")
        phrases = (
            checker.GovernancePhrase(
                phrase="alpha phrase",
                rationale="test invalid UTF-8 source",
                source=custom_source,
            ),
        )
        with tempfile.TemporaryDirectory() as tmp:
            repo_root = Path(tmp)
            (repo_root / custom_source).write_bytes(b"\xff\xfe\x00\x00")
            errors = checker.missing_phrase_errors(repo_root, phrases=phrases)
        self.assertEqual(1, len(errors))
        self.assertIn("cannot read", errors[0])
        self.assertIn("UnicodeDecodeError", errors[0])


class GovernancePhraseRationaleTests(unittest.TestCase):
    _LINE_NUMBER_GUARD_PATTERN = re.compile(r"(?::|#L|\bline[s]?\s)\d+")

    def test_no_governance_phrase_rationale_cites_line_number(self) -> None:
        """Rationales use symbolic anchors, not fragile line-number
        citations: colon-number (``:59``), GitHub line anchors
        (``#L59``), and prose ``line``/``lines`` references
        (``line 59``, ``lines 57-60``)."""
        for phrase in checker.GOVERNANCE_PHRASES:
            with self.subTest(phrase=phrase.phrase):
                self.assertIsNone(
                    self._LINE_NUMBER_GUARD_PATTERN.search(phrase.rationale),
                    f"Governance phrase {phrase.phrase!r} rationale "
                    f"{phrase.rationale!r} contains a line number",
                )

    def test_rejects_colon_line_number(self) -> None:
        self.assertIsNotNone(
            self._LINE_NUMBER_GUARD_PATTERN.search(
                "scripts/check_skill_frontmatter.py:59"
            )
        )

    def test_rejects_github_line_anchor(self) -> None:
        self.assertIsNotNone(
            self._LINE_NUMBER_GUARD_PATTERN.search(
                "scripts/check_skill_frontmatter.py#L59"
            )
        )

    def test_rejects_prose_line_citation(self) -> None:
        self.assertIsNotNone(
            self._LINE_NUMBER_GUARD_PATTERN.search(
                "scripts/check_skill_frontmatter.py line 59"
            )
        )

    def test_rejects_prose_line_range_citation(self) -> None:
        self.assertIsNotNone(
            self._LINE_NUMBER_GUARD_PATTERN.search(
                "scripts/check_skill_frontmatter.py lines 57-60"
            )
        )


class PythonStringLiteralsTests(unittest.TestCase):
    def test_implicit_concatenation_spanning_lines_is_merged(self) -> None:
        """An f-string plus a plain literal on the next line is one literal.

        A per-line text search would see only the suffix on either
        line and miss the full phrase; the AST walk must not.
        """
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.py"
            path.write_text(_VALID_ADR_AMENDMENTS, encoding="utf-8")
            literals = checker._python_string_literals(path)
        self.assertTrue(
            any("rewritten or replaced in place" in literal for literal in literals)
        )

    def test_unreadable_file_raises(self) -> None:
        with self.assertRaises(checker.GovernanceCheckError):
            checker._python_string_literals(Path("/nonexistent/check_foo.py"))

    def test_unparseable_file_raises(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "broken.py"
            path.write_text("def (:\n", encoding="utf-8")
            with self.assertRaises(checker.GovernanceCheckError):
                checker._python_string_literals(path)

    def test_non_utf8_file_raises_without_traceback(self) -> None:
        """Fail closed with a clean diagnostic on invalid UTF-8 (issue #855).

        ``UnicodeDecodeError`` is a ``ValueError`` subclass, not an
        ``OSError`` subclass; a bare ``except OSError`` around
        ``read_text(encoding="utf-8")`` lets a non-UTF-8 file crash with
        an unhandled traceback instead of raising
        ``GovernanceCheckError``.
        """
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "invalid_utf8.py"
            path.write_bytes(b"\xff\xfe\x00\x00")
            with self.assertRaises(checker.GovernanceCheckError) as raised:
                checker._python_string_literals(path)
        self.assertIn("UnicodeDecodeError", str(raised.exception))

    def test_module_docstring_excluded(self) -> None:
        """A module docstring must not count as a diagnostic string literal."""
        source = '"""Module docstring mentioning rewritten or replaced in place."""\n'
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.py"
            path.write_text(source, encoding="utf-8")
            literals = checker._python_string_literals(path)
        self.assertEqual([], literals)

    def test_function_docstring_excluded_but_body_string_included(self) -> None:
        """A function docstring is excluded; a body literal is not."""
        source = (
            "def _report_mutations(rel_posix, mutations):\n"
            '    """Print a diagnostic for rewritten or replaced in place."""\n'
            '    print(f"{rel_posix}: accepted or superseded decision text")\n'
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.py"
            path.write_text(source, encoding="utf-8")
            literals = checker._python_string_literals(path)
        self.assertFalse(
            any("rewritten or replaced in place" in literal for literal in literals)
        )
        self.assertTrue(
            any(
                "accepted or superseded decision text" in literal
                for literal in literals
            )
        )

    def test_class_docstring_excluded(self) -> None:
        """A class docstring is excluded from string literals."""
        source = (
            "class Foo:\n"
            '    """Docstring mentioning rewritten or replaced in place."""\n'
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.py"
            path.write_text(source, encoding="utf-8")
            literals = checker._python_string_literals(path)
        self.assertEqual([], literals)


class DiagnosticDriftTests(unittest.TestCase):
    def test_real_repo_diagnostic_contains_phrase(self) -> None:
        """Positive fixture: the real check_adr_amendments.py still matches."""
        self.assertEqual([], checker.diagnostic_drift_errors(checker.REPO_ROOT))

    def test_drifted_diagnostic_is_detected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo_root = _write_fixture_repo(
                Path(tmp), adr_amendments=_DRIFTED_ADR_AMENDMENTS
            )
            errors = checker.diagnostic_drift_errors(repo_root)
        self.assertEqual(1, len(errors))
        self.assertIn("diagnostic parity", errors[0])
        self.assertIn("rewritten or replaced in place", errors[0])
        self.assertIn(
            f"and {checker.SPEC_HIERARCHY_SKILL_RELATIVE.as_posix()} together",
            errors[0],
        )

    def test_drifted_diagnostic_for_agents_md_source(self) -> None:
        """A drifted diagnostic for an AGENTS.md-sourced phrase names AGENTS.md."""
        phrase = checker.GovernancePhrase(
            phrase="some agents invariant",
            rationale="test AGENTS.md dynamic source",
            source=checker.AGENTS_MD_RELATIVE,
            diagnostic_source=Path("scripts") / "check_adr_amendments.py",
        )
        with tempfile.TemporaryDirectory() as tmp:
            repo_root = _write_fixture_repo(Path(tmp))
            errors = checker.diagnostic_drift_errors(repo_root, phrases=(phrase,))
        self.assertEqual(1, len(errors))
        self.assertIn("diagnostic parity", errors[0])
        self.assertIn("and AGENTS.md together", errors[0])

    def test_docstring_phrase_does_not_satisfy_diagnostic_parity(self) -> None:
        """An invariant phrase appearing only in a docstring must trigger a diagnostic drift error."""
        docstring_only_source = (
            '"""Module docstring mentioning rewritten or replaced in place."""\n'
            "\n"
            "def _report_mutations(rel_posix, mutations):\n"
            '    print(f"{rel_posix}: accepted or superseded decision text was changed")\n'
        )
        with tempfile.TemporaryDirectory() as tmp:
            repo_root = _write_fixture_repo(
                Path(tmp), adr_amendments=docstring_only_source
            )
            errors = checker.diagnostic_drift_errors(repo_root)
        self.assertEqual(1, len(errors))
        self.assertIn("diagnostic parity", errors[0])
        self.assertIn("rewritten or replaced in place", errors[0])

    def test_shared_diagnostic_source_is_parsed_once(self) -> None:
        """Multiple phrases sharing one diagnostic_source parse it only once (issue #804 N2)."""
        shared_source = Path("scripts") / "check_adr_amendments.py"
        phrases = (
            checker.GovernancePhrase(
                phrase="rewritten or replaced in place",
                rationale="present in fixture",
                diagnostic_source=shared_source,
            ),
            checker.GovernancePhrase(
                phrase="accepted or superseded",
                rationale="also present in fixture",
                diagnostic_source=shared_source,
            ),
        )
        with tempfile.TemporaryDirectory() as tmp:
            repo_root = _write_fixture_repo(Path(tmp))
            with mock.patch.object(
                checker,
                "_python_string_literals",
                wraps=checker._python_string_literals,
            ) as wrapped:
                errors = checker.diagnostic_drift_errors(repo_root, phrases=phrases)
        self.assertEqual([], errors)
        wrapped.assert_called_once_with(repo_root / shared_source)

    def test_shared_diagnostic_source_evaluates_phrases_independently(self) -> None:
        """Two phrases sharing one source must not share a cached boolean."""
        shared_source = Path("scripts") / "check_adr_amendments.py"
        phrases = (
            checker.GovernancePhrase(
                phrase="rewritten or replaced in place",
                rationale="present in fixture",
                diagnostic_source=shared_source,
            ),
            checker.GovernancePhrase(
                phrase="absent governance phrase",
                rationale="absent from fixture",
                diagnostic_source=shared_source,
            ),
        )
        with tempfile.TemporaryDirectory() as tmp:
            repo_root = _write_fixture_repo(Path(tmp))
            # Present phrase followed by absent phrase:
            errors = checker.diagnostic_drift_errors(repo_root, phrases=phrases)
            self.assertEqual(1, len(errors))
            self.assertIn("diagnostic parity", errors[0])
            self.assertIn("absent governance phrase", errors[0])

            # Absent phrase followed by present phrase:
            phrases_reversed = (phrases[1], phrases[0])
            errors_reversed = checker.diagnostic_drift_errors(
                repo_root, phrases=phrases_reversed
            )
            self.assertEqual(1, len(errors_reversed))
            self.assertIn("diagnostic parity", errors_reversed[0])
            self.assertIn("absent governance phrase", errors_reversed[0])

    def test_unreadable_diagnostic_source_reports_error(self) -> None:
        """A nonexistent diagnostic_source exercises the GovernanceCheckError branch."""
        missing_source = Path("scripts") / "nonexistent_diagnostic_source.py"
        phrase = checker.GovernancePhrase(
            phrase="some invariant phrase",
            rationale="test unreadable source error handling",
            diagnostic_source=missing_source,
        )
        with tempfile.TemporaryDirectory() as tmp:
            repo_root = Path(tmp)
            errors = checker.diagnostic_drift_errors(repo_root, phrases=(phrase,))
        self.assertEqual(1, len(errors))
        self.assertIn("ERROR: cannot read", errors[0])
        self.assertIn("nonexistent_diagnostic_source.py", errors[0])

    def test_unparseable_diagnostic_source_reports_error(self) -> None:
        """A broken diagnostic_source exercises the GovernanceCheckError branch on syntax error."""
        phrase = checker.GovernancePhrase(
            phrase="some invariant phrase",
            rationale="test unparseable source error handling",
            diagnostic_source=Path("scripts") / "broken_diagnostic_source.py",
        )
        with tempfile.TemporaryDirectory() as tmp:
            repo_root = Path(tmp)
            scripts_dir = repo_root / "scripts"
            scripts_dir.mkdir()
            (scripts_dir / "broken_diagnostic_source.py").write_text(
                "def (:\n", encoding="utf-8"
            )
            errors = checker.diagnostic_drift_errors(repo_root, phrases=(phrase,))
        self.assertEqual(1, len(errors))
        self.assertIn("ERROR: cannot parse", errors[0])
        self.assertIn("broken_diagnostic_source.py", errors[0])


class PreCommitConfigTests(unittest.TestCase):
    def _get_agents_governance_hook(self) -> dict[str, object]:
        # Deferred so this module's own import stays standard-library-only
        # at module scope; ``ALLOWED_DEFERRED_IMPORTS`` in
        # scripts/check_gate_invariant.py vets this function body's PyYAML
        # import (ADR-0005 item 1 amendment).
        import yaml

        config_path = checker.REPO_ROOT / ".pre-commit-config.yaml"
        self.assertTrue(config_path.is_file(), f"{config_path} does not exist")
        with open(config_path, encoding="utf-8") as stream:
            data = yaml.safe_load(stream)
        self.assertIsInstance(
            data, dict, ".pre-commit-config.yaml must parse as a mapping"
        )
        for repo in data.get("repos") or []:
            if not isinstance(repo, dict):
                continue
            for hook in repo.get("hooks") or []:
                if isinstance(hook, dict) and hook.get("id") == "agents-governance":
                    return hook
        self.fail("agents-governance hook not found in .pre-commit-config.yaml")

    def _get_hook_files_pattern(self) -> re.Pattern[str]:
        hook = self._get_agents_governance_hook()
        files_pattern = hook.get("files")
        self.assertIsInstance(
            files_pattern, str, "agents-governance hook missing files pattern"
        )
        return re.compile(files_pattern)

    def test_agents_governance_hook_covers_all_diagnostic_sources(self) -> None:
        """The agents-governance hook files regex must cover every diagnostic_source in GOVERNANCE_PHRASES."""
        pattern = self._get_hook_files_pattern()
        for phrase in checker.GOVERNANCE_PHRASES:
            if phrase.diagnostic_source is not None:
                source_posix = phrase.diagnostic_source.as_posix()
                self.assertIsNotNone(
                    pattern.search(source_posix),
                    f"GOVERNANCE_PHRASES diagnostic_source '{source_posix}' "
                    f"is not matched by .pre-commit-config.yaml's agents-governance "
                    f"files pattern: {pattern.pattern}",
                )

    def test_unmatched_diagnostic_source_detected(self) -> None:
        """Fails if a GovernancePhrase references a diagnostic_source not in the files pattern."""
        pattern = self._get_hook_files_pattern()
        unregistered = checker.GovernancePhrase(
            phrase="foo",
            rationale="bar",
            diagnostic_source=Path("scripts") / "check_unregistered_future_script.py",
        )
        assert unregistered.diagnostic_source is not None
        self.assertIsNone(pattern.search(unregistered.diagnostic_source.as_posix()))

    def test_agents_governance_hook_covers_all_phrase_sources(self) -> None:
        """The agents-governance hook files regex must cover every declared phrase source."""
        pattern = self._get_hook_files_pattern()
        for phrase in checker.GOVERNANCE_PHRASES:
            source_posix = phrase.source.as_posix()
            self.assertIsNotNone(
                pattern.search(source_posix),
                f"GOVERNANCE_PHRASES source '{source_posix}' is not matched by "
                f".pre-commit-config.yaml's agents-governance files pattern: "
                f"{pattern.pattern}",
            )

    def test_agents_governance_hook_has_always_run(self) -> None:
        """The agents-governance hook must set always_run: true.

        Without this flag, pre-commit can skip the governance check when
        AGENTS.md is staged for deletion or renaming, silently
        reintroducing the failure mode from Issue #804.
        """
        hook = self._get_agents_governance_hook()
        self.assertIs(
            hook.get("always_run"),
            True,
            "agents-governance hook must specify always_run: true in "
            ".pre-commit-config.yaml",
        )

    def test_get_agents_governance_hook_handles_null_repos_and_hooks(self) -> None:
        """A null ``repos`` or ``hooks`` value must fail cleanly, not raise.

        ``yaml.safe_load`` maps an explicit or implicit null value
        (``repos: null``, ``hooks: ~``, or a key with no value) to
        ``None``, so ``dict.get(key, default)`` returns ``None`` rather
        than the fallback. Iterating over that ``None`` raises
        ``TypeError: 'NoneType' object is not iterable`` instead of the
        intended ``self.fail`` diagnostic.
        """
        synthetic_configs = [
            "repos: null\n",
            "repos:\n  - null\n",
            "repos:\n  - repo: local\n    hooks: null\n",
            "repos:\n  - repo: local\n    hooks:\n      - null\n",
        ]
        for config_content in synthetic_configs:
            with self.subTest(config=config_content):
                with (
                    mock.patch(
                        "builtins.open", mock.mock_open(read_data=config_content)
                    ),
                    self.assertRaises(AssertionError) as ctx,
                ):
                    self._get_agents_governance_hook()
                self.assertIn("agents-governance hook not found", str(ctx.exception))


class CheckTests(unittest.TestCase):
    def test_valid_repo_passes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo_root = _write_fixture_repo(Path(tmp))
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                result = checker.check(repo_root=repo_root)
        self.assertEqual(0, result)
        self.assertIn("Validated 17", stdout.getvalue())

    def test_missing_phrase_fails_with_actionable_diagnostic(self) -> None:
        corrupted = _VALID_SPEC_HIERARCHY_SKILL.replace(
            "never rewritten or replaced in place", "never rewritten in place"
        )
        with tempfile.TemporaryDirectory() as tmp:
            repo_root = _write_fixture_repo(Path(tmp), spec_hierarchy_skill=corrupted)
            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                result = checker.check(repo_root=repo_root)
        self.assertEqual(1, result)
        self.assertIn("rewritten or replaced in place", stderr.getvalue())

    def test_missing_agents_md_phrase_fails_with_actionable_diagnostic(self) -> None:
        """Omission of an AGENTS.md governance phrase causes check() to exit 1."""
        cases = [
            (
                "An isolated checkout for rebasing or review validation",
                "Rebasing or review validation",
                "An isolated checkout for rebasing or review validation",
            ),
            (
                "remove it when done",
                "remove when done",
                "remove it when done",
            ),
            (
                "GitHub closing keyword",
                "closing keyword",
                "GitHub closing keyword",
            ),
            (
                "Related to #<N> instead",
                "Related to #<N>",
                "Related to #<N> instead",
            ),
            (
                "coverage unnoticed",
                "coverage",
                "coverage unnoticed",
            ),
            (
                "independent Fullsend reviewer",
                "Fullsend reviewer",
                "independent Fullsend reviewer",
            ),
            (
                "list the CI configuration skipped in the PR body",
                "",
                "list the CI configuration skipped in the PR body",
            ),
            (
                "Do not claim gate or CI-configuration checks passed",
                "Do not claim neither passed",
                "Do not claim gate or CI-configuration checks passed",
            ),
            (
                "retire the old record in the same specification PR",
                "retire the old record",
                "retire the old record in the same specification PR",
            ),
            (
                "retag tests in the implementation PR that follows",
                "retag tests",
                "retag tests in the implementation PR that follows",
            ),
        ]
        for original, replacement, phrase in cases:
            with self.subTest(phrase=phrase):
                corrupted = _VALID_AGENTS_MD.replace(original, replacement)
                self.assertNotEqual(corrupted, _VALID_AGENTS_MD)
                with tempfile.TemporaryDirectory() as tmp:
                    repo_root = _write_fixture_repo(Path(tmp), agents_md=corrupted)
                    stderr = io.StringIO()
                    with contextlib.redirect_stderr(stderr):
                        result = checker.check(repo_root=repo_root)
                self.assertEqual(1, result)
                self.assertIn(
                    f'governance invariant phrase missing: "{phrase}"',
                    stderr.getvalue(),
                )

    def test_missing_agents_md_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                result = checker.check(repo_root=Path(tmp))
        self.assertEqual(1, result)
        self.assertIn("cannot read", stderr.getvalue())


class MainTests(unittest.TestCase):
    def test_main_returns_check_exit_code(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo_root = _write_fixture_repo(Path(tmp))
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                result = checker.main(["--repo-root", str(repo_root)])
        self.assertEqual(0, result)

    def test_main_ignores_positional_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo_root = _write_fixture_repo(Path(tmp))
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                result = checker.main(["--repo-root", str(repo_root), "AGENTS.md"])
        self.assertEqual(0, result)


if __name__ == "__main__":
    unittest.main()
