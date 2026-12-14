from __future__ import annotations

import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

if __package__:
    from scripts import check_skill_variable_isolation as checker
else:
    import check_skill_variable_isolation as checker


class ExtractBashBlocksTests(unittest.TestCase):
    """Unit coverage for ``extract_bash_blocks``."""

    def test_extracts_only_bash_fenced_blocks(self) -> None:
        text = (
            "```text\nnot bash\n```\n\n```bash\necho hi\n```\n\n```\nno language\n```\n"
        )
        blocks = checker.extract_bash_blocks(text.splitlines())
        self.assertEqual(1, len(blocks))
        _, block_lines = blocks[0]
        self.assertEqual(["echo hi"], block_lines)

    def test_bash_with_trailing_info_is_still_bash(self) -> None:
        text = "```bash title=example\nVAR=1\n```\n"
        blocks = checker.extract_bash_blocks(text.splitlines())
        self.assertEqual(1, len(blocks))


class CheckSkillMarkdownTests(unittest.TestCase):
    """Unit coverage for ``check_skill_markdown`` against in-memory fixtures."""

    def test_cross_block_variable_leakage_detected(self) -> None:
        # Block 1 defines a variable; block 2 references it without
        # re-defining it or loading it back from disk.
        content = (
            "```bash\n"
            'branch_name="feature-x"\n'
            "```\n"
            "\n"
            "```bash\n"
            'git checkout "$branch_name"\n'
            "```\n"
        )
        violations = checker.check_skill_markdown(content)
        self.assertEqual(1, len(violations))
        self.assertIn("branch_name", violations[0])

    def test_persisted_or_redefined_variable_allowed(self) -> None:
        # A variable redefined in the referencing block -- including by
        # reading a value persisted to disk -- is not flagged.
        content = (
            "```bash\n"
            'echo "feature-x" > /tmp/branch\n'
            "```\n"
            "\n"
            "```bash\n"
            "branch_name=$(cat /tmp/branch)\n"
            'git checkout "$branch_name"\n'
            "```\n"
        )
        self.assertEqual([], checker.check_skill_markdown(content))

    def test_standard_env_and_special_parameters_ignored(self) -> None:
        # Special shell parameters never match the variable-name pattern,
        # and common environment variables are allowlisted.
        content = (
            "```bash\n"
            "git status\n"
            "```\n"
            "\n"
            "```bash\n"
            'echo $? && cd "$HOME" && echo "$PATH"\n'
            "```\n"
        )
        self.assertEqual([], checker.check_skill_markdown(content))

    def test_variable_never_assigned_in_file_is_not_flagged(self) -> None:
        # A variable the file only ever references (never assigns with
        # VAR=...) is treated as an externally supplied input, not a leak.
        content = (
            "```bash\n"
            ': "${ISSUE_NUMBER:?set the issue number}"\n'
            'gh issue view "$ISSUE_NUMBER"\n'
            "```\n"
            "\n"
            "```bash\n"
            'gh issue comment "$ISSUE_NUMBER" --body hi\n'
            "```\n"
        )
        self.assertEqual([], checker.check_skill_markdown(content))

    def test_same_shell_marker_suppresses_all_findings(self) -> None:
        content = (
            f"{checker.SAME_SHELL_MARKER}\n"
            "```bash\n"
            "branch_name=feature-x\n"
            "```\n"
            "\n"
            "```bash\n"
            'git checkout "$branch_name"\n'
            "```\n"
        )
        self.assertEqual([], checker.check_skill_markdown(content))

    def test_export_assignment_counts_as_definition(self) -> None:
        content = (
            "```bash\n"
            "export FULLSEND_TARGET_VERSION=v1.0.0\n"
            "```\n"
            "\n"
            "```bash\n"
            "FULLSEND_TARGET_VERSION=v1.0.0\n"
            'echo "$FULLSEND_TARGET_VERSION"\n'
            "```\n"
        )
        self.assertEqual([], checker.check_skill_markdown(content))

    def test_case_arm_assignment_leakage_detected(self) -> None:
        # A variable assigned inside a case statement arm in an earlier block
        # is flagged when referenced in a later block without being redefined.
        # Mirrors the platform-detection case pattern in cli-installation.md.
        content = (
            "```bash\n"
            'case "$(uname -s):$(uname -m)" in\n'
            "  Darwin:arm64) FULLSEND_GOOS=darwin; FULLSEND_GOARCH=arm64 ;;\n"
            "  Linux:x86_64) FULLSEND_GOOS=linux; FULLSEND_GOARCH=amd64 ;;\n"
            "esac\n"
            "```\n"
            "\n"
            "```bash\n"
            'echo "$FULLSEND_GOOS $FULLSEND_GOARCH"\n'
            "```\n"
        )
        violations = checker.check_skill_markdown(content)
        self.assertEqual(2, len(violations))
        self.assertTrue(any("FULLSEND_GOOS" in v for v in violations))
        self.assertTrue(any("FULLSEND_GOARCH" in v for v in violations))

    def test_case_arm_assignment_redefined_in_later_block_allowed(self) -> None:
        content = (
            "```bash\n"
            'case "$(uname -s)" in\n'
            "  Darwin) FULLSEND_GOOS=darwin ;;\n"
            "  Linux) FULLSEND_GOOS=linux ;;\n"
            "esac\n"
            "```\n"
            "\n"
            "```bash\n"
            "FULLSEND_GOOS=linux\n"
            'echo "$FULLSEND_GOOS"\n'
            "```\n"
        )
        self.assertEqual([], checker.check_skill_markdown(content))

    def test_assignment_after_logical_or_and_background_detected(self) -> None:
        # Variables assigned following `||` or `&` command separators in an earlier
        # block are recorded as definitions and flagged when referenced in a later
        # block without redefinition.
        content = (
            "```bash\n"
            'cmd || FALLBACK_VAR="default"\n'
            "long_task & BG_JOB_VAR=started\n"
            "```\n"
            "\n"
            "```bash\n"
            'echo "$FALLBACK_VAR $BG_JOB_VAR"\n'
            "```\n"
        )
        violations = checker.check_skill_markdown(content)
        self.assertEqual(2, len(violations))
        self.assertTrue(any("FALLBACK_VAR" in v for v in violations))
        self.assertTrue(any("BG_JOB_VAR" in v for v in violations))

    def test_quoted_prose_containing_separator_does_not_mask_leak(self) -> None:
        # Quoted strings containing ')' or ';' (e.g. echo or printf prose)
        # must not be treated as real definitions that could mask a later
        # genuine leak of the same variable name across blocks.
        content = (
            "```bash\n"
            "LEAKED_VAR=initial_value\n"
            "```\n"
            "\n"
            "```bash\n"
            'echo "(see docs) LEAKED_VAR=example is just an illustration"\n'
            "printf '(note) ; LEAKED_VAR=example\\n'\n"
            'echo "$LEAKED_VAR"\n'
            "```\n"
        )
        violations = checker.check_skill_markdown(content)
        self.assertEqual(1, len(violations))
        self.assertIn("LEAKED_VAR", violations[0])

    def test_quoted_prose_containing_separator_not_treated_as_definition(self) -> None:
        # Incidental prose inside quotes shaped like `) VAR=value` or
        # `; VAR=value` is not treated as a variable definition, so a later
        # reference is treated as an externally supplied variable, not a leak.
        content = (
            "```bash\n"
            'echo "(see docs) PR_NUMBER=123 is just an example"\n'
            "```\n"
            "\n"
            "```bash\n"
            'echo "$PR_NUMBER"\n'
            "```\n"
        )
        self.assertEqual([], checker.check_skill_markdown(content))

    def test_name_collision_across_blocks_is_flagged(self) -> None:
        # A later block's "${VAR:-}" default-empty guard still counts as a
        # reference, even though it never crashes on an unset variable.
        content = (
            "```bash\n"
            'LABELS="$(gh api labels)"\n'
            "```\n"
            "\n"
            "```bash\n"
            '[ -n "${LABELS:-}" ] && ARGS+=(--label "$LABELS")\n'
            "```\n"
        )
        violations = checker.check_skill_markdown(content)
        self.assertEqual(1, len(violations))
        self.assertIn("LABELS", violations[0])

    def test_source_statement_exempts_the_whole_block(self) -> None:
        content = (
            "```bash\n"
            'printf "branch_name=feature-x\\n" > /tmp/state.sh\n'
            "```\n"
            "\n"
            "```bash\n"
            'source "/tmp/state.sh"\n'
            'git checkout "$branch_name"\n'
            "```\n"
        )
        self.assertEqual([], checker.check_skill_markdown(content))

    def test_dot_statement_exempts_the_whole_block(self) -> None:
        content = (
            "```bash\n"
            'printf "branch_name=feature-x\\n" > /tmp/state.sh\n'
            "```\n"
            "\n"
            "```bash\n"
            '. "/tmp/state.sh"\n'
            'git checkout "$branch_name"\n'
            "```\n"
        )
        self.assertEqual([], checker.check_skill_markdown(content))

    def test_for_loop_variable_is_block_local(self) -> None:
        content = (
            "```bash\n"
            'for ISSUE in "${ISSUE_NUMBERS[@]}"; do\n'
            '  echo "$ISSUE"\n'
            "done\n"
            "```\n"
        )
        self.assertEqual([], checker.check_skill_markdown(content))

    def test_read_variables_are_block_local(self) -> None:
        content = (
            "```bash\n"
            "while read -r FIRST SECOND; do\n"
            '  echo "$FIRST $SECOND"\n'
            'done <"$FILE"\n'
            "```\n"
        )
        # FIRST/SECOND are read-bound within the block; FILE is referenced
        # but never assigned anywhere in the file, so it is not flagged.
        self.assertEqual([], checker.check_skill_markdown(content))

    def test_read_with_argument_flags_leakage_detected(self) -> None:
        # Variables bound via argument-taking read flags (such as `read -p "..." VAR`)
        # in an earlier block are detected as defined and flagged when referenced
        # in a later block without redefinition.
        content = (
            "```bash\n"
            'read -p "Enter username: " USERNAME\n'
            "```\n"
            "\n"
            "```bash\n"
            'echo "$USERNAME"\n'
            "```\n"
        )
        violations = checker.check_skill_markdown(content)
        self.assertEqual(1, len(violations))
        self.assertIn("USERNAME", violations[0])

    def test_read_with_argument_flags_redefined_in_later_block_allowed(self) -> None:
        content = (
            "```bash\n"
            'read -p "Enter username: " USERNAME\n'
            "```\n"
            "\n"
            "```bash\n"
            'read -p "Confirm username: " USERNAME\n'
            'echo "$USERNAME"\n'
            "```\n"
        )
        self.assertEqual([], checker.check_skill_markdown(content))

    def test_three_blocks_only_flags_the_unrepaired_one(self) -> None:
        content = (
            "```bash\n"
            "VAR=1\n"
            "```\n"
            "\n"
            "```bash\n"
            "VAR=1\n"
            'echo "$VAR"\n'
            "```\n"
            "\n"
            "```bash\n"
            'echo "$VAR"\n'
            "```\n"
        )
        violations = checker.check_skill_markdown(content)
        self.assertEqual(1, len(violations))
        self.assertIn("line 11", violations[0])

    def test_arithmetic_expansion_cross_block_leak_detected(self) -> None:
        # Block 1 defines a variable; block 2 references it, unset, inside a
        # $((...)) arithmetic expansion -- a bare identifier, no $ prefix.
        content = "```bash\nCOUNT=1\n```\n\n```bash\nNEXT=$((COUNT + 1))\n```\n"
        violations = checker.check_skill_markdown(content)
        self.assertEqual(1, len(violations))
        self.assertIn("COUNT", violations[0])

    def test_arithmetic_evaluation_command_cross_block_leak_detected(self) -> None:
        # Block 1 defines a variable; block 2 evaluates it, unset, inside a
        # standalone ((...)) arithmetic command.
        content = (
            "```bash\n"
            "RETRIES=0\n"
            "```\n"
            "\n"
            "```bash\n"
            "if (( RETRIES > 3 )); then exit 1; fi\n"
            "```\n"
        )
        violations = checker.check_skill_markdown(content)
        self.assertEqual(1, len(violations))
        self.assertIn("RETRIES", violations[0])

    def test_arithmetic_expression_non_variable_tokens_ignored(self) -> None:
        # Integer literals and operators are never mistaken for variable
        # names; a block with only literals in arithmetic context is clean.
        content = "```bash\nRESULT=$(( 42 + 10 * 2 ))\n(( 100 > 50 ))\n```\n"
        self.assertEqual([], checker.check_skill_markdown(content))

    def test_arithmetic_expansion_redefined_in_same_block_allowed(self) -> None:
        # COUNT is both referenced and redefined in the same block (the
        # common `COUNT=$((COUNT + 1))` counter-increment idiom), so it is
        # not flagged -- consistent with the existing redefinition rule.
        content = (
            "```bash\n"
            "COUNT=1\n"
            "```\n"
            "\n"
            "```bash\n"
            "COUNT=$((COUNT + 1))\n"
            'echo "$COUNT"\n'
            "```\n"
        )
        self.assertEqual([], checker.check_skill_markdown(content))

    def test_arithmetic_command_substitution_not_mistaken_for_arithmetic(
        self,
    ) -> None:
        # A plain $(...) command substitution is not treated as a $((...))
        # arithmetic expansion: the identifiers it contains are ordinary
        # command text, not bare arithmetic variable references.
        content = "```bash\nCOUNT=1\n```\n\n```bash\necho $(date +%s)\n```\n"
        self.assertEqual([], checker.check_skill_markdown(content))

    def test_arithmetic_nested_command_substitution_ignored(self) -> None:
        # Command names and arguments inside a nested $(...) command substitution
        # within an arithmetic expression are ordinary command text, not bare
        # arithmetic variable references.
        content = (
            "```bash\n"
            "date=1\n"
            "s=1\n"
            "COUNT=1\n"
            "```\n"
            "\n"
            "```bash\n"
            "COUNT=5\n"
            "NEXT=$(( $(date +%s) + COUNT ))\n"
            "```\n"
        )
        self.assertEqual([], checker.check_skill_markdown(content))

        # A real bare-identifier reference alongside the nested command
        # substitution is still detected as a cross-block leak.
        leak_content = (
            "```bash\n"
            "date=1\n"
            "TOTAL=1\n"
            "```\n"
            "\n"
            "```bash\n"
            "NEXT=$(( $(date +%s) + TOTAL ))\n"
            "```\n"
        )
        violations = checker.check_skill_markdown(leak_content)
        self.assertEqual(1, len(violations))
        self.assertIn("TOTAL", violations[0])
        self.assertNotIn("date", violations[0])

    def test_arithmetic_assignment_command_treated_as_definition(self) -> None:
        # Block 1 defines COUNT; block 2 reassigns COUNT via (( COUNT = 5 ))
        # without referencing its prior value. Because (( VAR = ... )) is an
        # arithmetic assignment definition, block 2 does not leak.
        content = "```bash\nCOUNT=1\n```\n\n```bash\n(( COUNT = 5 ))\n```\n"
        self.assertEqual([], checker.check_skill_markdown(content))

    def test_arithmetic_compound_assignment_treated_as_definition(self) -> None:
        # Block 1 defines COUNT; block 2 increments it via (( COUNT += 1 )).
        # COUNT is both referenced and redefined in block 2, so it is allowed.
        content = (
            '```bash\nCOUNT=1\n```\n\n```bash\n(( COUNT += 1 ))\necho "$COUNT"\n```\n'
        )
        self.assertEqual([], checker.check_skill_markdown(content))

    def test_arithmetic_assignment_flags_cross_block_leak_in_later_block(self) -> None:
        # Block 1 defines COUNT via (( COUNT = 5 )). Block 2 references it
        # without redefining it. The cross-block leak must be detected.
        content = '```bash\n(( COUNT = 5 ))\n```\n\n```bash\necho "$COUNT"\n```\n'
        violations = checker.check_skill_markdown(content)
        self.assertEqual(1, len(violations))
        self.assertIn("COUNT", violations[0])

    def test_arithmetic_comparison_not_mistaken_for_definition(self) -> None:
        # Block 1 defines COUNT. Block 2 evaluates it in comparisons (==, <=, >=, !=).
        # These are comparisons, not assignments, so COUNT is not defined in
        # block 2 and the leak from block 1 is flagged.
        for op in ("==", "<=", ">=", "!="):
            with self.subTest(op=op):
                content = (
                    "```bash\n"
                    "COUNT=1\n"
                    "```\n"
                    "\n"
                    f"```bash\n"
                    f"if (( COUNT {op} 5 )); then exit 1; fi\n"
                    "```\n"
                )
                violations = checker.check_skill_markdown(content)
                self.assertEqual(1, len(violations))
                self.assertIn("COUNT", violations[0])

    def test_arithmetic_hex_and_based_literals_ignored(self) -> None:
        # Hexadecimal (0x1A) and based (16#1A) integer literals contain
        # letters, but must not be extracted as variable references or
        # trigger false-positive leaks against variables with matching names.
        # PROBE is a companion probe variable: defined uninitialized in
        # block 1 and referenced live via '(( PROBE > 0 ))' in block 2, it
        # proves the block was actually evaluated -- if arithmetic
        # extraction silently dropped the based-literal expressions instead
        # of merely ignoring them, the PROBE leak would go undetected too.
        content = (
            "```bash\n"
            "x1A=1\n"
            "A=1\n"
            "PROBE=1\n"
            "```\n"
            "\n"
            "```bash\n"
            "RESULT=$(( 0x1A + 16#1A + 1 ))\n"
            "(( 0XFF > 2#1010 ))\n"
            "(( PROBE > 0 ))\n"
            "```\n"
        )
        violations = checker.check_skill_markdown(content)
        self.assertEqual(1, len(violations))
        self.assertIn("'PROBE'", violations[0])
        self.assertNotIn("'x1A'", violations[0])
        self.assertNotIn("'A'", violations[0])

    def test_arithmetic_let_command_unparsed_known_limitation(self) -> None:
        # Acknowledged limitation (issue #966): `let "..."` arithmetic commands
        # are not currently parsed for bare-identifier variable references.
        # This test documents that a cross-block reference via `let` is
        # currently unflagged, as noted in `_extract_arithmetic_expressions()`.
        # PROBE is a companion probe variable: defined in block 1 and
        # referenced live via '(( PROBE > 0 ))' in block 2, it proves the
        # block was actually evaluated -- if arithmetic extraction silently
        # skipped the block instead of merely failing to parse `let`, the
        # PROBE leak would go undetected too.
        content = (
            "```bash\nCOUNT=1\nPROBE=1\n```\n\n"
            '```bash\nlet "NEXT = COUNT + 1"\n(( PROBE > 0 ))\n```\n'
        )
        violations = checker.check_skill_markdown(content)
        self.assertEqual(1, len(violations))
        self.assertIn("PROBE", violations[0])
        self.assertNotIn("COUNT", violations[0])

    def test_arithmetic_in_comment_and_single_quotes_ignored(self) -> None:
        # Comments and single-quoted strings containing arithmetic syntax
        # must not be treated as active variable references: bash never
        # evaluates '((...))' text inside a comment or single quotes. PROBE
        # is a companion probe variable defined in block 1 and referenced
        # live in block 2: if comment/quote masking silently dropped the
        # whole block instead of only the suppressed COUNT references, the
        # PROBE leak would vanish too and this test would catch it.
        content = (
            "```bash\n"
            "COUNT=1\n"
            "PROBE=1\n"
            "```\n\n"
            "```bash\n"
            "# bump (( COUNT )) here\n"
            "echo 'use (( COUNT )) syntax'\n"
            "echo '$(( COUNT + 1 ))'\n"
            "(( PROBE > 0 ))\n"
            "```\n"
        )
        violations = checker.check_skill_markdown(content)
        self.assertEqual(1, len(violations))
        self.assertIn("PROBE", violations[0])
        self.assertNotIn("COUNT", violations[0])

    def test_arithmetic_comment_mutation_not_treated_as_definition(self) -> None:
        # A unary mutation mentioned only inside a comment must not count as
        # a definition; 'count' is never defined anywhere in the file, and
        # block 2's reference to it is an undefined-variable reference rather
        # than a cross-block leak -- not flagged, per the existing 'referenced
        # but never assigned' rule.
        content = (
            "```bash\n"
            "# note: (( count++ )) increments the counter\n"
            "```\n\n"
            "```bash\n"
            'echo "$count"\n'
            "```\n"
        )
        self.assertEqual([], checker.check_skill_markdown(content))

        # To isolate comment-masking from the 'never defined' pass-through
        # rule, define 'count' in block 2 and reference it in block 3:
        # the cross-block leak identifies block 2 (line 6) as the earliest
        # defining block, not the comment in block 1 (line 2).
        content_with_def = (
            "```bash\n"
            "# note: (( count++ )) increments the counter\n"
            "```\n\n"
            "```bash\n"
            "count=1\n"
            "```\n\n"
            "```bash\n"
            'echo "$count"\n'
            "```\n"
        )
        violations = checker.check_skill_markdown(content_with_def)
        self.assertEqual(1, len(violations))
        self.assertIn("line 6", violations[0])
        self.assertIn("count", violations[0])

    def test_arithmetic_reference_between_double_quotes_with_apostrophes_detected(
        self,
    ) -> None:
        # Multiple double-quoted strings containing apostrophes (e.g. "it's"
        # and "that's") must not cause intervening or trailing arithmetic
        # constructs to be masked as if single-quoted.
        cases = (
            # Arithmetic expansion between two double-quoted strings with apostrophes:
            'echo "it\'s fine" ; echo $(( COUNT + 1 )) ; echo "that\'s all"',
            # Arithmetic command between two double-quoted strings with apostrophes:
            'echo "it\'s fine" ; (( COUNT > 0 )) ; echo "that\'s all"',
            # Arithmetic expansion inside double-quoted string with apostrophes:
            'echo "it\'s $(( COUNT + 1 ))" ; echo "that\'s all"',
            # Arithmetic construct after double-quoted strings with apostrophes:
            'echo "it\'s fine" ; echo "that\'s all" ; (( COUNT > 0 ))',
        )
        for cmd in cases:
            with self.subTest(cmd=cmd):
                content = f"```bash\nCOUNT=1\n```\n\n```bash\n{cmd}\n```\n"
                violations = checker.check_skill_markdown(content)
                self.assertEqual(1, len(violations))
                self.assertIn("COUNT", violations[0])

    def test_arithmetic_reference_after_comment_with_apostrophe_detected(
        self,
    ) -> None:
        # A comment containing an apostrophe (e.g. "don't" or "it's") must
        # not cause intervening text or subsequent lines to be masked as a
        # single-quoted string; following arithmetic constructs and
        # single-quoted string literals in the same block must still be
        # detected as active references.
        cases = (
            # Arithmetic expansion on next line after comment with apostrophe:
            "# don't increment count here\necho $(( COUNT + 1 ))",
            # Arithmetic command on next line after comment with apostrophe:
            "# don't increment count here\n(( COUNT > 0 ))",
            # Comment with apostrophe followed by single-quoted string and arithmetic:
            "# don't increment count here\necho 'literal'\n(( COUNT > 0 ))",
            # Comment with apostrophe and quotes on same line followed by arithmetic:
            "# don't do 'this'\n(( COUNT > 0 ))",
        )
        for cmd in cases:
            with self.subTest(cmd=cmd):
                content = f"```bash\nCOUNT=1\n```\n\n```bash\n{cmd}\n```\n"
                violations = checker.check_skill_markdown(content)
                self.assertEqual(1, len(violations))
                self.assertIn("COUNT", violations[0])

        # A unary mutation after a comment with an apostrophe defines the
        # variable; a later block referencing it without redefining is flagged.
        mutation_content = (
            '```bash\n# it\'s fine\n(( COUNT++ ))\n```\n\n```bash\necho "$COUNT"\n```\n'
        )
        violations = checker.check_skill_markdown(mutation_content)
        self.assertEqual(1, len(violations))
        self.assertIn("COUNT", violations[0])
        self.assertIn("line 2", violations[0])

        # A comment containing an apostrophe and arithmetic syntax must
        # still be ignored as an active reference. PROBE is a companion
        # probe variable: defined in block 1 and referenced live via
        # '(( PROBE > 0 ))' in block 2, it proves the block was actually
        # evaluated -- if comment masking silently dropped the whole block
        # instead of only the suppressed COUNT reference, the PROBE leak
        # would vanish too and this assertion would catch it.
        content = (
            "```bash\n"
            "COUNT=1\n"
            "PROBE=1\n"
            "```\n\n"
            "```bash\n"
            "# don't use (( COUNT )) here\n"
            "echo 'done'\n"
            "(( PROBE > 0 ))\n"
            "```\n"
        )
        violations = checker.check_skill_markdown(content)
        self.assertEqual(1, len(violations))
        self.assertIn("PROBE", violations[0])
        self.assertNotIn("COUNT", violations[0])

    def test_arithmetic_reference_after_double_quoted_hash_detected(self) -> None:
        # A '#' legitimately inside a double-quoted string must not cause the
        # rest of the line to be discarded as a comment; a following arithmetic
        # construct on the same line is live and must still be checked.
        content = (
            '```bash\nVAR=1\n```\n\n```bash\necho "text #tag" ; (( VAR > 0 ))\n```\n'
        )
        violations = checker.check_skill_markdown(content)
        self.assertEqual(1, len(violations))
        self.assertIn("VAR", violations[0])

    def test_arithmetic_reference_after_apostrophe_hash_double_quoted_string_detected(
        self,
    ) -> None:
        # A double-quoted string combining an apostrophe and a '#' must not
        # be misparsed as a comment or single-quoted string; a following
        # arithmetic construct on the same line is live and must still be
        # checked.
        content = (
            "```bash\n"
            "COUNT=1\n"
            "```\n"
            "\n"
            "```bash\n"
            'echo "it\'s #not-a-comment" ; (( COUNT > 0 ))\n'
            "```\n"
        )
        violations = checker.check_skill_markdown(content)
        self.assertEqual(1, len(violations))
        self.assertIn("COUNT", violations[0])

    def test_arithmetic_reference_after_word_internal_cmd_subst_paren_hash_detected(
        self,
    ) -> None:
        # Regression: 'echo $(echo x)#not_a_comment' must not treat the '#'
        # as a comment boundary. Bash keeps the ')' that closes a
        # word-internal '$(...)' command substitution inside the current
        # word, so a following arithmetic construct on the same line is live
        # and must still be checked.
        content = (
            "```bash\n"
            "COUNT=1\n"
            "```\n"
            "\n"
            "```bash\n"
            "echo $(echo x)#not_a_comment ; (( COUNT > 0 ))\n"
            "```\n"
        )
        violations = checker.check_skill_markdown(content)
        self.assertEqual(1, len(violations))
        self.assertIn("COUNT", violations[0])

    def test_arithmetic_after_standalone_subshell_paren_hash_ignored(self) -> None:
        # Control: a '#' after a standalone ')' IS a comment boundary in
        # bash, so the arithmetic command text after '#' is a comment and
        # must not be detected as an active reference. PROBE is a companion
        # probe variable referenced live before the comment boundary: it
        # proves the line is scanned up to '#', while COUNT after '#' stays
        # masked as a comment.
        content = (
            "```bash\n"
            "COUNT=1\n"
            "PROBE=1\n"
            "```\n"
            "\n"
            "```bash\n"
            "(( PROBE > 0 )) ; (echo x)#real_comment ; (( COUNT > 0 ))\n"
            "```\n"
        )
        violations = checker.check_skill_markdown(content)
        self.assertEqual(1, len(violations))
        self.assertIn("PROBE", violations[0])
        self.assertNotIn("COUNT", violations[0])

    def test_arithmetic_expansion_in_double_quotes_with_hash_detected(self) -> None:
        # Arithmetic expansion inside double quotes with a preceding '#' in
        # the string must still be detected as a live variable reference.
        content = (
            '```bash\nCOUNT=1\n```\n\n```bash\necho "note #1: $(( COUNT + 1 ))"\n```\n'
        )
        violations = checker.check_skill_markdown(content)
        self.assertEqual(1, len(violations))
        self.assertIn("COUNT", violations[0])

    def test_arithmetic_syntax_in_double_quotes_without_dollar_ignored(self) -> None:
        # Literal (( ... )) text inside double quotes (without a leading $)
        # is ordinary string content in bash and not an arithmetic command.
        # PROBE is a companion probe variable referenced live alongside the
        # suppressed LIMIT text, proving the block was scanned.
        content = (
            "```bash\nLIMIT=1\nPROBE=1\n```\n\n"
            '```bash\necho "use (( LIMIT )) syntax" ; (( PROBE > 0 ))\n```\n'
        )
        violations = checker.check_skill_markdown(content)
        self.assertEqual(1, len(violations))
        self.assertIn("PROBE", violations[0])
        self.assertNotIn("LIMIT", violations[0])

    def test_arithmetic_unary_increment_decrement_treated_as_definition(
        self,
    ) -> None:
        # Unary mutations (( count++ )), (( ++count )), (( count-- )), and
        # (( --count )) define/mutate 'count', so a later block that
        # references it without redefining it is a cross-block leak. The
        # whitespace-separated forms count as definitions like the tight
        # forms.
        for op in ("count++", "++count", "count--", "--count", "count ++", "-- count"):
            with self.subTest(op=op):
                content = f'```bash\n(( {op} ))\n```\n\n```bash\necho "$count"\n```\n'
                violations = checker.check_skill_markdown(content)
                self.assertEqual(1, len(violations))
                self.assertIn("count", violations[0])

    def test_arithmetic_unary_increment_redefined_in_same_block_allowed(self) -> None:
        # 'count' is both defined and referenced in the same block via a
        # postfix increment, so it is not flagged -- consistent with the
        # existing redefinition rule for '='-style arithmetic assignments.
        # PROBE is a companion probe variable referenced in block 2 without
        # being redefined, proving the block was parsed.
        content = (
            "```bash\ncount=1\nPROBE=1\n```\n\n"
            '```bash\n(( count++ ))\n(( PROBE > 0 ))\necho "$count"\n```\n'
        )
        violations = checker.check_skill_markdown(content)
        self.assertEqual(1, len(violations))
        self.assertIn("PROBE", violations[0])
        self.assertNotIn("count", violations[0])

    def test_quoted_assignment_with_apostrophe_and_arithmetic_definition_in_same_block(
        self,
    ) -> None:
        # A single block combining a quoted plain-variable assignment containing
        # an apostrophe (e.g. NAME="it's a test") with an arithmetic definition
        # or unary mutation must track both variables as definitions without
        # cross-contamination or masking corruption.
        content = (
            "```bash\n"
            'NAME="it\'s a test"\n'
            "(( count++ ))\n"
            "(( TOTAL = 10 ))\n"
            "```\n\n"
            "```bash\n"
            'echo "$NAME"\n'
            'echo "$count"\n'
            'echo "$TOTAL"\n'
            "```\n"
        )
        violations = checker.check_skill_markdown(content)
        self.assertEqual(3, len(violations))
        self.assertTrue(any("NAME" in v and "line 2" in v for v in violations))
        self.assertTrue(any("count" in v and "line 2" in v for v in violations))
        self.assertTrue(any("TOTAL" in v and "line 2" in v for v in violations))

        # When all variables are redefined in the second block before use,
        # none are flagged as cross-block leaks.
        redefined_content = (
            "```bash\n"
            'NAME="it\'s a test"\n'
            "(( count++ ))\n"
            "(( TOTAL = 10 ))\n"
            "```\n\n"
            "```bash\n"
            'NAME="other"\n'
            "count=0\n"
            "TOTAL=0\n"
            'echo "$NAME"\n'
            'echo "$count"\n'
            'echo "$TOTAL"\n'
            "```\n"
        )
        self.assertEqual([], checker.check_skill_markdown(redefined_content))

    def test_arithmetic_multiple_expansions_in_single_double_quoted_string_detected(
        self,
    ) -> None:
        # A double-quoted string containing multiple $((...)) arithmetic
        # expansions must preserve all expansions so every bare identifier
        # is detected as a live variable reference.
        content = (
            "```bash\n"
            "FIRST=1\n"
            "SECOND=2\n"
            "```\n\n"
            "```bash\n"
            'echo "first: $(( FIRST + 1 )), second: $(( SECOND + 2 ))"\n'
            "```\n"
        )
        violations = checker.check_skill_markdown(content)
        self.assertEqual(2, len(violations))
        self.assertTrue(any("FIRST" in v for v in violations))
        self.assertTrue(any("SECOND" in v for v in violations))

        # Also verify multiple expansions with surrounding text and contractions
        # in the same double-quoted string.
        cases = (
            "echo \"it's $(( FIRST + 1 )) and that's $(( SECOND + 2 ))\"",
            'echo "$(( FIRST * 2 )) between $(( SECOND - 1 ))"',
        )
        for cmd in cases:
            with self.subTest(cmd=cmd):
                content = f"```bash\nFIRST=1\nSECOND=2\n```\n\n```bash\n{cmd}\n```\n"
                violations = checker.check_skill_markdown(content)
                self.assertEqual(2, len(violations))
                self.assertTrue(any("FIRST" in v for v in violations))
                self.assertTrue(any("SECOND" in v for v in violations))

    def test_arithmetic_based_hex_literal_preserves_cross_block_leak(
        self,
    ) -> None:
        # Based literal '16#1A' inside arithmetic must not be masked as a
        # comment, preserving detection of subsequent variable references.
        content = "```bash\nCOUNT=1\n```\n\n```bash\n(( x = 16#1A + COUNT ))\n```\n"
        violations = checker.check_skill_markdown(content)
        self.assertEqual(1, len(violations))
        self.assertTrue(any("COUNT" in v for v in violations))

    def test_arithmetic_based_binary_literal_preserves_cross_block_leak(
        self,
    ) -> None:
        # Based literal '2#1010' inside arithmetic must not be masked as a
        # comment, preserving detection of subsequent variable references.
        content = "```bash\nCOUNT=1\n```\n\n```bash\n(( x = 2#1010 + COUNT ))\n```\n"
        violations = checker.check_skill_markdown(content)
        self.assertEqual(1, len(violations))
        self.assertTrue(any("COUNT" in v for v in violations))

    def test_parameter_length_expansion_preserves_arithmetic_cross_block_leak(
        self,
    ) -> None:
        # Parameter length syntax '${#NAME}' must not be treated as starting
        # a comment, so subsequent arithmetic constructs on the line are
        # not blanked out.
        content = (
            "```bash\nCOUNT=1\n```\n\n```bash\necho ${#NAME} ; (( COUNT > 0 ))\n```\n"
        )
        violations = checker.check_skill_markdown(content)
        self.assertEqual(1, len(violations))
        self.assertTrue(any("COUNT" in v for v in violations))

    def test_parameter_pattern_removal_preserves_arithmetic_cross_block_leak(
        self,
    ) -> None:
        # Parameter expansion pattern removal '${VAR#pat}' must not be treated
        # as starting a comment, preserving subsequent arithmetic constructs.
        content = (
            "```bash\nCOUNT=1\n```\n\n```bash\necho ${VAR#pat} ; (( COUNT > 0 ))\n```\n"
        )
        violations = checker.check_skill_markdown(content)
        self.assertEqual(1, len(violations))
        self.assertTrue(any("COUNT" in v for v in violations))

    def test_ansi_c_string_adjacent_hash_preserves_arithmetic_cross_block_leak(
        self,
    ) -> None:
        # A '#' immediately following an ANSI-C $'...' string does not begin
        # a comment in bash, so subsequent arithmetic constructs are retained.
        content = (
            "```bash\nCOUNT=1\n```\n\n```bash\necho $'abc'#def ; (( COUNT > 0 ))\n```\n"
        )
        violations = checker.check_skill_markdown(content)
        self.assertEqual(1, len(violations))
        self.assertTrue(any("COUNT" in v for v in violations))

    def test_ansi_c_string_escaped_quote_preserves_arithmetic_cross_block_leak(
        self,
    ) -> None:
        # An ANSI-C $'...' string with an escaped quote (\') does not terminate
        # at the escaped quote; subsequent '#' characters inside the string do
        # not start a comment, preserving subsequent arithmetic constructs.
        content = "```bash\nCOUNT=1\n```\n\n```bash\necho $'it\\'s #1' ; (( COUNT > 0 ))\n```\n"
        violations = checker.check_skill_markdown(content)
        self.assertEqual(1, len(violations))
        self.assertTrue(any("COUNT" in v for v in violations))

    def test_arithmetic_assignment_inside_command_substitution_in_double_quotes_not_definition(
        self,
    ) -> None:
        # Arithmetic assignments inside double-quoted command substitutions
        # must not be registered as definitions in _local_definitions.
        content = (
            "```bash\n"
            "COUNT=1\n"
            "```\n\n"
            "```bash\n"
            'result=$(echo "$(( COUNT = 5 ))")\n'
            "(( COUNT > 0 ))\n"
            "```\n"
        )
        violations = checker.check_skill_markdown(content)
        self.assertEqual(1, len(violations))
        self.assertTrue(any("COUNT" in v for v in violations))

    def test_arithmetic_assignment_inside_escaped_literal_in_double_quotes_not_definition(
        self,
    ) -> None:
        # Escaped arithmetic assignments inside double quotes must not be
        # registered as definitions in _local_definitions.
        content = (
            "```bash\n"
            "COUNT=1\n"
            "```\n\n"
            "```bash\n"
            'echo "\\$(( COUNT = 5 ))"\n'
            "(( COUNT > 0 ))\n"
            "```\n"
        )
        violations = checker.check_skill_markdown(content)
        self.assertEqual(1, len(violations))
        self.assertTrue(any("COUNT" in v for v in violations))

    def test_arithmetic_quoted_variable_name_cross_block_leak_detected(
        self,
    ) -> None:
        # Double-quoted variable names evaluated inside arithmetic must
        # be preserved and detected as variable references.
        content = '```bash\nCOUNT=1\n```\n\n```bash\nx=$(( "COUNT" + 1 ))\n```\n'
        violations = checker.check_skill_markdown(content)
        self.assertEqual(1, len(violations))
        self.assertTrue(any("COUNT" in v for v in violations))

    def test_arithmetic_command_in_command_substitution_in_double_quotes_detected(
        self,
    ) -> None:
        # Standalone arithmetic commands ((...)) inside $(...) within
        # double quotes must be extracted and detected as variable references.
        content = (
            "```bash\n"
            "COUNT=1\n"
            "```\n\n"
            "```bash\n"
            'echo "$( (( COUNT > 0 )) && echo ready )"\n'
            "```\n"
        )
        violations = checker.check_skill_markdown(content)
        self.assertEqual(1, len(violations))
        self.assertTrue(any("COUNT" in v for v in violations))

    def test_arithmetic_quoted_parameter_length_cross_block_leak_detected(
        self,
    ) -> None:
        # Quoted parameter expansions like "${#NAME}" inside arithmetic
        # commands must be preserved and detected as variable references.
        content = '```bash\nNAME=1\n```\n\n```bash\n(( "${#NAME}" > 3 ))\n```\n'
        violations = checker.check_skill_markdown(content)
        self.assertEqual(1, len(violations))
        self.assertTrue(any("NAME" in v for v in violations))


