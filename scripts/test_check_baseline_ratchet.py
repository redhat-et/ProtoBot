from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from unittest.mock import patch

if __package__:
    from scripts import check_baseline_ratchet as checker
    from scripts import git_base
else:
    import check_baseline_ratchet as checker
    import git_base


def _ceiling(
    file_path: str = "AGENTS.md",
    value: int = 4000,
    rule_id: str = "context-budget",
) -> dict[str, object]:
    """Return one skillsaw ceiling baseline entry."""
    return {
        "fingerprint": "test",
        "rule_id": rule_id,
        "file_path": file_path,
        "message": "test",
        "severity": "warning",
        "value": value,
        "baseline_mode": "ceiling",
    }


def _non_ceiling(
    file_path: str = "AGENTS.md",
    rule_id: str = "content-section-length",
    message: str = "test message",
    fingerprint: str = "test",
) -> dict[str, object]:
    """Return one skillsaw non-ceiling baseline entry (no ``baseline_mode``)."""
    return {
        "fingerprint": fingerprint,
        "rule_id": rule_id,
        "file_path": file_path,
        "message": message,
        "severity": "warning",
    }


def _baseline(*entries: dict[str, object]) -> dict[str, object]:
    """Return a skillsaw baseline document containing *entries*."""
    return {"version": "1", "violations": list(entries)}


def _init_git_repo(root: Path, branch: str = "main") -> None:
    """Initialize a minimal git repository at *root* on *branch*."""
    for args in (
        ["init", "-b", branch],
        ["config", "user.email", "ratchet@example.com"],
        ["config", "user.name", "Ratchet Test"],
        ["config", "commit.gpgsign", "false"],
    ):
        subprocess.run(
            ["git", *args], cwd=str(root), capture_output=True, text=True, check=True
        )


def _commit_file(root: Path, path: str, content: str) -> str:
    """Write *content* to *path* under *root*, commit it, and return its SHA."""
    full_path = root / path
    full_path.parent.mkdir(parents=True, exist_ok=True)
    full_path.write_text(content, encoding="utf-8")
    subprocess.run(
        ["git", "add", path], cwd=str(root), capture_output=True, text=True, check=True
    )
    subprocess.run(
        ["git", "commit", "-m", f"add {path}"],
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


def _skillsaw_config(agents_md_limit: object) -> dict[str, object]:
    """Return a skillsaw config with one ``agents-md`` limit entry."""
    return {
        "rules": {
            "context-budget": {
                "limits": {
                    "agents-md": agents_md_limit,
                }
            }
        }
    }


def _clean_env(**overrides: str) -> dict[str, str]:
    """Return ``os.environ`` without CI base-selection variables.

    PATH and the rest of the ambient environment are kept so git can
    run. *overrides* is applied last, so tests can opt back into the
    variables they need. The event-base variables are stripped too:
    the lint step exports ``PUSH_BEFORE_SHA``, which a push run then
    inherits.
    """
    event_base_vars = (
        *git_base.EVENT_BASE_ENV_VARS.values(),
        "WORKFLOW_DISPATCH_BASE_SHA",
    )
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("GITHUB_", "PRE_COMMIT_", "BASELINE_"))
        and key != "CI"
        and key not in event_base_vars
    }
    env.update(overrides)
    return env


class CompareCeilingsTests(unittest.TestCase):
    def test_increase_is_rejected(self) -> None:
        """Fail when a ceiling value rises relative to the base."""
        diagnostics = checker.compare_ceilings(
            _baseline(_ceiling(value=4100)),
            _baseline(_ceiling(value=4000)),
        )

        expected = (
            "ERROR: .skillsaw-baseline.json ceiling for AGENTS.md "
            "increased from 4000 to 4100. Baseline ceilings may only "
            "ratchet downwards or remain unchanged."
        )
        self.assertEqual([expected], diagnostics)

    def test_increase_sanitizes_file_path(self) -> None:
        """Strip control bytes and :: from file_path in increase diagnostics."""
        malicious_path = "AGENTS.md\n::warning::bump"
        diagnostics = checker.compare_ceilings(
            _baseline(_ceiling(file_path=malicious_path, value=4100)),
            _baseline(_ceiling(file_path=malicious_path, value=4000)),
        )
        self.assertEqual(1, len(diagnostics))
        diag = diagnostics[0]
        self.assertNotIn("\n", diag)
        self.assertNotIn("::", diag)
        self.assertIn("AGENTS.mdwarningbump", diag)

    def test_same_value_is_accepted(self) -> None:
        """Allow a ceiling that matches the base value."""
        diagnostics = checker.compare_ceilings(
            _baseline(_ceiling(value=4000)),
            _baseline(_ceiling(value=4000)),
        )

        self.assertEqual([], diagnostics)

    def test_decrease_is_accepted(self) -> None:
        """Allow a ceiling that ratchets downward."""
        diagnostics = checker.compare_ceilings(
            _baseline(_ceiling(value=3900)),
            _baseline(_ceiling(value=4000)),
        )

        self.assertEqual([], diagnostics)

    def test_new_ceiling_key_is_accepted(self) -> None:
        """Allow a newly introduced (file_path, rule_id) ceiling."""
        diagnostics = checker.compare_ceilings(
            _baseline(_ceiling(file_path="NEW.md", value=100)),
            _baseline(_ceiling(value=4000)),
        )

        self.assertEqual([], diagnostics)

    def test_dropped_ceiling_for_existing_file_is_rejected(self) -> None:
        """Reject dropping a baseline ceiling entry if the file still exists."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            repo_root = Path(tmp_dir)
            (repo_root / "AGENTS.md").write_text("dummy", encoding="utf-8")
            diagnostics = checker.compare_ceilings(
                _baseline(),
                _baseline(_ceiling(value=4000)),
                repo_root=repo_root,
            )

        self.assertEqual(
            [
                (
                    "ERROR: .skillsaw-baseline.json ceiling for AGENTS.md "
                    "(context-budget) was removed while the file still exists. "
                    "Baseline ceilings may only ratchet downwards or remain "
                    "unchanged, not be deleted."
                )
            ],
            diagnostics,
        )

    def test_dropped_ceiling_for_deleted_file_is_accepted(self) -> None:
        """Permit dropping a ceiling if the tracked file was deleted."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            diagnostics = checker.compare_ceilings(
                _baseline(),
                _baseline(
                    _ceiling(file_path="docs/nonexistent_deleted_file.md", value=100)
                ),
                repo_root=Path(tmp_dir),
            )

        self.assertEqual([], diagnostics)

    def test_dropped_ceiling_for_dangling_symlink_is_rejected(self) -> None:
        """A broken symlink still occupies the tracked path."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            repo_root = Path(tmp_dir)
            os.symlink(repo_root / "missing-target", repo_root / "AGENTS.md")
            diagnostics = checker.compare_ceilings(
                _baseline(),
                _baseline(_ceiling(value=4000)),
                repo_root=repo_root,
            )

        self.assertEqual(1, len(diagnostics))
        self.assertIn("was removed while the file still exists", diagnostics[0])

    def test_dropped_ceiling_is_skipped_without_repo_root(self) -> None:
        """Skip dropped-ceiling detection when file existence cannot be checked."""
        diagnostics = checker.compare_ceilings(
            _baseline(),
            _baseline(_ceiling(value=4000)),
        )

        self.assertEqual([], diagnostics)

    def test_dropped_ceiling_for_non_context_budget_rule_is_rejected(self) -> None:
        """Retain ceilings for every rule, not only context-budget."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            repo_root = Path(tmp_dir)
            (repo_root / "docs").mkdir()
            (repo_root / "docs/vision.md").write_text("dummy", encoding="utf-8")
            diagnostics = checker.compare_ceilings(
                _baseline(),
                _baseline(
                    _ceiling(
                        file_path="docs/vision.md",
                        rule_id="content-section-length",
                        value=500,
                    )
                ),
                repo_root=repo_root,
            )

        self.assertEqual(1, len(diagnostics))
        self.assertIn("(content-section-length)", diagnostics[0])
        self.assertIn("was removed while the file still exists", diagnostics[0])

    def test_non_ceiling_entries_are_ignored(self) -> None:
        """Ignore baseline rows that are not ceiling mode."""
        head = _baseline(
            {
                "rule_id": "content-section-length",
                "file_path": "AGENTS.md",
                "value": 9999,
            }
        )
        base = _baseline(
            {
                "rule_id": "content-section-length",
                "file_path": "AGENTS.md",
                "value": 1,
            }
        )

        self.assertEqual([], checker.compare_ceilings(head, base))

    def test_duplicate_head_entries_are_rejected_as_ambiguous(self) -> None:
        """Reject duplicate ceiling keys instead of choosing a tie-break."""
        head = _baseline(_ceiling(value=4000), _ceiling(value=4100))

        with self.assertRaises(checker.BaselineRatchetError) as raised:
            checker.ceiling_values(head, "working tree")

        self.assertIn("more than one ceiling for AGENTS.md", str(raised.exception))

    def test_supplied_head_index_is_used_instead_of_rebuilding_it(self) -> None:
        """Use the caller's head index so the working tree is indexed once."""
        diagnostics = checker.compare_ceilings(
            _baseline(),
            _baseline(_ceiling(value=4000)),
            head_index={("AGENTS.md", "context-budget"): [4100]},
        )

        self.assertEqual(1, len(diagnostics))
        self.assertIn("increased from 4000 to 4100", diagnostics[0])

    def test_distinct_rule_ids_are_independent(self) -> None:
        """Ratchet each (file_path, rule_id) pair separately."""
        diagnostics = checker.compare_ceilings(
            _baseline(
                _ceiling(value=4000),
                _ceiling(rule_id="other-rule", value=20),
            ),
            _baseline(
                _ceiling(value=4000),
                _ceiling(rule_id="other-rule", value=10),
            ),
        )

        self.assertEqual(1, len(diagnostics))
        self.assertIn("increased from 10 to 20", diagnostics[0])

    def test_dot_slash_prefix_matches_canonical_base_path(self) -> None:
        """A ``./`` prefix on the head path must still ratchet against base."""
        diagnostics = checker.compare_ceilings(
            _baseline(_ceiling(file_path="./AGENTS.md", value=4100)),
            _baseline(_ceiling(file_path="AGENTS.md", value=4000)),
        )

        self.assertEqual(1, len(diagnostics))
        self.assertIn("AGENTS.md", diagnostics[0])
        self.assertIn("increased from 4000 to 4100", diagnostics[0])

    def test_redundant_separators_match_canonical_base_path(self) -> None:
        """Redundant path separators on the head path must still ratchet."""
        diagnostics = checker.compare_ceilings(
            _baseline(_ceiling(file_path="docs//vision.md", value=2050)),
            _baseline(_ceiling(file_path="docs/vision.md", value=2000)),
        )

        self.assertEqual(1, len(diagnostics))
        self.assertIn("docs/vision.md", diagnostics[0])
        self.assertIn("increased from 2000 to 2050", diagnostics[0])

    def test_backslash_separators_match_canonical_base_path(self) -> None:
        """Windows backslashes on the head path must still ratchet against base."""
        diagnostics = checker.compare_ceilings(
            _baseline(_ceiling(file_path=r"docs\vision.md", value=2050)),
            _baseline(_ceiling(file_path="docs/vision.md", value=2000)),
        )

        self.assertEqual(1, len(diagnostics))
        self.assertIn("docs/vision.md", diagnostics[0])
        self.assertIn("increased from 2000 to 2050", diagnostics[0])

    def test_trailing_separator_matches_canonical_base_path(self) -> None:
        """A trailing path separator on the head path must still ratchet."""
        diagnostics = checker.compare_ceilings(
            _baseline(_ceiling(file_path="AGENTS.md/", value=4100)),
            _baseline(_ceiling(file_path="AGENTS.md", value=4000)),
        )

        self.assertEqual(1, len(diagnostics))
        self.assertIn("AGENTS.md", diagnostics[0])
        self.assertIn("increased from 4000 to 4100", diagnostics[0])

    def test_equivalent_paths_ratchet_against_canonical_base_path(self) -> None:
        """Normalization is applied to both head and base before matching."""
        diagnostics = checker.compare_ceilings(
            _baseline(_ceiling(file_path="./docs//vision.md", value=2100)),
            _baseline(_ceiling(file_path="docs/vision.md", value=2050)),
        )

        self.assertEqual(1, len(diagnostics))
        self.assertIn("docs/vision.md", diagnostics[0])
        self.assertIn("increased from 2050 to 2100", diagnostics[0])


