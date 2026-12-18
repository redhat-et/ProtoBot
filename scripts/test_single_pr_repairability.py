#!/usr/bin/env python3
"""Verify scripts/*.py callers of git_base.resolve_comparison_base stay audited.

Issue #1262 found that a coding agent introduced
``scripts/check_protobotv2_mirror_parity.py`` -- a caller of
``git_base.resolve_comparison_base`` -- without adding it to
``.agents/skills/single-pr-repairability/SKILL.md``'s audit table or
declaring its single-PR repairability class in its own module
docstring, as issue #972 requires. ``check_skill_frontmatter.py``
mechanically enforces description-term parity for skill frontmatter,
but nothing verified that a new ``git_base.resolve_comparison_base``
caller was enumerated in the audit table. This module closes that
gap: it finds every non-test ``scripts/*.py`` file that calls
``git_base.resolve_comparison_base(`` and asserts each such caller is
named in the audit table and declares ``Single-PR repairability:
class`` in its own module docstring.

This only verifies that a caller is *named* in the table and
*declares* a class in its docstring; it does not verify the declared
class matches the table's class column, or that the declared class
itself is correct for the check's actual base usage -- that judgment
stays with the ``single-pr-repairability`` skill's review guidance.

Single-PR repairability: class (a) -- diff/content-scoped. The check
reads only the working tree (``scripts/*.py`` source and the audit
table's Markdown), consuming no git comparison base or history, so any
violated state is corrected in the same commit that corrects it.
"""

from __future__ import annotations

import re
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
AUDIT_SKILL_PATH = (
    REPO_ROOT / ".agents" / "skills" / "single-pr-repairability" / "SKILL.md"
)

# This module reads these scripts' text at runtime (docstring and audit-table
# scanning) rather than importing them, so ADR-0005's gate-invariant trigger-
# precision check (scripts/check_gate_invariant.py) cannot discover the
# relationship through static imports; COVERS declares it explicitly so the
# .pre-commit-config.yaml hook's files: trigger is accepted.
COVERS = (
    "scripts/check_baseline_ratchet.py",
    "scripts/check_protobotv2_mirror_parity.py",
    "scripts/check_spec_validator.py",
)

# Matches an actual call site (``git_base.resolve_comparison_base(``), not a
# bare import or a docstring/comment mention -- see
# ``scripts/ci.py``'s module docstring, which names the function in prose
# without calling it, and must not be treated as a caller.
_CALL_RE = re.compile(r"git_base\.resolve_comparison_base\(")
_BARE_CALL_RE = re.compile(r"(?<!\.)\bresolve_comparison_base\(")
_IMPORT_RE = re.compile(
    r"from\s+(?:scripts\.)?git_base\s+import\s+(?:\([^)]*?\bresolve_comparison_base\b[^)]*?\)|[^\n#;]*?\bresolve_comparison_base\b)",
    re.DOTALL,
)
_CLASS_DECLARATION_RE = re.compile(r"Single-PR repairability:\s*class")
_TABLE_ROW_CHECK_RE = re.compile(r"`([A-Za-z0-9_]+\.py)`")


def find_resolve_comparison_base_callers(scripts_dir: Path) -> list[Path]:
    """Return non-test ``scripts/*.py`` files that call ``resolve_comparison_base``.

    Excludes ``test_*.py`` files (the test suite for a caller, not the
    caller itself) and ``git_base.py`` (the function's own definition).
    """
    callers = []
    for path in sorted(scripts_dir.glob("*.py")):
        if path.name.startswith("test_") or path.name == "git_base.py":
            continue
        content = path.read_text(encoding="utf-8")
        if _CALL_RE.search(content) or (
            _IMPORT_RE.search(content) and _BARE_CALL_RE.search(content)
        ):
            callers.append(path)
    return callers


def audited_check_names(skill_text: str) -> set[str]:
    """Return every ``*.py`` filename named in the audit table's Check column.

    Parses only lines that look like Markdown table rows (start with
    ``|``) so prose mentioning a filename elsewhere in the skill does
    not count as an audit-table entry.
    """
    names: set[str] = set()
    for line in skill_text.splitlines():
        if not line.strip().startswith("|"):
            continue
        cells = line.split("|")
        if len(cells) < 2:
            continue
        check_cell = cells[1]
        names.update(_TABLE_ROW_CHECK_RE.findall(check_cell))
    return names


