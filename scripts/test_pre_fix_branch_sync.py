"""Tests for the fix harness branch-sync pre-script (issue #549)."""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

if __package__:
    from scripts import host_tool
else:
    import host_tool

REPO_ROOT = Path(__file__).resolve().parent.parent
WRAPPER = REPO_ROOT / ".fullsend" / "scripts" / "pre-fix-branch-sync.sh"
FIX_HARNESS = REPO_ROOT / ".fullsend" / "harness" / "fix.yaml"

FAKE_CURL = """#!/usr/bin/env bash
while [ "$#" -gt 0 ]; do
  if [ "$1" = "--output" ]; then
    cp "${STUB_UPSTREAM}" "$2"
  fi
  shift
done
"""
STUB_UPSTREAM = '#!/usr/bin/env bash\ntouch "${MARKER}"\nexit "${STUB_EXIT:-0}"\n'


def _git(cwd: Path, *args: str) -> str:
    """Run git in cwd and return stripped stdout."""
    result = subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


class BranchSyncTests(unittest.TestCase):
    """Run the wrapper against local repositories and a stub upstream."""

    def setUp(self) -> None:
        """Build origin, a stale pull request branch, and a moved main."""
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        tmp = Path(self._tmp.name)
        self.origin = tmp / "origin.git"
        self.target = tmp / "target-repo"
        self.marker = tmp / "upstream-ran"
        bin_dir = tmp / "bin"
        bin_dir.mkdir()
        (bin_dir / "curl").write_text(FAKE_CURL)
        (bin_dir / "curl").chmod(0o755)
        (tmp / "stub.sh").write_text(STUB_UPSTREAM)
        self.stub = tmp / "stub.sh"
        self.env = {
            **os.environ,
            "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
            "GIT_AUTHOR_NAME": "dev",
            "GIT_AUTHOR_EMAIL": "dev@example.com",
            "GIT_COMMITTER_NAME": "dev",
            "GIT_COMMITTER_EMAIL": "dev@example.com",
            "REPO_DIR": str(self.target),
            "TARGET_BRANCH": "main",
            "PUSH_TOKEN": "dummy-token",
            "STUB_UPSTREAM": str(self.stub),
            "MARKER": str(self.marker),
        }
        for name in ("GITHUB_ACTIONS", "GITHUB_SIGNED_COMMITS", "FULLSEND_FORGE"):
            self.env.pop(name, None)

        subprocess.run(
            ["git", "init", "-q", "--bare", "-b", "main", str(self.origin)], check=True
        )
        subprocess.run(
            ["git", "clone", "-q", str(self.origin), str(self.target)],
            check=True,
            capture_output=True,
        )
        self._commit(self.target, "base.txt", "base\n")
        _git(self.target, "push", "-q", "origin", "main")
        _git(self.target, "checkout", "-q", "-b", "feature")
        self._commit(self.target, "feature.txt", "feature\n")
        _git(self.target, "push", "-q", "origin", "feature")
        # Advance main on origin through a second clone.
        self.other = tmp / "other"
        subprocess.run(
            ["git", "clone", "-q", str(self.origin), str(self.other)],
            check=True,
            capture_output=True,
        )
        self._commit(self.other, "main-1.txt", "one\n")
        self._commit(self.other, "main-2.txt", "two\n")
        _git(self.other, "push", "-q", "origin", "main")
        self.wrapper = self._wrapper_with_hash(
            hashlib.sha256(STUB_UPSTREAM.encode()).hexdigest()
        )

    def _commit(self, repo: Path, name: str, content: str) -> None:
        """Commit one file in repo."""
        (repo / name).write_text(content)
        _git(repo, "add", name)
        _git(repo, "commit", "-q", "-m", f"add {name}")

    def _wrapper_with_hash(self, sha256: str) -> Path:
        """Copy the wrapper with its pinned hash replaced."""
        text = WRAPPER.read_text()
        text = re.sub(
            r'^UPSTREAM_SHA256="[0-9a-f]{64}"',
            f'UPSTREAM_SHA256="{sha256}"',
            text,
            flags=re.MULTILINE,
        )
        copy = Path(self._tmp.name) / "wrapper.sh"
        copy.write_text(text)
        return copy

    def _run(self, **extra: str) -> subprocess.CompletedProcess[str]:
        """Run the wrapper copy."""
        return subprocess.run(
            [host_tool.require_host_binary("bash"), str(self.wrapper)],
            env={**self.env, **extra},
            capture_output=True,
            text=True,
            check=False,
        )

    def test_rebases_onto_base_and_publishes_only_pr_commits(self) -> None:
        """A stale branch is rebased, pushed, and gains no merge commits."""
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.marker.exists(), "upstream script did not run")
        _git(self.target, "fetch", "-q", "origin")
        self.assertEqual(
            _git(self.target, "rev-parse", "HEAD"),
            _git(self.target, "rev-parse", "origin/feature"),
        )
        self.assertEqual(
            _git(self.target, "merge-base", "HEAD", "origin/main"),
            _git(self.target, "rev-parse", "origin/main"),
        )
        self.assertEqual(
            _git(self.target, "diff", "--name-only", "origin/main...origin/feature"),
            "feature.txt",
        )
        self.assertEqual(
            _git(self.target, "rev-list", "--merges", "origin/main..origin/feature"), ""
        )

    def test_up_to_date_branch_is_left_alone(self) -> None:
        """A branch that already contains the base tip is not rewritten."""
        _git(self.target, "fetch", "-q", "origin")
        _git(self.target, "rebase", "-q", "origin/main")
        _git(self.target, "push", "-q", "--force", "origin", "feature")
        head = _git(self.target, "rev-parse", "HEAD")
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(_git(self.target, "rev-parse", "HEAD"), head)
        self.assertIn("nothing to sync", result.stdout)

    def test_conflict_stops_the_run_without_pushing(self) -> None:
        """A conflicting rebase aborts cleanly and never force-pushes."""
        self._commit(self.other, "feature.txt", "conflicting\n")
        _git(self.other, "push", "-q", "origin", "main")
        before_remote = _git(self.origin, "rev-parse", "feature")
        before_head = _git(self.target, "rev-parse", "HEAD")
        result = self._run()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("feature.txt", result.stderr)
        self.assertEqual(_git(self.origin, "rev-parse", "feature"), before_remote)
        self.assertEqual(_git(self.target, "rev-parse", "HEAD"), before_head)
        self.assertFalse((self.target / ".git" / "rebase-merge").exists())

    def test_hash_mismatch_refuses_to_run_upstream(self) -> None:
        """An upstream script that differs from the pin never executes."""
        self.wrapper = self._wrapper_with_hash("0" * 64)
        result = self._run()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("hash mismatch", result.stderr)
        self.assertFalse(self.marker.exists())

    def test_upstream_failure_stops_before_any_sync(self) -> None:
        """A failing upstream check, such as the iteration cap, blocks the sync."""
        before_remote = _git(self.origin, "rev-parse", "feature")
        result = self._run(STUB_EXIT="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(_git(self.origin, "rev-parse", "feature"), before_remote)

    def test_signed_commit_mode_is_refused(self) -> None:
        """A plain push cannot honor signed commits, so the run fails closed."""
        result = self._run(GITHUB_SIGNED_COMMITS="true")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("GITHUB_SIGNED_COMMITS", result.stderr)

    def test_dirty_workspace_is_refused(self) -> None:
        """Uncommitted changes block the rebase."""
        (self.target / "feature.txt").write_text("dirty\n")
        result = self._run()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("uncommitted", result.stderr)

    def test_pinned_tag_matches_harness_base(self) -> None:
        """The wrapper's upstream tag equals the tag pinned in fix.yaml."""
        wrapper_tag = re.search(
            r'^UPSTREAM_TAG="([^"]+)"$', WRAPPER.read_text(), re.MULTILINE
        )
        base_tag = re.search(
            r"fullsend-ai/agents/(v[^/]+)/harness/fix\.yaml", FIX_HARNESS.read_text()
        )
        self.assertIsNotNone(wrapper_tag)
        self.assertIsNotNone(base_tag)
        self.assertEqual(wrapper_tag.group(1), base_tag.group(1))

    def test_harness_sets_the_wrapper_as_pre_script(self) -> None:
        """fix.yaml names a pre_script that exists and is executable."""
        match = re.search(
            r"^pre_script:\s*(\S+)\s*$", FIX_HARNESS.read_text(), re.MULTILINE
        )
        self.assertIsNotNone(match)
        script = REPO_ROOT / ".fullsend" / match.group(1)
        self.assertEqual(script, WRAPPER)
        self.assertTrue(os.access(script, os.X_OK))


if __name__ == "__main__":
    unittest.main()
