#!/usr/bin/env python3
"""Unit tests for scripts/git_base.py."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

if __package__:
    from scripts import git_base
else:
    import git_base


class IsSafeGitRefTests(unittest.TestCase):
    def test_typical_refs_are_accepted(self) -> None:
        """Accept ordinary git ref names and commit SHAs."""
        for ref in (
            "main",
            "origin/main",
            "upstream/main",
            "refs/heads/main",
            "HEAD~1",
            "origin/main~2",
            "abc1234",
        ):
            with self.subTest(ref=ref):
                self.assertTrue(git_base.is_safe_git_ref(ref))

    def test_option_like_and_path_smuggling_refs_are_rejected(self) -> None:
        """Reject refs that git could parse as an option or a ref:path pair."""
        for ref in (
            "-h",
            "--upload-pack=touch /tmp/x",
            "-main",
            "main:.git/config",
            "",
        ):
            with self.subTest(ref=ref):
                self.assertFalse(git_base.is_safe_git_ref(ref))


class IsSafeRevisionExpressionTests(unittest.TestCase):
    def test_revision_expressions_are_accepted(self) -> None:
        """Accept ordinary refs, commit SHAs, and git revision expressions."""
        for ref in (
            "main",
            "origin/main",
            "upstream/main",
            "refs/heads/main",
            "HEAD^",
            "HEAD~1",
            "HEAD^{commit}",
            "main^2",
            "abc1234",
            "HEAD~2^",
        ):
            with self.subTest(ref=ref):
                self.assertTrue(git_base.is_safe_revision_expression(ref))

    def test_option_like_and_path_smuggling_are_rejected(self) -> None:
        """Reject revision expressions with leading '-' or smuggled ':'."""
        for ref in (
            "-h",
            "--help",
            "--upload-pack=touch /tmp/x",
            "-main",
            "main:.git/config",
            "HEAD:path/to/file",
            ":path",
            "",
        ):
            with self.subTest(ref=ref):
                self.assertFalse(git_base.is_safe_revision_expression(ref))


@unittest.skipUnless(shutil.which("git"), "git required")
class GitPrimitiveTests(unittest.TestCase):
    """Exercise the low-level primitives against a real throwaway repo."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self._git("init", "-q", "-b", "trunk")
        self._git("config", "user.email", "test@example.com")
        self._git("config", "user.name", "Test")
        self._git("config", "commit.gpgsign", "false")
        (self.root / "a.txt").write_text("a")
        self._git("add", "-A")
        self._git("commit", "-q", "-m", "one")
        self.head = self._git("rev-parse", "HEAD").stdout.strip()

    def _git(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", *args],
            cwd=str(self.root),
            capture_output=True,
            text=True,
            check=True,
        )

    def test_git_commit_sha_resolves_head(self) -> None:
        """Resolve HEAD to its commit SHA."""
        self.assertEqual(self.head, git_base.git_commit_sha(self.root, "HEAD"))

    def test_resolve_revision_commit_resolves_revision_expressions(self) -> None:
        """Resolve revision expressions like HEAD^ and HEAD^{commit} to commit SHAs."""
        self.assertEqual(self.head, git_base.resolve_revision_commit(self.root, "HEAD"))
        self.assertEqual(
            self.head, git_base.resolve_revision_commit(self.root, "HEAD^{commit}")
        )
        (self.root / "b.txt").write_text("b")
        self._git("add", "-A")
        self._git("commit", "-q", "-m", "two")
        new_head = self._git("rev-parse", "HEAD").stdout.strip()
        self.assertEqual(new_head, git_base.resolve_revision_commit(self.root, "HEAD"))
        self.assertEqual(
            self.head, git_base.resolve_revision_commit(self.root, "HEAD^")
        )
        self.assertEqual(
            self.head, git_base.resolve_revision_commit(self.root, "HEAD~1")
        )

    def test_resolve_revision_commit_rejects_unsafe_expressions(self) -> None:
        """Refuse to resolve option-like or path-smuggling expressions."""
        for unsafe in ("-h", "--help", "trunk:.git/config", ""):
            with self.subTest(ref=unsafe):
                self.assertIsNone(git_base.resolve_revision_commit(self.root, unsafe))

    def test_resolve_revision_commit_returns_none_for_missing_ref(self) -> None:
        """Return None when the revision expression cannot be resolved."""
        self.assertIsNone(
            git_base.resolve_revision_commit(self.root, "no-such-branch^")
        )

    def test_git_commit_sha_rejects_unsafe_ref(self) -> None:
        """Refuse to resolve an option-like ref instead of passing it to git."""
        self.assertIsNone(git_base.git_commit_sha(self.root, "-h"))

    def test_git_commit_sha_returns_none_for_missing_ref(self) -> None:
        """Return None for a ref that does not exist."""
        self.assertIsNone(git_base.git_commit_sha(self.root, "no-such-branch"))

    def test_git_ref_exists_matches_commit_sha(self) -> None:
        """Report existence consistently with git_commit_sha."""
        self.assertTrue(git_base.git_ref_exists(self.root, "HEAD"))
        self.assertFalse(git_base.git_ref_exists(self.root, "no-such-branch"))
        self.assertFalse(git_base.git_ref_exists(self.root, "-h"))

    def test_git_merge_base_common_ancestor(self) -> None:
        """Compute the merge base of two diverged branches."""
        self._git("branch", "main")
        self._git("checkout", "-q", "-b", "feature")
        (self.root / "b.txt").write_text("b")
        self._git("add", "-A")
        self._git("commit", "-q", "-m", "two")
        self.assertEqual(self.head, git_base.git_merge_base(self.root, "main"))

    def test_git_merge_base_returns_none_for_unsafe_ref(self) -> None:
        """Refuse to compute a merge base against an option-like ref."""
        self.assertIsNone(git_base.git_merge_base(self.root, "--upload-pack=x"))

    def test_git_merge_base_returns_none_when_unresolvable(self) -> None:
        """Return None when the candidate ref does not exist."""
        self.assertIsNone(git_base.git_merge_base(self.root, "no-such-branch"))


