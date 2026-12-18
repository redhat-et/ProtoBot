from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

if __package__:
    from scripts import check_protobotv2_mirror_parity as checker
    from scripts import ci
else:
    import check_protobotv2_mirror_parity as checker

    import ci


def _init_git_repo(root: Path, branch: str = "main") -> None:
    """Initialize a minimal git repository at *root* on *branch*."""
    for args in (
        ["init", "-b", branch],
        ["config", "user.email", "mirror-parity@example.com"],
        ["config", "user.name", "Mirror Parity Test"],
        ["config", "commit.gpgsign", "false"],
    ):
        subprocess.run(
            ["git", *args], cwd=str(root), capture_output=True, text=True, check=True
        )


def _commit_file(root: Path, path: str, content: str, message: str = "") -> str:
    """Write *content* to *path* under *root*, commit it, and return its SHA."""
    full_path = root / path
    full_path.parent.mkdir(parents=True, exist_ok=True)
    full_path.write_text(content, encoding="utf-8")
    subprocess.run(
        ["git", "add", path], cwd=str(root), capture_output=True, text=True, check=True
    )
    subprocess.run(
        ["git", "commit", "-m", message or f"update {path}"],
        cwd=str(root),
        capture_output=True,
        text=True,
        check=True,
    )
    result = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=str(root),
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout.strip()


def _delete_file(root: Path, path: str, message: str = "delete") -> None:
    """Delete *path* under *root* and commit the removal."""
    subprocess.run(
        ["git", "rm", path], cwd=str(root), capture_output=True, text=True, check=True
    )
    subprocess.run(
        ["git", "commit", "-m", message],
        cwd=str(root),
        capture_output=True,
        text=True,
        check=True,
    )


_PV2_BASE = """# ProtoBot V2: A Minimal Specification-Driven Factory

## Summary

Original summary text.

## Relationship to V1

V1 comparison text, excluded from the mirror.
"""

_ARCH_BASE = """# Architecture

## Related Documents

- Some link.

## Appendix: ProtoBot V2 Design

### Summary

Original summary text.
"""


class StripExcludedSectionsTests(unittest.TestCase):
    def test_excluded_section_is_removed(self) -> None:
        """Drop a top-level section named in EXCLUDED_TOP_LEVEL_SECTIONS."""
        stripped = checker.strip_excluded_sections(_PV2_BASE)
        self.assertNotIn("Relationship to V1", stripped)
        self.assertIn("Original summary text.", stripped)

    def test_no_excluded_sections_returns_text_unchanged(self) -> None:
        """Leave text with no excluded sections untouched."""
        text = "# Title\n\n## Summary\n\nBody.\n"
        self.assertEqual(text, checker.strip_excluded_sections(text))

    def test_empty_text_returns_empty(self) -> None:
        """Return an empty string unchanged."""
        self.assertEqual("", checker.strip_excluded_sections(""))

    def test_last_section_runs_to_end_of_document(self) -> None:
        """Drop an excluded trailing section through end of file."""
        text = "# Title\n\n## Related Documents\n\n- A link.\n"
        self.assertEqual("# Title\n\n", checker.strip_excluded_sections(text))

    def test_heading_inside_fence_is_not_treated_as_a_section(self) -> None:
        """Ignore a '##' line that only appears inside a fenced code block."""
        text = (
            "# Title\n\n## Relationship to V1\n\n```yaml\n## Related Documents\n```\n"
        )
        stripped = checker.strip_excluded_sections(text)
        self.assertNotIn("Relationship to V1", stripped)
        # The fenced "## Related Documents" line is not a real heading, so
        # it is not independently matched and dropped; it is removed only
        # because it falls inside the excluded "Relationship to V1" span.
        self.assertNotIn("## Related Documents", stripped)


class ExtractAppendixSectionTests(unittest.TestCase):
    def test_extracts_appendix_body(self) -> None:
        """Return the appendix body between its heading and the next H2."""
        section = checker.extract_appendix_section(_ARCH_BASE)
        self.assertIn("Original summary text.", section)
        self.assertNotIn("Some link.", section)

    def test_missing_heading_returns_empty_string(self) -> None:
        """Return '' when the appendix heading is absent."""
        self.assertEqual(
            "", checker.extract_appendix_section("# Architecture\n\nNo appendix.\n")
        )

    def test_empty_text_returns_empty_string(self) -> None:
        """Return '' for empty input without raising."""
        self.assertEqual("", checker.extract_appendix_section(""))

    def test_appendix_runs_to_end_of_document_when_last(self) -> None:
        """Return the remainder of the document when the appendix is last."""
        text = "# Architecture\n\n## Appendix: ProtoBot V2 Design\n\n### Summary\n\nBody.\n"
        section = checker.extract_appendix_section(text)
        self.assertIn("Body.", section)

    def test_heading_inside_fence_is_ignored(self) -> None:
        """Ignore an appendix heading that only appears inside a fenced block."""
        text = (
            "# Architecture\n\n"
            "```text\n"
            "## Appendix: ProtoBot V2 Design\n"
            "```\n\n"
            "## Related Documents\n\n"
            "Real content.\n"
        )
        self.assertEqual("", checker.extract_appendix_section(text))


class CheckRepoTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        _init_git_repo(self.root)
        _commit_file(self.root, "README.md", "readme")
        self.base = _commit_file(
            self.root,
            checker.PROTOBOTV2_RELATIVE.as_posix(),
            _PV2_BASE,
            "add ProtoBotV2.md",
        )
        _commit_file(
            self.root,
            checker.ARCHITECTURE_RELATIVE.as_posix(),
            _ARCH_BASE,
            "add Architecture.md",
        )
        self.base = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=str(self.root),
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()

    def test_one_sided_protobotv2_edit_is_rejected(self) -> None:
        """Fail when ProtoBotV2.md's mirrored content changes alone."""
        _commit_file(
            self.root,
            checker.PROTOBOTV2_RELATIVE.as_posix(),
            _PV2_BASE.replace("Original summary text.", "New summary text."),
        )
        exit_code, messages = checker.check_repo(self.root, base_ref=self.base)
        self.assertEqual(1, exit_code)
        self.assertIn("without a", messages[0])
        self.assertIn("Architecture.md", messages[0])

    def test_one_sided_appendix_edit_is_rejected(self) -> None:
        """Fail when the Architecture.md appendix changes alone."""
        _commit_file(
            self.root,
            checker.ARCHITECTURE_RELATIVE.as_posix(),
            _ARCH_BASE.replace("Original summary text.", "New summary text."),
        )
        exit_code, messages = checker.check_repo(self.root, base_ref=self.base)
        self.assertEqual(1, exit_code)
        self.assertIn("ProtoBotV2.md", messages[0])

    def test_matching_edits_on_both_sides_pass(self) -> None:
        """Pass when both files' mirrored content change together."""
        _commit_file(
            self.root,
            checker.PROTOBOTV2_RELATIVE.as_posix(),
            _PV2_BASE.replace("Original summary text.", "New summary text."),
        )
        _commit_file(
            self.root,
            checker.ARCHITECTURE_RELATIVE.as_posix(),
            _ARCH_BASE.replace("Original summary text.", "New summary text."),
        )
        exit_code, _messages = checker.check_repo(self.root, base_ref=self.base)
        self.assertEqual(0, exit_code)

    def test_unrelated_diff_passes(self) -> None:
        """Pass when neither file's mirrored content changes."""
        _commit_file(self.root, "README.md", "unrelated change")
        exit_code, _messages = checker.check_repo(self.root, base_ref=self.base)
        self.assertEqual(0, exit_code)

    def test_edit_confined_to_excluded_section_passes_alone(self) -> None:
        """Pass when only an excluded ProtoBotV2.md section changes."""
        _commit_file(
            self.root,
            checker.PROTOBOTV2_RELATIVE.as_posix(),
            _PV2_BASE.replace(
                "V1 comparison text, excluded from the mirror.",
                "Updated V1 comparison text.",
            ),
        )
        exit_code, _messages = checker.check_repo(self.root, base_ref=self.base)
        self.assertEqual(0, exit_code)

    def test_edit_outside_appendix_does_not_require_protobotv2_edit(self) -> None:
        """Pass when an Architecture.md edit falls outside the appendix section."""
        _commit_file(
            self.root,
            checker.ARCHITECTURE_RELATIVE.as_posix(),
            _ARCH_BASE.replace("Some link.", "A different link."),
        )
        exit_code, _messages = checker.check_repo(self.root, base_ref=self.base)
        self.assertEqual(0, exit_code)

    def test_removal_r6_skips_the_check(self) -> None:
        """Pass without inspecting git history once ProtoBotV2.md is deleted."""
        _delete_file(self.root, checker.PROTOBOTV2_RELATIVE.as_posix())
        exit_code, messages = checker.check_repo(self.root, base_ref=self.base)
        self.assertEqual(0, exit_code)
        self.assertIn("Removal R6", messages[0])

    def test_local_run_skips_with_warning_when_base_unresolvable(self) -> None:
        """Warn and exit 0 outside CI when no comparison base resolves."""
        with ci.isolated_env():
            exit_code, messages = checker.check_repo(self.root, base_ref="not-a-ref")
        self.assertEqual(0, exit_code)
        self.assertIn("WARNING", messages[0])

    def test_ci_fails_closed_when_base_unresolvable(self) -> None:
        """Fail closed in CI naming the missing inputs when no base resolves."""
        with ci.isolated_env(CI="true"):
            exit_code, messages = checker.check_repo(self.root)
        self.assertEqual(1, exit_code)
        self.assertIn("ERROR", messages[0])

    def test_ci_rejects_self_comparison(self) -> None:
        """Fail closed in CI when the resolved base equals HEAD."""
        with ci.isolated_env(CI="true"):
            exit_code, messages = checker.check_repo(self.root, base_ref="HEAD")
        self.assertEqual(1, exit_code)
        self.assertIn("equals HEAD", messages[0])