class NonCeilingKeysTests(unittest.TestCase):
    def test_basic_entry_is_indexed(self) -> None:
        """Index a non-ceiling entry by (file_path, rule_id, identifier)."""
        keys = checker.non_ceiling_keys(_baseline(_non_ceiling()), "working tree")

        self.assertEqual({("AGENTS.md", "content-section-length", "test"): 1}, keys)

    def test_ceiling_entries_are_excluded(self) -> None:
        """Ceiling-mode entries are not indexed as non-ceiling suppressions."""
        keys = checker.non_ceiling_keys(_baseline(_ceiling()), "working tree")

        self.assertEqual(Counter(), keys)

    def test_missing_baseline_mode_is_treated_as_non_ceiling(self) -> None:
        """An entry with no baseline_mode key is a non-ceiling suppression."""
        entry = _non_ceiling()
        self.assertNotIn("baseline_mode", entry)

        keys = checker.non_ceiling_keys(_baseline(entry), "working tree")

        self.assertEqual(1, len(keys))

    def test_duplicate_entries_increment_count(self) -> None:
        """Repeated identical non-ceiling entries increment the multiset count."""
        keys = checker.non_ceiling_keys(
            _baseline(_non_ceiling(), _non_ceiling()), "working tree"
        )

        self.assertEqual(2, keys[("AGENTS.md", "content-section-length", "test")])

    def test_distinct_fingerprints_are_distinct_keys(self) -> None:
        """Two findings on the same (file_path, rule_id) with different fingerprints differ."""
        keys = checker.non_ceiling_keys(
            _baseline(
                _non_ceiling(fingerprint="first-fp"),
                _non_ceiling(fingerprint="second-fp"),
            ),
            "working tree",
        )

        self.assertEqual(2, len(keys))

    def test_same_fingerprint_with_different_messages_collapses_to_one_key(
        self,
    ) -> None:
        """Two findings with the same fingerprint share a key despite differing message text."""
        keys = checker.non_ceiling_keys(
            _baseline(
                _non_ceiling(fingerprint="shared-fp", message="first message"),
                _non_ceiling(fingerprint="shared-fp", message="second message"),
            ),
            "working tree",
        )

        self.assertEqual(1, len(keys))
        self.assertEqual(2, keys[("AGENTS.md", "content-section-length", "shared-fp")])

    def test_missing_fingerprint_falls_back_to_message(self) -> None:
        """When fingerprint is omitted, fall back to message as the stable identifier."""
        entry1 = _non_ceiling(message="first message")
        del entry1["fingerprint"]
        entry2 = _non_ceiling(message="second message")
        del entry2["fingerprint"]
        keys = checker.non_ceiling_keys(
            _baseline(entry1, entry2),
            "working tree",
        )

        self.assertEqual(2, len(keys))
        self.assertEqual(
            1, keys[("AGENTS.md", "content-section-length", "first message")]
        )
        self.assertEqual(
            1, keys[("AGENTS.md", "content-section-length", "second message")]
        )

    def test_non_string_fingerprint_is_rejected(self) -> None:
        """Reject a non-ceiling entry whose fingerprint is not a string."""
        entry = _non_ceiling()
        entry["fingerprint"] = 123

        with self.assertRaises(checker.BaselineRatchetError) as raised:
            checker.non_ceiling_keys(_baseline(entry), "working tree")

        self.assertIn("has non-string fingerprint", str(raised.exception))

    def test_non_string_message_is_rejected(self) -> None:
        """Reject a non-ceiling entry with a missing or non-string message."""
        entry = _non_ceiling()
        del entry["message"]

        with self.assertRaises(checker.BaselineRatchetError) as raised:
            checker.non_ceiling_keys(_baseline(entry), "working tree")

        self.assertIn("is missing message", str(raised.exception))

    def test_non_string_type_message_is_rejected(self) -> None:
        """Reject a non-ceiling entry whose message is not a string."""
        entry = _non_ceiling(message=123)  # type: ignore[arg-type]

        with self.assertRaises(checker.BaselineRatchetError) as raised:
            checker.non_ceiling_keys(_baseline(entry), "working tree")

        self.assertIn("is missing message", str(raised.exception))

    def test_missing_file_path_is_rejected(self) -> None:
        """Reject a non-ceiling entry without file_path."""
        entry = _non_ceiling()
        del entry["file_path"]

        with self.assertRaises(checker.BaselineRatchetError) as raised:
            checker.non_ceiling_keys(_baseline(entry), "working tree")

        self.assertIn("missing file_path", str(raised.exception))

    def test_missing_rule_id_is_rejected(self) -> None:
        """Reject a non-ceiling entry without rule_id."""
        entry = _non_ceiling()
        del entry["rule_id"]

        with self.assertRaises(checker.BaselineRatchetError) as raised:
            checker.non_ceiling_keys(_baseline(entry), "working tree")

        self.assertIn("missing rule_id", str(raised.exception))

    def test_invalid_file_path_is_rejected(self) -> None:
        """Reject a non-ceiling entry whose file_path escapes the repo root."""
        with self.assertRaises(checker.BaselineRatchetError) as raised:
            checker.non_ceiling_keys(
                _baseline(_non_ceiling(file_path="../AGENTS.md")), "working tree"
            )

        self.assertIn("invalid file_path", str(raised.exception))

    def test_file_path_is_normalized(self) -> None:
        """Normalize alternate path spellings the same way as ceiling entries."""
        keys = checker.non_ceiling_keys(
            _baseline(_non_ceiling(file_path="./docs//vision.md")), "working tree"
        )

        self.assertEqual(
            {("docs/vision.md", "content-section-length", "test"): 1}, keys
        )