@unittest.skipUnless(shutil.which("git"), "git required")
class ResolveComparisonBaseTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self._git("init", "-q", "-b", "trunk")
        self._git("config", "user.email", "test@example.com")
        self._git("config", "user.name", "Test")
        self._git("config", "commit.gpgsign", "false")
        (self.root / "a.txt").write_text("a")
        self._git("add", "-A")
        self._git("commit", "-q", "-m", "one")
        self.head = self._git("rev-parse", "HEAD").stdout.strip()

    def _git(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", *args],
            cwd=str(self.root),
            capture_output=True,
            text=True,
            check=True,
        )

    def test_explicit_ref_is_returned_directly(self) -> None:
        """An explicit override is returned as given, not as a merge base."""
        self._git("branch", "feature-base")
        base, is_head = git_base.resolve_comparison_base(
            self.root, explicit_ref="feature-base", env={}
        )
        self.assertEqual("feature-base", base)
        self.assertTrue(is_head)

    def test_unresolvable_explicit_ref_fails_closed(self) -> None:
        """An explicit override that cannot be resolved fails closed."""
        base, is_head = git_base.resolve_comparison_base(
            self.root, explicit_ref="no-such-ref", env={}
        )
        self.assertIsNone(base)
        self.assertFalse(is_head)

    def test_unsafe_explicit_ref_fails_closed_without_running_git(self) -> None:
        """An option-like explicit override fails closed and is never executed."""
        with patch.object(git_base, "_run_git") as run_git:
            base, is_head = git_base.resolve_comparison_base(
                self.root, explicit_ref="-h", env={}
            )
        self.assertIsNone(base)
        self.assertFalse(is_head)
        run_git.assert_not_called()

    def test_pre_commit_from_ref_takes_priority_over_default_candidates(self) -> None:
        """PRE_COMMIT_FROM_REF wins over GITHUB_BASE_SHA/REF and defaults."""
        self._git("branch", "main")
        (self.root / "b.txt").write_text("b")
        self._git("add", "-A")
        self._git("commit", "-q", "-m", "two")
        env = {
            "PRE_COMMIT_FROM_REF": "main",
            "GITHUB_BASE_SHA": "0" * 40,
            "GITHUB_BASE_REF": "nonexistent",
        }
        base, is_head = git_base.resolve_comparison_base(self.root, env=env)
        self.assertEqual(self.head, base)
        self.assertFalse(is_head)

    def test_github_base_sha_is_honoured(self) -> None:
        """Use GITHUB_BASE_SHA when it resolves to a commit."""
        base, is_head = git_base.resolve_comparison_base(
            self.root, env={"GITHUB_BASE_SHA": self.head}
        )
        self.assertEqual(self.head, base)
        self.assertTrue(is_head)

    def test_github_base_ref_probes_origin_prefix_first(self) -> None:
        """Probe origin/<ref> before the bare ref name."""
        self._git("update-ref", "refs/remotes/origin/release", self.head)
        base, is_head = git_base.resolve_comparison_base(
            self.root, env={"GITHUB_BASE_REF": "release"}
        )
        self.assertEqual(self.head, base)
        self.assertTrue(is_head)

    def test_github_base_ref_injection_fails_closed(self) -> None:
        """An option-like GITHUB_BASE_REF is skipped, not passed to git."""
        with patch.object(git_base, "_run_git", wraps=git_base._run_git) as run_git:
            base, is_head = git_base.resolve_comparison_base(
                self.root, env={"GITHUB_BASE_REF": "--upload-pack=true"}
            )
        self.assertIsNone(base)
        self.assertFalse(is_head)
        for call in run_git.call_args_list:
            self.assertNotIn("--upload-pack=true", call.args)

    def test_event_base_selected_by_event_name(self) -> None:
        """Select the event base field that matches GITHUB_EVENT_NAME."""
        cases = {
            "pull_request": "PULL_REQUEST_BASE_SHA",
            "merge_group": "MERGE_GROUP_BASE_SHA",
            "push": "PUSH_BEFORE_SHA",
        }
        for event_name, env_var in cases.items():
            with self.subTest(event=event_name):
                env = {"GITHUB_EVENT_NAME": event_name, env_var: self.head}
                base, is_head = git_base.resolve_comparison_base(self.root, env=env)
                self.assertEqual(self.head, base)
                self.assertTrue(is_head)

    def test_event_base_ignored_for_unmapped_event(self) -> None:
        """An event name without a mapped base field falls through to defaults."""
        self._git("branch", "main")
        env = {
            "GITHUB_EVENT_NAME": "workflow_dispatch",
            "PUSH_BEFORE_SHA": self.head,
        }
        base, is_head = git_base.resolve_comparison_base(self.root, env=env)
        self.assertEqual(self.head, base)
        self.assertTrue(is_head)

    def test_default_candidates_tried_in_order(self) -> None:
        """Prefer upstream/main over origin/main and main."""
        self._git("branch", "main")
        (self.root / "b.txt").write_text("b")
        self._git("add", "-A")
        self._git("commit", "-q", "-m", "two")
        new_head = self._git("rev-parse", "HEAD").stdout.strip()
        self._git("update-ref", "refs/remotes/upstream/main", new_head)
        base, is_head = git_base.resolve_comparison_base(self.root, env={})
        self.assertEqual(new_head, base)
        self.assertTrue(is_head)

    def test_diverged_branch_uses_merge_base_not_tip(self) -> None:
        """Reduce an automatically discovered candidate to its merge base."""
        self._git("branch", "main")
        self._git("checkout", "-q", "-b", "feature")
        (self.root / "b.txt").write_text("b")
        self._git("add", "-A")
        self._git("commit", "-q", "-m", "two")
        base, is_head = git_base.resolve_comparison_base(self.root, env={})
        self.assertEqual(self.head, base)
        self.assertFalse(is_head)

    def test_deterministic_fail_closed_when_nothing_resolves(self) -> None:
        """Return (None, False) when no candidate resolves, never HEAD."""
        base, is_head = git_base.resolve_comparison_base(self.root, env={})
        self.assertIsNone(base)
        self.assertFalse(is_head)

    def test_fail_closed_does_not_run_git_with_unsafe_candidates(self) -> None:
        """Every unsafe candidate in a mixed set is skipped before touching git."""
        env = {
            "GITHUB_BASE_SHA": "-h",
            "GITHUB_BASE_REF": "--upload-pack=true",
        }
        with patch.object(
            git_base, "git_commit_sha", wraps=git_base.git_commit_sha
        ) as commit_sha:
            base, is_head = git_base.resolve_comparison_base(self.root, env=env)
        self.assertIsNone(base)
        self.assertFalse(is_head)
        for call in commit_sha.call_args_list:
            for arg in call.args:
                if isinstance(arg, str):
                    self.assertFalse(
                        arg.startswith(("-", "--")),
                        f"git_commit_sha called with candidate argument starting with '-' or '--': {arg!r}",
                    )

    def test_unsafe_env_base_skipped_when_later_candidate_resolves(self) -> None:
        """An unsafe env candidate is skipped, allowing a subsequent candidate to resolve."""
        self._git("branch", "main")
        env = {
            "PRE_COMMIT_FROM_REF": "--upload-pack=true",
            "GITHUB_BASE_SHA": "-h",
        }
        base, is_head = git_base.resolve_comparison_base(self.root, env=env)
        self.assertEqual(self.head, base)
        self.assertTrue(is_head)

    def test_merge_base_failure_for_unrelated_histories(self) -> None:
        """Fail closed when candidate ref exists but shares no common ancestor."""
        self._git("checkout", "-q", "--orphan", "unrelated")
        (self.root / "orphan.txt").write_text("orphan")
        self._git("add", "-A")
        self._git("commit", "-q", "-m", "orphan-root")
        self.assertIsNone(git_base.git_merge_base(self.root, "trunk"))
        base, is_head = git_base.resolve_comparison_base(
            self.root, default_candidates=("trunk",)
        )
        self.assertIsNone(base)
        self.assertFalse(is_head)

    def test_unsafe_explicit_ref_with_safe_env_fallback_fails_closed(self) -> None:
        """An unsafe explicit ref fails closed without trying env fallbacks."""
        env = {"GITHUB_BASE_SHA": self.head}
        base, is_head = git_base.resolve_comparison_base(
            self.root, env=env, explicit_ref="-h"
        )
        self.assertIsNone(base)
        self.assertFalse(is_head)

    def test_push_before_all_zero_sha_is_skipped(self) -> None:
        """An all-zero PUSH_BEFORE_SHA for a new branch push is skipped."""
        all_zeros = "0" * 40
        env = {
            "GITHUB_EVENT_NAME": "push",
            "PUSH_BEFORE_SHA": all_zeros,
        }
        base, is_head = git_base.resolve_comparison_base(self.root, env=env)
        self.assertIsNone(base)
        self.assertFalse(is_head)
        self._git("branch", "main")
        base, is_head = git_base.resolve_comparison_base(self.root, env=env)
        self.assertEqual(self.head, base)
        self.assertTrue(is_head)