class PushToMainMirrorParityRepairTests(unittest.TestCase):
    """Rehearse the push-to-main single-PR repair path (issue #972).

    Models a red default branch whose tip contains an unbalanced
    one-sided edit (e.g. ``Architecture.md`` edited without the
    ``ProtoBotV2.md`` counterpart). ``PUSH_BEFORE_SHA`` names that tip,
    matching how GitHub's ``push`` event reports ``before`` for a push
    landing on top of that broken state. A candidate commit repairs the
    mirror, producing a balanced diff against ``PUSH_BEFORE_SHA`` and
    passing with exit code 0. A control verifies that the unbalanced tip
    alone fails against the prior balanced base.
    """

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        _init_git_repo(self.root)
        _commit_file(
            self.root,
            checker.PROTOBOTV2_RELATIVE.as_posix(),
            _PV2_BASE,
            "add ProtoBotV2.md",
        )
        _commit_file(
            self.root,
            checker.ARCHITECTURE_RELATIVE.as_posix(),
            _ARCH_BASE,
            "add Architecture.md",
        )
        self.balanced_tip = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=str(self.root),
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        _commit_file(
            self.root,
            checker.ARCHITECTURE_RELATIVE.as_posix(),
            _ARCH_BASE.replace("Original summary text.", "Unbalanced summary text."),
            "edit Architecture.md alone (unbalanced base tip)",
        )
        self.unbalanced_tip = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=str(self.root),
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()

    def test_repair_commit_passes_against_unbalanced_push_before_sha(
        self,
    ) -> None:
        """A candidate commit repairing mirror parity passes against PUSH_BEFORE_SHA."""
        (self.root / checker.PROTOBOTV2_RELATIVE).write_text(
            _PV2_BASE.replace("Original summary text.", "Repaired summary text."),
            encoding="utf-8",
        )
        (self.root / checker.ARCHITECTURE_RELATIVE).write_text(
            _ARCH_BASE.replace("Original summary text.", "Repaired summary text."),
            encoding="utf-8",
        )
        subprocess.run(
            [
                "git",
                "add",
                checker.PROTOBOTV2_RELATIVE.as_posix(),
                checker.ARCHITECTURE_RELATIVE.as_posix(),
            ],
            cwd=str(self.root),
            check=True,
        )
        subprocess.run(
            ["git", "commit", "-m", "candidate commit repairs the mirror"],
            cwd=str(self.root),
            check=True,
        )
        with ci.isolated_env(
            CI="true", GITHUB_EVENT_NAME="push", PUSH_BEFORE_SHA=self.unbalanced_tip
        ):
            exit_code, messages = checker.check_repo(self.root)
        self.assertEqual(0, exit_code, messages)

    def test_unbalanced_tip_alone_fails_against_push_before_sha(
        self,
    ) -> None:
        """Control: the unbalanced tip alone fails against PUSH_BEFORE_SHA."""
        with ci.isolated_env(
            CI="true", GITHUB_EVENT_NAME="push", PUSH_BEFORE_SHA=self.balanced_tip
        ):
            exit_code, _messages = checker.check_repo(self.root)
        self.assertEqual(1, exit_code)


class MainTests(unittest.TestCase):
    def test_main_returns_check_repo_exit_code(self) -> None:
        """Propagate check_repo's exit code through main()."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            _init_git_repo(root)
            _commit_file(root, "README.md", "readme")
            exit_code = checker.main(["--repo-root", str(root), "--base-ref", "HEAD"])
        self.assertEqual(0, exit_code)


if __name__ == "__main__":
    unittest.main()