class RepositorySkillFilesTests(unittest.TestCase):
    """The repository's own skill Markdown files pass the check cleanly."""

    def test_every_shipped_skill_markdown_file_passes(self) -> None:
        skill_files = sorted((checker.REPO_ROOT / ".agents" / "skills").rglob("*.md"))
        self.assertTrue(skill_files, "expected to find .agents/skills/**/*.md files")
        for path in skill_files:
            with self.subTest(path=path.relative_to(checker.REPO_ROOT)):
                text = path.read_text(encoding="utf-8")
                self.assertEqual([], checker.check_skill_markdown(text))


class DiscoverAndCheckFixtureTests(unittest.TestCase):
    """Negative and positive fixtures exercised through ``check()``.

    Per ADR-0005 (``docs/decisions/0005-commit-hook-framework.md``), every
    repository checker carries a negative fixture that asserts the exact
    diagnostic a real violation produces. These fixtures write real files
    under a temporary ``checker.REPO_ROOT`` and run the real
    ``discover_skill_markdown_files``/``check`` code path, not a copy of
    the logic.
    """

    def setUp(self) -> None:
        temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(temporary_directory.cleanup)
        self.root = Path(temporary_directory.name).resolve()
        self.skills_dir = self.root / ".agents" / "skills"

    def _write_skill(self, name: str, text: str, filename: str = "SKILL.md") -> Path:
        skill_dir = self.skills_dir / name
        path = skill_dir / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def test_negative_fixture_reports_the_named_diagnostic(self) -> None:
        # Reproduces the rebase-pr defect from issue #763: a value set in
        # one code block is referenced, unset, in a later one.
        self._write_skill(
            "widget-triage",
            (
                "# Widget Triage\n"
                "\n"
                "```bash\n"
                "expected_remote_head=$(git rev-parse FETCH_HEAD)\n"
                "```\n"
                "\n"
                "```bash\n"
                'git merge-base --is-ancestor "$expected_remote_head" HEAD\n'
                "```\n"
            ),
        )
        with patch.object(checker, "REPO_ROOT", self.root):
            stdout = io.StringIO()
            stderr = io.StringIO()
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                exit_code = checker.check(None)
        self.assertEqual(1, exit_code)
        self.assertIn("widget-triage/SKILL.md", stderr.getvalue())
        self.assertIn("expected_remote_head", stderr.getvalue())
        self.assertIn("defined in an earlier code block", stderr.getvalue())

    def test_positive_fixture_passes(self) -> None:
        self._write_skill(
            "widget-triage",
            (
                "# Widget Triage\n"
                "\n"
                "```bash\n"
                "git rev-parse FETCH_HEAD > /tmp/expected-head\n"
                "```\n"
                "\n"
                "```bash\n"
                "expected_remote_head=$(cat /tmp/expected-head)\n"
                'git merge-base --is-ancestor "$expected_remote_head" HEAD\n'
                "```\n"
            ),
        )
        with patch.object(checker, "REPO_ROOT", self.root):
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                exit_code = checker.check(None)
        self.assertEqual(0, exit_code)

    def test_comment_masking_and_unary_fixture_reports_leak(self) -> None:
        # End-to-end fixture exercising the ANSI-C quote masking and the
        # unary-mutation definition behavior through the checker: a block
        # whose ANSI-C-quoted string contains an apostrophe and a '#' must
        # not swallow the rest of the line, and an arithmetic unary mutation
        # in a separate block defines the variable, so a later reference is
        # reported.
        self._write_skill(
            "arithmetic-masking",
            (
                "# Arithmetic Masking\n"
                "\n"
                "```bash\n"
                "echo $'it\\'s #1'\n"
                "```\n"
                "\n"
                "```bash\n"
                "(( count++ ))\n"
                "```\n"
                "\n"
                "```bash\n"
                'echo "$count"\n'
                "```\n"
            ),
        )
        with patch.object(checker, "REPO_ROOT", self.root):
            stdout = io.StringIO()
            stderr = io.StringIO()
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                exit_code = checker.check(None)
        self.assertEqual(1, exit_code)
        self.assertIn("arithmetic-masking/SKILL.md", stderr.getvalue())
        self.assertIn("count", stderr.getvalue())

    def test_same_shell_marker_fixture_passes(self) -> None:
        self._write_skill(
            "widget-triage",
            (
                "# Widget Triage\n"
                "\n"
                f"{checker.SAME_SHELL_MARKER}\n"
                "\n"
                "```bash\n"
                "branch_name=feature-x\n"
                "```\n"
                "\n"
                "```bash\n"
                'git checkout "$branch_name"\n'
                "```\n"
            ),
        )
        with patch.object(checker, "REPO_ROOT", self.root):
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                exit_code = checker.check(None)
        self.assertEqual(0, exit_code)

    def test_allowlisted_env_var_fixture_passes(self) -> None:
        self._write_skill(
            "widget-triage",
            (
                "# Widget Triage\n"
                "\n"
                "```bash\n"
                "export GITHUB_TOKEN=secret\n"
                "```\n"
                "\n"
                "```bash\n"
                'curl -H "Authorization: token $GITHUB_TOKEN" -H "Home: $HOME"\n'
                "```\n"
            ),
        )
        with patch.object(checker, "REPO_ROOT", self.root):
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                exit_code = checker.check(None)
        self.assertEqual(0, exit_code)

    def test_case_arm_assignment_fixture_flags_unrepaired_leak(self) -> None:
        self._write_skill(
            "widget-triage",
            (
                "# Widget Triage\n"
                "\n"
                "```bash\n"
                'case "$(uname -s):$(uname -m)" in\n'
                "  Darwin:arm64) FULLSEND_GOOS=darwin; FULLSEND_GOARCH=arm64 ;;\n"
                "  Linux:x86_64) FULLSEND_GOOS=linux; FULLSEND_GOARCH=amd64 ;;\n"
                "esac\n"
                "```\n"
                "\n"
                "```bash\n"
                'echo "$FULLSEND_GOOS $FULLSEND_GOARCH"\n'
                "```\n"
            ),
        )
        with patch.object(checker, "REPO_ROOT", self.root):
            stdout = io.StringIO()
            stderr = io.StringIO()
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                exit_code = checker.check(None)
        self.assertEqual(1, exit_code)
        self.assertIn("widget-triage/SKILL.md", stderr.getvalue())
        self.assertIn("FULLSEND_GOOS", stderr.getvalue())
        self.assertIn("FULLSEND_GOARCH", stderr.getvalue())

    def test_quoted_prose_fixture_flags_unrepaired_leak(self) -> None:
        self._write_skill(
            "widget-triage",
            (
                "# Widget Triage\n"
                "\n"
                "```bash\n"
                "LEAKED_VAR=initial_value\n"
                "```\n"
                "\n"
                "```bash\n"
                'echo "(see docs) LEAKED_VAR=example"\n'
                'echo "$LEAKED_VAR"\n'
                "```\n"
            ),
        )
        with patch.object(checker, "REPO_ROOT", self.root):
            stdout = io.StringIO()
            stderr = io.StringIO()
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                exit_code = checker.check(None)
        self.assertEqual(1, exit_code)
        self.assertIn("widget-triage/SKILL.md", stderr.getvalue())
        self.assertIn("LEAKED_VAR", stderr.getvalue())

    def test_arithmetic_expansion_fixture_flags_unrepaired_leak(self) -> None:
        # Reproduces the gap noted in issue #966: a counter defined in one
        # block is referenced, unset, via bare-identifier arithmetic in a
        # later block.
        self._write_skill(
            "widget-triage",
            (
                "# Widget Triage\n"
                "\n"
                "```bash\n"
                "COUNT=1\n"
                "```\n"
                "\n"
                "```bash\n"
                "NEXT=$((COUNT + 1))\n"
                "```\n"
            ),
        )
        with patch.object(checker, "REPO_ROOT", self.root):
            stdout = io.StringIO()
            stderr = io.StringIO()
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                exit_code = checker.check(None)
        self.assertEqual(1, exit_code)
        self.assertIn("widget-triage/SKILL.md", stderr.getvalue())
        self.assertIn("COUNT", stderr.getvalue())

    def test_read_prompt_assignment_fixture_flags_unrepaired_leak(self) -> None:
        self._write_skill(
            "widget-triage",
            (
                "# Widget Triage\n"
                "\n"
                "```bash\n"
                'read -p "Enter target: " TARGET_ID\n'
                "```\n"
                "\n"
                "```bash\n"
                'echo "$TARGET_ID"\n'
                "```\n"
            ),
        )
        with patch.object(checker, "REPO_ROOT", self.root):
            stdout = io.StringIO()
            stderr = io.StringIO()
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                exit_code = checker.check(None)
        self.assertEqual(1, exit_code)
        self.assertIn("widget-triage/SKILL.md", stderr.getvalue())
        self.assertIn("TARGET_ID", stderr.getvalue())

    def test_nested_reference_file_is_checked(self) -> None:
        self._write_skill(
            "widget-triage",
            (
                "# Widget Triage\n"
                "\n"
                "```bash\n"
                "branch_name=feature-x\n"
                "```\n"
                "\n"
                "```bash\n"
                'git checkout "$branch_name"\n'
                "```\n"
            ),
            filename="references/details.md",
        )
        with patch.object(checker, "REPO_ROOT", self.root):
            stdout = io.StringIO()
            stderr = io.StringIO()
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                exit_code = checker.check(None)
        self.assertEqual(1, exit_code)
        self.assertIn("widget-triage/references/details.md", stderr.getvalue())

    def test_explicit_files_filter_out_non_skill_paths(self) -> None:
        self._write_skill(
            "widget-triage",
            (
                "```bash\n"
                "branch_name=feature-x\n"
                "```\n"
                "\n"
                "```bash\n"
                'git checkout "$branch_name"\n'
                "```\n"
            ),
        )
        with patch.object(checker, "REPO_ROOT", self.root):
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                exit_code = checker.check(["README.md", "scripts/lint.py"])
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