@unittest.skipUnless(shutil.which("git"), "git required")
class CiMissingBaseMessageTests(unittest.TestCase):
    """Exercise ``ci_base_input_state`` and ``build_ci_missing_base_message``."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self._git("init", "-q", "-b", "trunk")
        self._git("config", "user.email", "test@example.com")
        self._git("config", "user.name", "Test")
        self._git("config", "commit.gpgsign", "false")
        (self.root / "a.txt").write_text("a")
        self._git("add", "-A")
        self._git("commit", "-q", "-m", "one")
        self.head = self._git("rev-parse", "HEAD").stdout.strip()

    def _git(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", *args],
            cwd=str(self.root),
            capture_output=True,
            text=True,
            check=True,
        )

    def test_ci_base_input_state_not_set(self) -> None:
        """Report an unset input as not set."""
        self.assertEqual(
            "GITHUB_BASE_SHA is not set.",
            git_base.ci_base_input_state(self.root, {}, "GITHUB_BASE_SHA"),
        )

    def test_ci_base_input_state_unresolvable(self) -> None:
        """Report an input that names no commit in the checkout."""
        self.assertEqual(
            "PULL_REQUEST_BASE_SHA is set but resolves to no commit in this checkout.",
            git_base.ci_base_input_state(
                self.root,
                {"PULL_REQUEST_BASE_SHA": "0" * 40},
                "PULL_REQUEST_BASE_SHA",
            ),
        )

    def test_ci_base_input_state_produced_no_base(self) -> None:
        """Report an existing commit that produced no comparison base."""
        self.assertEqual(
            "GITHUB_BASE_SHA is set but produced no comparison base.",
            git_base.ci_base_input_state(
                self.root,
                {"GITHUB_BASE_SHA": self.head},
                "GITHUB_BASE_SHA",
            ),
        )

    def test_message_names_event_and_selected_inputs(self) -> None:
        """Name the event, GITHUB_BASE_SHA, and the event's base variable."""
        message = git_base.build_ci_missing_base_message(
            self.root, {"GITHUB_EVENT_NAME": "pull_request"}
        )
        self.assertIn("GITHUB_EVENT_NAME: pull_request.", message)
        self.assertIn("GITHUB_BASE_SHA is not set.", message)
        self.assertIn("PULL_REQUEST_BASE_SHA is not set.", message)
        self.assertIn(
            "GITHUB_BASE_REF and default-branch refs are ignored in CI.", message
        )
        self.assertIn("Refusing to compare the working tree with HEAD.", message)

    def test_message_names_unresolvable_event_base(self) -> None:
        """Name the event and the unresolvable selected input."""
        env = {"GITHUB_EVENT_NAME": "merge_group", "MERGE_GROUP_BASE_SHA": "0" * 40}
        message = git_base.build_ci_missing_base_message(self.root, env)
        self.assertIn("GITHUB_EVENT_NAME: merge_group.", message)
        self.assertIn(
            "MERGE_GROUP_BASE_SHA is set but resolves to no commit in this checkout.",
            message,
        )

    def test_message_reports_ignored_variable_for_another_event(self) -> None:
        """Report a base variable for another event as ignored, never unresolved."""
        env = {
            "GITHUB_EVENT_NAME": "push",
            "PULL_REQUEST_BASE_SHA": self.head,
            "GITHUB_BASE_SHA": self.head,
        }
        message = git_base.build_ci_missing_base_message(self.root, env)
        self.assertIn("PUSH_BEFORE_SHA is not set.", message)
        self.assertIn(
            "PULL_REQUEST_BASE_SHA is set but ignored for a push event.", message
        )
        self.assertNotIn("MERGE_GROUP_BASE_SHA", message)

    def test_message_reports_unmapped_event(self) -> None:
        """Name the event and GITHUB_BASE_SHA for an unmapped event."""
        env = {"GITHUB_EVENT_NAME": "workflow_dispatch"}
        message = git_base.build_ci_missing_base_message(self.root, env)
        self.assertIn("GITHUB_EVENT_NAME: workflow_dispatch.", message)
        self.assertIn("GITHUB_BASE_SHA is not set.", message)

    def test_message_reports_missing_event_name(self) -> None:
        """Name GITHUB_EVENT_NAME and GITHUB_BASE_SHA when neither is set."""
        message = git_base.build_ci_missing_base_message(self.root, {})
        self.assertIn("GITHUB_EVENT_NAME is not set.", message)
        self.assertIn("GITHUB_BASE_SHA is not set.", message)

    def test_message_prepends_prefix(self) -> None:
        """Prepend *prefix* to the message."""
        message = git_base.build_ci_missing_base_message(self.root, {}, "PRE ")
        self.assertTrue(
            message.startswith("PRE no comparison base resolved in CI."),
            message,
        )

    def test_message_suggests_no_fetch(self) -> None:
        """Suggest no fetch or other remedy in the diagnostic."""
        message = git_base.build_ci_missing_base_message(self.root, {})
        self.assertNotIn("fetch", message.casefold())