class CompareBaselineSuppressionsTests(unittest.TestCase):
    def test_new_suppression_on_existing_file_is_rejected(self) -> None:
        """Reject a new non-ceiling suppression for a file tracked at base."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            _init_git_repo(root)
            base_ref = _commit_file(root, "AGENTS.md", "dummy")

            diagnostics = checker.compare_baseline_suppressions(
                _baseline(_non_ceiling()), _baseline(), root, base_ref
            )

        self.assertEqual(1, len(diagnostics))
        self.assertEqual(
            "ERROR: .skillsaw-baseline.json contains new non-ceiling "
            "suppression for existing file AGENTS.md (content-section-length): "
            "test message. New violations in existing files must be resolved "
            "rather than suppressed in the baseline.",
            diagnostics[0],
        )

    def test_new_suppression_on_new_file_is_accepted(self) -> None:
        """Allow a new non-ceiling suppression for a file absent at base."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            _init_git_repo(root)
            base_ref = _commit_file(root, "README.md", "dummy")

            diagnostics = checker.compare_baseline_suppressions(
                _baseline(_non_ceiling(file_path="NEW_MODULE.md")),
                _baseline(),
                root,
                base_ref,
            )

        self.assertEqual([], diagnostics)

    def test_case_variant_path_on_existing_file_is_rejected(self) -> None:
        """Reject a new non-ceiling suppression whose path differs only in case from an existing base file."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            _init_git_repo(root)
            base_ref = _commit_file(root, "AGENTS.md", "dummy")

            diagnostics = checker.compare_baseline_suppressions(
                _baseline(_non_ceiling(file_path="agents.md")),
                _baseline(),
                root,
                base_ref,
            )

        self.assertEqual(1, len(diagnostics))
        self.assertIn(
            "contains new non-ceiling suppression for existing file agents.md",
            diagnostics[0],
        )

    def test_case_variant_path_in_subdirectory_is_rejected(self) -> None:
        """Reject a new non-ceiling suppression whose subdirectory path differs in case from base."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            _init_git_repo(root)
            base_ref = _commit_file(root, "docs/vision.md", "dummy")

            diagnostics = checker.compare_baseline_suppressions(
                _baseline(_non_ceiling(file_path="DOCS/VISION.MD")),
                _baseline(),
                root,
                base_ref,
            )

        self.assertEqual(1, len(diagnostics))
        self.assertIn(
            "contains new non-ceiling suppression for existing file DOCS/VISION.MD",
            diagnostics[0],
        )

    def test_git_path_exists_at_ref_exact_and_case_variant(self) -> None:
        """Detect path presence in a git ref tree both literally and case-insensitively."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            _init_git_repo(root)
            _commit_file(root, "AGENTS.md", "dummy")
            base_ref = _commit_file(root, "docs/vision.md", "dummy")

            self.assertTrue(checker.git_path_exists_at_ref(root, base_ref, "AGENTS.md"))
            self.assertTrue(checker.git_path_exists_at_ref(root, base_ref, "agents.md"))
            self.assertTrue(checker.git_path_exists_at_ref(root, base_ref, "Agents.md"))
            self.assertTrue(
                checker.git_path_exists_at_ref(root, base_ref, "docs/vision.md")
            )
            self.assertTrue(
                checker.git_path_exists_at_ref(root, base_ref, "DOCS/VISION.MD")
            )
            self.assertFalse(
                checker.git_path_exists_at_ref(root, base_ref, "NEW_FILE.md")
            )

    def test_grandfathered_suppression_is_accepted(self) -> None:
        """Allow a non-ceiling suppression already present in the base baseline."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            _init_git_repo(root)
            base_ref = _commit_file(root, "AGENTS.md", "dummy")

            diagnostics = checker.compare_baseline_suppressions(
                _baseline(_non_ceiling()), _baseline(_non_ceiling()), root, base_ref
            )

        self.assertEqual([], diagnostics)

    def test_message_drift_with_same_fingerprint_is_accepted(self) -> None:
        """A changed message with the same fingerprint is accepted as grandfathered."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            _init_git_repo(root)
            base_ref = _commit_file(root, "AGENTS.md", "dummy")

            diagnostics = checker.compare_baseline_suppressions(
                _baseline(
                    _non_ceiling(
                        fingerprint="fp1",
                        message="Section 1 has 50 tokens at line 25",
                    )
                ),
                _baseline(
                    _non_ceiling(
                        fingerprint="fp1",
                        message="Section 1 has 50 tokens at line 20",
                    )
                ),
                root,
                base_ref,
            )

        self.assertEqual([], diagnostics)

    def test_new_fingerprint_for_existing_file_is_rejected(self) -> None:
        """A new fingerprint for the same file/rule is a new suppression and rejected."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            _init_git_repo(root)
            base_ref = _commit_file(root, "AGENTS.md", "dummy")

            diagnostics = checker.compare_baseline_suppressions(
                _baseline(_non_ceiling(fingerprint="new-fp", message="new message")),
                _baseline(_non_ceiling(fingerprint="old-fp", message="test message")),
                root,
                base_ref,
            )

        self.assertEqual(1, len(diagnostics))
        self.assertIn("contains new non-ceiling suppression", diagnostics[0])
        self.assertIn("new message", diagnostics[0])

    def test_git_tree_paths_failure_raises_baseline_ratchet_error(self) -> None:
        """Fail closed when git ls-tree fails rather than returning an empty set."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            with self.assertRaises(checker.BaselineRatchetError) as raised:
                checker.git_tree_paths(root, "nonexistent-ref")

            self.assertIn("failed to inspect git tree", str(raised.exception))

    def test_compare_baseline_suppressions_fails_closed_on_git_failure(self) -> None:
        """Fail closed in compare_baseline_suppressions when git tree inspection fails."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            _init_git_repo(root)
            base_ref = _commit_file(root, "AGENTS.md", "dummy")

            orig_git = checker._git

            def fake_git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
                if args and args[0] == "ls-tree":
                    return subprocess.CompletedProcess(
                        args=["git", *args],
                        returncode=128,
                        stdout="",
                        stderr="fatal: corrupted repository",
                    )
                return orig_git(repo, *args)

            with (
                patch.object(checker, "_git", side_effect=fake_git),
                self.assertRaises(checker.BaselineRatchetError) as raised,
            ):
                checker.compare_baseline_suppressions(
                    _baseline(_non_ceiling(file_path="NEW_FILE.md")),
                    _baseline(),
                    root,
                    base_ref,
                )

            self.assertIn("failed to inspect git tree", str(raised.exception))

    def test_ceiling_entries_are_not_treated_as_suppressions(self) -> None:
        """Ceiling-mode entries are excluded from the suppression comparison."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            _init_git_repo(root)
            base_ref = _commit_file(root, "AGENTS.md", "dummy")

            diagnostics = checker.compare_baseline_suppressions(
                _baseline(_ceiling(value=4100)),
                _baseline(_ceiling(value=4000)),
                root,
                base_ref,
            )

        self.assertEqual([], diagnostics)

    def test_removed_suppression_is_not_flagged(self) -> None:
        """Dropping a non-ceiling suppression is not this check's concern."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            _init_git_repo(root)
            base_ref = _commit_file(root, "AGENTS.md", "dummy")

            diagnostics = checker.compare_baseline_suppressions(
                _baseline(), _baseline(_non_ceiling()), root, base_ref
            )

        self.assertEqual([], diagnostics)

    def test_duplicate_suppression_on_existing_file_is_rejected(self) -> None:
        """Reject an added duplicate occurrence of a grandfathered suppression."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            _init_git_repo(root)
            base_ref = _commit_file(root, "AGENTS.md", "dummy")

            diagnostics = checker.compare_baseline_suppressions(
                _baseline(_non_ceiling(), _non_ceiling()),
                _baseline(_non_ceiling()),
                root,
                base_ref,
            )

        self.assertEqual(1, len(diagnostics))
        self.assertIn(
            "contains new non-ceiling suppression for existing file AGENTS.md",
            diagnostics[0],
        )

    def test_duplicate_suppression_grandfathered_is_accepted(self) -> None:
        """Allow duplicate occurrences when all occurrences are grandfathered."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            _init_git_repo(root)
            base_ref = _commit_file(root, "AGENTS.md", "dummy")

            diagnostics = checker.compare_baseline_suppressions(
                _baseline(_non_ceiling(), _non_ceiling()),
                _baseline(_non_ceiling(), _non_ceiling()),
                root,
                base_ref,
            )

        self.assertEqual([], diagnostics)

    def test_missing_base_git_ref_fails_in_ci_when_new_suppressions_exist(
        self,
    ) -> None:
        """Fail closed in CI when base_git_ref is None and new suppressions exist."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)

            with patch.dict(os.environ, {"CI": "true"}):
                diagnostics = checker.compare_baseline_suppressions(
                    _baseline(_non_ceiling()), _baseline(), root, None
                )

        self.assertEqual(1, len(diagnostics))
        self.assertIn(
            "cannot verify new non-ceiling baseline suppressions without a base git ref in CI",
            diagnostics[0],
        )

    def test_missing_base_git_ref_warns_offline_when_new_suppressions_exist(
        self,
    ) -> None:
        """Warn and skip offline when base_git_ref is None and new suppressions exist."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            warnings: list[str] = []

            env = {
                k: v
                for k, v in os.environ.items()
                if k
                not in {
                    "CI",
                    "GITHUB_ACTIONS",
                    "GITHUB_BASE_REF",
                    "GITHUB_REPOSITORY",
                }
            }
            with patch.dict(os.environ, env, clear=True):
                diagnostics = checker.compare_baseline_suppressions(
                    _baseline(_non_ceiling()),
                    _baseline(),
                    root,
                    None,
                    warnings=warnings,
                )

        self.assertEqual([], diagnostics)
        self.assertEqual(1, len(warnings))
        self.assertIn(
            "cannot verify new non-ceiling baseline suppressions without a base git ref",
            warnings[0],
        )
        self.assertIn("pass --base-ref", warnings[0])

    def test_missing_base_git_ref_with_no_new_suppressions_passes(self) -> None:
        """Pass when base_git_ref is None but no new suppressions were added."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)

            with patch.dict(os.environ, {"CI": "true"}):
                diagnostics = checker.compare_baseline_suppressions(
                    _baseline(_non_ceiling()),
                    _baseline(_non_ceiling()),
                    root,
                    None,
                )

        self.assertEqual([], diagnostics)

    def test_sanitizes_fields_in_diagnostic(self) -> None:
        """Strip control bytes and :: from rule_id and message in diagnostics."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            _init_git_repo(root)
            base_ref = _commit_file(root, "AGENTS.md", "dummy")

            diagnostics = checker.compare_baseline_suppressions(
                _baseline(
                    _non_ceiling(
                        rule_id="content-section-length",
                        message="payload\n::warning::msg",
                    )
                ),
                _baseline(),
                root,
                base_ref,
            )

        self.assertEqual(1, len(diagnostics))
        self.assertNotIn("\n", diagnostics[0])
        self.assertNotIn("::", diagnostics[0])


