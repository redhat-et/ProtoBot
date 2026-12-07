"""Tests for the fix harness branch-sync pre-script (issues #549, #548)."""

from __future__ import annotations

import base64
import hashlib
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

if __package__:
    from scripts import host_tool, rehearse_gate
else:
    import host_tool
    import rehearse_gate

REPO_ROOT = Path(__file__).resolve().parent.parent
WRAPPER = REPO_ROOT / ".fullsend" / "scripts" / "pre-fix-branch-sync.sh"
FIX_HARNESS = REPO_ROOT / ".fullsend" / "harness" / "fix.yaml"

FAKE_CURL = """#!/usr/bin/env bash
if [ -n "${CURL_LOG:-}" ]; then echo "$*" >> "${CURL_LOG}"; fi
while [ "$#" -gt 0 ]; do
  if [ "$1" = "--output" ]; then
    cp "${STUB_UPSTREAM}" "$2"
  fi
  shift
done
"""
STUB_UPSTREAM = (
    "#!/usr/bin/env bash\n"
    'git -C "${REPO_DIR}" rev-parse HEAD > "${MARKER}"\n'
    'if [ -n "${STUB_ADVANCE:-}" ]; then\n'
    '  git -C "${STUB_ADVANCE}" commit -q --allow-empty -m moved\n'
    '  git -C "${STUB_ADVANCE}" push -q origin main\n'
    '  git -C "${REPO_DIR}" fetch -q origin +refs/heads/main:refs/remotes/origin/main\n'
    "fi\n"
    'if [ -n "${STUB_LOCK:-}" ]; then\n'
    '  touch "$(git -C "${REPO_DIR}" rev-parse --absolute-git-dir)/index.lock"\n'
    "fi\n"
    'if [ "${STUB_EXIT:-0}" != 0 ]; then echo "stub upstream failure" >&2; fi\n'
    'exit "${STUB_EXIT:-0}"\n'
)

# Stands in for git on the HTTPS credential path: it records the credential
# environment of fetch and push, then runs real git against a local origin.
FAKE_GIT = """#!/usr/bin/env bash
case " $* " in
  *" fetch "* | *" push "*)
    printf '%s|%s|%s\\n' "${GIT_CONFIG_COUNT:-}" "${GIT_CONFIG_KEY_1:-}" \\
      "${GIT_CONFIG_VALUE_1:-}" >> "${GIT_LOG}"
    exec "${REAL_GIT}" -c "url.${LOCAL_ORIGIN}.insteadOf=${HTTPS_URL}" "$@"
    ;;
esac
exec "${REAL_GIT}" "$@"
"""


# Host tools the wrapper and the stubs call. The gate rehearsal's PATH holds
# only git, python3, and pre-commit (ADR-0005), so the test resolves each tool
# from the host and exposes it through its own bin directory.
HOST_TOOLS = (
    "bash",
    "base64",
    "cp",
    "git",
    "mktemp",
    "rm",
    "sha256sum",
    "touch",
    "tr",
)

# Ignore the host's git configuration (signing, hooks) so the test is hermetic.
HERMETIC_GIT = {
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_SYSTEM": os.devnull,
}

IDENTITY = {
    "GIT_AUTHOR_NAME": "dev",
    "GIT_AUTHOR_EMAIL": "dev@example.com",
    "GIT_COMMITTER_NAME": "dev",
    "GIT_COMMITTER_EMAIL": "dev@example.com",
}


def _harness_env_by_context() -> dict[str, dict[str, str]]:
    """Split the fix.yaml env: block into its runner and sandbox mappings.

    Values keep their YAML quoting.
    """
    contexts: dict[str, dict[str, str]] = {}
    current: str | None = None
    in_env = False
    for line in FIX_HARNESS.read_text().splitlines():
        if line == "env:":
            in_env = True
            continue
        if not in_env:
            continue
        if line and not line.startswith("    "):
            break
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(line.lstrip(" "))
        if indent == 4 and stripped.endswith(":"):
            current = stripped[:-1]
            contexts[current] = {}
        elif indent == 8 and ":" in stripped and current is not None:
            key, _, value = stripped.partition(":")
            contexts[current][key.strip()] = value.strip()
    return contexts


