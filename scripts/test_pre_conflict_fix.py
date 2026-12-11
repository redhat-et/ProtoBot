"""Tests for the conflict-fix harness pre-script (issue #880)."""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

if __package__:
    from scripts import host_tool
else:
    import host_tool

REPO_ROOT = Path(__file__).resolve().parent.parent
WRAPPER = REPO_ROOT / ".fullsend" / "scripts" / "pre-conflict-fix.sh"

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

# Stands in for gh: `pr view` serves the fixture; everything else fails.
FAKE_GH = """#!/usr/bin/env bash
set -eu
if [ -n "${FAKE_GH_LOG:-}" ]; then echo "$*" >> "${FAKE_GH_LOG}"; fi
if [ "${1:-}" = "pr" ] && [ "${2:-}" = "view" ]; then
  cat "${FAKE_GH_DIR}/view.json"
  exit 0
fi
echo "fake gh: unsupported call: $*" >&2
exit 1
"""

# The branch-sync pre-script is stubbed by this fixture. It records the
# environment it receives and where the workspace points.
BRANCH_SYNC_FIXTURE = """#!/usr/bin/env bash
{
  printf 'TARGET_BRANCH=%s\\n' "${TARGET_BRANCH:-}"
  printf 'PR_NUMBER=%s\\n' "${PR_NUMBER:-}"
  printf 'REPO_FULL_NAME=%s\\n' "${REPO_FULL_NAME:-}"
  printf 'TRIGGER_SOURCE=%s\\n' "${TRIGGER_SOURCE:-}"
  printf 'HEAD=%s\\n' "$(git -C "${GITHUB_WORKSPACE}/target-repo" symbolic-ref --short HEAD)"
} > "${BRANCH_SYNC_MARKER}"
"""