class WarnLimitTests(unittest.TestCase):
    def test_warn_limit_exceeding_ceiling_is_rejected(self) -> None:
        """Reject an agents-md warn limit above the tracked ceiling."""
        diagnostics = checker.compare_warn_limits(
            {("AGENTS.md", "context-budget"): [4000]},
            _skillsaw_config({"warn": 4100}),
        )

        self.assertEqual(
            [
                (
                    "ERROR: .skillsaw.yaml context-budget warn limit for "
                    "AGENTS.md (4100) exceeds baseline ceiling (4000). Lower the "
                    "warn limit in .skillsaw.yaml to match or precede the ceiling."
                )
            ],
            diagnostics,
        )

    def test_warn_limit_equal_to_ceiling_is_accepted(self) -> None:
        """Allow an agents-md warn limit equal to the ceiling."""
        diagnostics = checker.compare_warn_limits(
            {("AGENTS.md", "context-budget"): [4000]},
            _skillsaw_config({"warn": 4000}),
        )

        self.assertEqual([], diagnostics)

    def test_warn_limit_below_ceiling_is_accepted(self) -> None:
        """Allow an agents-md warn limit below the ceiling."""
        diagnostics = checker.compare_warn_limits(
            {("AGENTS.md", "context-budget"): [4009]},
            _skillsaw_config({"warn": 3950}),
        )

        self.assertEqual([], diagnostics)

    def test_integer_shorthand_warn_limit_is_accepted(self) -> None:
        """Allow skillsaw's integer shorthand for the agents-md limit."""
        diagnostics = checker.compare_warn_limits(
            {("AGENTS.md", "context-budget"): [4000]},
            _skillsaw_config(4000),
        )

        self.assertEqual([], diagnostics)

    def test_present_non_numeric_warn_limit_is_rejected(self) -> None:
        """Report a present limit whose value is not numeric as the wrong type."""
        for entry in ({}, {"warn": "4000"}, {"warn": True}, None, True):
            with self.subTest(entry=entry):
                diagnostics = checker.compare_warn_limits(
                    {("AGENTS.md", "context-budget"): [4000]},
                    _skillsaw_config(entry),
                )

                self.assertEqual(1, len(diagnostics))
                self.assertIn("is not a numeric warn limit", diagnostics[0])
                self.assertIn("limits.agents-md", diagnostics[0])

    def test_absent_warn_limit_is_reported_as_missing(self) -> None:
        """Report an absent agents-md key as missing, not as the wrong type."""
        config = {"rules": {"context-budget": {"limits": {"other-file": 4000}}}}

        diagnostics = checker.compare_warn_limits(
            {("AGENTS.md", "context-budget"): [4000]},
            config,
        )

        self.assertEqual(1, len(diagnostics))
        self.assertIn("is missing from", diagnostics[0])
        self.assertNotIn("is not a numeric warn limit", diagnostics[0])

    def test_non_agents_context_budget_ceiling_is_ignored(self) -> None:
        """Do not infer skillsaw categories for other tracked context-budget files."""
        diagnostics = checker.compare_warn_limits(
            {(".agents/skills/helper/SKILL.md", "context-budget"): [3000]},
            _skillsaw_config({"warn": 9999}),
        )

        self.assertEqual([], diagnostics)

    def test_missing_config_fails_closed(self) -> None:
        """Fail closed when .skillsaw.yaml is absent but AGENTS.md is tracked."""
        diagnostics = checker.compare_warn_limits(
            {("AGENTS.md", "context-budget"): [4000]},
            None,
        )

        self.assertEqual(1, len(diagnostics))
        self.assertIn(".skillsaw.yaml is missing", diagnostics[0])
        self.assertIn("baseline ceiling (4000)", diagnostics[0])