class AuditParityTests(unittest.TestCase):
    def setUp(self) -> None:
        self.skill_text = AUDIT_SKILL_PATH.read_text(encoding="utf-8")
        self.audited_names = audited_check_names(self.skill_text)
        self.callers = find_resolve_comparison_base_callers(SCRIPTS_DIR)

    def test_at_least_one_caller_is_found(self) -> None:
        """Sanity-check the scan itself finds the known callers.

        Guards against a regex or glob regression silently turning every
        other assertion in this class into a vacuous pass.
        """
        caller_names = {path.name for path in self.callers}
        self.assertIn("check_protobotv2_mirror_parity.py", caller_names)
        self.assertIn("check_baseline_ratchet.py", caller_names)
        self.assertIn("check_spec_validator.py", caller_names)

    def test_every_caller_is_named_in_the_audit_table(self) -> None:
        """Every resolve_comparison_base caller has an audit-table row."""
        missing = [
            path.name for path in self.callers if path.name not in self.audited_names
        ]
        self.assertEqual(
            [],
            missing,
            "add an audit-table row in "
            f"{AUDIT_SKILL_PATH.relative_to(REPO_ROOT)} for: {missing}",
        )

    def test_every_caller_declares_its_class_in_its_docstring(self) -> None:
        """Every resolve_comparison_base caller declares its repairability class."""
        undeclared = [
            path.name
            for path in self.callers
            if not _CLASS_DECLARATION_RE.search(path.read_text(encoding="utf-8"))
        ]
        self.assertEqual(
            [],
            undeclared,
            "add 'Single-PR repairability: class (a|b|c)' to the module "
            f"docstring of: {undeclared}",
        )


class ScanHelperTests(unittest.TestCase):
    """Rehearse the scan helpers against a synthetic scripts directory.

    Proves the test fails when a caller is missing from the table or
    undeclared, instead of only ever exercising the real repository's
    (already-audited) state.
    """

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.scripts_dir = Path(tmp.name)

    def _write(self, name: str, content: str) -> None:
        (self.scripts_dir / name).write_text(content, encoding="utf-8")

    def test_caller_without_a_call_site_is_not_flagged(self) -> None:
        """A script that only mentions the function in prose is not a caller."""
        self._write(
            "check_example.py",
            '"""Mentions git_base.resolve_comparison_base in prose only."""\n',
        )
        self.assertEqual([], find_resolve_comparison_base_callers(self.scripts_dir))

    def test_test_file_caller_is_excluded(self) -> None:
        """A test_*.py file calling the function is not itself a caller."""
        self._write(
            "test_check_example.py",
            "git_base.resolve_comparison_base(repo_root)\n",
        )
        self.assertEqual([], find_resolve_comparison_base_callers(self.scripts_dir))

    def test_git_base_module_itself_is_excluded(self) -> None:
        """git_base.py, which defines the function, is not its own caller."""
        self._write(
            "git_base.py",
            "def resolve_comparison_base(repo_root):\n    pass\n",
        )
        self.assertEqual([], find_resolve_comparison_base_callers(self.scripts_dir))

    def test_actual_call_site_is_found(self) -> None:
        """A script with a real call site is reported as a caller."""
        self._write(
            "check_example.py",
            "base = git_base.resolve_comparison_base(repo_root)\n",
        )
        callers = find_resolve_comparison_base_callers(self.scripts_dir)
        self.assertEqual(["check_example.py"], [path.name for path in callers])

    def test_direct_import_call_site_is_found(self) -> None:
        """A script with a direct import and bare call is reported as a caller."""
        self._write(
            "check_example.py",
            "from git_base import (\n"
            "    is_safe_git_ref,\n"
            "    resolve_comparison_base,\n"
            ")\n\n"
            "base = resolve_comparison_base(repo_root)\n",
        )
        callers = find_resolve_comparison_base_callers(self.scripts_dir)
        self.assertEqual(["check_example.py"], [path.name for path in callers])

    def test_unaudited_caller_is_reported_missing(self) -> None:
        """An un-audited caller does not appear in the parsed table names."""
        skill_text = (
            "## Audit\n\n"
            "| Check | Base / history use | Class |\n"
            "| --- | --- | --- |\n"
            "| `check_known.py` | Working tree vs base | (b) |\n"
        )
        names = audited_check_names(skill_text)
        self.assertEqual({"check_known.py"}, names)
        self.assertNotIn("check_unaudited.py", names)


if __name__ == "__main__":
    unittest.main()