HOST_TOOLS = (
    "base64",
    "bash",
    "cat",
    "dirname",
    "mkdir",
    "mv",
    "rm",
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

REPO = "o/r"
TOKEN = "dummy-dispatch-token-value"  # pragma: allowlist secret


def _git_env() -> dict[str, str]:
    env = {**os.environ, **HERMETIC_GIT, **IDENTITY}
    return env


def _git(cwd: Path, *args: str) -> str:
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


class PreConflictFixTests(unittest.TestCase):
    """Run the wrapper against local repositories and a stub branch-sync."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        tmp = Path(self._tmp.name)
        self.origin = tmp / "origin.git"
        self.workspace = tmp / "workspace"
        self.workspace.mkdir()
        self.placeholder = self.workspace / "target-repo"
        bin_dir = tmp / "bin"
        bin_dir.mkdir()
        self.bin_dir = bin_dir
        for tool in HOST_TOOLS:
            (bin_dir / tool).symlink_to(host_tool.require_host_binary(tool))
        (bin_dir / "git").write_text(FAKE_GIT)
        (bin_dir / "git").chmod(0o755)
        (bin_dir / "gh").write_text(FAKE_GH)
        (bin_dir / "gh").chmod(0o755)
        (bin_dir / "jq").symlink_to(host_tool.require_host_binary("jq"))
        self.gh_dir = tmp / "gh-fixtures"
        self.gh_dir.mkdir()
        self.git_log = tmp / "git.log"
        self.git_log.touch()
        self.branch_sync = tmp / "branch-sync.sh"
        self.branch_sync.write_text(BRANCH_SYNC_FIXTURE)
        self.branch_sync.chmod(0o755)
        self.branch_sync_marker = tmp / "branch-sync-marker"
        self.env = {
            **_git_env(),
            "PATH": str(bin_dir),
            "GITHUB_WORKSPACE": str(self.workspace),
            "PR_NUMBER": "123",
            "REPO_FULL_NAME": REPO,
            "PUSH_TOKEN": TOKEN,
            "FAKE_GH_DIR": str(self.gh_dir),
            "FAKE_GH_LOG": str(tmp / "gh.log"),
            "REAL_GIT": host_tool.require_host_binary("git"),
            "LOCAL_ORIGIN": str(self.origin),
            "HTTPS_URL": f"https://github.com/{REPO}.git",
            "GIT_LOG": str(self.git_log),
            "PRE_FIX_BRANCH_SYNC": str(self.branch_sync),
            "BRANCH_SYNC_MARKER": str(self.branch_sync_marker),
        }
        for name in (
            "GITHUB_ACTIONS",
            "GH_TOKEN",
            "ISSUE_NUMBER",
            "TRIGGER_SOURCE",
            "TARGET_BRANCH",
        ):
            self.env.pop(name, None)

        subprocess.run(
            ["git", "init", "-q", "--bare", "-b", "main", str(self.origin)],
            check=True,
            env=_git_env(),
        )
        seed = tmp / "seed"
        subprocess.run(
            ["git", "clone", "-q", str(self.origin), str(seed)],
            check=True,
            capture_output=True,
            env=_git_env(),
        )
        self._commit(seed, "base.txt", "base\n")
        _git(seed, "checkout", "-q", "-b", "agent/foo")
        self._commit(seed, "agent.txt", "agent\n")
        _git(seed, "push", "-q", "origin", "agent/foo")
        _git(seed, "checkout", "-q", "main")
        self._commit(seed, "main.txt", "main\n")
        _git(seed, "push", "-q", "origin", "main")
        self.head_sha = _git(self.origin, "rev-parse", "agent/foo")
        # The harness-run checkout lands here on the default branch; the
        # wrapper must replace it.
        subprocess.run(
            ["git", "clone", "-q", str(self.origin), str(self.placeholder)],
            check=True,
            capture_output=True,
            env=_git_env(),
        )
        self._write_view(head_sha=self.head_sha)

    def _commit(self, repo: Path, name: str, content: str) -> None:
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
        _git(repo, "add", name)
        _git(repo, "commit", "-q", "-m", f"add {name}")

    def _write_view(self, **overrides: object) -> None:
        import json

        view = {
            "headRefName": "agent/foo",
            "baseRefName": "main",
            "headRefOid": self.head_sha,
            "headRepository": {"name": "r"},
            "headRepositoryOwner": {"login": "o"},
            "isCrossRepository": False,
        }
        view.update(overrides)
        (self.gh_dir / "view.json").write_text(json.dumps(view), encoding="utf-8")

    def _run(self, **extra: str | None) -> subprocess.CompletedProcess[str]:
        merged = {**self.env, **extra}
        if (
            "REPO_FULL_NAME" in extra
            and "HTTPS_URL" not in extra
            and extra["REPO_FULL_NAME"]
        ):
            merged["HTTPS_URL"] = f"https://github.com/{extra['REPO_FULL_NAME']}.git"
        env = {key: value for key, value in merged.items() if value is not None}
        return subprocess.run(
            [host_tool.require_host_binary("bash"), str(WRAPPER)],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    def _marker(self) -> dict[str, str]:
        result: dict[str, str] = {}
        for line in self.branch_sync_marker.read_text(encoding="utf-8").splitlines():
            key, _, value = line.partition("=")
            result[key] = value
        return result

    # -- environment validation ----------------------------------------------

    def test_missing_github_workspace_exits_one(self) -> None:
        result = self._run(GITHUB_WORKSPACE=None)
        self.assertEqual(result.returncode, 1)

    def test_missing_pr_number_exits_one(self) -> None:
        result = self._run(PR_NUMBER=None)
        self.assertEqual(result.returncode, 1)

    def test_malformed_pr_number_exits_one(self) -> None:
        result = self._run(PR_NUMBER="abc")
        self.assertEqual(result.returncode, 1)

    def test_malformed_repo_full_name_exits_one(self) -> None:
        result = self._run(REPO_FULL_NAME="not-a-repo")
        self.assertEqual(result.returncode, 1)

    def test_missing_tokens_exit_one(self) -> None:
        result = self._run(PUSH_TOKEN=None)
        self.assertEqual(result.returncode, 1)

    def test_issue_number_serves_as_pr_number(self) -> None:
        result = self._run(PR_NUMBER=None, ISSUE_NUMBER="123")
        self.assertEqual(result.returncode, 0, result.stderr)

    # -- forge checks ----------------------------------------------------------

    def test_fork_pull_request_exits_one(self) -> None:
        self._write_view(
            isCrossRepository=True,
            headRepository={"name": "r"},
            headRepositoryOwner={"login": "fork-owner"},
        )
        result = self._run()
        self.assertEqual(result.returncode, 1)
        self.assertIn("fork", result.stderr)

    def test_head_repo_mismatch_exits_one(self) -> None:
        self._write_view(
            headRepository={"name": "other"},
            headRepositoryOwner={"login": "octo"},
        )
        result = self._run()
        self.assertEqual(result.returncode, 1)

    def test_same_repo_comparison_is_case_insensitive(self) -> None:
        cases = (
            ("OCTO", "REPO", "octo/repo"),
            ("octo", "repo", "OCTO/REPO"),
        )
        for owner, name, repo_full in cases:
            with self.subTest(owner=owner, name=name, repo_full=repo_full):
                self._write_view(
                    headRepository={"name": name},
                    headRepositoryOwner={"login": owner},
                )
                result = self._run(REPO_FULL_NAME=repo_full)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertNotIn("refusing to reconcile it", result.stderr)

    def test_head_sha_mismatch_exits_one_and_keeps_placeholder(self) -> None:
        before = _git(self.placeholder, "rev-parse", "HEAD")
        self._write_view(headRefOid="0" * 40)
        result = self._run()
        self.assertEqual(result.returncode, 1)
        self.assertEqual(_git(self.placeholder, "rev-parse", "HEAD"), before)

    def test_failed_swap_restores_the_original_checkout(self) -> None:
        """A failed move into place restores the backup and exits 1."""
        real_mv = host_tool.require_host_binary("mv")
        workspace = str(self.workspace)
        (self.bin_dir / "mv").unlink()
        (self.bin_dir / "mv").write_text(
            "#!/usr/bin/env bash\n"
            f'if [ "${{1:-}}" = "--" ] && [ "$2" = "{workspace}/target-repo.conflict-fix" ] && [ "$3" = "{workspace}/target-repo" ]; then\n'
            '  echo "fake mv: forced failure" >&2\n'
            "  exit 1\n"
            "fi\n"
            f'exec "{real_mv}" "$@"\n',
            encoding="utf-8",
        )
        (self.bin_dir / "mv").chmod(0o755)
        before = _git(self.placeholder, "rev-parse", "HEAD")

        result = self._run()

        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("Cannot move the fresh clone into place", result.stderr)
        self.assertEqual(_git(self.placeholder, "rev-parse", "HEAD"), before)
        # The EXIT trap removed the fresh clone; the backup was restored.
        self.assertFalse((self.workspace / "target-repo.conflict-fix").exists())
        self.assertFalse((self.workspace / "target-repo.conflict-fix-backup").exists())
        self.assertNotIn(TOKEN, result.stdout + result.stderr)

    # -- happy path -------------------------------------------------------------

    def test_happy_path_builds_fresh_clone_on_the_pr_branch(self) -> None:
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)

        target = self.workspace / "target-repo"
        self.assertEqual(_git(target, "branch", "--show-current"), "agent/foo")
        self.assertEqual(_git(target, "rev-parse", "HEAD"), self.head_sha)
        # Full history of the branch is present, not a depth-1 checkout.
        self.assertGreater(int(_git(target, "rev-list", "--count", "HEAD")), 1)
        self.assertEqual(
            _git(target, "rev-parse", "refs/remotes/origin/main"),
            _git(self.origin, "rev-parse", "main"),
        )
        # The clone does not carry the token in its remote configuration.
        self.assertEqual(
            _git(target, "remote", "get-url", "origin"),
            f"https://github.com/{REPO}.git",
        )

    def test_branch_sync_receives_the_base_and_pr_context(self) -> None:
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        marker = self._marker()
        self.assertEqual(marker["TARGET_BRANCH"], "main")
        self.assertEqual(marker["PR_NUMBER"], "123")
        self.assertEqual(marker["REPO_FULL_NAME"], REPO)
        self.assertEqual(marker["TRIGGER_SOURCE"], "conflict-dispatch")
        self.assertEqual(marker["HEAD"], "agent/foo")

    def test_trigger_source_is_preserved_when_set(self) -> None:
        result = self._run(TRIGGER_SOURCE="manual")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self._marker()["TRIGGER_SOURCE"], "manual")

    def test_token_never_appears_in_output(self) -> None:
        result = self._run()
        combined = result.stdout + result.stderr
        self.assertNotIn(TOKEN, combined)
        self.assertNotIn("dummy-dispatch-token", combined)

    def test_branch_sync_override_must_exist(self) -> None:
        result = self._run(PRE_FIX_BRANCH_SYNC=str(self.workspace / "nonexistent.sh"))
        self.assertEqual(result.returncode, 1)


if __name__ == "__main__":
    unittest.main()