class LoadSkillsawConfigTests(unittest.TestCase):
    def test_absent_config_returns_none(self) -> None:
        """Return None when .skillsaw.yaml is absent."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            self.assertIsNone(checker.load_skillsaw_config(Path(tmp_dir)))

    def test_valid_config_is_parsed(self) -> None:
        """Parse a minimal context-budget configuration."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            repo_root = Path(tmp_dir)
            config_path = repo_root / checker.SKILLSAW_CONFIG_RELATIVE_PATH
            config_path.write_text(
                "rules:\n"
                "  context-budget:\n"
                "    limits:\n"
                "      agents-md:\n"
                "        warn: 3950\n",
                encoding="utf-8",
            )

            config = checker.load_skillsaw_config(repo_root)

        self.assertIsNotNone(config)
        self.assertEqual(3950, checker.agents_md_warn_limit(config or {}))

    def test_empty_config_is_rejected(self) -> None:
        """Fail closed when .skillsaw.yaml parses to None (e.g. an empty file)."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            repo_root = Path(tmp_dir)
            (repo_root / checker.SKILLSAW_CONFIG_RELATIVE_PATH).write_text(
                "",
                encoding="utf-8",
            )

            with self.assertRaises(checker.BaselineRatchetError) as raised:
                checker.load_skillsaw_config(repo_root)

        self.assertIn("must be a YAML mapping", str(raised.exception))

    def test_invalid_yaml_is_rejected(self) -> None:
        """Fail closed when .skillsaw.yaml is unparseable."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            repo_root = Path(tmp_dir)
            (repo_root / checker.SKILLSAW_CONFIG_RELATIVE_PATH).write_text(
                "rules: [invalid: yaml: :\n",
                encoding="utf-8",
            )

            with self.assertRaises(checker.BaselineRatchetError) as raised:
                checker.load_skillsaw_config(repo_root)

        self.assertIn("invalid YAML in .skillsaw.yaml", str(raised.exception))

    def test_non_mapping_config_is_rejected(self) -> None:
        """Fail closed when .skillsaw.yaml is not a YAML mapping."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            repo_root = Path(tmp_dir)
            (repo_root / checker.SKILLSAW_CONFIG_RELATIVE_PATH).write_text(
                "- not-a-mapping\n",
                encoding="utf-8",
            )

            with self.assertRaises(checker.BaselineRatchetError) as raised:
                checker.load_skillsaw_config(repo_root)

        self.assertIn("must be a YAML mapping", str(raised.exception))


class ParseBaselineTests(unittest.TestCase):
    def test_invalid_json_is_rejected(self) -> None:
        """Reject a baseline file that is not JSON."""
        with self.assertRaises(checker.BaselineRatchetError) as raised:
            checker.parse_baseline("{", "working tree")

        self.assertIn("invalid JSON in working tree", str(raised.exception))

    def test_non_object_root_is_rejected(self) -> None:
        """Reject a JSON array at the document root."""
        with self.assertRaises(checker.BaselineRatchetError) as raised:
            checker.parse_baseline("[]", "working tree")

        self.assertIn("must be a JSON object", str(raised.exception))

    def test_non_list_violations_are_rejected(self) -> None:
        """Reject a violations field that is not a list."""
        with self.assertRaises(checker.BaselineRatchetError) as raised:
            checker.parse_baseline('{"violations": {}}', "working tree")

        self.assertIn("must be a list", str(raised.exception))

    def test_non_integer_ceiling_value_is_rejected(self) -> None:
        """Reject a ceiling whose value is not an integer."""
        with self.assertRaises(checker.BaselineRatchetError) as raised:
            checker.ceiling_values(
                _baseline(_ceiling(value="4000")),  # type: ignore[arg-type]
                "working tree",
            )

        self.assertIn("non-integer value", str(raised.exception))

    def test_boolean_ceiling_value_is_rejected(self) -> None:
        """Reject a ceiling whose value is a boolean."""
        with self.assertRaises(checker.BaselineRatchetError) as raised:
            checker.ceiling_values(
                _baseline(_ceiling(value=True)),  # type: ignore[arg-type]
                "working tree",
            )

        self.assertIn("non-integer value", str(raised.exception))

    def test_missing_file_path_is_rejected(self) -> None:
        """Reject a ceiling entry without file_path."""
        entry = _ceiling()
        del entry["file_path"]
        with self.assertRaises(checker.BaselineRatchetError) as raised:
            checker.ceiling_values(_baseline(entry), "working tree")

        self.assertIn("missing file_path", str(raised.exception))

    def test_whitespace_file_path_is_rejected(self) -> None:
        """Reject a ceiling entry whose file_path is only whitespace."""
        with self.assertRaises(checker.BaselineRatchetError) as raised:
            checker.ceiling_values(_baseline(_ceiling(file_path="   ")), "working tree")

        self.assertIn("missing file_path", str(raised.exception))

    def test_absolute_file_path_is_rejected(self) -> None:
        """Reject a ceiling entry whose file_path is absolute."""
        with self.assertRaises(checker.BaselineRatchetError) as raised:
            checker.ceiling_values(
                _baseline(_ceiling(file_path="/AGENTS.md")), "working tree"
            )

        self.assertIn("invalid file_path", str(raised.exception))

    def test_parent_directory_file_path_is_rejected(self) -> None:
        """Reject a ceiling entry whose file_path contains parent directory segments."""
        with self.assertRaises(checker.BaselineRatchetError) as raised:
            checker.ceiling_values(
                _baseline(_ceiling(file_path="../AGENTS.md")), "working tree"
            )

        self.assertIn("invalid file_path", str(raised.exception))

    def test_invalid_file_path_sanitizes_file_path(self) -> None:
        """Strip control bytes and :: from file_path in invalid file_path error messages."""
        malicious_path = "/AGENTS.md\n::warning::payload"
        with self.assertRaises(checker.BaselineRatchetError) as raised:
            checker.ceiling_values(
                _baseline(_ceiling(file_path=malicious_path)), "working tree"
            )
        msg = str(raised.exception)
        self.assertNotIn("\n", msg)
        self.assertNotIn("::", msg)
        self.assertIn("invalid file_path", msg)

    def test_non_integer_ceiling_sanitizes_file_path(self) -> None:
        """Strip control bytes and :: from file_path in non-integer error messages."""
        malicious_path = "AGENTS.md\n::warning::injected\r\n::add-mask::token"
        with self.assertRaises(checker.BaselineRatchetError) as raised:
            checker.ceiling_values(
                _baseline(_ceiling(file_path=malicious_path, value="bad")),  # type: ignore[arg-type]
                "working tree",
            )
        msg = str(raised.exception)
        self.assertNotIn("\n", msg)
        self.assertNotIn("\r", msg)
        self.assertNotIn("::", msg)
        self.assertIn("AGENTS.mdwarninginjectedadd-masktoken", msg)

    def test_missing_rule_id_sanitizes_file_path(self) -> None:
        """Strip control bytes and :: from file_path when rule_id is missing."""
        malicious_path = "AGENTS.md\n::warning::payload"
        entry = _ceiling(file_path=malicious_path)
        del entry["rule_id"]
        with self.assertRaises(checker.BaselineRatchetError) as raised:
            checker.ceiling_values(_baseline(entry), "working tree")
        msg = str(raised.exception)
        self.assertNotIn("\n", msg)
        self.assertNotIn("::", msg)
        self.assertIn("AGENTS.mdwarningpayload", msg)

    def test_missing_value_sanitizes_file_path(self) -> None:
        """Strip control bytes and :: from file_path when value is missing."""
        malicious_path = "AGENTS.md\r\n::warning::payload"
        entry = _ceiling(file_path=malicious_path)
        del entry["value"]
        with self.assertRaises(checker.BaselineRatchetError) as raised:
            checker.ceiling_values(_baseline(entry), "working tree")
        msg = str(raised.exception)
        self.assertNotIn("\r", msg)
        self.assertNotIn("\n", msg)
        self.assertNotIn("::", msg)
        self.assertIn("AGENTS.mdwarningpayload", msg)


class SanitizeLogStringTests(unittest.TestCase):
    def test_clean_string_is_unchanged(self) -> None:
        """Leave safe strings without newlines, control bytes, or :: untouched."""
        self.assertEqual("AGENTS.md", checker.sanitize_log_string("AGENTS.md"))
        self.assertEqual(
            "docs/vision.md", checker.sanitize_log_string("docs/vision.md")
        )
        self.assertEqual(
            "path with spaces.txt", checker.sanitize_log_string("path with spaces.txt")
        )

    def test_strip_crlf_and_control_bytes(self) -> None:
        """Strip CR, LF, null bytes, escape characters, and DEL."""
        self.assertEqual("foobar", checker.sanitize_log_string("foo\r\nbar"))
        self.assertEqual(
            "foobar", checker.sanitize_log_string("foo\x00\x07\x1b\x7fbar")
        )
        self.assertEqual("foobar", checker.sanitize_log_string("\n\rfoo\tbar\n"))

    def test_strip_ascii_colons(self) -> None:
        """Strip ASCII '::' workflow command delimiters, including nested or repeated."""
        self.assertEqual("warning", checker.sanitize_log_string("::warning::"))
        self.assertEqual("", checker.sanitize_log_string("::::"))
        self.assertEqual(":", checker.sanitize_log_string(":::"))
        self.assertEqual(
            "set-output name=xval",
            checker.sanitize_log_string("::set-output name=x::val"),
        )

    def test_strip_crlf_and_workflow_commands_combined(self) -> None:
        """Neutralize workflow command injection payloads in interpolated values."""
        payload = (
            "AGENTS.md\r\n::warning::malicious workflow command\n::add-mask::secret"
        )
        sanitized = checker.sanitize_log_string(payload)
        self.assertNotIn("\r", sanitized)
        self.assertNotIn("\n", sanitized)
        self.assertNotIn("::", sanitized)
        self.assertEqual(
            "AGENTS.mdwarningmalicious workflow commandadd-masksecret",
            sanitized,
        )


class SafeRefTests(unittest.TestCase):
    def test_typical_refs_are_accepted(self) -> None:
        """Accept ordinary git ref names used as base-branch candidates."""
        for ref in (
            "main",
            "origin/main",
            "upstream/main",
            "refs/heads/main",
            "HEAD~1",
            "origin/main~2",
        ):
            with self.subTest(ref=ref):
                self.assertTrue(checker.is_safe_ref(ref))

    def test_path_smuggling_and_flags_are_rejected(self) -> None:
        """Reject refs that could be parsed as a path or git option."""
        for ref in ("main:.git/config", "--output=/tmp/x", "", "-main"):
            with self.subTest(ref=ref):
                self.assertFalse(checker.is_safe_ref(ref))
                self.assertFalse(checker.git_ref_exists(Path("/tmp"), ref))


class ResolveBaseRefTests(unittest.TestCase):
    """Cover event-base (CI) and ambient-environment (local) resolution."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        _init_git_repo(self.root)
        self.first = _commit_file(self.root, "a.txt", "a")
        self.second = _commit_file(self.root, "b.txt", "b")

    def _git(self, *args: str) -> str:
        """Run git in the scratch repository and return stdout."""
        result = subprocess.run(
            ["git", *args],
            cwd=str(self.root),
            capture_output=True,
            text=True,
            check=True,
        )
        return result.stdout.strip()

    def test_event_base_resolves_by_event_name_in_ci(self) -> None:
        """Use the event base that GITHUB_EVENT_NAME selects under CI.

        Each event base names the first commit, an ancestor of HEAD,
        so its merge base with HEAD is itself.
        """
        cases = {
            "pull_request": "PULL_REQUEST_BASE_SHA",
            "merge_group": "MERGE_GROUP_BASE_SHA",
            "push": "PUSH_BEFORE_SHA",
        }
        for event, env_var in cases.items():
            with self.subTest(event=event):
                env = {"CI": "true", "GITHUB_EVENT_NAME": event, env_var: self.first}
                self.assertEqual(
                    self.first, checker.resolve_base_ref(self.root, environ=env)
                )

    def test_event_base_is_reduced_to_merge_base_with_head(self) -> None:
        """Reduce a diverged event base to its merge base with HEAD.

        The event base names the tip of ``main`` after ``main`` and
        ``feature`` diverged. The comparison base must be the fork
        point, not the tip, so records added on ``main`` after the
        divergence do not enter the comparison.
        """
        self._git("checkout", "-q", "-b", "feature")
        _commit_file(self.root, "d.txt", "d")
        self._git("checkout", "-q", "main")
        main_tip = _commit_file(self.root, "c.txt", "c")
        self._git("checkout", "-q", "feature")

        env = {
            "CI": "true",
            "GITHUB_EVENT_NAME": "pull_request",
            "PULL_REQUEST_BASE_SHA": main_tip,
        }
        self.assertEqual(self.second, checker.resolve_base_ref(self.root, environ=env))

    def test_ci_ignores_github_base_ref_and_default_candidates(self) -> None:
        """Ignore GITHUB_BASE_REF and every default-branch ref under CI.

        ``main``, ``origin/main``, ``upstream/main``, and
        ``refs/remotes/origin/HEAD`` all resolve, so honoring any of
        them would return a base instead of nothing.
        """
        self._git("update-ref", "refs/remotes/origin/main", self.second)
        self._git("update-ref", "refs/remotes/upstream/main", self.second)
        self._git("update-ref", "refs/remotes/origin/HEAD", self.second)

        env = {"CI": "true", "GITHUB_BASE_REF": "main"}
        self.assertIsNone(checker.resolve_base_ref(self.root, environ=env))

    def test_ci_github_base_sha_resolves(self) -> None:
        """Use GITHUB_BASE_SHA under CI; it applies to every event."""
        env = {"CI": "true", "GITHUB_BASE_SHA": self.first}
        self.assertEqual(self.first, checker.resolve_base_ref(self.root, environ=env))

    def test_local_pre_commit_from_ref_is_used(self) -> None:
        """Prefer PRE_COMMIT_FROM_REF outside CI."""
        env = {"PRE_COMMIT_FROM_REF": self.first}
        self.assertEqual(self.first, checker.resolve_base_ref(self.root, environ=env))

    def test_local_github_base_sha_is_used(self) -> None:
        """Use GITHUB_BASE_SHA outside CI when no earlier tier matches."""
        env = {"GITHUB_BASE_SHA": self.first}
        self.assertEqual(self.first, checker.resolve_base_ref(self.root, environ=env))

    def test_local_github_base_ref_is_honoured(self) -> None:
        """Use origin/$GITHUB_BASE_REF outside CI when set and resolvable."""
        self._git("update-ref", "refs/remotes/origin/release", self.first)
        env = {"GITHUB_BASE_REF": "release"}
        self.assertEqual(self.first, checker.resolve_base_ref(self.root, environ=env))

    def test_local_default_candidates_are_used(self) -> None:
        """Fall back to the default-branch candidates outside CI."""
        self.assertEqual(self.second, checker.resolve_base_ref(self.root, environ={}))

    def test_local_returns_none_when_nothing_resolves(self) -> None:
        """Return None outside CI when no candidate resolves."""
        other = self.root / "lone-feature"
        other.mkdir()
        _init_git_repo(other, "feature")
        _commit_file(other, "a.txt", "a")
        self.assertIsNone(checker.resolve_base_ref(other, environ={}))

    def test_explicit_ref_wins_and_is_not_reduced(self) -> None:
        """Return an explicit ref as given without a merge-base reduction.

        The explicit ref names a tip that has diverged from the default
        branch. Comparing against the fork point instead of the ref
        keeps the assertion from passing when the resolver reduces the
        base to its merge base with HEAD.
        """
        self._git("checkout", "-q", "-b", "divergent", self.first)
        _commit_file(self.root, "divergent.txt", "divergent")
        divergent_tip = self._git("rev-parse", "HEAD")
        self._git("checkout", "-q", "main")

        self.assertEqual(
            divergent_tip,
            checker.resolve_base_ref(self.root, explicit=divergent_tip, environ={}),
        )
        self.assertIsNone(
            checker.resolve_base_ref(self.root, explicit="no-such-ref", environ={})
        )