def _git_env() -> dict[str, str]:
    """Return the process environment with a git identity filled in."""
    env = {**rehearse_gate.without_untrusted_variables(os.environ), **HERMETIC_GIT}
    for key, value in IDENTITY.items():
        env.setdefault(key, value)
    return env


def _git(cwd: Path, *args: str) -> str:
    """Run git in cwd and return stripped stdout; show stderr on failure."""
    result = subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=False,
        capture_output=True,
        text=True,
        env=_git_env(),
    )
    if result.returncode != 0:
        raise RuntimeError(
            f"git {' '.join(args)} failed ({result.returncode}): {result.stderr}"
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
        for tool in HOST_TOOLS:
            (bin_dir / tool).symlink_to(host_tool.require_host_binary(tool))
        (bin_dir / "curl").write_text(FAKE_CURL)
        (bin_dir / "curl").chmod(0o755)
        (tmp / "stub.sh").write_text(STUB_UPSTREAM)
        self.stub = tmp / "stub.sh"
        self.env = {
            **rehearse_gate.without_untrusted_variables(os.environ),
            **IDENTITY,
            **HERMETIC_GIT,
            "PATH": str(bin_dir),
            "REPO_DIR": str(self.target),
            "TARGET_BRANCH": "main",
            "PUSH_TOKEN": "dummy-token",
            "STUB_UPSTREAM": str(self.stub),
            "MARKER": str(self.marker),
        }
        for name in ("GITHUB_ACTIONS", "GITHUB_SIGNED_COMMITS", "FULLSEND_FORGE"):
            self.env.pop(name, None)

        subprocess.run(
            ["git", "init", "-q", "--bare", "-b", "main", str(self.origin)],
            check=True,
            env=_git_env(),
        )
        subprocess.run(
            ["git", "clone", "-q", str(self.origin), str(self.target)],
            check=True,
            capture_output=True,
            env=_git_env(),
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
            env=_git_env(),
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

    def test_upstream_script_sees_the_rebased_tree(self) -> None:
        """Upstream resolves tools from the checkout, so it runs after the rebase."""
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        seen = self.marker.read_text().strip()
        _git(self.target, "fetch", "-q", "origin")
        self.assertEqual(seen, _git(self.target, "rev-parse", "origin/feature"))
        _git(self.target, "merge-base", "--is-ancestor", "origin/main", seen)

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
        """A failing upstream check, such as the iteration cap, blocks the push."""
        before_remote = _git(self.origin, "rev-parse", "feature")
        before_head = _git(self.target, "rev-parse", "HEAD")
        result = self._run(STUB_EXIT="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue(self.marker.exists(), "upstream script did not run")
        self.assertIn("stub upstream failure", result.stderr)
        self.assertIn("Restored", result.stderr)
        self.assertEqual(_git(self.origin, "rev-parse", "feature"), before_remote)
        self.assertEqual(_git(self.target, "rev-parse", "HEAD"), before_head)

    def test_checkout_behind_remote_branch_is_refused(self) -> None:
        """Commits that reached the PR branch after checkout are never dropped."""
        _git(self.other, "checkout", "-q", "-b", "feature", "origin/feature")
        self._commit(self.other, "late.txt", "late\n")
        _git(self.other, "push", "-q", "origin", "feature")
        before_remote = _git(self.origin, "rev-parse", "feature")
        before_head = _git(self.target, "rev-parse", "HEAD")
        result = self._run()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("commits that the checkout lacks", result.stderr)
        self.assertEqual(_git(self.origin, "rev-parse", "feature"), before_remote)
        self.assertEqual(_git(self.target, "rev-parse", "HEAD"), before_head)

    def test_empty_push_token_is_refused_before_rewriting(self) -> None:
        """Without PUSH_TOKEN the rebase would be reverted, so nothing changes."""
        before_remote = _git(self.origin, "rev-parse", "feature")
        before_head = _git(self.target, "rev-parse", "HEAD")
        result = self._run(PUSH_TOKEN="")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("PUSH_TOKEN", result.stderr)
        self.assertEqual(_git(self.origin, "rev-parse", "feature"), before_remote)
        self.assertEqual(_git(self.target, "rev-parse", "HEAD"), before_head)

    def test_detached_head_is_refused(self) -> None:
        """A detached HEAD names no pull request branch to sync."""
        _git(self.target, "checkout", "-q", "--detach")
        result = self._run()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("detached HEAD", result.stderr)

    def test_base_branch_checkout_is_refused(self) -> None:
        """The wrapper never rewrites the base branch."""
        _git(self.target, "checkout", "-q", "main")
        before_remote = _git(self.origin, "rev-parse", "main")
        result = self._run()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("on the base branch", result.stderr)
        self.assertEqual(_git(self.origin, "rev-parse", "main"), before_remote)

    def test_invalid_base_branch_name_is_refused(self) -> None:
        """A malformed TARGET_BRANCH stops the run before any git network call."""
        result = self._run(TARGET_BRANCH="bad..name")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Invalid base branch name", result.stderr)

    def test_lease_rejection_leaves_the_remote_untouched(self) -> None:
        """A remote that moves between fetch and push is not overwritten."""
        _git(self.other, "checkout", "-q", "-b", "feature", "origin/feature")
        hook = self.target / ".git" / "hooks" / "pre-push"
        hook.write_text(
            "#!/usr/bin/env bash\n"
            "unset GIT_DIR GIT_WORK_TREE\n"
            f'git -C "{self.other}" commit -q --allow-empty -m moved\n'
            f'git -C "{self.other}" push -q origin feature\n'
        )
        hook.chmod(0o755)
        result = self._run()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Pushing the rebased feature failed", result.stderr)
        self.assertIn("rejected", result.stderr)
        self.assertEqual(
            _git(self.origin, "rev-parse", "feature"),
            _git(self.other, "rev-parse", "HEAD"),
        )

    def test_lease_failure_stays_one_workflow_command(self) -> None:
        """Multi-line git output cannot start a second ::command:: line."""
        _git(self.other, "checkout", "-q", "-b", "feature", "origin/feature")
        hook = self.target / ".git" / "hooks" / "pre-push"
        hook.write_text(
            "#!/usr/bin/env bash\n"
            "unset GIT_DIR GIT_WORK_TREE\n"
            f'git -C "{self.other}" commit -q --allow-empty -m moved\n'
            f'git -C "{self.other}" push -q origin feature\n'
        )
        hook.chmod(0o755)
        result = self._run(GITHUB_ACTIONS="true")
        self.assertNotEqual(result.returncode, 0)
        lines = [line for line in result.stderr.splitlines() if line]
        self.assertEqual(len(lines), 1, lines)
        self.assertTrue(lines[0].startswith("::error::"), lines[0])

    def test_merge_commit_with_resolution_is_refused(self) -> None:
        """A rebase would drop a merge's conflict resolution, so it is refused."""
        self._commit(self.other, "feature.txt", "main version\n")
        _git(self.other, "push", "-q", "origin", "main")
        _git(self.target, "fetch", "-q", "origin")
        merge = subprocess.run(
            ["git", "merge", "-q", "origin/main"],
            cwd=self.target,
            capture_output=True,
            text=True,
            env=_git_env(),
            check=False,
        )
        self.assertNotEqual(merge.returncode, 0, "expected a merge conflict")
        (self.target / "feature.txt").write_text("resolved\n")
        _git(self.target, "add", "feature.txt")
        _git(self.target, "commit", "-q", "--no-edit")
        _git(self.target, "push", "-q", "origin", "feature")
        self._commit(self.other, "later.txt", "later\n")
        _git(self.other, "push", "-q", "origin", "main")
        before_remote = _git(self.origin, "rev-parse", "feature")
        before_head = _git(self.target, "rev-parse", "HEAD")
        result = self._run()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("drops merge commits", result.stderr)
        self.assertEqual(_git(self.origin, "rev-parse", "feature"), before_remote)
        self.assertEqual(_git(self.target, "rev-parse", "HEAD"), before_head)
        self.assertEqual((self.target / "feature.txt").read_text(), "resolved\n")

    def test_commit_that_becomes_empty_is_kept(self) -> None:
        """A commit that the base already covers is kept, not dropped silently."""
        self._commit(self.target, "base.txt", "edit\n")
        _git(self.target, "push", "-q", "origin", "feature")
        (self.other / "base.txt").write_text("edit\n")
        (self.other / "extra.txt").write_text("extra\n")
        _git(self.other, "add", "base.txt", "extra.txt")
        _git(self.other, "commit", "-q", "-m", "main edits base")
        _git(self.other, "push", "-q", "origin", "main")
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(_git(self.origin, "rev-list", "--count", "main..feature"), "2")

    def test_branch_contained_in_base_is_not_rewritten(self) -> None:
        """A branch that the base already contains is left alone, not reset."""
        _git(self.target, "reset", "-q", "--hard", "main")
        _git(self.target, "push", "-q", "--force", "origin", "feature")
        before_remote = _git(self.origin, "rev-parse", "feature")
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("nothing to sync", result.stdout)
        self.assertTrue(self.marker.exists(), "upstream script did not run")
        self.assertEqual(_git(self.origin, "rev-parse", "feature"), before_remote)

    def test_download_stays_on_https_with_few_redirects(self) -> None:
        """The upstream download refuses redirects off HTTPS and long chains."""
        log = Path(self._tmp.name) / "curl-log"
        result = self._run(CURL_LOG=str(log))
        self.assertEqual(result.returncode, 0, result.stderr)
        args = log.read_text()
        self.assertIn("--proto-redir =https", args)
        self.assertIn("--max-redirs 3", args)

    def test_https_origin_passes_the_token_by_environment_only(self) -> None:
        """The credential reaches git through GIT_CONFIG_*, never .git/config."""
        https_url = "https://example.invalid/org/repo.git"
        _git(self.target, "remote", "set-url", "origin", https_url)
        bin_dir = Path(self._tmp.name) / "bin"
        (bin_dir / "git").unlink()
        (bin_dir / "git").write_text(FAKE_GIT)
        (bin_dir / "git").chmod(0o755)
        log = Path(self._tmp.name) / "git-log"
        result = self._run(
            REAL_GIT=host_tool.require_host_binary("git"),
            LOCAL_ORIGIN=str(self.origin),
            HTTPS_URL=https_url,
            GIT_LOG=str(log),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        encoded = base64.b64encode(b"x-access-token:dummy-token").decode()
        lines = log.read_text().splitlines()
        self.assertEqual(len(lines), 2, lines)  # one fetch, one push
        for line in lines:
            count, key, value = line.split("|")
            self.assertEqual(count, "2")
            self.assertEqual(key, "http.https://example.invalid/.extraheader")
            self.assertEqual(value, f"AUTHORIZATION: basic {encoded}")
        config = (self.target / ".git" / "config").read_text()
        self.assertNotIn("dummy-token", config)
        self.assertNotIn(encoded, config)
        self.assertNotIn("dummy-token", result.stdout + result.stderr)

    def test_signed_commit_mode_is_refused(self) -> None:
        """A plain push cannot honor signed commits, so the run fails closed."""
        result = self._run(GITHUB_SIGNED_COMMITS="true")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("GITHUB_SIGNED_COMMITS", result.stderr)
        self.assertFalse(self.marker.exists(), "guard must run before upstream")

    def test_dirty_workspace_is_refused(self) -> None:
        """Uncommitted changes block the rebase."""
        (self.target / "feature.txt").write_text("dirty\n")
        result = self._run()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("uncommitted", result.stderr)

    def test_upstream_failure_on_a_synced_branch_is_logged(self) -> None:
        """An upstream failure with nothing rewritten still names the wrapper."""
        _git(self.target, "fetch", "-q", "origin")
        _git(self.target, "rebase", "-q", "origin/main")
        _git(self.target, "push", "-q", "--force", "origin", "feature")
        result = self._run(STUB_EXIT="1")
        self.assertEqual(result.returncode, 1)
        self.assertIn("Upstream pre-fix.sh failed (exit 1)", result.stderr)

    def test_failed_restore_is_reported(self) -> None:
        """A restore that git refuses is named instead of skipped silently."""
        before_remote = _git(self.origin, "rev-parse", "feature")
        result = self._run(STUB_EXIT="1", STUB_LOCK="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Upstream pre-fix.sh failed (exit 1)", result.stderr)
        self.assertIn("Could not restore", result.stderr)
        self.assertEqual(_git(self.origin, "rev-parse", "feature"), before_remote)

    def test_default_branch_head_is_refused(self) -> None:
        """A pull request whose head is main is never rewritten."""
        _git(self.other, "push", "-q", "origin", "main:develop")
        _git(self.target, "checkout", "-q", "main")
        before_remote = _git(self.origin, "rev-parse", "main")
        result = self._run(TARGET_BRANCH="develop")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("default branch", result.stderr)
        self.assertEqual(_git(self.origin, "rev-parse", "main"), before_remote)

    def test_forge_default_branch_head_is_refused(self) -> None:
        """The forge default branch is protected even when it is not main."""
        _git(self.target, "checkout", "-q", "-b", "trunk")
        _git(self.target, "push", "-q", "origin", "trunk")
        _git(self.target, "remote", "set-head", "origin", "trunk")
        before_remote = _git(self.origin, "rev-parse", "trunk")
        result = self._run()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("default branch", result.stderr)
        self.assertEqual(_git(self.origin, "rev-parse", "trunk"), before_remote)

    def test_cherry_picked_and_reverted_commit_is_kept(self) -> None:
        """A commit that the base cherry-picked and reverted is not dropped."""
        _git(self.other, "fetch", "-q", "origin")
        _git(self.other, "cherry-pick", "origin/feature")
        _git(self.other, "revert", "--no-edit", "HEAD")
        _git(self.other, "push", "-q", "origin", "main")
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        _git(self.target, "fetch", "-q", "origin")
        _git(self.target, "cat-file", "-e", "origin/feature:feature.txt")

    def test_base_moved_by_upstream_is_synced_again(self) -> None:
        """A base that the upstream script advanced is rebased onto before the push."""
        result = self._run(STUB_ADVANCE=str(self.other))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("moved while the upstream script ran", result.stdout)
        _git(self.target, "fetch", "-q", "origin")
        _git(
            self.target, "merge-base", "--is-ancestor", "origin/main", "origin/feature"
        )
        self.assertEqual(
            _git(self.target, "diff", "--name-only", "origin/main...origin/feature"),
            "feature.txt",
        )

    def test_base_moved_by_upstream_after_a_no_op_sync_is_synced(self) -> None:
        """A branch that was current is rebased when the upstream moves the base."""
        _git(self.target, "fetch", "-q", "origin")
        _git(self.target, "rebase", "-q", "origin/main")
        _git(self.target, "push", "-q", "--force", "origin", "feature")
        result = self._run(STUB_ADVANCE=str(self.other))
        self.assertEqual(result.returncode, 0, result.stderr)
        _git(self.target, "fetch", "-q", "origin")
        _git(
            self.target, "merge-base", "--is-ancestor", "origin/main", "origin/feature"
        )

    def test_harness_reconciles_conflicts_by_rebase(self) -> None:
        """The overlay replaces the upstream merge default for runner and sandbox."""
        env = _harness_env_by_context()
        self.assertEqual(env["runner"]["FIX_CONFLICT_UPDATE_STRATEGY"], "rebase")
        self.assertEqual(env["sandbox"]["FIX_CONFLICT_UPDATE_STRATEGY"], "rebase")

    def test_harness_raises_human_cap_where_it_is_read(self) -> None:
        """fix.yaml raises the human cap for the pre-script and the agent."""
        env = _harness_env_by_context()
        # Compare the literal scalar, including its quotes, so the overlay
        # keeps one spelling.
        self.assertEqual(env["runner"]["ITERATION_CAP_HUMAN"], '"20"')
        self.assertEqual(env["sandbox"]["ITERATION_CAP_HUMAN"], '"20"')
        # The bot cap stays at the upstream default of 5.
        self.assertNotIn("ITERATION_CAP", env["runner"])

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
