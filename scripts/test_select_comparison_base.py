"""Tests for scripts/select_comparison_base.py."""

from __future__ import annotations

import contextlib
import io
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

if __package__:
    from scripts import select_comparison_base as selector
else:
    import select_comparison_base as selector


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout.strip()


def _make_repo(root: Path) -> tuple[Path, str, str]:
    """Create a repo on ``main`` with an ``origin/main`` remote-tracking ref.

    The ``origin`` remote is a local bare repo with no tags, so a
    ``git fetch --tags`` is a hermetic no-op. Returns the repo path, the
    previous tip, and ``HEAD``.
    """
    remote = root / "origin.git"
    _git(root, "init", "-q", "--bare", remote)
    repo = root / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "remote", "add", "origin", str(remote))
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test")
    _git(repo, "config", "commit.gpgsign", "false")
    (repo / "README.md").write_text("first\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "first")
    previous = _git(repo, "rev-parse", "HEAD")
    _git(repo, "update-ref", "refs/remotes/origin/main", previous)
    _git(repo, "update-ref", "refs/remotes/origin/trunk", previous)
    (repo / "README.md").write_text("second\n")
    _git(repo, "commit", "-q", "-am", "second")
    return repo, previous, _git(repo, "rev-parse", "HEAD")


class SelectTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.repo, self.previous, self.head = _make_repo(Path(self._tmp.name))

    def test_pull_request_uses_base_sha(self) -> None:
        selection = selector.select(
            {
                "GITHUB_EVENT_NAME": "pull_request",
                "PULL_REQUEST_BASE_SHA": self.previous,
                "DEFAULT_BRANCH": "main",
            },
            self.repo,
        )
        self.assertEqual(selector.Selection(merge_base=self.previous), selection)

    def test_pull_request_merge_commit_selects_first_parent(self) -> None:
        repo = self.repo
        fork = self.previous
        # The pull request branch changes only specification text.
        _git(repo, "checkout", "-q", "-b", "feature-spec", fork)
        (repo / "spec-req.yaml").write_text("spec\n")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", "specification change")
        # The base branch advances with an implementation change.
        _git(repo, "checkout", "-q", "main")
        (repo / "src-main.go").write_text("package main\n")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", "implementation change on main")
        base_tip = _git(repo, "rev-parse", "HEAD")
        # A synthetic pull request merge commit: first parent is the
        # base branch tip, second parent is the pull request head.
        _git(repo, "merge", "-q", "--no-edit", "feature-spec")
        selection = selector.select(
            {
                "GITHUB_EVENT_NAME": "pull_request",
                "PULL_REQUEST_BASE_SHA": fork,
                "DEFAULT_BRANCH": "main",
            },
            repo,
        )
        self.assertEqual(selector.Selection(merge_base=base_tip), selection)

    def test_pull_request_merge_commit_selects_first_parent_when_base_is_equal(
        self,
    ) -> None:
        repo = self.repo
        fork = self.previous
        _git(repo, "checkout", "-q", "-b", "feature-spec", fork)
        (repo / "spec-req.yaml").write_text("spec\n")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", "specification change")
        _git(repo, "checkout", "-q", "main")
        _git(
            repo, "commit", "-q", "--allow-empty", "-m", "implementation change on main"
        )
        _git(repo, "merge", "-q", "--no-edit", "feature-spec")
        first_parent = _git(repo, "rev-parse", "HEAD^1")
        selection = selector.select(
            {
                "GITHUB_EVENT_NAME": "pull_request",
                "PULL_REQUEST_BASE_SHA": first_parent,
                "DEFAULT_BRANCH": "main",
            },
            repo,
        )
        self.assertEqual(selector.Selection(merge_base=first_parent), selection)

    def test_merge_group_uses_base_sha(self) -> None:
        selection = selector.select(
            {
                "GITHUB_EVENT_NAME": "merge_group",
                "MERGE_GROUP_BASE_SHA": self.previous,
                "DEFAULT_BRANCH": "main",
            },
            self.repo,
        )
        self.assertEqual(selector.Selection(merge_base=self.previous), selection)

    def test_pull_request_base_wins_over_merge_group(self) -> None:
        selection = selector.select(
            {
                "GITHUB_EVENT_NAME": "pull_request",
                "PULL_REQUEST_BASE_SHA": self.previous,
                "MERGE_GROUP_BASE_SHA": self.head,
                "DEFAULT_BRANCH": "main",
            },
            self.repo,
        )
        self.assertEqual(selector.Selection(merge_base=self.previous), selection)

    def test_pull_request_without_base_sha_fails(self) -> None:
        with self.assertRaises(selector.SelectionError) as raised:
            selector.select(
                {"GITHUB_EVENT_NAME": "pull_request", "DEFAULT_BRANCH": "main"},
                self.repo,
            )
        self.assertIn("PULL_REQUEST_BASE_SHA", str(raised.exception))

    def test_merge_group_without_base_sha_fails(self) -> None:
        with self.assertRaises(selector.SelectionError) as raised:
            selector.select(
                {"GITHUB_EVENT_NAME": "merge_group", "DEFAULT_BRANCH": "main"},
                self.repo,
            )
        self.assertIn("MERGE_GROUP_BASE_SHA", str(raised.exception))

    def test_default_branch_push_uses_exact_previous_tip(self) -> None:
        selection = selector.select(
            {
                "GITHUB_EVENT_NAME": "push",
                "GITHUB_REF": "refs/heads/main",
                "PUSH_BEFORE_SHA": self.previous,
                "DEFAULT_BRANCH": "main",
            },
            self.repo,
        )
        self.assertEqual(selector.Selection(exact_base=self.previous), selection)

    def test_initial_default_branch_push_fails_closed(self) -> None:
        with self.assertRaises(selector.SelectionError) as raised:
            selector.select(
                {
                    "GITHUB_EVENT_NAME": "push",
                    "GITHUB_REF": "refs/heads/main",
                    "PUSH_BEFORE_SHA": selector.ZERO_SHA,
                    "DEFAULT_BRANCH": "main",
                },
                self.repo,
            )
        self.assertIn("PUSH_BEFORE_SHA", str(raised.exception))

    def test_default_branch_push_missing_before_sha_fails(self) -> None:
        with self.assertRaises(selector.SelectionError) as raised:
            selector.select(
                {
                    "GITHUB_EVENT_NAME": "push",
                    "GITHUB_REF": "refs/heads/release",
                    "DEFAULT_BRANCH": "release",
                },
                self.repo,
            )
        self.assertIn("PUSH_BEFORE_SHA", str(raised.exception))

    def test_unavailable_previous_tip_fails(self) -> None:
        missing = "a" * 40
        with self.assertRaises(selector.SelectionError) as raised:
            selector.select(
                {
                    "GITHUB_EVENT_NAME": "push",
                    "GITHUB_REF": "refs/heads/main",
                    "PUSH_BEFORE_SHA": missing,
                    "DEFAULT_BRANCH": "main",
                },
                self.repo,
            )
        self.assertIn(missing, str(raised.exception))

    def test_non_default_branch_push_uses_event_base(self) -> None:
        selection = selector.select(
            {
                "GITHUB_EVENT_NAME": "push",
                "GITHUB_REF": "refs/heads/issue-405",
                "PUSH_BEFORE_SHA": self.previous,
                "DEFAULT_BRANCH": "main",
            },
            self.repo,
        )
        self.assertEqual(selector.Selection(merge_base=self.previous), selection)

    def _tag_env(self, ref: str) -> dict[str, str]:
        return {
            "GITHUB_EVENT_NAME": "push",
            "GITHUB_REF": ref,
            "DEFAULT_BRANCH": "main",
        }

    def _add_commit(self, name: str) -> str:
        (self.repo / "README.md").write_text(f"{name}\n")
        _git(self.repo, "commit", "-q", "-am", name)
        return _git(self.repo, "rev-parse", "HEAD")

    def test_tag_push_uses_previous_release_tag_as_base(self) -> None:
        _git(self.repo, "tag", "v1.0.0", self.previous)
        _git(self.repo, "tag", "v1.1.0", self.head)
        selection = selector.select(self._tag_env("refs/tags/v1.1.0"), self.repo)
        self.assertEqual(
            selector.Selection(exact_base=self.previous, merge_base=self.previous),
            selection,
        )

    def test_tag_push_version_sort_picks_highest_ancestor(self) -> None:
        second = self.head
        third = self._add_commit("third")
        fourth = self._add_commit("fourth")
        _git(self.repo, "tag", "v1.0.0", self.previous)
        _git(self.repo, "tag", "v1.1.0", second)
        _git(self.repo, "tag", "v1.9.0", second)
        _git(self.repo, "tag", "v1.10.0", third)
        _git(self.repo, "checkout", "-q", "-b", "diverged", self.previous)
        (self.repo / "diverged.txt").write_text("diverged\n")
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-q", "-m", "diverged")
        diverged = _git(self.repo, "rev-parse", "HEAD")
        _git(self.repo, "tag", "v2.0.0", diverged)
        _git(self.repo, "checkout", "-q", "main")
        self.assertEqual(fourth, _git(self.repo, "rev-parse", "HEAD"))
        _git(self.repo, "tag", "v1.11.0", fourth)

        selection = selector.select(self._tag_env("refs/tags/v1.11.0"), self.repo)

        # A lexical sort would rank v1.9.0 above v1.10.0 and pick the
        # second commit; the version sort picks v1.10.0 (third).
        self.assertEqual(
            selector.Selection(exact_base=third, merge_base=third), selection
        )

    def test_tag_push_annotated_and_lightweight_tags_share_the_commit_base(
        self,
    ) -> None:
        third = self._add_commit("third")
        # Light-weight tag at the first commit, annotated tag at the
        # second (self.head): the annotated tag must win on version
        # order and resolve to its commit.
        _git(self.repo, "tag", "v1.0.0", self.previous)
        _git(self.repo, "tag", "-a", "v1.1.0", "-m", "v1.1.0", self.head)
        _git(self.repo, "tag", "v1.2.0", third)

        selection = selector.select(self._tag_env("refs/tags/v1.2.0"), self.repo)

        self.assertEqual(
            selector.Selection(exact_base=self.head, merge_base=self.head),
            selection,
        )
        self.assertEqual(self.head, selector._tag_commit(self.repo, "v1.1.0"))

    def test_tag_push_without_release_tags_bootstraps_previous_tip_on_main(
        self,
    ) -> None:
        _git(self.repo, "update-ref", "refs/remotes/origin/main", self.head)
        # No local release tags at all, so the selector fetches once
        # (a no-op against the local bare origin) and re-lists.
        fetches: list[tuple[str, ...]] = []
        real_git = selector._git

        def spy(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
            fetches.append(args)
            return real_git(repo, *args)

        with patch.object(selector, "_git", side_effect=spy):
            selection = selector.select(self._tag_env("refs/tags/v1.0.0"), self.repo)

        self.assertIn(("fetch", "--tags", "--force", "origin"), fetches)
        self.assertEqual(
            selector.Selection(exact_base=self.previous, merge_base=self.previous),
            selection,
        )

    def test_tag_push_with_only_the_pushed_tag_skips_the_fetch(self) -> None:
        _git(self.repo, "update-ref", "refs/remotes/origin/main", self.head)
        # The pushed tag is the only local release tag; the fetch must
        # be skipped because a local release tag list exists.
        _git(self.repo, "tag", "v1.0.0", self.head)
        fetches: list[tuple[str, ...]] = []
        real_git = selector._git

        def spy(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
            fetches.append(args)
            return real_git(repo, *args)

        with patch.object(selector, "_git", side_effect=spy):
            selection = selector.select(self._tag_env("refs/tags/v1.0.0"), self.repo)

        self.assertNotIn(("fetch", "--tags", "--force", "origin"), fetches)
        self.assertEqual(
            selector.Selection(exact_base=self.previous, merge_base=self.previous),
            selection,
        )

    def test_tag_push_on_a_commit_not_on_main_bootstraps_merge_base(self) -> None:
        _git(self.repo, "checkout", "-q", "-b", "side")
        (self.repo / "side.txt").write_text("side\n")
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-q", "-m", "side")
        side = _git(self.repo, "rev-parse", "HEAD")
        _git(self.repo, "tag", "v1.0.0", side)
        # origin/main still points at the first commit, so the merge
        # base with HEAD is the first commit, not HEAD^1 (second).

        selection = selector.select(self._tag_env("refs/tags/v1.0.0"), self.repo)

        self.assertEqual(
            selector.Selection(exact_base=self.previous, merge_base=self.previous),
            selection,
        )

    def test_tag_push_without_release_tags_and_without_default_branch_ref_fails(
        self,
    ) -> None:
        _git(self.repo, "update-ref", "-d", "refs/remotes/origin/main")
        _git(self.repo, "update-ref", "-d", "refs/remotes/origin/trunk")
        _git(self.repo, "tag", "v1.0.0", self.head)

        with self.assertRaises(selector.SelectionError) as raised:
            selector.select(self._tag_env("refs/tags/v1.0.0"), self.repo)

        self.assertIn("origin/main", str(raised.exception))

    def test_tag_push_bootstrap_at_a_root_commit_fails(self) -> None:
        root = Path(self._tmp.name)
        remote = root / "single-origin.git"
        _git(root, "init", "-q", "--bare", remote)
        repo = root / "single"
        repo.mkdir()
        _git(repo, "init", "-q", "-b", "main")
        _git(repo, "config", "user.email", "test@example.com")
        _git(repo, "config", "user.name", "Test")
        _git(repo, "config", "commit.gpgsign", "false")
        (repo / "README.md").write_text("only\n")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", "only")
        _git(repo, "remote", "add", "origin", str(remote))
        _git(
            repo,
            "update-ref",
            "refs/remotes/origin/main",
            _git(repo, "rev-parse", "HEAD"),
        )
        _git(repo, "tag", "v1.0.0", "HEAD")

        with self.assertRaises(selector.SelectionError) as raised:
            selector.select(self._tag_env("refs/tags/v1.0.0"), repo)

        self.assertIn("root commit", str(raised.exception))

    def test_tag_push_without_an_ancestor_release_tag_fails(self) -> None:
        _git(self.repo, "checkout", "-q", "-b", "diverged")
        (self.repo / "diverged.txt").write_text("diverged\n")
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-q", "-m", "diverged")
        diverged = _git(self.repo, "rev-parse", "HEAD")
        _git(self.repo, "tag", "v1.0.0", diverged)
        _git(self.repo, "checkout", "-q", "main")
        _git(self.repo, "tag", "v1.1.0", self.head)

        with self.assertRaises(selector.SelectionError) as raised:
            selector.select(self._tag_env("refs/tags/v1.1.0"), self.repo)

        self.assertIn("v1.0.0", str(raised.exception))

    def test_tag_push_with_an_unresolvable_release_tag_fails(self) -> None:
        tree = _git(self.repo, "rev-parse", "HEAD^{tree}")
        _git(self.repo, "update-ref", "refs/tags/v2.0.0", tree)
        _git(self.repo, "tag", "v1.0.0", self.previous)
        _git(self.repo, "tag", "v1.1.0", self.head)

        with self.assertRaises(selector.SelectionError) as raised:
            selector.select(self._tag_env("refs/tags/v1.1.0"), self.repo)

        self.assertIn("v2.0.0", str(raised.exception))

    def test_tag_push_retagging_the_same_commit_fails(self) -> None:
        _git(self.repo, "tag", "v1.0.0", self.head)
        _git(self.repo, "tag", "v1.1.0", self.head)

        with self.assertRaises(selector.SelectionError) as raised:
            selector.select(self._tag_env("refs/tags/v1.1.0"), self.repo)

        self.assertIn("equals HEAD", str(raised.exception))
        self.assertIn(
            "refusing to compare the working tree with itself", str(raised.exception)
        )

    def test_non_release_tag_uses_the_bootstrap_base(self) -> None:
        _git(self.repo, "update-ref", "refs/remotes/origin/main", self.head)
        _git(self.repo, "tag", "v1.0.0", self.head)
        _git(self.repo, "tag", "nightly", self.head)

        selection = selector.select(self._tag_env("refs/tags/nightly"), self.repo)

        # The release tag is an ancestor of HEAD but must be bypassed;
        # the bootstrap base (HEAD^1) is expected instead.
        self.assertEqual(
            selector.Selection(exact_base=self.previous, merge_base=self.previous),
            selection,
        )

    def test_prerelease_tag_is_treated_as_a_non_release_tag(self) -> None:
        _git(self.repo, "update-ref", "refs/remotes/origin/main", self.head)
        _git(self.repo, "tag", "v1.0.0", self.head)
        _git(self.repo, "tag", "v1.0.0-rc.1", self.head)

        selection = selector.select(self._tag_env("refs/tags/v1.0.0-rc.1"), self.repo)

        # The release tag is an ancestor of HEAD but must be bypassed;
        # the bootstrap base (HEAD^1) is expected instead.
        self.assertEqual(
            selector.Selection(exact_base=self.previous, merge_base=self.previous),
            selection,
        )

    def test_new_non_default_branch_push_with_zero_before_fails_closed(self) -> None:
        # The workflow skips the gate for a new branch push, and the
        # selector still fails closed for that input.
        with self.assertRaises(selector.SelectionError) as raised:
            selector.select(
                {
                    "GITHUB_EVENT_NAME": "push",
                    "GITHUB_REF": "refs/heads/issue-405",
                    "PUSH_BEFORE_SHA": selector.ZERO_SHA,
                    "DEFAULT_BRANCH": "main",
                },
                self.repo,
            )
        self.assertIn("PUSH_BEFORE_SHA", str(raised.exception))

    def test_workflow_dispatch_base_at_head_fails_closed(self) -> None:
        with self.assertRaises(selector.SelectionError) as raised:
            selector.select(
                {
                    "GITHUB_EVENT_NAME": "workflow_dispatch",
                    "WORKFLOW_DISPATCH_BASE_SHA": self.head,
                    "DEFAULT_BRANCH": "main",
                },
                self.repo,
            )
        self.assertIn("equals HEAD", str(raised.exception))
        self.assertIn(
            "refusing to compare the working tree with itself", str(raised.exception)
        )

    def test_force_reset_push_to_ancestor_fails_closed(self) -> None:
        # The branch was force-reset to its ancestor F1, so HEAD is F1
        # while push.before is the descendant F2.
        _git(self.repo, "checkout", "-q", self.previous)
        with self.assertRaises(selector.SelectionError) as raised:
            selector.select(
                {
                    "GITHUB_EVENT_NAME": "push",
                    "GITHUB_REF": "refs/heads/feature",
                    "PUSH_BEFORE_SHA": self.head,
                    "DEFAULT_BRANCH": "main",
                },
                self.repo,
            )
        self.assertIn("PUSH_BEFORE_SHA", str(raised.exception))

    def test_default_branch_push_to_head_fails_closed(self) -> None:
        with self.assertRaises(selector.SelectionError):
            selector.select(
                {
                    "GITHUB_EVENT_NAME": "push",
                    "GITHUB_REF": "refs/heads/main",
                    "PUSH_BEFORE_SHA": self.head,
                    "DEFAULT_BRANCH": "main",
                },
                self.repo,
            )

    def test_pull_request_base_equal_to_head_fails_closed(self) -> None:
        with self.assertRaises(selector.SelectionError) as raised:
            selector.select(
                {
                    "GITHUB_EVENT_NAME": "pull_request",
                    "PULL_REQUEST_BASE_SHA": self.head,
                    "DEFAULT_BRANCH": "main",
                },
                self.repo,
            )
        self.assertIn("PULL_REQUEST_BASE_SHA", str(raised.exception))

    def test_workflow_dispatch_with_base_sha_resolves(self) -> None:
        selection = selector.select(
            {
                "GITHUB_EVENT_NAME": "workflow_dispatch",
                "WORKFLOW_DISPATCH_BASE_SHA": self.previous,
                "DEFAULT_BRANCH": "main",
            },
            self.repo,
        )
        self.assertEqual(selector.Selection(merge_base=self.previous), selection)

    def test_workflow_dispatch_without_base_sha_fails(self) -> None:
        with self.assertRaises(selector.SelectionError) as raised:
            selector.select(
                {"GITHUB_EVENT_NAME": "workflow_dispatch", "DEFAULT_BRANCH": "main"},
                self.repo,
            )
        self.assertIn("WORKFLOW_DISPATCH_BASE_SHA", str(raised.exception))

    def test_unrecognized_event_fails_closed(self) -> None:
        with self.assertRaises(selector.SelectionError) as raised:
            selector.select(
                {"GITHUB_EVENT_NAME": "schedule", "DEFAULT_BRANCH": "main"},
                self.repo,
            )
        self.assertIn("GITHUB_EVENT_NAME", str(raised.exception))

    def test_missing_event_fails_closed(self) -> None:
        with self.assertRaises(selector.SelectionError) as raised:
            selector.select({"DEFAULT_BRANCH": "main"}, self.repo)
        self.assertIn("GITHUB_EVENT_NAME", str(raised.exception))

    def test_diverged_base_is_reduced_to_merge_base(self) -> None:
        _git(self.repo, "checkout", "-q", "-b", "side", self.previous)
        (self.repo / "side.txt").write_text("side\n")
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-q", "-m", "side")
        diverged = _git(self.repo, "rev-parse", "HEAD")
        _git(self.repo, "checkout", "-q", "main")
        merge_base = _git(self.repo, "merge-base", diverged, "HEAD")
        self.assertNotEqual(diverged, merge_base)
        selection = selector.select(
            {
                "GITHUB_EVENT_NAME": "pull_request",
                "PULL_REQUEST_BASE_SHA": diverged,
                "DEFAULT_BRANCH": "main",
            },
            self.repo,
        )
        self.assertEqual(selector.Selection(merge_base=merge_base), selection)

    def test_renamed_default_branch_treats_main_as_non_default(self) -> None:
        selection = selector.select(
            {
                "GITHUB_EVENT_NAME": "push",
                "GITHUB_REF": "refs/heads/main",
                "PUSH_BEFORE_SHA": self.previous,
                "DEFAULT_BRANCH": "trunk",
            },
            self.repo,
        )
        self.assertEqual(selector.Selection(merge_base=self.previous), selection)

    def test_renamed_default_branch_push_uses_exact_tip(self) -> None:
        selection = selector.select(
            {
                "GITHUB_EVENT_NAME": "push",
                "GITHUB_REF": "refs/heads/trunk",
                "PUSH_BEFORE_SHA": self.previous,
                "DEFAULT_BRANCH": "trunk",
            },
            self.repo,
        )
        self.assertEqual(selector.Selection(exact_base=self.previous), selection)

    def test_missing_default_branch_falls_back_to_main(self) -> None:
        selection = selector.select(
            {
                "GITHUB_EVENT_NAME": "push",
                "GITHUB_REF": "refs/heads/main",
                "PUSH_BEFORE_SHA": self.previous,
                "DEFAULT_BRANCH": "",
            },
            self.repo,
        )
        self.assertEqual(selector.Selection(exact_base=self.previous), selection)

    def test_base_not_present_fails(self) -> None:
        missing = "b" * 40
        with self.assertRaises(selector.SelectionError):
            selector.select(
                {"GITHUB_EVENT_NAME": "pull_request", "PULL_REQUEST_BASE_SHA": missing},
                self.repo,
            )

    def test_merge_commit_head_with_absent_base_sha_fails_closed(self) -> None:
        repo = self.repo
        fork = self.previous
        _git(repo, "checkout", "-q", "-b", "feature-spec", fork)
        (repo / "spec-req.yaml").write_text("spec\n")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", "specification change")
        _git(repo, "checkout", "-q", "main")
        _git(
            repo, "commit", "-q", "--allow-empty", "-m", "implementation change on main"
        )
        # A synthetic pull request merge commit: first parent is the
        # base branch tip, second parent is the pull request head.
        _git(repo, "merge", "-q", "--no-edit", "feature-spec")
        missing = "b" * 40
        with self.assertRaises(selector.SelectionError) as raised:
            selector.select(
                {
                    "GITHUB_EVENT_NAME": "pull_request",
                    "PULL_REQUEST_BASE_SHA": missing,
                    "DEFAULT_BRANCH": "main",
                },
                repo,
            )
        self.assertIn("PULL_REQUEST_BASE_SHA", str(raised.exception))
        self.assertIn("not present in this checkout", str(raised.exception))

    def test_merge_commit_head_with_base_not_ancestor_of_first_parent_fails_closed(
        self,
    ) -> None:
        repo = self.repo
        fork = self.previous
        _git(repo, "checkout", "-q", "-b", "feature-spec", fork)
        (repo / "spec-req.yaml").write_text("spec\n")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", "specification change")
        # The feature tip is not an ancestor of the base branch tip,
        # which is the first parent of the synthetic merge commit.
        feature_tip = _git(repo, "rev-parse", "HEAD")
        _git(repo, "checkout", "-q", "main")
        _git(
            repo, "commit", "-q", "--allow-empty", "-m", "implementation change on main"
        )
        _git(repo, "merge", "-q", "--no-edit", "feature-spec")
        with self.assertRaises(selector.SelectionError) as raised:
            selector.select(
                {
                    "GITHUB_EVENT_NAME": "pull_request",
                    "PULL_REQUEST_BASE_SHA": feature_tip,
                    "DEFAULT_BRANCH": "main",
                },
                repo,
            )
        self.assertIn("not an ancestor", str(raised.exception))

    def test_option_like_base_is_rejected(self) -> None:
        with self.assertRaises(selector.SelectionError):
            selector.select(
                {
                    "GITHUB_EVENT_NAME": "pull_request",
                    "PULL_REQUEST_BASE_SHA": "--help",
                },
                self.repo,
            )

    def test_malformed_base_is_rejected(self) -> None:
        with self.assertRaises(selector.SelectionError):
            selector.select(
                {"GITHUB_EVENT_NAME": "pull_request", "PULL_REQUEST_BASE_SHA": "main"},
                self.repo,
            )

    def test_malformed_previous_tip_is_rejected(self) -> None:
        with self.assertRaises(selector.SelectionError):
            selector.select(
                {
                    "GITHUB_EVENT_NAME": "push",
                    "GITHUB_REF": "refs/heads/main",
                    "PUSH_BEFORE_SHA": "not-a-sha",
                    "DEFAULT_BRANCH": "main",
                },
                self.repo,
            )

    def test_invalid_default_branch_is_rejected(self) -> None:
        for name in ("ma in", "--help", "main..x", "main:x"):
            with (
                self.subTest(name=name),
                self.assertRaises(selector.SelectionError) as raised,
            ):
                selector.select(
                    {
                        "GITHUB_EVENT_NAME": "push",
                        "GITHUB_REF": "refs/heads/feature",
                        "PUSH_BEFORE_SHA": self.previous,
                        "DEFAULT_BRANCH": name,
                    },
                    self.repo,
                )
            self.assertIn("DEFAULT_BRANCH", str(raised.exception))


class OutputTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.repo, self.previous, self.head = _make_repo(Path(self._tmp.name))
        self.output = Path(self._tmp.name) / "github_output"

    def _run(self, env: dict[str, str]) -> tuple[int, str, str]:
        stdout = io.StringIO()
        stderr = io.StringIO()
        clean_env = {
            key: os.environ[key] for key in ("PATH", "HOME") if key in os.environ
        }
        clean_env.update(env)
        with (
            contextlib.chdir(self.repo),
            patch.dict(os.environ, clean_env, clear=True),
            contextlib.redirect_stdout(stdout),
            contextlib.redirect_stderr(stderr),
        ):
            status = selector.main([])
        return status, stdout.getvalue(), stderr.getvalue()

    def test_appends_outputs_to_github_output(self) -> None:
        self.output.write_text("prior=value\n")
        status, stdout, stderr = self._run(
            {
                "GITHUB_EVENT_NAME": "pull_request",
                "PULL_REQUEST_BASE_SHA": self.previous,
                "GITHUB_OUTPUT": str(self.output),
            }
        )
        self.assertEqual(0, status, stderr)
        self.assertEqual("", stdout)
        self.assertEqual(
            f"prior=value\nmerge_base={self.previous}\nexact_base=\n",
            self.output.read_text(),
        )

    def test_writes_outputs_to_stdout_without_github_output(self) -> None:
        status, stdout, stderr = self._run(
            {
                "GITHUB_EVENT_NAME": "merge_group",
                "MERGE_GROUP_BASE_SHA": self.previous,
                "GITHUB_OUTPUT": "",
            }
        )
        self.assertEqual(0, status, stderr)
        self.assertEqual(
            f"merge_base={self.previous}\nexact_base=\n",
            stdout,
        )

    def test_failure_reports_an_error_annotation(self) -> None:
        status, stdout, stderr = self._run(
            {"GITHUB_EVENT_NAME": "pull_request", "PULL_REQUEST_BASE_SHA": "c" * 40}
        )
        self.assertEqual(1, status)
        self.assertEqual("", stdout)
        self.assertIn("::error::", stderr)
        self.assertIn("is not present in this checkout", stderr)

    def test_error_annotation_stays_single_line(self) -> None:
        status, _, stderr = self._run(
            {"GITHUB_EVENT_NAME": "push", "DEFAULT_BRANCH": "ma\nin"}
        )
        self.assertEqual(1, status)
        self.assertIn("::error::", stderr)
        self.assertEqual(1, stderr.count("\n"))

    def test_annotation_text_escaping(self) -> None:
        self.assertEqual(
            "a%25b%0Ac%0D",
            selector.escape_command_text("a%b\nc\r"),
        )


class WorkflowBindingTests(unittest.TestCase):
    """The workflow must bind the events to the script's documented inputs."""

    WORKFLOW = (
        Path(__file__).resolve().parent.parent / ".github/workflows/ci-workflow.yaml"
    )

    def setUp(self) -> None:
        self.workflow = yaml.safe_load(self.WORKFLOW.read_text(encoding="utf-8"))
        self.job = self.workflow["jobs"]["validator"]
        self.steps = self.job["steps"]

    def _step(self, name: str) -> dict:
        matches = [step for step in self.steps if step.get("name") == name]
        self.assertEqual(1, len(matches), f"expected one {name!r} step")
        return matches[0]

    def _job_step(self, job: dict, name: str) -> dict:
        matches = [step for step in job["steps"] if step.get("name") == name]
        self.assertEqual(1, len(matches), f"expected one {name!r} step")
        return matches[0]

    def test_step_runs_the_selector(self) -> None:
        step = self._step("Select the comparison base")
        self.assertEqual(
            "python3 scripts/select_comparison_base.py", step["run"].strip()
        )

    def test_step_supplies_the_script_inputs(self) -> None:
        step = self._step("Select the comparison base")
        self.assertEqual(
            {
                "DEFAULT_BRANCH": "${{ github.event.repository.default_branch }}",
                "PULL_REQUEST_BASE_SHA": "${{ github.event.pull_request.base.sha }}",
                "MERGE_GROUP_BASE_SHA": "${{ github.event.merge_group.base_sha }}",
                "PUSH_BEFORE_SHA": "${{ github.event.before }}",
                "WORKFLOW_DISPATCH_BASE_SHA": "${{ inputs.base_sha }}",
            },
            step["env"],
        )

    def test_check_step_receives_both_outputs(self) -> None:
        env = self._step("Run the V2 specification validator")["env"]
        self.assertEqual("${{ steps.base.outputs.merge_base }}", env["GITHUB_BASE_SHA"])
        self.assertEqual(
            "${{ steps.base.outputs.exact_base }}", env["PROTOBOT_VALIDATOR_BASE"]
        )

    def test_job_builds_the_validator_without_the_shared_checks(self) -> None:
        """The module checks run in go-module-checks; this job only builds."""
        setup = self._step("Set up Go")
        self.assertEqual("validator/go.mod", setup["with"]["go-version-file"])
        uses = [step.get("uses") for step in self.steps]
        self.assertNotIn("./.github/actions/check-go-module", uses)

    def test_matrix_consumes_the_discovery_output(self) -> None:
        """Bind the matrix to discovery, so a static list cannot return."""
        jobs = self.workflow["jobs"]
        discovery_job = jobs["discover-go-modules"]
        self.assertEqual(
            "${{ steps.discover.outputs.modules }}",
            discovery_job["outputs"]["modules"],
        )
        discover_run = self._job_step(discovery_job, "Discover Go modules")["run"]
        self.assertEqual("make -f ci/Makefile discover", discover_run.strip())
        matrix_job = jobs["go-module-checks"]
        needs = matrix_job["needs"]
        needs_list = [needs] if isinstance(needs, str) else needs
        self.assertIn("discover-go-modules", needs_list)
        self.assertIn("split-gate", needs_list)
        matrix = matrix_job["strategy"]["matrix"]
        self.assertEqual({"module"}, set(matrix))
        self.assertEqual(
            "${{ fromJSON(needs.discover-go-modules.outputs.modules) }}",
            matrix["module"],
        )
        self.assertNotIn("continue-on-error", matrix_job)
        self.assertIn("needs.discover-go-modules.result == 'success'", matrix_job["if"])
        action_steps = [
            step
            for step in matrix_job["steps"]
            if step.get("uses") == "./.github/actions/check-go-module"
        ]
        self.assertEqual([], action_steps, "the composite action must be removed")
        go_module_steps = [
            step
            for step in matrix_job["steps"]
            if "make -f ci/Makefile go-module" in step.get("run", "")
        ]
        self.assertEqual(1, len(go_module_steps), "expected one module check step")
        go_module_step = go_module_steps[0]
        self.assertNotIn("continue-on-error", go_module_step)
        self.assertEqual(
            "${{ matrix.module }}", go_module_step["env"]["PROTOBOT_GO_MODULE"]
        )
        for job_name, job in jobs.items():
            for step in job.get("steps", []):
                value = (step.get("with") or {}).get("module-path")
                if value is not None:
                    with self.subTest(job=job_name, step=step.get("name")):
                        self.assertIn(
                            "${{",
                            value,
                            "a literal module-path would freeze the module list",
                        )

    def test_steps_run_in_dependency_order(self) -> None:
        order = [
            "Set up Go",
            "Select the comparison base",
            "Run the V2 specification validator",
        ]
        names = [step.get("name") for step in self.steps]
        positions = [names.index(name) for name in order]
        self.assertEqual(sorted(positions), positions)

    def test_gate_jobs_share_the_comparison_gate_condition(self) -> None:
        condition = self.workflow["jobs"]["pre-commit"]["if"]
        self.assertEqual(condition, self.workflow["jobs"]["validator"]["if"])
        split_gate = self.workflow["jobs"]["split-gate"]["if"]
        self.assertNotEqual(condition, split_gate)
        self.assertIn("ref_type == 'tag'", split_gate)

    def _comparison_gate_runs(self, event: dict[str, str]) -> bool:
        """Evaluate the parsed ``&comparison_gate_runs`` condition for *event*.

        Translates the literal YAML ``if`` string into a Python expression
        and evaluates it. A YAML edit the translator cannot handle raises
        and fails the test.
        """
        condition = self.workflow["jobs"]["pre-commit"]["if"].strip()
        expr = condition.replace(
            "format('refs/heads/{0}', github.event.repository.default_branch)",
            "default_ref",
        )
        expr = expr.replace("!(", "not (")
        expr = expr.replace(" && ", " and ").replace(" || ", " or ")
        for name, bare in (
            ("github.ref_type", "ref_type"),
            ("github.event.repository.default_branch", "default_branch"),
            ("github.event_name", "event_name"),
            ("github.event.before", "before"),
            ("github.ref", "ref"),
        ):
            expr = expr.replace(name, bare)
        result = eval(
            expr,
            {"__builtins__": {}},
            {
                **event,
                "default_ref": f"refs/heads/{event['default_branch']}",
            },
        )
        return bool(result)

    def test_comparison_gate_condition_skips_only_pushes_without_a_base(self) -> None:
        condition = self.workflow["jobs"]["pre-commit"]["if"].strip()
        self.assertEqual(
            "!(github.event_name == 'push' && github.ref_type == 'branch' && "
            "github.event.before == '0000000000000000000000000000000000000000' && "
            "github.ref != format("
            "'refs/heads/{0}', github.event.repository.default_branch))",
            condition,
        )
        self.assertEqual(condition, self.workflow["jobs"]["validator"]["if"].strip())
        # A tag push runs the comparison gate; the split gate keeps
        # skipping it. Only a push that creates a non-default branch
        # skips the comparison gate.
        self.assertNotIn("github.ref_type == 'tag'", condition)
        self.assertIn(
            "github.ref_type == 'tag'",
            self.workflow["jobs"]["split-gate"]["if"],
        )

    def test_comparison_gate_condition_events(self) -> None:
        zeros = "0" * 40
        base = {
            "event_name": "push",
            "ref_type": "branch",
            "before": zeros,
            "ref": "refs/heads/feature",
            "default_branch": "main",
        }
        cases = [
            ("tag push", {**base, "ref_type": "tag", "ref": "refs/tags/v1.0.0"}, True),
            (
                "default-branch push",
                {**base, "before": "a" * 40, "ref": "refs/heads/main"},
                True,
            ),
            (
                "default-branch creation push",
                {**base, "ref": "refs/heads/main"},
                True,
            ),
            ("existing-branch push", {**base, "before": "a" * 40}, True),
            ("pull_request", {**base, "event_name": "pull_request"}, True),
            ("merge_group", {**base, "event_name": "merge_group"}, True),
            ("workflow_dispatch", {**base, "event_name": "workflow_dispatch"}, True),
            ("new non-default branch push", base, False),
        ]
        for label, event, expected in cases:
            with self.subTest(event=label):
                self.assertIs(expected, self._comparison_gate_runs(event))

    def test_select_steps_bind_workflow_dispatch_base_sha(self) -> None:
        for name in ("pre-commit", "validator", "split-gate"):
            with self.subTest(job=name):
                step = self._job_step(
                    self.workflow["jobs"][name], "Select the comparison base"
                )
                self.assertEqual(
                    "${{ inputs.base_sha }}",
                    step["env"]["WORKFLOW_DISPATCH_BASE_SHA"],
                )

    def test_gate_requires_every_required_job(self) -> None:
        jobs = self.workflow["jobs"]
        needs = jobs["ci-success"]["needs"]
        self.assertEqual(sorted(set(jobs) - {"ci-success"}), sorted(needs))
        for job in (
            "discover-go-modules",
            "go-module-checks",
            "validator",
            "scm",
            "wms",
        ):
            with self.subTest(job=job):
                self.assertIn(job, needs)


class WorkflowTriggerTests(unittest.TestCase):
    """The CI workflow runs on the agreed trigger set (issues #626, #767).

    A push run on a non-default branch duplicates the pull-request
    run. It fails when the previous tip is unreachable after a
    force-push. The push trigger therefore uses a positive branch
    list, so a new bot prefix such as `renovate/**` or
    `dependabot/**` cannot reintroduce the failure.
    """

    WORKFLOW = (
        Path(__file__).resolve().parent.parent / ".github/workflows/ci-workflow.yaml"
    )

    def setUp(self) -> None:
        self.workflow = yaml.safe_load(self.WORKFLOW.read_text(encoding="utf-8"))
        # YAML 1.1 parses the bare `on:` key as the boolean True.
        self.triggers = self.workflow[True]

    def test_push_runs_on_default_branch_and_tags(self) -> None:
        # A positive list stops a new bot prefix such as `renovate/**`
        # or `dependabot/**` from reintroducing the force-push failure.
        self.assertEqual(["main"], self.triggers["push"]["branches"])
        self.assertEqual(["*"], self.triggers["push"]["tags"])

    def test_push_sets_no_branches_ignore(self) -> None:
        # GitHub rejects a `push` filter that sets both `branches` and
        # `branches-ignore`. The positive `branches` list already covers
        # every non-default branch.
        self.assertNotIn("branches-ignore", self.triggers["push"])

    def test_pull_requests_target_main(self) -> None:
        # Agent branches stay validated through their pull requests.
        self.assertEqual(["main"], self.triggers["pull_request"]["branches"])

    def test_merge_group_and_dispatch_triggers_are_present(self) -> None:
        for trigger in ("merge_group", "workflow_dispatch"):
            with self.subTest(trigger=trigger):
                self.assertIn(trigger, self.triggers)

    def test_workflow_dispatches_require_base_sha_input(self) -> None:
        dispatch = self.triggers["workflow_dispatch"]
        self.assertIs(True, dispatch["inputs"]["base_sha"]["required"])


if __name__ == "__main__":
    unittest.main()