class CiEventBaseForwardingTests(unittest.TestCase):
    """Pin the exact set of variables the CI path forwards."""

    def test_ci_forwarded_env_vars_are_exact(self) -> None:
        """Forward exactly the event-base contract under CI."""
        self.assertEqual(
            (
                "GITHUB_EVENT_NAME",
                "GITHUB_BASE_SHA",
                "PULL_REQUEST_BASE_SHA",
                "MERGE_GROUP_BASE_SHA",
                "PUSH_BEFORE_SHA",
            ),
            checker.CI_FORWARDED_ENV_VARS,
        )


class CleanEnvTests(unittest.TestCase):
    """Keep ``_clean_env`` free of ambient CI base-selection variables."""

    _EVENT_BASE_VARS = (
        "PUSH_BEFORE_SHA",
        "PULL_REQUEST_BASE_SHA",
        "MERGE_GROUP_BASE_SHA",
        "WORKFLOW_DISPATCH_BASE_SHA",
    )

    def test_strips_all_event_base_variables_github_base_sha_and_ci(self) -> None:
        """Drop every event-base variable, GITHUB_BASE_SHA, and CI."""
        ambient = {
            "PUSH_BEFORE_SHA": "1" * 40,
            "PULL_REQUEST_BASE_SHA": "2" * 40,
            "MERGE_GROUP_BASE_SHA": "3" * 40,
            "WORKFLOW_DISPATCH_BASE_SHA": "4" * 40,
            "GITHUB_BASE_SHA": "5" * 40,
            "CI": "true",
        }
        with patch.dict(os.environ, ambient, clear=False):
            env = _clean_env()

        for name in (*self._EVENT_BASE_VARS, "GITHUB_BASE_SHA", "CI"):
            self.assertNotIn(name, env)

    def test_explicit_overrides_are_applied(self) -> None:
        """Apply *overrides* after the ambient variables are stripped."""
        with patch.dict(os.environ, {"PUSH_BEFORE_SHA": "1" * 40}, clear=False):
            env = _clean_env(PUSH_BEFORE_SHA="override")

        self.assertEqual("override", env["PUSH_BEFORE_SHA"])

    def test_ignored_for_other_event_passes_with_ambient_push_before_sha(self) -> None:
        """Pass with an ambient non-empty PUSH_BEFORE_SHA.

        The lint step exports ``PUSH_BEFORE_SHA``, so push CI inherits
        one. ``_clean_env`` must strip it for tests that exercise the
        missing-base path.
        """
        case = CheckRepoCiFailClosedTests(
            "test_ci_event_base_ignored_for_other_event_reported_as_ignored"
        )
        case.setUp()
        self.addCleanup(case.doCleanups)
        with patch.dict(os.environ, {"PUSH_BEFORE_SHA": "deadbeef"}, clear=False):
            getattr(case, case._testMethodName)()


class CheckRepoCiFailClosedTests(unittest.TestCase):
    """Fail closed in CI with a diagnostic naming the event and input."""

    def _write_baseline(self, data: dict[str, object]) -> None:
        """Write *data* as the working-tree skillsaw baseline."""
        path = self.root / checker.BASELINE_RELATIVE_PATH
        path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

    def _write_config(self, warn: int) -> None:
        """Write a minimal .skillsaw.yaml with the given agents-md warn limit."""
        path = self.root / checker.SKILLSAW_CONFIG_RELATIVE_PATH
        path.write_text(
            "rules:\n"
            "  context-budget:\n"
            "    limits:\n"
            "      agents-md:\n"
            f"        warn: {warn}\n",
            encoding="utf-8",
        )

    def _commit_all(self, message: str) -> None:
        """Stage and commit every change in the scratch repository."""
        subprocess.run(
            ["git", "add", "-A"], cwd=str(self.root), capture_output=True, check=True
        )
        subprocess.run(
            ["git", "commit", "-m", message],
            cwd=str(self.root),
            capture_output=True,
            check=True,
        )

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        _init_git_repo(self.root)
        _commit_file(self.root, "a.txt", "a")
        self._write_baseline(_baseline(_ceiling(value=4000)))
        self._write_config(3950)
        self._commit_all("base ceiling")
        self.head = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=str(self.root),
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        self._write_baseline(_baseline(_ceiling(value=3900)))
        self._write_config(3900)
        self._commit_all("lower ceiling")

    def _git(self, *args: str) -> str:
        """Run git in the scratch repository and return stdout."""
        result = subprocess.run(
            ["git", *args],
            cwd=str(self.root),
            capture_output=True,
            text=True,
            check=True,
        )
        return result.stdout.strip()

    def _run(self, **overrides: str) -> tuple[int, list[str]]:
        with patch.dict(os.environ, _clean_env(**overrides), clear=True):
            return checker.check_repo(self.root)

    def test_ci_missing_event_and_input_fail_closed(self) -> None:
        """Name GITHUB_EVENT_NAME and GITHUB_BASE_SHA when unset under CI."""
        exit_code, messages = self._run(CI="true")

        self.assertEqual(1, exit_code)
        self.assertIn("no comparison base resolved in CI", messages[0])
        self.assertIn("GITHUB_EVENT_NAME is not set", messages[0])
        self.assertIn("GITHUB_BASE_SHA is not set", messages[0])
        self.assertIn("Refusing to compare the working tree with HEAD", messages[0])

    def test_ci_unresolvable_event_base_names_input(self) -> None:
        """Name the event and the unresolvable event base under CI."""
        exit_code, messages = self._run(
            CI="true",
            GITHUB_EVENT_NAME="pull_request",
            PULL_REQUEST_BASE_SHA="0" * 40,
        )

        self.assertEqual(1, exit_code)
        self.assertIn("GITHUB_EVENT_NAME: pull_request", messages[0])
        self.assertIn(
            "PULL_REQUEST_BASE_SHA is set but resolves to no commit in this checkout.",
            messages[0],
        )

    def test_ci_unrecognized_event_names_event_and_input(self) -> None:
        """Name the event and GITHUB_BASE_SHA for an unmapped event."""
        exit_code, messages = self._run(
            CI="true",
            GITHUB_EVENT_NAME="workflow_dispatch",
        )

        self.assertEqual(1, exit_code)
        self.assertIn("GITHUB_EVENT_NAME: workflow_dispatch", messages[0])
        self.assertIn("GITHUB_BASE_SHA is not set", messages[0])

    def test_ci_event_base_ignored_for_other_event_reported_as_ignored(self) -> None:
        """Report an event base for another event as ignored, never unresolved."""
        exit_code, messages = self._run(
            CI="true",
            GITHUB_EVENT_NAME="push",
            PULL_REQUEST_BASE_SHA=self.head,
        )

        self.assertEqual(1, exit_code)
        self.assertIn("PUSH_BEFORE_SHA is not set", messages[0])
        self.assertIn(
            "PULL_REQUEST_BASE_SHA is set but ignored for a push event",
            messages[0],
        )
        self.assertNotIn(
            "PULL_REQUEST_BASE_SHA is set but resolves to no commit", messages[0]
        )

    def test_ci_resolvable_event_base_runs_check(self) -> None:
        """Run the ceiling comparison under CI against the event base.

        ``PUSH_BEFORE_SHA`` names the parent commit, where the
        baseline ceiling is 4000. The working tree tracks 3900, so
        the ceiling decreased and the check passes. The source named
        in the message is the parent commit, not HEAD.
        """
        head_sha = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=str(self.root),
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        self.assertNotEqual(self.head, head_sha)

        exit_code, messages = self._run(
            CI="true",
            GITHUB_EVENT_NAME="push",
            PUSH_BEFORE_SHA=self.head,
        )

        self.assertEqual(0, exit_code)
        self.assertIn(
            f"Validated 1 ceiling(s) against {self.head}:{checker.BASELINE_RELATIVE_PATH}",
            messages[0],
        )

    def test_ci_force_reset_push_to_ancestor_fails_closed(self) -> None:
        """Fail closed when the event base reduces to HEAD in CI.

        A force reset can leave HEAD at an ancestor of
        ``push.before``. The event base reduces to its merge base with
        HEAD, which is HEAD itself, so the ratchet must refuse to
        compare the working tree with itself.
        """
        descendant = self._git("rev-parse", "HEAD")
        self._git("reset", "--hard", self.head)

        exit_code, messages = self._run(
            CI="true",
            GITHUB_EVENT_NAME="push",
            PUSH_BEFORE_SHA=descendant,
        )

        self.assertEqual(1, exit_code)
        self.assertIn("the comparison base equals HEAD", messages[0])
        self.assertIn("refusing to compare the working tree with itself", messages[0])

    def test_ci_explicit_base_ref_equal_to_head_fails_closed(self) -> None:
        """Fail closed when an explicit ``--base-ref`` equals HEAD in CI."""
        with patch.dict(os.environ, _clean_env(CI="true"), clear=True):
            exit_code, messages = checker.check_repo(self.root, base_ref="HEAD")

        self.assertEqual(1, exit_code)
        self.assertIn("the comparison base equals HEAD", messages[0])
        self.assertIn("refusing to compare the working tree with itself", messages[0])