@unittest.skipUnless(shutil.which("git"), "git required")
class RejectSelfComparisonTests(unittest.TestCase):
    """Exercise the shared self-comparison guard."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self._git("init", "-q", "-b", "trunk")
        self._git("config", "user.email", "test@example.com")
        self._git("config", "user.name", "Test")
        self._git("config", "commit.gpgsign", "false")
        (self.root / "a.txt").write_text("a")
        self._git("add", "-A")
        self._git("commit", "-q", "-m", "one")
        self.head = self._git("rev-parse", "HEAD").stdout.strip()

    def _git(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", *args],
            cwd=str(self.root),
            capture_output=True,
            text=True,
            check=True,
        )

    def test_reject_self_comparison_in_ci(self) -> None:
        """Raise when the comparison base resolves to HEAD in CI."""
        head_sha = git_base.git_commit_sha(self.root, "HEAD")
        with self.assertRaises(git_base.SelfComparisonError) as ctx:
            git_base.reject_self_comparison(
                self.root,
                base=head_sha,
                is_head=True,
                is_ci=True,
                label="comparison base",
            )
        self.assertIn(
            "refusing to compare the working tree with itself", str(ctx.exception)
        )
        self.assertIn("comparison base equals HEAD", str(ctx.exception))

    def test_reject_self_comparison_outside_ci_does_not_raise(self) -> None:
        """Allow a self-comparison outside CI even when is_head is True."""
        git_base.reject_self_comparison(
            self.root,
            base=self.head,
            is_head=True,
            is_ci=False,
            label="comparison base",
        )

    def test_reject_self_comparison_defaults_is_ci_to_no_rejection(self) -> None:
        """Treat an unspecified is_ci the same as False."""
        git_base.reject_self_comparison(
            self.root, base=self.head, is_head=True, label="comparison base"
        )

    def test_reject_self_comparison_computes_is_head_when_not_supplied(self) -> None:
        """Compute the equality from *base* when is_head is not supplied."""
        with self.assertRaises(git_base.SelfComparisonError):
            git_base.reject_self_comparison(
                self.root, base=self.head, is_ci=True, label="comparison base"
            )

    def test_reject_self_comparison_allows_a_different_base(self) -> None:
        """Do not raise when the computed base differs from HEAD."""
        (self.root / "b.txt").write_text("b")
        self._git("add", "-A")
        self._git("commit", "-q", "-m", "two")
        git_base.reject_self_comparison(
            self.root, base=self.head, is_ci=True, label="comparison base"
        )

    def test_is_self_comparison(self) -> None:
        """Return True when base resolves to HEAD, False otherwise."""
        self.assertTrue(git_base.is_self_comparison(self.root, "HEAD"))
        self.assertTrue(git_base.is_self_comparison(self.root, self.head))
        self.assertTrue(git_base.is_self_comparison(self.root, "trunk"))

        (self.root / "b.txt").write_text("b")
        self._git("add", "-A")
        self._git("commit", "-q", "-m", "two")

        self.assertFalse(git_base.is_self_comparison(self.root, self.head))
        self.assertTrue(git_base.is_self_comparison(self.root, "HEAD"))
        self.assertFalse(git_base.is_self_comparison(self.root, "nonexistent-ref"))

    def test_self_comparison_message_uses_the_label_verbatim(self) -> None:
        """Build the standard diagnostic naming *label*."""
        message = git_base.self_comparison_message("PULL_REQUEST_BASE_SHA")
        self.assertEqual(
            "PULL_REQUEST_BASE_SHA equals HEAD; refusing to compare the "
            "working tree with itself in CI",
            message,
        )


if __name__ == "__main__":
    unittest.main()