class CheckRepoTests(unittest.TestCase):
    def setUp(self) -> None:
        """Create an isolated git repository with a committed baseline.

        The environment is stripped of CI variables so the tests see a
        local run. ``PATH`` and ``HOME`` stay so git can run.
        """
        temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(temporary_directory.cleanup)
        environ_patcher = patch.dict(os.environ, _clean_env(), clear=True)
        environ_patcher.start()
        self.addCleanup(environ_patcher.stop)
        self.root = Path(temporary_directory.name)
        self._git("init", "-b", "main")
        self._git("config", "user.email", "ratchet@example.com")
        self._git("config", "user.name", "Ratchet Test")
        self._git("config", "commit.gpgsign", "false")
        self._write_baseline(_baseline(_ceiling(value=4000)))
        self._write_config(3950)
        self._git("add", checker.BASELINE_RELATIVE_PATH)
        self._git("commit", "-m", "base ceiling")

    def _git(self, *args: str) -> subprocess.CompletedProcess[str]:
        """Run a git command in the isolated repository."""
        return subprocess.run(
            ["git", *args],
            cwd=str(self.root),
            capture_output=True,
            text=True,
            check=True,
        )

    def _write_baseline(self, data: dict[str, object]) -> None:
        """Write *data* as the working-tree skillsaw baseline."""
        path = self.root / checker.BASELINE_RELATIVE_PATH
        path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

    def _write_config(self, warn: int) -> None:
        """Write a minimal .skillsaw.yaml with the given agents-md warn limit."""
        path = self.root / checker.SKILLSAW_CONFIG_RELATIVE_PATH
        path.write_text(
            "rules:\n"
            "  context-budget:\n"
            "    limits:\n"
            "      agents-md:\n"
            f"        warn: {warn}\n",
            encoding="utf-8",
        )

    def test_increase_against_base_ref_fails(self) -> None:
        """Fail when the working-tree ceiling exceeds the committed base."""
        self._write_baseline(_baseline(_ceiling(value=4100)))

        exit_code, messages = checker.check_repo(self.root, base_ref="main")

        self.assertEqual(1, exit_code)
        self.assertTrue(messages)
        self.assertIn("increased from 4000 to 4100", messages[0])
        self.assertIn("AGENTS.md", messages[0])

    def test_decrease_against_base_ref_passes(self) -> None:
        """Pass when the working-tree ceiling is lowered."""
        self._write_baseline(_baseline(_ceiling(value=3900)))
        self._write_config(3900)

        exit_code, messages = checker.check_repo(self.root, base_ref="main")

        self.assertEqual(0, exit_code)
        self.assertTrue(messages)
        self.assertIn("none increased", messages[0])

    def test_unchanged_ceiling_passes(self) -> None:
        """Pass when the working-tree ceiling matches the committed base."""
        exit_code, messages = checker.check_repo(self.root, base_ref="main")

        self.assertEqual(0, exit_code)
        head_sha = checker.git_commit_sha(self.root, "HEAD")
        self.assertIn(
            f"Validated 1 ceiling(s) against {head_sha}:{checker.BASELINE_RELATIVE_PATH}",
            messages[0],
        )

    def test_reject_new_non_ceiling_suppression_on_existing_file(self) -> None:
        """Reject a newly added non-ceiling suppression for a file tracked at base."""
        (self.root / "AGENTS.md").write_text("dummy", encoding="utf-8")
        self._git("add", "AGENTS.md")
        self._git("commit", "-m", "track AGENTS.md")
        self._write_baseline(_baseline(_ceiling(value=4000), _non_ceiling()))

        exit_code, messages = checker.check_repo(self.root, base_ref="main")

        self.assertEqual(1, exit_code)
        self.assertIn(
            "contains new non-ceiling suppression for existing file AGENTS.md "
            "(content-section-length): test message",
            messages[0],
        )

    def test_reject_new_non_ceiling_suppression_case_variant_on_existing_file(
        self,
    ) -> None:
        """Reject a newly added non-ceiling suppression whose path differs in case from base."""
        (self.root / "AGENTS.md").write_text("dummy", encoding="utf-8")
        self._git("add", "AGENTS.md")
        self._git("commit", "-m", "track AGENTS.md")
        self._write_baseline(
            _baseline(_ceiling(value=4000), _non_ceiling(file_path="agents.md"))
        )

        exit_code, messages = checker.check_repo(self.root, base_ref="main")

        self.assertEqual(1, exit_code)
        self.assertIn(
            "contains new non-ceiling suppression for existing file agents.md "
            "(content-section-length): test message",
            messages[0],
        )

    def test_reject_duplicate_non_ceiling_suppression_on_existing_file(self) -> None:
        """Reject an added duplicate non-ceiling suppression for a file tracked at base."""
        (self.root / "AGENTS.md").write_text("dummy", encoding="utf-8")
        self._git("add", "AGENTS.md")
        self._write_baseline(_baseline(_ceiling(value=4000), _non_ceiling()))
        self._git("add", checker.BASELINE_RELATIVE_PATH)
        self._git("commit", "-m", "track AGENTS.md and its suppression")

        self._write_baseline(
            _baseline(_ceiling(value=4000), _non_ceiling(), _non_ceiling())
        )
        exit_code, messages = checker.check_repo(self.root, base_ref="main")

        self.assertEqual(1, exit_code)
        self.assertIn(
            "contains new non-ceiling suppression for existing file AGENTS.md "
            "(content-section-length): test message",
            messages[0],
        )

    def test_accept_grandfathered_non_ceiling_suppressions(self) -> None:
        """Accept a non-ceiling suppression already present in the base baseline."""
        (self.root / "AGENTS.md").write_text("dummy", encoding="utf-8")
        self._git("add", "AGENTS.md")
        self._write_baseline(_baseline(_ceiling(value=4000), _non_ceiling()))
        self._git("add", checker.BASELINE_RELATIVE_PATH)
        self._git("commit", "-m", "track AGENTS.md and its suppression")

        exit_code, messages = checker.check_repo(self.root, base_ref="main")

        self.assertEqual(0, exit_code)
        self.assertIn("none increased", messages[0])

    def test_accept_non_ceiling_suppressions_for_new_files(self) -> None:
        """Accept a non-ceiling suppression for a file not present at base."""
        self._write_baseline(
            _baseline(_ceiling(value=4000), _non_ceiling(file_path="NEW_MODULE.md"))
        )

        exit_code, messages = checker.check_repo(self.root, base_ref="main")

        self.assertEqual(0, exit_code)
        self.assertIn("none increased", messages[0])

    def test_dropped_ceiling_for_existing_file_fails(self) -> None:
        """Fail when a tracked file's ceiling is removed but the file remains."""
        (self.root / "AGENTS.md").write_text("dummy", encoding="utf-8")
        self._write_baseline(_baseline())

        exit_code, messages = checker.check_repo(self.root, base_ref="main")

        self.assertEqual(1, exit_code)
        self.assertIn("was removed while the file still exists", messages[0])
        self.assertIn("(context-budget)", messages[0])

    def test_dropped_ceiling_for_deleted_file_passes(self) -> None:
        """Pass when a tracked file and its ceiling are both removed."""
        self._write_baseline(_baseline())

        exit_code, messages = checker.check_repo(self.root, base_ref="main")

        self.assertEqual(0, exit_code)
        self.assertIn("none increased", messages[0])

    def test_warn_limit_exceeding_ceiling_fails(self) -> None:
        """Reject .skillsaw.yaml when its agents-md warn limit exceeds the ceiling."""
        (self.root / checker.SKILLSAW_CONFIG_RELATIVE_PATH).write_text(
            "rules:\n"
            "  context-budget:\n"
            "    limits:\n"
            "      agents-md:\n"
            "        warn: 4100\n",
            encoding="utf-8",
        )

        exit_code, messages = checker.check_repo(self.root, base_ref="main")

        self.assertEqual(1, exit_code)
        self.assertIn(
            "context-budget warn limit for AGENTS.md (4100) exceeds "
            "baseline ceiling (4000)",
            messages[0],
        )

    def test_warn_limit_at_or_below_ceiling_passes(self) -> None:
        """Accept .skillsaw.yaml when its agents-md warn limit is synchronized."""
        (self.root / checker.SKILLSAW_CONFIG_RELATIVE_PATH).write_text(
            "rules:\n"
            "  context-budget:\n"
            "    limits:\n"
            "      agents-md:\n"
            "        warn: 3950\n",
            encoding="utf-8",
        )

        exit_code, messages = checker.check_repo(self.root, base_ref="main")

        self.assertEqual(0, exit_code)
        self.assertIn("none increased", messages[0])

    def test_malformed_config_fails_closed_without_tracked_agents_ceiling(
        self,
    ) -> None:
        """Fail closed on malformed config even without an AGENTS.md ceiling."""
        (self.root / checker.SKILLSAW_CONFIG_RELATIVE_PATH).write_text(
            "rules: [\n",
            encoding="utf-8",
        )
        self._write_baseline(_baseline())

        exit_code, messages = checker.check_repo(self.root, base_ref="main")

        self.assertEqual(1, exit_code)
        self.assertIn("invalid YAML in .skillsaw.yaml", messages[0])

    def test_missing_config_with_tracked_agents_ceiling_fails_closed(self) -> None:
        """Fail closed when .skillsaw.yaml is deleted but AGENTS.md is tracked."""
        (self.root / checker.SKILLSAW_CONFIG_RELATIVE_PATH).unlink()

        exit_code, messages = checker.check_repo(self.root, base_ref="main")

        self.assertEqual(1, exit_code)
        self.assertIn(".skillsaw.yaml is missing", messages[0])

    def test_missing_config_without_tracked_agents_ceiling_passes(self) -> None:
        """Allow an absent .skillsaw.yaml when no AGENTS.md ceiling is tracked."""
        (self.root / checker.SKILLSAW_CONFIG_RELATIVE_PATH).unlink()
        self._write_baseline(_baseline())

        exit_code, messages = checker.check_repo(self.root, base_ref="main")

        self.assertEqual(0, exit_code)
        self.assertIn("none increased", messages[0])

    def test_merge_base_missing_uses_named_ref_in_source_label(self) -> None:
        """Use the named ref as the source label when merge-base returns None."""
        with patch.object(checker, "git_merge_base", return_value=None):
            exit_code, messages = checker.check_repo(self.root, base_ref="main")

        self.assertEqual(0, exit_code)
        self.assertIn(
            f"Validated 1 ceiling(s) against main:{checker.BASELINE_RELATIVE_PATH}",
            messages[0],
        )

    def test_missing_working_tree_baseline_with_deleted_file_passes(self) -> None:
        """Allow baseline deletion when every referenced ceiling file was deleted."""
        (self.root / checker.BASELINE_RELATIVE_PATH).unlink()

        exit_code, messages = checker.check_repo(self.root, base_ref="main")

        self.assertEqual(0, exit_code)
        self.assertIn("No .skillsaw-baseline.json", messages[0])
        self.assertIn("deleted files", messages[0])

    def test_missing_working_tree_baseline_with_existing_file_fails(self) -> None:
        """Reject baseline deletion while a referenced ceiling file remains."""
        (self.root / "AGENTS.md").write_text("dummy", encoding="utf-8")
        (self.root / checker.BASELINE_RELATIVE_PATH).unlink()

        exit_code, messages = checker.check_repo(self.root, base_ref="main")

        self.assertEqual(1, exit_code)
        self.assertIn("was removed while the file still exists", messages[0])
        self.assertIn("(context-budget)", messages[0])

    def test_missing_explicit_base_ref_fails(self) -> None:
        """Fail closed when --base-ref does not exist."""
        exit_code, messages = checker.check_repo(self.root, base_ref="does-not-exist")

        self.assertEqual(1, exit_code)
        self.assertIn("not found", messages[0])

    def test_unsafe_explicit_base_ref_fails(self) -> None:
        """Fail closed when --base-ref is not a safe git ref."""
        exit_code, messages = checker.check_repo(self.root, base_ref="main:.git/config")

        self.assertEqual(1, exit_code)
        self.assertIn("invalid --base-ref", messages[0])

    def test_invalid_working_tree_json_fails(self) -> None:
        """Fail when the working-tree baseline is not valid JSON."""
        (self.root / checker.BASELINE_RELATIVE_PATH).write_text("{", encoding="utf-8")

        exit_code, messages = checker.check_repo(self.root, base_ref="main")

        self.assertEqual(1, exit_code)
        self.assertIn("invalid JSON", messages[0])

    def test_missing_base_file_treats_ceilings_as_new(self) -> None:
        """Treat a missing base baseline as empty, allowing new ceilings."""
        self._git("rm", "-f", checker.BASELINE_RELATIVE_PATH)
        self._git("commit", "-m", "remove baseline")
        self._write_baseline(_baseline(_ceiling(value=4100)))

        exit_code, messages = checker.check_repo(self.root, base_ref="main")

        self.assertEqual(0, exit_code)
        self.assertIn("none increased", messages[0])

    def test_auto_detect_skips_when_no_candidate_ref_exists(self) -> None:
        """Skip auto-detection when none of the default refs exist."""
        other = self.root / "not-a-default-branch"
        other.mkdir()
        _init_git_repo(other, "feature")
        _commit_file(other, "seed.txt", "seed")
        (other / checker.BASELINE_RELATIVE_PATH).write_text(
            json.dumps(_baseline(_ceiling(value=4100))), encoding="utf-8"
        )

        with patch.dict(os.environ, _clean_env(), clear=True):
            exit_code, messages = checker.check_repo(other)

        self.assertEqual(0, exit_code)
        self.assertIn("baseline ratchet skipped", messages[0])

    def test_auto_detect_rejects_increase_when_head_matches_main(self) -> None:
        """Reject working-tree ceiling increase when HEAD points to main."""
        self._write_baseline(_baseline(_ceiling(value=4100)))

        with patch.dict(os.environ, _clean_env(), clear=True):
            exit_code, messages = checker.check_repo(self.root)

        self.assertEqual(1, exit_code)
        self.assertTrue(messages)
        self.assertIn("increased from 4000 to 4100", messages[0])
        self.assertIn("AGENTS.md", messages[0])

    def test_offline_local_skips_when_no_base_source(self) -> None:
        """Skip with warning on offline local runs where no base source exists."""
        other = self.root / "local_offline"
        other.mkdir()
        _init_git_repo(other, "feature")
        _commit_file(other, "seed.txt", "seed")
        (other / checker.BASELINE_RELATIVE_PATH).write_text(
            json.dumps(_baseline(_ceiling(value=4100))) + "\n",
            encoding="utf-8",
        )

        with patch.dict(os.environ, _clean_env(), clear=True):
            exit_code, messages = checker.check_repo(other)

        self.assertEqual(0, exit_code)
        self.assertIn("baseline ratchet skipped", messages[0])

    def test_cli_increase_writes_stderr_and_exits_one(self) -> None:
        """Print ratchet errors on stderr and return exit status 1."""
        self._write_baseline(_baseline(_ceiling(value=4100)))
        stderr = io.StringIO()

        with (
            patch.object(checker, "REPO_ROOT", self.root),
            contextlib.redirect_stderr(stderr),
        ):
            result = checker.main(["--base-ref", "main"])

        self.assertEqual(1, result)
        self.assertIn("increased from 4000 to 4100", stderr.getvalue())

    def test_cli_sanitizes_workflow_commands_in_diagnostics(self) -> None:
        """Verify that main() strips control bytes and :: before printing to stream."""
        malicious_path = "AGENTS.md\n::warning::injected\n"
        self._write_baseline(
            _baseline(_ceiling(file_path=malicious_path, value="invalid"))
        )  # type: ignore[arg-type]
        stderr = io.StringIO()

        with (
            patch.object(checker, "REPO_ROOT", self.root),
            contextlib.redirect_stderr(stderr),
        ):
            result = checker.main(["--base-ref", "main"])

        self.assertEqual(1, result)
        out = stderr.getvalue()
        self.assertEqual(1, out.count("\n"))
        self.assertNotIn("::", out)
        self.assertIn("AGENTS.mdwarninginjected", out)

    def test_merge_base_used_when_base_branch_lowered_ceiling(self) -> None:
        """Use merge-base so stale branches do not fail when base branch lowered a ceiling."""
        self._git("checkout", "-b", "feature")

        self._git("checkout", "main")
        self._write_baseline(_baseline(_ceiling(value=3800)))
        self._git("add", checker.BASELINE_RELATIVE_PATH)
        self._git("commit", "-m", "main lowers ceiling to 3800")

        self._git("checkout", "feature")

        exit_code, messages = checker.check_repo(self.root, base_ref="main")
        self.assertEqual(0, exit_code)
        self.assertTrue(messages)
        self.assertIn("none increased", messages[0])

        self._write_baseline(_baseline(_ceiling(value=4100)))
        exit_code, messages = checker.check_repo(self.root, base_ref="main")
        self.assertEqual(1, exit_code)
        self.assertIn("increased from 4000 to 4100", messages[0])

    def test_baseline_entry_added_on_main_after_pr_opened_passes(self) -> None:
        """Pass when main added a baseline ceiling after the pull request opened.

        ``main`` adds a ceiling for ``OTHER.md`` after ``feature``
        branches. The working tree on ``feature`` does not contain the
        entry. Comparing against the event base reduced to its merge
        base passes; comparing against ``main``'s tip would reject the
        dropped ``OTHER.md`` ceiling on a file that still exists.
        """
        (self.root / "OTHER.md").write_text("dummy", encoding="utf-8")
        self._git("add", "OTHER.md")
        self._git("commit", "-m", "track OTHER.md")
        self._git("checkout", "-b", "feature")
        # A pull request has its own commit, so the merge base of the
        # event base and HEAD is not HEAD itself.
        (self.root / "feature.txt").write_text("feature\n", encoding="utf-8")
        self._git("add", "feature.txt")
        self._git("commit", "-m", "feature change")

        self._git("checkout", "main")
        self._write_baseline(
            _baseline(
                _ceiling(value=4000),
                _ceiling(file_path="OTHER.md", value=100, rule_id="other-rule"),
            )
        )
        self._git("add", checker.BASELINE_RELATIVE_PATH)
        self._git("commit", "-m", "main adds ceiling for OTHER.md")
        main_tip = self._git("rev-parse", "HEAD").stdout.strip()
        self._git("checkout", "feature")

        env = _clean_env(
            CI="true",
            GITHUB_EVENT_NAME="pull_request",
            PULL_REQUEST_BASE_SHA=main_tip,
        )
        with patch.dict(os.environ, env, clear=True):
            exit_code, messages = checker.check_repo(self.root)

        self.assertEqual(0, exit_code)
        self.assertIn("none increased", messages[0])
        self.assertNotIn("was removed while the file still exists", messages[0])

    def test_cli_base_ref_help_documents_suppression_enforcement(self) -> None:
        """Verify that --base-ref help documents local non-ceiling suppression enforcement."""
        stdout = io.StringIO()
        with (
            contextlib.redirect_stdout(stdout),
            self.assertRaises(SystemExit) as cm,
        ):
            checker.main(["--help"])

        self.assertEqual(0, cm.exception.code)
        help_text = " ".join(stdout.getvalue().split())
        self.assertIn("--base-ref", help_text)
        self.assertIn("enforce non-ceiling suppression checks", help_text)
        self.assertIn("locally when running offline", help_text)


if __name__ == "__main__":
    unittest.main()
