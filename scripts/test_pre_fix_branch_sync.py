"""Tests for the fix harness branch-sync pre-script (issues #549, #548, #1154)."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import subprocess
import tempfile
import unittest
from collections.abc import Mapping
from pathlib import Path

if __package__:
    from scripts import fake_gh, host_tool, rehearse_gate
else:
    import fake_gh
    import host_tool
    import rehearse_gate

REPO_ROOT = Path(__file__).resolve().parent.parent
WRAPPER = REPO_ROOT / ".fullsend" / "scripts" / "pre-fix-branch-sync.sh"
FIX_HARNESS = REPO_ROOT / ".fullsend" / "harness" / "fix.yaml"

# The fixed PR number this suite's harness environment uses (see
# _build_env). FAKE_GH_DIR fixtures that are keyed per pull request
# (scripts/fake_gh.py) use this suffix.
PR_NUMBER = "123"
HANDOFF_MARKER = "<!-- protobot:fix-handoff -->"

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
    'if [ -n "${STUB_LOG:-}" ]; then printf \'run\\n\' >> "${STUB_LOG}"; fi\n'
    'if [ -n "${STUB_ADVANCE:-}" ]; then\n'
    '  git -C "${STUB_ADVANCE}" commit -q --allow-empty -m moved\n'
    '  git -C "${STUB_ADVANCE}" push -q origin main\n'
    '  git -C "${REPO_DIR}" fetch -q origin +refs/heads/main:refs/remotes/origin/main\n'
    "fi\n"
    'if [ -n "${STUB_ADVANCE_CONFLICT:-}" ]; then\n'
    '  conflict_file="${STUB_ADVANCE_CONFLICT_FILE:-feature.txt}"\n'
    '  mkdir -p "$(dirname "${STUB_ADVANCE_CONFLICT}/${conflict_file}")"\n'
    '  printf "conflicting main version\\n" > "${STUB_ADVANCE_CONFLICT}/${conflict_file}"\n'
    '  git -C "${STUB_ADVANCE_CONFLICT}" add "${conflict_file}"\n'
    '  git -C "${STUB_ADVANCE_CONFLICT}" commit -q -m move-conflict\n'
    '  git -C "${STUB_ADVANCE_CONFLICT}" push -q origin main\n'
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

# Stands in for git on the conflict-read path: everything runs real git
# except `diff`, which fails. It simulates an unreadable unmerged path set.
FAKE_GIT_DIFF_FAIL = """#!/usr/bin/env bash
case " $* " in
  *" diff "*)
    echo "simulated diff failure" >&2
    exit 2
    ;;
esac
exec "${REAL_GIT}" "$@"
"""

# Stands in for git on the rebase-abort path: everything runs real git
# except `rebase --abort`, which fails. It simulates an abort the wrapper
# cannot complete.
FAKE_GIT_ABORT_FAIL = """#!/usr/bin/env bash
case " $* " in
  *" rebase --abort "*)
    echo "simulated abort failure" >&2
    exit 2
    ;;
esac
exec "${REAL_GIT}" "$@"
"""

# Stands in for git on the conflict-read path: everything runs real git,
# but `diff` succeeds with empty output. It simulates an unmerged set the
# wrapper cannot read.
FAKE_GIT_EMPTY_DIFF = """#!/usr/bin/env bash
case " $* " in
  *" diff "*)
    exit 0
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
    "cat",
    "cp",
    "dirname",
    "git",
    "jq",
    "mkdir",
    "mktemp",
    "python3",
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


def _resolve_bash32() -> str | None:
    """Resolve the optional bash3.2 binary for the compatibility leg.

    Mirrors ``scripts/test_check_harness_integrity.py`` and
    ``scripts/test_pre_coordinator_guard.py``: try ``bash3.2`` then
    ``bash-3.2``, returning ``None`` when neither is on PATH.
    """
    return host_tool.resolve_host_binary("bash3.2") or host_tool.resolve_host_binary(
        "bash-3.2"
    )


_BASH32 = _resolve_bash32()


class Bash32RequirementTest(unittest.TestCase):
    """Fail loudly if CI requires bash3.2 but it is not on PATH.

    ``BranchSyncTestsBash32`` below is only defined when ``_BASH32`` is
    resolved, so a missing binary would otherwise just silently drop
    the bash3.2 leg's ~106 regression tests instead of failing. The CI
    pre-commit job installs bash3.2 and exports
    ``PROTOBOT_REQUIRE_BASH32=1`` (issue #959); fail loudly here if the
    install regresses, the same fail-closed gate
    ``scripts/test_check_harness_integrity.py`` and
    ``scripts/test_pre_coordinator_guard.py`` apply per test.
    """

    def test_bash32_available_when_required(self) -> None:
        if os.environ.get("PROTOBOT_REQUIRE_BASH32") == "1":
            self.assertIsNotNone(
                _BASH32,
                "PROTOBOT_REQUIRE_BASH32=1 but neither bash3.2 nor "
                "bash-3.2 was found on PATH",
            )


class BranchSyncTests(unittest.TestCase):
    """Run the wrapper against local repositories and a stub upstream."""

    #: Shell used to invoke the wrapper copy in _run(). Overridden by
    #: BranchSyncTestsBash32 below to re-run every case under bash3.2.
    SHELL = host_tool.require_host_binary("bash")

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
        fake_gh.write(bin_dir)
        self.fake_gh_dir = tmp / "fake-gh"
        self.fake_gh_dir.mkdir()
        (tmp / "stub.sh").write_text(STUB_UPSTREAM)
        self.stub = tmp / "stub.sh"
        self.bin_dir = bin_dir
        self.env = self._build_env()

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

    def _build_env(self, ambient: Mapping[str, str] | None = None) -> dict[str, str]:
        """Build the wrapper environment from ambient, defaulting to os.environ."""
        if ambient is None:
            ambient = os.environ
        env = {
            **rehearse_gate.without_untrusted_variables(ambient),
            **IDENTITY,
            **HERMETIC_GIT,
            "PATH": str(self.bin_dir),
            "REPO_DIR": str(self.target),
            "TARGET_BRANCH": "main",
            "PUSH_TOKEN": "dummy-token",
            "STUB_UPSTREAM": str(self.stub),
            "MARKER": str(self.marker),
            "REVIEW_PROTECTED_PATHS_FILE": str(
                REPO_ROOT / ".fullsend" / "harness" / "review.yaml"
            ),
            "PR_NUMBER": PR_NUMBER,
            "REPO_FULL_NAME": "org/repo",
            "FAKE_GH_DIR": str(self.fake_gh_dir),
        }
        for name in (
            "GITHUB_ACTIONS",
            "GITHUB_SIGNED_COMMITS",
            "FULLSEND_FORGE",
            "GH_TOKEN",
            "FIX_HANDOFF_CAP",
        ):
            env.pop(name, None)
        return env

    def _commit(self, repo: Path, name: str, content: str) -> None:
        """Commit one file in repo."""
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
        _git(repo, "add", name)
        _git(repo, "commit", "-q", "-m", f"add {name}")

    def _make_conflict(self, name: str) -> None:
        """Make both sides of the rebase touch name with different content."""
        self._commit(self.target, name, f"feature {name}\n")
        _git(self.target, "push", "-q", "origin", "feature")
        self._commit(self.other, name, f"main {name}\n")
        _git(self.other, "push", "-q", "origin", "main")

    def _append_feature_commit(self, name: str, content: str) -> None:
        """Append one more commit on top of the feature branch and push it."""
        self._commit(self.target, name, content)
        _git(self.target, "push", "-q", "origin", "feature")

    def _handoff_comments(self) -> list[str]:
        """Return the stored comment bodies that carry the handoff marker.

        ``scripts/fake_gh.py`` appends one freestanding JSON array per
        POST to ``comments_<n>.json`` without merging them, the same way
        ``gh api --paginate --jq`` streams multiple JSON documents
        through ``jq``, so this decodes the file as a concatenated JSON
        stream rather than a single document.
        """
        path = self.fake_gh_dir / f"comments_{PR_NUMBER}.json"
        if not path.exists():
            return []
        text = path.read_text().strip()
        decoder = json.JSONDecoder()
        comments: list[dict[str, object]] = []
        idx = 0
        while idx < len(text):
            batch, end = decoder.raw_decode(text, idx)
            comments.extend(batch)
            idx = end
            while idx < len(text) and text[idx].isspace():
                idx += 1
        return [
            str(comment["body"])
            for comment in comments
            if str(comment.get("body", "")).startswith(HANDOFF_MARKER)
        ]

    def _handoff_labels(self) -> list[str]:
        """Return the stored labels."""
        path = self.fake_gh_dir / f"labels_{PR_NUMBER}"
        if not path.exists():
            return []
        return path.read_text().split()

    def _seed_fixture(self, name: str, content: str) -> None:
        """Write a plain-text FAKE_GH_DIR fixture before a wrapper run."""
        (self.fake_gh_dir / name).write_text(content, encoding="utf-8")

    def _seed_json_fixture(self, name: str, value: object) -> None:
        """Write a JSON FAKE_GH_DIR fixture before a wrapper run.

        *name* excludes the ``.json`` suffix the generic sequence-value
        and structured pr-view primitives in scripts/fake_gh.py read.
        """
        (self.fake_gh_dir / f"{name}.json").write_text(
            json.dumps(value), encoding="utf-8"
        )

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
        """Run the wrapper copy under this leg's shell (self.SHELL)."""
        return subprocess.run(
            [self.SHELL, str(self.wrapper)],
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

    def test_governed_prefix_conflict_stops_the_run_without_pushing(self) -> None:
        """A conflict in a governed directory aborts cleanly and never pushes."""
        self._make_conflict("docs/guide.md")
        before_remote = _git(self.origin, "rev-parse", "feature")
        before_head = _git(self.target, "rev-parse", "HEAD")
        result = self._run()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("governed", result.stderr)
        self.assertIn("docs/guide.md", result.stderr)
        self.assertEqual(_git(self.origin, "rev-parse", "feature"), before_remote)
        self.assertEqual(_git(self.target, "rev-parse", "HEAD"), before_head)
        self.assertFalse((self.target / ".git" / "rebase-merge").exists())
        self.assertFalse(self.marker.exists(), "upstream script must not run")
        self.assertEqual(self._handoff_comments(), [])
        self.assertEqual(self._handoff_labels(), [])

    def test_phantom_governed_conflict_with_empty_net_diff_rebases_cleanly(
        self,
    ) -> None:
        """An intermediate governed edit that a later commit reverts rebases."""
        self._stage_phantom_branch()
        self._append_feature_commit("code.py", "print('hello')\n")
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("conflicts in governed paths", result.stderr)
        self.assertTrue(self.marker.exists(), "upstream script did not run")
        self.assertEqual(
            (self.target / "AGENTS.md").read_text(),
            (self.other / "AGENTS.md").read_text(),
        )
        _git(self.target, "fetch", "-q", "origin")
        self.assertEqual(
            _git(self.target, "rev-parse", "HEAD"),
            _git(self.target, "rev-parse", "origin/feature"),
        )
        self.assertEqual(
            _git(self.target, "diff", "--name-only", "origin/main", "origin/feature"),
            "code.py\nfeature.txt",
        )
        self.assertEqual(
            _git(self.target, "rev-list", "--count", "origin/main..origin/feature"),
            "4",
        )
        self.assertEqual(self._handoff_comments(), [])

    def _stage_phantom_branch(
        self,
        name: str = "AGENTS.md",
        *,
        intermediate: str = "base rule 1\nintermediate\nbase rule 2\n",
        bundle: str | None = None,
        base_deletes: bool = False,
        message: str | None = None,
    ) -> None:
        """Land a base file, then a branch edit, a revert, and a moving main.

        bundle adds one more path to the edit commit, base_deletes makes main
        delete name instead of editing it, and message replaces the edit
        commit message, which may be empty.
        """
        self._commit(self.other, name, "base rule 1\nbase rule 2\n")
        _git(self.other, "push", "-q", "origin", "main")
        _git(self.target, "fetch", "-q", "origin")
        _git(self.target, "rebase", "-q", "origin/main")
        paths = [name, bundle] if bundle else [name]
        for path in paths:
            file = self.target / path
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(intermediate if path == name else f"{path}\n")
        _git(self.target, "add", *paths)
        if message is None:
            message = f"edit {name}"
        _git(
            self.target,
            "commit",
            "-q",
            "--allow-empty-message",
            "--cleanup=verbatim",
            "-m",
            message,
        )
        self._commit(self.target, name, "base rule 1\nbase rule 2\n")
        _git(self.target, "push", "-q", "--force", "origin", "feature")
        if base_deletes:
            _git(self.other, "rm", "-q", name)
            _git(self.other, "commit", "-q", "-m", f"drop {name}")
        else:
            self._commit(self.other, name, "base rule 1\nmain updated\nbase rule 2\n")
        _git(self.other, "push", "-q", "origin", "main")

    def _shim_git(self) -> None:
        """Wrap git so a call that matches FAIL_PATTERN exits 1.

        FAIL_AFTER=n (with FAIL_COUNT naming a scratch file) spares the first n
        matching calls.
        """
        real = host_tool.require_host_binary("git")
        shim = self.bin_dir / "git"
        shim.unlink()
        shim.write_text(
            "#!/usr/bin/env bash\n"
            'case "$*" in *"$FAIL_PATTERN"*)\n'
            '  n="$(cat "${FAIL_COUNT:-/dev/null}" 2>/dev/null)"; n=$((${n:-0} + 1))\n'
            '  echo "${n}" > "${FAIL_COUNT:-/dev/null}"\n'
            '  if [ "${n}" -gt "${FAIL_AFTER:-0}" ]; then exit 1; fi ;;\n'
            "esac\n"
            f'exec "{real}" "$@"\n'
        )
        shim.chmod(0o755)

    def test_phantom_stop_with_a_bundled_non_governed_change_rebases(self) -> None:
        """A stopped commit that also carries a non-governed change continues."""
        self._stage_phantom_branch(bundle="helper.txt")
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        _git(self.target, "fetch", "-q", "origin")
        self.assertEqual(
            _git(self.target, "show", "origin/feature:helper.txt"), "helper.txt"
        )
        self.assertEqual(
            _git(self.target, "rev-list", "--count", "origin/main..origin/feature"),
            "3",
        )

    def test_phantom_reconcile_resolves_several_stops(self) -> None:
        """Two governed files that conflict at separate commits both resolve."""
        for name in ("AGENTS.md", "Architecture.md"):
            self._commit(self.other, name, "one\ntwo\n")
        _git(self.other, "push", "-q", "origin", "main")
        _git(self.target, "fetch", "-q", "origin")
        _git(self.target, "rebase", "-q", "origin/main")
        self._commit(self.target, "AGENTS.md", "one\nA\ntwo\n")
        self._commit(self.target, "Architecture.md", "one\nB\ntwo\n")
        self._commit(self.target, "AGENTS.md", "one\ntwo\n")
        self._commit(self.target, "Architecture.md", "one\ntwo\n")
        _git(self.target, "push", "-q", "--force", "origin", "feature")
        for name in ("AGENTS.md", "Architecture.md"):
            self._commit(self.other, name, "one\nmain\ntwo\n")
        _git(self.other, "push", "-q", "origin", "main")
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        _git(self.target, "fetch", "-q", "origin")
        self.assertEqual(
            _git(self.target, "rev-list", "--count", "origin/main..origin/feature"),
            "5",
        )
        self.assertEqual(
            _git(self.target, "diff", "--name-only", "origin/main", "origin/feature"),
            "feature.txt",
        )

    def test_phantom_reconcile_keeps_author_and_message(self) -> None:
        """A reconciled commit keeps its author, date and message, no trailer."""
        self._stage_phantom_branch()
        fmt = "%an <%ae> %ad%n%B"
        before = _git(self.target, "log", "--format=" + fmt, "origin/main..HEAD")
        result = self._run(
            GIT_COMMITTER_NAME="Sync Bot", GIT_COMMITTER_EMAIL="bot@example.com"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        _git(self.target, "fetch", "-q", "origin")
        log = _git(self.target, "log", "--format=" + fmt, "origin/main..origin/feature")
        self.assertNotIn("Conflicts", log)
        self.assertNotIn(
            "Sync Bot",
            _git(self.target, "log", "--format=%an", "origin/main..origin/feature"),
        )
        for line in before.splitlines():
            self.assertIn(line, log)

    def test_phantom_reconcile_removes_a_path_the_base_deleted(self) -> None:
        """A governed path the base deleted is removed, not restored."""
        self._stage_phantom_branch(
            intermediate="base rule 1\nintermediate\n", base_deletes=True
        )
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        _git(self.target, "fetch", "-q", "origin")
        self.assertEqual(
            _git(self.target, "diff", "--name-only", "origin/main", "origin/feature"),
            "feature.txt",
        )
        self.assertEqual(
            _git(self.target, "rev-list", "--count", "origin/main..origin/feature"),
            "3",
        )

    def test_phantom_reconcile_wrong_commit_count_restores_head(self) -> None:
        """A rebase whose commit count cannot be proven is not published."""
        self._stage_phantom_branch()
        self._shim_git()
        self._record_before()
        result = self._run(
            FAIL_PATTERN="rev-list --count refs/remotes/origin/main..HEAD"
        )
        self._assert_aborted_unpublished(result, "commits instead of")

    def test_phantom_reconcile_unreadable_branch_tip_count_restores_head(
        self,
    ) -> None:
        """A branch commit count that cannot be read is not proven, so not published."""
        self._stage_phantom_branch()
        self._shim_git()
        self._record_before()
        result = self._run(
            FAIL_PATTERN=f"rev-list --count refs/remotes/origin/main..{self.before_head}",
            FAIL_AFTER="1",
            FAIL_COUNT=str(Path(self._tmp.name) / "fail-count"),
        )
        self._assert_aborted_unpublished(result, "commits instead of an unknown number")

    def test_unreadable_pass_start_head_fails_closed(self) -> None:
        """A HEAD that cannot be read before the rebase is not published."""
        self._stage_phantom_branch()
        self._shim_git()
        self._record_before()
        result = self._run(
            FAIL_PATTERN="rev-parse HEAD",
            FAIL_AFTER="1",
            FAIL_COUNT=str(Path(self._tmp.name) / "fail-count"),
        )
        self._assert_aborted_unpublished(result, "Cannot read the HEAD")

    def test_phantom_reconcile_runs_no_commit_hooks(self) -> None:
        """No failing commit hook of the checkout runs for reconciled commits."""
        self._stage_phantom_branch()
        ran = Path(self._tmp.name) / "hooks-ran"
        for name in (
            "pre-commit",
            "prepare-commit-msg",
            "commit-msg",
            "post-commit",
            "post-checkout",
        ):
            hook = self.target / ".git" / "hooks" / name
            hook.write_text(f"#!/bin/sh\necho {name} >> '{ran}'\nexit 1\n")
            hook.chmod(0o755)
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(ran.exists(), ran.read_text() if ran.exists() else "")

    def test_phantom_reconcile_keeps_an_empty_commit_message(self) -> None:
        """A reconciled commit with an empty message replays as rebase does."""
        self._stage_phantom_branch(message="")
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        _git(self.target, "fetch", "-q", "origin")
        self.assertEqual(
            _git(self.target, "rev-list", "--count", "origin/main..origin/feature"),
            "3",
        )

    def test_phantom_reconcile_log_folds_line_breaks_in_file_names(self) -> None:
        """A governed file name with a newline cannot forge a workflow command."""
        self._stage_phantom_branch("docs/evil\n::error::spoof.md")
        result = self._run(GITHUB_ACTIONS="true")
        self.assertEqual(result.returncode, 0, result.stderr)
        notices = [
            line
            for line in result.stdout.splitlines()
            if "kept the base version" in line
        ]
        self.assertEqual(len(notices), 1, result.stdout)
        self.assertIn("spoof.md", notices[0])
        for line in result.stdout.splitlines():
            self.assertFalse(line.startswith("::error::"), line)

    def _assert_aborted_unpublished(
        self, result: subprocess.CompletedProcess[str], message: str
    ) -> None:
        """Assert a failed run that names message and leaves everything as is."""
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(message, result.stderr)
        self.assertEqual(_git(self.origin, "rev-parse", "feature"), self.before_remote)
        self.assertEqual(_git(self.target, "rev-parse", "HEAD"), self.before_head)
        self.assertFalse((self.target / ".git" / "rebase-merge").exists())
        self.assertFalse(self.marker.exists(), "upstream script must not run")
        self.assertEqual(self._handoff_comments(), [])
        self.assertEqual(self._handoff_labels(), [])

    def _record_before(self) -> None:
        """Record the remote branch and the checkout before a run."""
        self.before_remote = _git(self.origin, "rev-parse", "feature")
        self.before_head = _git(self.target, "rev-parse", "HEAD")

    def test_phantom_reconcile_unreadable_net_diff_restores_head(self) -> None:
        """An unreadable post-rebase net diff stops the run fail-closed."""
        self._stage_phantom_branch()
        self._shim_git()
        self._record_before()
        result = self._run(
            FAIL_PATTERN="diff -z --no-renames --name-only refs/remotes/origin/main HEAD"
        )
        self._assert_aborted_unpublished(result, "the conflict is treated as governed")

    def test_phantom_reconcile_failed_continue_is_logged_once(self) -> None:
        """A continue that fails without a new stop is logged, then fails closed."""
        self._stage_phantom_branch()
        self._shim_git()
        self._record_before()
        result = self._run(FAIL_PATTERN="rebase --continue")
        self._assert_aborted_unpublished(result, "the conflict is treated as governed")
        lines = [
            line
            for line in result.stderr.splitlines()
            if "Cannot continue the rebase" in line
        ]
        self.assertEqual(len(lines), 1, result.stderr)
        self.assertIn("git printed no reason", lines[0])
        self.assertLess(
            result.stderr.index("Cannot continue the rebase"),
            result.stderr.index("treated as governed"),
        )

    def test_phantom_reconcile_with_a_later_clean_governed_change_aborts(
        self,
    ) -> None:
        """A later commit that cleanly nets a governed change is not published."""
        self._stage_phantom_branch()
        self._append_feature_commit("docs/spec.md", "feature spec\n")
        self._record_before()
        result = self._run()
        self._assert_aborted_unpublished(
            result, "the rebased branch changes governed paths: docs/spec.md"
        )

    def test_phantom_stop_with_a_bundled_governed_change_aborts(self) -> None:
        """A phantom stop commit that also nets a governed change aborts."""
        self._stage_phantom_branch(bundle="docs/bundled.md")
        self._record_before()
        result = self._run()
        self._assert_aborted_unpublished(
            result, "the rebased branch changes governed paths: docs/bundled.md"
        )

    def test_phantom_reconcile_then_non_governed_conflict_does_not_hand_off(
        self,
    ) -> None:
        """A non-governed stop after reconciled stops aborts without a handoff."""
        self._stage_phantom_branch()
        self._make_conflict("code.py")
        self._record_before()
        result = self._run()
        self._assert_aborted_unpublished(
            result, "A handoff would replay the governed conflicts"
        )
        self.assertIn("(AGENTS.md)", result.stderr)

    def test_rename_delete_conflict_on_a_governed_target_aborts(self) -> None:
        """A path that the base renamed and the branch deleted is not phantom."""
        draft = "line 1\nline 2\nline 3\nline 4\nline 5\n"
        self._commit(self.other, "docs/draft.md", draft)
        _git(self.other, "push", "-q", "origin", "main")
        _git(self.target, "fetch", "-q", "origin")
        _git(self.target, "rebase", "-q", "origin/main")
        _git(self.target, "rm", "-q", "docs/draft.md")
        _git(self.target, "commit", "-q", "-m", "delete draft")
        _git(self.target, "push", "-q", "--force", "origin", "feature")
        _git(self.other, "mv", "docs/draft.md", "docs/guide.md")
        _git(self.other, "commit", "-q", "-m", "rename draft")
        _git(self.other, "push", "-q", "origin", "main")
        self._record_before()
        result = self._run()
        self._assert_aborted_unpublished(
            result, "conflicts in governed paths: docs/guide.md"
        )

    def test_phantom_reconcile_then_second_sync_conflict_does_not_hand_off(
        self,
    ) -> None:
        """A non-governed stop in the second sync, after a reconciled first, aborts."""
        self._stage_phantom_branch()
        self._append_feature_commit("code.py", "feature code\n")
        self._record_before()
        result = self._run(
            STUB_ADVANCE_CONFLICT=str(self.other),
            STUB_ADVANCE_CONFLICT_FILE="code.py",
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("A handoff would replay the governed conflicts", result.stderr)
        self.assertEqual(_git(self.origin, "rev-parse", "feature"), self.before_remote)
        self.assertEqual(_git(self.target, "rev-parse", "HEAD"), self.before_head)
        self.assertFalse((self.target / ".git" / "rebase-merge").exists())
        self.assertEqual(self._handoff_comments(), [])
        self.assertEqual(self._handoff_labels(), [])

    def test_phantom_reconcile_then_clean_second_rebase_is_verified(self) -> None:
        """A clean second rebase that drops base governed content is not published."""
        self._stage_phantom_branch()
        self._commit(self.target, "docs/rules.md", "conflicting main version\n")
        _git(self.target, "rm", "-q", "docs/rules.md")
        _git(self.target, "commit", "-q", "-m", "remove rules")
        _git(self.target, "push", "-q", "--force", "origin", "feature")
        self._record_before()
        result = self._run(
            STUB_ADVANCE_CONFLICT=str(self.other),
            STUB_ADVANCE_CONFLICT_FILE="docs/rules.md",
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(
            "the rebased branch changes governed paths: docs/rules.md", result.stderr
        )
        self.assertEqual(_git(self.origin, "rev-parse", "feature"), self.before_remote)
        self.assertEqual(_git(self.target, "rev-parse", "HEAD"), self.before_head)
        self.assertEqual(self._handoff_comments(), [])

    def test_phantom_reconcile_then_moved_base_publishes(self) -> None:
        """A base that the upstream script moves under a reconciled branch syncs."""
        self._stage_phantom_branch()
        result = self._run(STUB_ADVANCE=str(self.other))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("moved while the upstream script ran", result.stdout)
        _git(self.target, "fetch", "-q", "origin")
        self.assertEqual(
            _git(self.target, "diff", "--name-only", "origin/main", "origin/feature"),
            "feature.txt",
        )
        self.assertEqual(
            _git(self.target, "rev-list", "--count", "origin/main..origin/feature"),
            "3",
        )

    def test_phantom_reconcile_keeps_message_bytes(self) -> None:
        """A reconciled commit keeps blank runs and trailing spaces of its message."""
        message = "subject\n\n\n\nbody  \n\n   \nend"
        self._stage_phantom_branch(message=message)
        self.assertEqual(
            _git(self.target, "log", "-1", "--format=%B", "HEAD~1"), message
        )
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        _git(self.target, "fetch", "-q", "origin")
        self.assertEqual(
            _git(self.target, "log", "-1", "--format=%B", "origin/feature~1"), message
        )

    def test_phantom_reconcile_unreadable_base_path_is_not_removed(self) -> None:
        """A base path that cannot be read fails closed instead of being removed."""
        self._stage_phantom_branch()
        self._shim_git()
        self._record_before()
        result = self._run(FAIL_PATTERN="ls-tree -r --name-only -z refs/remotes")
        self._assert_aborted_unpublished(result, "Cannot read AGENTS.md in origin/main")

    def test_phantom_reconcile_log_folds_control_bytes_in_file_names(self) -> None:
        """An escape byte in a governed file name cannot reach the log."""
        self._stage_phantom_branch("docs/evil\x1b[31m.md")
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("\x1b", result.stdout)
        self.assertIn("evil [31m.md", result.stdout)

    def test_unreadable_fork_point_aborts_fail_closed(self) -> None:
        """An unreadable net diff keeps the governed abort."""
        self._stage_phantom_branch()
        self._shim_git()
        self._record_before()
        result = self._run(FAIL_PATTERN="merge-base refs/remotes/origin/main")
        self._assert_aborted_unpublished(result, "governed")

    def test_phantom_stop_mixed_with_a_non_governed_conflict_aborts(self) -> None:
        """A stop that also conflicts outside governed paths still aborts."""
        self._commit(self.other, "AGENTS.md", "one\ntwo\n")
        self._commit(self.other, "code.py", "one\ntwo\n")
        _git(self.other, "push", "-q", "origin", "main")
        _git(self.target, "fetch", "-q", "origin")
        _git(self.target, "rebase", "-q", "origin/main")
        (self.target / "AGENTS.md").write_text("one\nA\ntwo\n")
        (self.target / "code.py").write_text("one\nfeature\ntwo\n")
        _git(self.target, "add", "AGENTS.md", "code.py")
        _git(self.target, "commit", "-q", "-m", "mixed")
        self._commit(self.target, "AGENTS.md", "one\ntwo\n")
        _git(self.target, "push", "-q", "--force", "origin", "feature")
        for name in ("AGENTS.md", "code.py"):
            self._commit(self.other, name, "one\nmain\ntwo\n")
        _git(self.other, "push", "-q", "origin", "main")
        self._record_before()
        result = self._run()
        self._assert_aborted_unpublished(result, "governed")

    def test_governed_conflict_with_nonempty_net_diff_still_aborts(self) -> None:
        """A branch that nets a governed change keeps the fail-closed abort."""
        self._commit(self.other, "AGENTS.md", "base rule 1\nbase rule 2\n")
        _git(self.other, "push", "-q", "origin", "main")
        _git(self.target, "fetch", "-q", "origin")
        _git(self.target, "rebase", "-q", "origin/main")
        self._commit(self.target, "AGENTS.md", "base rule 1\nfeature rule\n")
        _git(self.target, "push", "-q", "--force", "origin", "feature")
        self._commit(self.other, "AGENTS.md", "base rule 1\nmain rule\n")
        _git(self.other, "push", "-q", "origin", "main")
        before_remote = _git(self.origin, "rev-parse", "feature")
        result = self._run()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("conflicts in governed paths: AGENTS.md", result.stderr)
        self.assertEqual(_git(self.origin, "rev-parse", "feature"), before_remote)
        self.assertFalse(self.marker.exists(), "upstream script must not run")

    def test_governed_exact_conflict_stops_the_run_without_pushing(self) -> None:
        """A conflict in an exactly governed path aborts before upstream runs."""
        self._make_conflict("AGENTS.md")
        before_remote = _git(self.origin, "rev-parse", "feature")
        before_head = _git(self.target, "rev-parse", "HEAD")
        result = self._run()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("governed", result.stderr)
        self.assertIn("AGENTS.md", result.stderr)
        self.assertEqual(_git(self.origin, "rev-parse", "feature"), before_remote)
        self.assertEqual(_git(self.target, "rev-parse", "HEAD"), before_head)
        self.assertFalse(self.marker.exists(), "upstream script must not run")
        self.assertEqual(self._handoff_comments(), [])
        self.assertEqual(self._handoff_labels(), [])

    def test_rename_of_governed_path_conflict_aborts_as_governed(self) -> None:
        """A rename conflict that deletes a governed path aborts as governed."""
        self._commit(self.other, "docs/guide.md", "guide base\n")
        _git(self.other, "push", "-q", "origin", "main")
        _git(self.target, "fetch", "-q", "origin")
        _git(self.target, "rebase", "-q", "origin/main")
        _git(self.target, "push", "-q", "--force", "origin", "feature")
        scripts_dir = self.target / "scripts"
        scripts_dir.mkdir()
        _git(self.target, "mv", "docs/guide.md", "scripts/guide.md")
        (self.target / "scripts" / "guide.md").write_text("feature version\n")
        _git(self.target, "add", "scripts/guide.md")
        _git(self.target, "commit", "-q", "-m", "rename and change guide.md")
        _git(self.target, "push", "-q", "origin", "feature")
        (self.other / "docs" / "guide.md").write_text("guide main version\n")
        _git(self.other, "add", "docs/guide.md")
        _git(self.other, "commit", "-q", "-m", "modify guide.md")
        _git(self.other, "push", "-q", "origin", "main")
        before_remote = _git(self.origin, "rev-parse", "feature")
        before_head = _git(self.target, "rev-parse", "HEAD")
        result = self._run()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("governed", result.stderr)
        self.assertIn("docs/guide.md", result.stderr)
        self.assertFalse(self.marker.exists(), "upstream script must not run")
        self.assertEqual(_git(self.origin, "rev-parse", "feature"), before_remote)
        self.assertEqual(_git(self.target, "rev-parse", "HEAD"), before_head)
        self.assertEqual(self._handoff_comments(), [])
        self.assertEqual(self._handoff_labels(), [])

    def test_stopped_commit_touches_a_governed_path(self) -> None:
        """The commit being applied can touch a governed path itself."""
        self._commit(self.other, "docs/guide.md", "guide base\n")
        _git(self.other, "push", "-q", "origin", "main")
        _git(self.target, "fetch", "-q", "origin")
        _git(self.target, "rebase", "-q", "origin/main")
        _git(self.target, "push", "-q", "--force", "origin", "feature")
        scripts_dir = self.target / "scripts"
        scripts_dir.mkdir()
        _git(self.target, "mv", "docs/guide.md", "scripts/guide.md")
        (self.target / "other.txt").write_text("feature version\n")
        _git(self.target, "add", "other.txt")
        _git(self.target, "commit", "-q", "-m", "rename guide.md and add other.txt")
        _git(self.target, "push", "-q", "origin", "feature")
        self._commit(self.other, "other.txt", "main version\n")
        _git(self.other, "push", "-q", "origin", "main")
        before_remote = _git(self.origin, "rev-parse", "feature")
        before_head = _git(self.target, "rev-parse", "HEAD")
        result = self._run()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("governed", result.stderr)
        self.assertIn("docs/guide.md", result.stderr)
        self.assertFalse(self.marker.exists(), "upstream script must not run")
        self.assertEqual(_git(self.origin, "rev-parse", "feature"), before_remote)
        self.assertEqual(_git(self.target, "rev-parse", "HEAD"), before_head)
        self.assertEqual(self._handoff_comments(), [])
        self.assertEqual(self._handoff_labels(), [])

    def test_first_conflict_handoff_recovers_to_attempt_one(self) -> None:
        """The record-time recheck still yields attempt 1 of 3, once."""
        self._make_conflict("feature.txt")
        stub_log = Path(self._tmp.name) / "stub-log"
        result = self._run(
            STUB_ADVANCE_CONFLICT=str(self.other),
            STUB_ADVANCE_CONFLICT_FILE="feature.txt",
            STUB_LOG=str(stub_log),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(stub_log.read_text().splitlines(), ["run"])
        comments = self._handoff_comments()
        self.assertEqual(len(comments), 1)
        self.assertIn("attempt 1 of 3", comments[0])
        self.assertEqual(self._handoff_labels(), ["needs-human"])

    def test_forge_state_rechecked_before_recording_handoff(self) -> None:
        """A forge MERGEABLE at record time stops the handoff."""
        self._make_conflict("feature.txt")
        stub_log = Path(self._tmp.name) / "stub-log"
        before_remote = _git(self.origin, "rev-parse", "feature")
        before_head = _git(self.target, "rev-parse", "HEAD")
        self._seed_json_fixture(f"mergeable_{PR_NUMBER}", ["CONFLICTING", "MERGEABLE"])
        result = self._run(
            STUB_ADVANCE_CONFLICT=str(self.other),
            STUB_ADVANCE_CONFLICT_FILE="feature.txt",
            STUB_LOG=str(stub_log),
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("MERGEABLE", result.stderr)
        self.assertIn("rebase-pr", result.stderr)
        self.assertEqual(stub_log.read_text().splitlines(), ["run"])
        self.assertEqual(_git(self.origin, "rev-parse", "feature"), before_remote)
        self.assertEqual(_git(self.target, "rev-parse", "HEAD"), before_head)
        self.assertEqual(self._handoff_comments(), [])
        self.assertEqual(self._handoff_labels(), [])

    def test_forge_base_ref_mismatch_stops_the_handoff(self) -> None:
        """A retargeted pull request is not reconciled by this run."""
        self._make_conflict("feature.txt")
        before_remote = _git(self.origin, "rev-parse", "feature")
        before_head = _git(self.target, "rev-parse", "HEAD")
        self._seed_json_fixture(f"base_ref_name_{PR_NUMBER}", "develop")
        result = self._run()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("develop", result.stderr)
        self.assertIn("main", result.stderr)
        self.assertIn("rebase-pr", result.stderr)
        self.assertFalse(self.marker.exists(), "upstream script must not run")
        self.assertEqual(_git(self.origin, "rev-parse", "feature"), before_remote)
        self.assertEqual(_git(self.target, "rev-parse", "HEAD"), before_head)
        self.assertEqual(self._handoff_comments(), [])
        self.assertEqual(self._handoff_labels(), [])

    def test_upstream_moved_base_conflicts_on_a_governed_path(self) -> None:
        """A governed conflict after upstream moved the base stops the run."""
        # Build the PR branch on top of the base so the replay order is
        # docs/guide.md first, then the feature.txt conflict commit.
        _git(self.target, "fetch", "-q", "origin")
        _git(self.target, "checkout", "-q", "-b", "pr-branch", "origin/main")
        self._commit(self.target, "docs/guide.md", "feature docs\n")
        self._commit(self.target, "feature.txt", "feature feature.txt\n")
        _git(self.target, "push", "-q", "origin", "pr-branch")
        self._commit(self.other, "feature.txt", "main feature.txt\n")
        _git(self.other, "push", "-q", "origin", "main")
        before_remote = _git(self.origin, "rev-parse", "pr-branch")
        before_head = _git(self.target, "rev-parse", "HEAD")
        stub_log = Path(self._tmp.name) / "stub-log"
        result = self._run(
            STUB_ADVANCE_CONFLICT=str(self.other),
            STUB_ADVANCE_CONFLICT_FILE="docs/guide.md",
            STUB_LOG=str(stub_log),
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("governed", result.stderr)
        self.assertEqual(stub_log.read_text().splitlines(), ["run"])
        self.assertEqual(_git(self.origin, "rev-parse", "pr-branch"), before_remote)
        self.assertEqual(_git(self.target, "rev-parse", "HEAD"), before_head)
        self.assertEqual(self._handoff_comments(), [])
        self.assertEqual(self._handoff_labels(), [])

    def test_later_conflicting_commit_touches_a_governed_path(self) -> None:
        """A governed path in a later rebase commit blocks the handoff."""
        self._make_conflict("feature.txt")
        self._append_feature_commit("docs/guide.md", "feature docs\n")
        before_remote = _git(self.origin, "rev-parse", "feature")
        before_head = _git(self.target, "rev-parse", "HEAD")
        result = self._run()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("governed", result.stderr)
        self.assertIn("docs/guide.md", result.stderr)
        self.assertFalse(self.marker.exists(), "upstream script must not run")
        self.assertEqual(_git(self.origin, "rev-parse", "feature"), before_remote)
        self.assertEqual(_git(self.target, "rev-parse", "HEAD"), before_head)
        self.assertEqual(self._handoff_comments(), [])
        self.assertEqual(self._handoff_labels(), [])

    def test_later_conflicting_commit_touches_only_non_governed_paths(self) -> None:
        """A later commit outside governed paths still hands off."""
        self._make_conflict("feature.txt")
        self._append_feature_commit("other.txt", "other\n")
        before_remote = _git(self.origin, "rev-parse", "feature")
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.marker.exists(), "upstream script did not run")
        self.assertEqual(_git(self.origin, "rev-parse", "feature"), before_remote)
        comments = self._handoff_comments()
        self.assertEqual(len(comments), 1)
        self.assertIn("attempt 1 of 3", comments[0])
        self.assertEqual(self._handoff_labels(), ["needs-human"])

    def test_non_governed_conflict_hands_off_to_the_fix_agent(self) -> None:
        """A conflict outside governed paths is handed to the fix agent."""
        self._make_conflict("feature.txt")
        before_remote = _git(self.origin, "rev-parse", "feature")
        before_head = _git(self.target, "rev-parse", "HEAD")
        base_sha = _git(self.origin, "rev-parse", "main")
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.marker.exists(), "upstream script did not run")
        self.assertEqual(_git(self.origin, "rev-parse", "feature"), before_remote)
        self.assertEqual(_git(self.target, "rev-parse", "HEAD"), before_head)
        self.assertEqual(self._handoff_labels(), ["needs-human"])
        comments = self._handoff_comments()
        self.assertEqual(len(comments), 1)
        self.assertIn("attempt 1 of 3", comments[0])
        self.assertIn(base_sha, comments[0])
        self.assertIn("rebase-pr", comments[0])
        self.assertEqual(
            _git(self.target, "rev-list", "--merges", "origin/main..origin/feature"), ""
        )
        self.assertNotIn("dummy-token", result.stdout + result.stderr)

    def test_second_non_governed_conflict_records_attempt_two_of_three(self) -> None:
        """Each handoff run posts one comment; the second run is attempt 2."""
        self._make_conflict("feature.txt")
        first = self._run()
        self.assertEqual(first.returncode, 0, first.stderr)
        self.marker.unlink()
        second = self._run()
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertTrue(self.marker.exists(), "upstream script did not run")
        comments = self._handoff_comments()
        self.assertEqual(len(comments), 2)
        self.assertIn("attempt 1 of 3", comments[0])
        self.assertIn("attempt 2 of 3", comments[1])

    def test_handoff_count_sums_matching_comment_lines(self) -> None:
        """The count reads one line per matching comment across pages."""
        self._make_conflict("feature.txt")
        self._seed_json_fixture(
            f"comments_{PR_NUMBER}",
            [
                {"body": "an unrelated comment"},
                {"body": "quoted: <!-- protobot:fix-handoff --> not a handoff"},
                {"body": "<!-- protobot:fix-handoff --> attempt 1"},
                {"body": "<!-- protobot:fix-handoff --> attempt 2"},
            ],
        )
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("attempt 3 of 3", self._handoff_comments()[-1])

    def test_handoff_cap_blocks_the_run_before_upstream(self) -> None:
        """At the cap, the run fails closed and records no new handoff."""
        self._make_conflict("feature.txt")
        before_remote = _git(self.origin, "rev-parse", "feature")
        first = self._run(FIX_HANDOFF_CAP="1")
        self.assertEqual(first.returncode, 0, first.stderr)
        self.marker.unlink()
        second = self._run(FIX_HANDOFF_CAP="1")
        self.assertNotEqual(second.returncode, 0)
        self.assertIn("cap of 1", second.stderr)
        self.assertIn("rebase-pr", second.stderr)
        self.assertFalse(
            self.marker.exists(), "upstream script must not run at the cap"
        )
        self.assertEqual(len(self._handoff_comments()), 1)
        self.assertEqual(_git(self.origin, "rev-parse", "feature"), before_remote)
        self.assertNotIn("dummy-token", second.stdout + second.stderr)

    def test_invalid_handoff_cap_fails_closed(self) -> None:
        """An invalid FIX_HANDOFF_CAP fails the handoff and records nothing."""
        self._make_conflict("feature.txt")
        for value in ("abc", "0", "07", "1001", "18446744073709551617"):
            with self.subTest(value=value):
                self.marker.unlink(missing_ok=True)
                result = self._run(FIX_HANDOFF_CAP=value)
                self.assertNotEqual(result.returncode, 0, result.stderr)
                self.assertIn(
                    "FIX_HANDOFF_CAP must be a plain positive integer at most 1000",
                    result.stderr,
                )
                self.assertFalse(self.marker.exists(), "upstream script must not run")

    def test_upstream_failure_on_a_handoff_records_nothing(self) -> None:
        """An upstream failure on a handoff stops the run without recording it."""
        self._make_conflict("feature.txt")
        before_remote = _git(self.origin, "rev-parse", "feature")
        before_head = _git(self.target, "rev-parse", "HEAD")
        result = self._run(STUB_EXIT="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue(self.marker.exists(), "upstream script did not run")
        self.assertIn("stub upstream failure", result.stderr)
        self.assertEqual(self._handoff_comments(), [])
        self.assertEqual(self._handoff_labels(), [])
        self.assertEqual(_git(self.origin, "rev-parse", "feature"), before_remote)
        self.assertEqual(_git(self.target, "rev-parse", "HEAD"), before_head)
        self.assertNotIn("dummy-token", result.stdout + result.stderr)

    def _stage_default_layout(self) -> Path:
        """Stage the .fullsend/scripts + .fullsend/harness layout.

        Return the staged wrapper path. The staged copy carries the same
        pinned-upstream substitution as self.wrapper.
        """
        layout = Path(self._tmp.name) / ".fullsend"
        scripts_dir = layout / "scripts"
        harness_dir = layout / "harness"
        scripts_dir.mkdir(parents=True)
        harness_dir.mkdir(parents=True)
        (harness_dir / "review.yaml").write_text(
            (REPO_ROOT / ".fullsend" / "harness" / "review.yaml").read_text()
        )
        staged = self._wrapper_with_hash(
            hashlib.sha256(STUB_UPSTREAM.encode()).hexdigest()
        )
        default_wrapper = scripts_dir / "wrapper.sh"
        default_wrapper.write_text(staged.read_text())
        return default_wrapper

    def test_default_governed_paths_file_resolves_next_to_the_wrapper(self) -> None:
        """Without the override, the wrapper reads ../harness/review.yaml."""
        self.wrapper = self._stage_default_layout()
        self.env.pop("REVIEW_PROTECTED_PATHS_FILE")
        self._make_conflict("feature.txt")
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        comments = self._handoff_comments()
        self.assertEqual(len(comments), 1)
        self.assertIn("rebase-pr", comments[0])

    def test_default_governed_paths_file_resolves_with_relative_script_path(
        self,
    ) -> None:
        """The default resolution works when bash gets a relative script path."""
        default_wrapper = self._stage_default_layout()
        self.env.pop("REVIEW_PROTECTED_PATHS_FILE")
        self._make_conflict("feature.txt")
        result = subprocess.run(
            [self.SHELL, default_wrapper.name],
            cwd=default_wrapper.parent,
            env=self.env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self._handoff_comments()), 1)

    def test_decoy_comment_is_not_read_as_governed_paths(self) -> None:
        """A comment that names the key does not become the governed set."""
        review = Path(self._tmp.name) / "review.yaml"
        review.write_text(
            '# REVIEW_PROTECTED_PATHS: "feature.txt"\n'
            + (REPO_ROOT / ".fullsend" / "harness" / "review.yaml").read_text()
        )
        self._make_conflict("feature.txt")
        result = self._run(REVIEW_PROTECTED_PATHS_FILE=str(review))
        self.assertEqual(result.returncode, 0, result.stderr)
        comments = self._handoff_comments()
        self.assertEqual(len(comments), 1)
        self.assertIn("rebase-pr", comments[0])

    def test_second_rebase_governed_conflict_aborts_without_handoff(self) -> None:
        """A governed conflict in the second sync aborts and restores HEAD."""
        self._commit(self.target, "docs/guide.md", "feature docs\n")
        _git(self.target, "push", "-q", "origin", "feature")
        before_remote = _git(self.origin, "rev-parse", "feature")
        before_head = _git(self.target, "rev-parse", "HEAD")
        stub_log = Path(self._tmp.name) / "stub-log"
        result = self._run(
            STUB_ADVANCE_CONFLICT=str(self.other),
            STUB_ADVANCE_CONFLICT_FILE="docs/guide.md",
            STUB_LOG=str(stub_log),
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("governed", result.stderr)
        self.assertIn("docs/guide.md", result.stderr)
        self.assertEqual(stub_log.read_text().splitlines(), ["run"])
        self.assertEqual(self._handoff_comments(), [])
        self.assertEqual(self._handoff_labels(), [])
        self.assertEqual(_git(self.origin, "rev-parse", "feature"), before_remote)
        self.assertEqual(_git(self.target, "rev-parse", "HEAD"), before_head)

    def test_missing_review_config_fails_closed_on_conflict(self) -> None:
        """A missing governed-paths file treats the conflict as governed."""
        self._make_conflict("feature.txt")
        before_remote = _git(self.origin, "rev-parse", "feature")
        before_head = _git(self.target, "rev-parse", "HEAD")
        result = self._run(
            REVIEW_PROTECTED_PATHS_FILE=str(Path(self._tmp.name) / "nonexistent.yaml")
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("governed paths", result.stderr)
        self.assertFalse(self.marker.exists(), "upstream script must not run")
        self.assertEqual(_git(self.origin, "rev-parse", "feature"), before_remote)
        self.assertEqual(_git(self.target, "rev-parse", "HEAD"), before_head)
        self.assertEqual(self._handoff_comments(), [])
        self.assertEqual(self._handoff_labels(), [])

    def test_non_ascii_governed_path_conflict_aborts_as_governed(self) -> None:
        """A non-ASCII governed path is read raw and matched, not quoted away."""
        self._make_conflict("docs/café.md")
        before_remote = _git(self.origin, "rev-parse", "feature")
        before_head = _git(self.target, "rev-parse", "HEAD")
        result = self._run()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("governed", result.stderr)
        self.assertIn("docs/", result.stderr)
        self.assertFalse(self.marker.exists(), "upstream script must not run")
        self.assertEqual(_git(self.origin, "rev-parse", "feature"), before_remote)
        self.assertEqual(_git(self.target, "rev-parse", "HEAD"), before_head)
        self.assertEqual(self._handoff_comments(), [])
        self.assertEqual(self._handoff_labels(), [])

    def test_conflict_with_unreadable_unmerged_set_fails_closed(self) -> None:
        """A git diff failure on the conflict set treats the conflict as governed."""
        self._make_conflict("feature.txt")
        bin_dir = Path(self._tmp.name) / "bin"
        (bin_dir / "git").unlink()
        (bin_dir / "git").write_text(FAKE_GIT_DIFF_FAIL)
        (bin_dir / "git").chmod(0o755)
        before_remote = _git(self.origin, "rev-parse", "feature")
        before_head = _git(self.target, "rev-parse", "HEAD")
        result = self._run(REAL_GIT=host_tool.require_host_binary("git"))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("governed", result.stderr)
        self.assertFalse(self.marker.exists(), "upstream script must not run")
        self.assertEqual(_git(self.origin, "rev-parse", "feature"), before_remote)
        self.assertEqual(_git(self.target, "rev-parse", "HEAD"), before_head)
        self.assertEqual(self._handoff_comments(), [])
        self.assertEqual(self._handoff_labels(), [])

    def test_rebase_abort_failure_stops_the_run(self) -> None:
        """An abort the wrapper cannot complete stops the run before upstream."""
        self._make_conflict("feature.txt")
        bin_dir = Path(self._tmp.name) / "bin"
        (bin_dir / "git").unlink()
        (bin_dir / "git").write_text(FAKE_GIT_ABORT_FAIL)
        (bin_dir / "git").chmod(0o755)
        before_remote = _git(self.origin, "rev-parse", "feature")
        result = self._run(REAL_GIT=host_tool.require_host_binary("git"))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Could not abort the rebase", result.stderr)
        self.assertFalse(self.marker.exists(), "upstream script must not run")
        self.assertEqual(_git(self.origin, "rev-parse", "feature"), before_remote)
        self.assertEqual(self._handoff_comments(), [])
        self.assertEqual(self._handoff_labels(), [])

    def test_empty_conflict_set_fails_closed(self) -> None:
        """An empty unmerged set cannot prove there is no governed path."""
        self._make_conflict("feature.txt")
        bin_dir = Path(self._tmp.name) / "bin"
        (bin_dir / "git").unlink()
        (bin_dir / "git").write_text(FAKE_GIT_EMPTY_DIFF)
        (bin_dir / "git").chmod(0o755)
        before_remote = _git(self.origin, "rev-parse", "feature")
        before_head = _git(self.target, "rev-parse", "HEAD")
        result = self._run(REAL_GIT=host_tool.require_host_binary("git"))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Cannot determine the conflicting files", result.stderr)
        self.assertFalse(self.marker.exists(), "upstream script must not run")
        self.assertEqual(_git(self.origin, "rev-parse", "feature"), before_remote)
        self.assertEqual(_git(self.target, "rev-parse", "HEAD"), before_head)
        self.assertEqual(self._handoff_comments(), [])
        self.assertEqual(self._handoff_labels(), [])

    def test_flow_sequence_governed_paths_fails_closed(self) -> None:
        """A flow sequence is not a scalar and is rejected."""
        text = (REPO_ROOT / ".fullsend" / "harness" / "review.yaml").read_text()
        new_lines = []
        replaced = False
        for line in text.splitlines(keepends=True):
            if not replaced and line.lstrip().startswith("REVIEW_PROTECTED_PATHS:"):
                new_lines.append(
                    'REVIEW_PROTECTED_PATHS: [".claude/", "docs/", "AGENTS.md"]\n'
                )
                replaced = True
            else:
                new_lines.append(line)
        self.assertTrue(replaced, "anchored REVIEW_PROTECTED_PATHS line not found")
        review = Path(self._tmp.name) / "review.yaml"
        review.write_text("".join(new_lines))
        self._make_conflict("feature.txt")
        before_remote = _git(self.origin, "rev-parse", "feature")
        before_head = _git(self.target, "rev-parse", "HEAD")
        result = self._run(REVIEW_PROTECTED_PATHS_FILE=str(review))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("one double-quoted scalar", result.stderr)
        self.assertFalse(self.marker.exists(), "upstream script must not run")
        self.assertEqual(_git(self.origin, "rev-parse", "feature"), before_remote)
        self.assertEqual(_git(self.target, "rev-parse", "HEAD"), before_head)
        self.assertEqual(self._handoff_comments(), [])
        self.assertEqual(self._handoff_labels(), [])

    def test_handoff_log_folds_line_breaks_in_file_names(self) -> None:
        """A file name with a newline cannot start a second workflow command."""
        self._make_conflict("evil\n::error::spoof.txt")
        result = self._run(GITHUB_ACTIONS="true")
        self.assertEqual(result.returncode, 0, result.stderr)
        for line in result.stdout.splitlines():
            self.assertFalse(line.startswith("::error::"), line)
        self.assertEqual(len(self._handoff_comments()), 1)
        self.assertEqual(self._handoff_labels(), ["needs-human"])

    def test_missing_pr_number_on_a_non_governed_conflict_fails_closed(self) -> None:
        """A missing PR_NUMBER stops the handoff before upstream runs."""
        self._make_conflict("feature.txt")
        self.env.pop("PR_NUMBER")
        before_remote = _git(self.origin, "rev-parse", "feature")
        result = self._run()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("PR_NUMBER", result.stderr)
        self.assertFalse(self.marker.exists(), "upstream script must not run")
        self.assertEqual(_git(self.origin, "rev-parse", "feature"), before_remote)
        self.assertEqual(self._handoff_comments(), [])
        self.assertEqual(self._handoff_labels(), [])

    def test_handoff_count_failure_fails_before_upstream(self) -> None:
        """A failed comments count stops the handoff before upstream runs."""
        self._make_conflict("feature.txt")
        before_remote = _git(self.origin, "rev-parse", "feature")
        result = self._run(FAKE_GH_FAIL_COMMENTS="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("handoff comments", result.stderr)
        self.assertFalse(self.marker.exists(), "upstream script must not run")
        self.assertEqual(_git(self.origin, "rev-parse", "feature"), before_remote)
        self.assertEqual(self._handoff_comments(), [])
        self.assertEqual(self._handoff_labels(), [])

    def test_handoff_label_failure_records_no_comment(self) -> None:
        """A failed needs-human label stops the record before the comment."""
        self._make_conflict("feature.txt")
        before_remote = _git(self.origin, "rev-parse", "feature")
        before_head = _git(self.target, "rev-parse", "HEAD")
        self._seed_fixture("label_edit_fail", "")
        result = self._run()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("needs-human", result.stderr)
        self.assertTrue(self.marker.exists(), "upstream must run before the record")
        self.assertEqual(self._handoff_comments(), [])
        self.assertEqual(self._handoff_labels(), [])
        self.assertEqual(_git(self.origin, "rev-parse", "feature"), before_remote)
        self.assertEqual(_git(self.target, "rev-parse", "HEAD"), before_head)

    def test_handoff_comment_failure_rolls_back_the_label(self) -> None:
        """A failed comment POST removes the needs-human label again."""
        self._make_conflict("feature.txt")
        before_remote = _git(self.origin, "rev-parse", "feature")
        before_head = _git(self.target, "rev-parse", "HEAD")
        self._seed_fixture("comment_post_fail", "")
        result = self._run()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("removing the needs-human label", result.stderr)
        self.assertTrue(self.marker.exists(), "upstream must run before the record")
        self.assertEqual(self._handoff_comments(), [])
        self.assertEqual(self._handoff_labels(), [])
        self.assertEqual(_git(self.origin, "rev-parse", "feature"), before_remote)
        self.assertEqual(_git(self.target, "rev-parse", "HEAD"), before_head)

    def test_escape_sequence_in_governed_paths_fails_closed(self) -> None:
        """An escape sequence in the governed list is rejected."""
        text = (REPO_ROOT / ".fullsend" / "harness" / "review.yaml").read_text()
        new_lines = []
        replaced = False
        for line in text.splitlines(keepends=True):
            if not replaced and line.lstrip().startswith("REVIEW_PROTECTED_PATHS:"):
                new_lines.append('REVIEW_PROTECTED_PATHS: "\\x64ocs/,AGENTS.md"\n')
                replaced = True
            else:
                new_lines.append(line)
        self.assertTrue(replaced, "anchored REVIEW_PROTECTED_PATHS line not found")
        review = Path(self._tmp.name) / "review.yaml"
        review.write_text("".join(new_lines))
        self._make_conflict("docs/guide.md")
        before_remote = _git(self.origin, "rev-parse", "feature")
        before_head = _git(self.target, "rev-parse", "HEAD")
        result = self._run(REVIEW_PROTECTED_PATHS_FILE=str(review))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("backslash", result.stderr)
        self.assertFalse(self.marker.exists(), "upstream script must not run")
        self.assertEqual(_git(self.origin, "rev-parse", "feature"), before_remote)
        self.assertEqual(_git(self.target, "rev-parse", "HEAD"), before_head)
        self.assertEqual(self._handoff_comments(), [])
        self.assertEqual(self._handoff_labels(), [])

    def test_forge_mergeable_state_stops_the_handoff(self) -> None:
        """A forge MERGEABLE state blocks the handoff before upstream runs."""
        self._make_conflict("feature.txt")
        before_remote = _git(self.origin, "rev-parse", "feature")
        before_head = _git(self.target, "rev-parse", "HEAD")
        self._seed_json_fixture(f"mergeable_{PR_NUMBER}", "MERGEABLE")
        result = self._run()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("MERGEABLE", result.stderr)
        self.assertIn("rebase-pr", result.stderr)
        self.assertFalse(self.marker.exists(), "upstream script must not run")
        self.assertEqual(_git(self.origin, "rev-parse", "feature"), before_remote)
        self.assertEqual(_git(self.target, "rev-parse", "HEAD"), before_head)
        self.assertEqual(self._handoff_comments(), [])
        self.assertEqual(self._handoff_labels(), [])

    def test_forge_mergeable_read_failure_stops_the_handoff(self) -> None:
        """A failed forge state read fails closed before upstream runs."""
        self._make_conflict("feature.txt")
        before_remote = _git(self.origin, "rev-parse", "feature")
        self._seed_fixture("mergeable_view_fail", "")
        result = self._run()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("forge pr state", result.stderr)
        self.assertFalse(self.marker.exists(), "upstream script must not run")
        self.assertEqual(_git(self.origin, "rev-parse", "feature"), before_remote)
        self.assertEqual(self._handoff_comments(), [])
        self.assertEqual(self._handoff_labels(), [])

    def test_labels_read_failure_stops_the_record(self) -> None:
        """A failed labels read fails closed after upstream ran."""
        self._make_conflict("feature.txt")
        before_remote = _git(self.origin, "rev-parse", "feature")
        before_head = _git(self.target, "rev-parse", "HEAD")
        self._seed_fixture("labels_view_fail", "")
        result = self._run()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("labels of PR", result.stderr)
        self.assertTrue(self.marker.exists(), "upstream must run before the record")
        self.assertEqual(_git(self.origin, "rev-parse", "feature"), before_remote)
        self.assertEqual(_git(self.target, "rev-parse", "HEAD"), before_head)
        self.assertEqual(self._handoff_comments(), [])
        self.assertEqual(self._handoff_labels(), [])

    def test_preexisting_needs_human_label_is_preserved_on_comment_failure(
        self,
    ) -> None:
        """A preexisting needs-human label survives a failed handoff record."""
        self._make_conflict("feature.txt")
        before_remote = _git(self.origin, "rev-parse", "feature")
        before_head = _git(self.target, "rev-parse", "HEAD")
        self._seed_fixture(f"labels_{PR_NUMBER}", "needs-human")
        self._seed_fixture("comment_post_fail", "")
        result = self._run()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("already present", result.stderr)
        self.assertEqual(self._handoff_comments(), [])
        self.assertEqual(self._handoff_labels(), ["needs-human"])
        self.assertEqual(_git(self.origin, "rev-parse", "feature"), before_remote)
        self.assertEqual(_git(self.target, "rev-parse", "HEAD"), before_head)

    def test_handoff_comment_omits_conflicting_file_names(self) -> None:
        """Untrusted file names stay out of the comment; they stay in the log."""
        self._make_conflict("@org/team")
        before_remote = _git(self.origin, "rev-parse", "feature")
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("@org/team", result.stdout + result.stderr)
        comments = self._handoff_comments()
        self.assertEqual(len(comments), 1)
        self.assertNotIn("@org/team", comments[0])
        self.assertEqual(_git(self.origin, "rev-parse", "feature"), before_remote)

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

    def _assert_lease_failure_stays_one_workflow_command(self) -> None:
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

    def test_merge_queue_push_rejection_restores_head_and_exits_cleanly(self) -> None:
        """A push rejected with GH006 because the PR is queued is skipped cleanly."""
        _git(self.other, "checkout", "-q", "-b", "feature", "origin/feature")
        hook = self.target / ".git" / "hooks" / "pre-push"
        hook.write_text(
            "#!/usr/bin/env bash\n"
            "echo 'remote: error: GH006: Protected branch update failed for"
            " refs/heads/feature.' >&2\n"
            "echo 'remote: - A pull request for this branch has been added to"
            " a merge queue. Branches that are queued for merging cannot be"
            " updated.' >&2\n"
            "exit 1\n"
        )
        hook.chmod(0o755)
        before_head = _git(self.target, "rev-parse", "HEAD")
        before_remote = _git(self.origin, "rev-parse", "feature")
        prescript_output = Path(self._tmp.name) / "prescript_output.txt"
        self._seed_json_fixture(f"merge_queue_{PR_NUMBER}", ["false", "true"])
        result = self._run(
            GITHUB_ACTIONS="true",
            FULLSEND_PRESCRIPT_OUTPUT=str(prescript_output),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("locked in GitHub Merge Queue", result.stdout + result.stderr)
        self.assertNotIn("::error::", result.stderr)
        self.assertEqual(_git(self.target, "rev-parse", "HEAD"), before_head)
        self.assertEqual(_git(self.origin, "rev-parse", "feature"), before_remote)
        content = prescript_output.read_text()
        self.assertIn("skipped=true", content)

    def test_merge_queue_push_rejection_not_confirmed_by_forge_fails_closed(
        self,
    ) -> None:
        """A push rejection with merge-queue text fails closed if forge does not confirm merge queue."""
        _git(self.other, "checkout", "-q", "-b", "feature", "origin/feature")
        hook = self.target / ".git" / "hooks" / "pre-push"
        hook.write_text(
            "#!/usr/bin/env bash\n"
            "echo 'remote: error: GH006: Protected branch update failed for"
            " refs/heads/feature.' >&2\n"
            "echo 'remote: - A pull request for this branch has been added to"
            " a merge queue. Branches that are queued for merging cannot be"
            " updated.' >&2\n"
            "exit 1\n"
        )
        hook.chmod(0o755)
        prescript_output = Path(self._tmp.name) / "prescript_output.txt"
        result = self._run(
            GITHUB_ACTIONS="true",
            FULLSEND_PRESCRIPT_OUTPUT=str(prescript_output),
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Pushing the rebased feature failed", result.stderr)
        self.assertNotIn("locked in GitHub Merge Queue", result.stdout + result.stderr)
        self.assertFalse(prescript_output.exists())

    def test_unrelated_gh006_push_rejection_fails_closed(self) -> None:
        """An unrelated GH006 protected branch rejection is not treated as merge-queue skip."""
        _git(self.other, "checkout", "-q", "-b", "feature", "origin/feature")
        hook = self.target / ".git" / "hooks" / "pre-push"
        hook.write_text(
            "#!/usr/bin/env bash\n"
            "echo 'remote: error: GH006: Protected branch update failed for"
            " refs/heads/feature.' >&2\n"
            "echo 'remote: - Changes must be made through a pull request.' >&2\n"
            "exit 1\n"
        )
        hook.chmod(0o755)
        prescript_output = Path(self._tmp.name) / "prescript_output.txt"
        result = self._run(
            GITHUB_ACTIONS="true",
            FULLSEND_PRESCRIPT_OUTPUT=str(prescript_output),
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Pushing the rebased feature failed", result.stderr)
        self.assertNotIn("locked in GitHub Merge Queue", result.stdout + result.stderr)
        self.assertFalse(prescript_output.exists())

    def test_merge_queue_preflight_unexpected_token_count_logs_error_and_does_not_skip(
        self,
    ) -> None:
        """An unexpected token count in forge merge-queue state logs an error and does not skip."""
        self._seed_fixture(f"graphql_raw_{PR_NUMBER}", "OPEN")
        result = self._run(GITHUB_ACTIONS="true")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            "::error::Unexpected forge merge-queue state format", result.stderr
        )
        self.assertTrue(self.marker.exists(), "upstream script did not run")

    def test_merge_queue_preflight_skips_before_rebasing(self) -> None:
        """A PR already queued for merge is skipped before any rebase or push."""
        before_remote = _git(self.origin, "rev-parse", "feature")
        before_head = _git(self.target, "rev-parse", "HEAD")
        prescript_output = Path(self._tmp.name) / "prescript_output.txt"
        self._seed_json_fixture(f"merge_queue_{PR_NUMBER}", "true")
        result = self._run(
            FULLSEND_PRESCRIPT_OUTPUT=str(prescript_output),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("locked in GitHub Merge Queue", result.stdout)
        self.assertFalse(self.marker.exists(), "upstream script must not run")
        self.assertEqual(_git(self.origin, "rev-parse", "feature"), before_remote)
        self.assertEqual(_git(self.target, "rev-parse", "HEAD"), before_head)
        content = prescript_output.read_text()
        self.assertIn("skipped=true", content)

    def test_merge_queue_preflight_skips_when_pr_not_open(self) -> None:
        """A merged or closed pull request is skipped before any rebase."""
        before_remote = _git(self.origin, "rev-parse", "feature")
        self._seed_json_fixture(f"pr_state_{PR_NUMBER}", "MERGED")
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.marker.exists(), "upstream script must not run")
        self.assertEqual(_git(self.origin, "rev-parse", "feature"), before_remote)

    def test_merge_queue_preflight_failure_does_not_block_sync(self) -> None:
        """A failed merge-queue read logs a notice and does not stop sync."""
        self._seed_fixture("graphql_fail", "")
        result = self._run(GITHUB_ACTIONS="true")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            "::notice::Merge-queue preflight check could not be read from forge",
            result.stdout + result.stderr,
        )
        self.assertTrue(self.marker.exists(), "upstream script did not run")

    def test_merge_queue_preflight_missing_pr_number_does_not_block_sync(self) -> None:
        """A missing PR_NUMBER logs a notice and syncs normally."""
        self.env.pop("PR_NUMBER")
        result = self._run(GITHUB_ACTIONS="true")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            "::notice::Merge-queue preflight check bypassed",
            result.stdout + result.stderr,
        )
        self.assertTrue(self.marker.exists(), "upstream script did not run")
        _git(self.target, "fetch", "-q", "origin")
        self.assertEqual(
            _git(self.target, "rev-parse", "HEAD"),
            _git(self.target, "rev-parse", "origin/feature"),
        )

    def test_merge_queue_preflight_missing_repo_full_name_does_not_block_sync(
        self,
    ) -> None:
        """A missing REPO_FULL_NAME logs a notice and syncs normally."""
        self.env.pop("REPO_FULL_NAME")
        result = self._run(GITHUB_ACTIONS="true")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            "::notice::Merge-queue preflight check bypassed",
            result.stdout + result.stderr,
        )
        self.assertTrue(self.marker.exists(), "upstream script did not run")
        _git(self.target, "fetch", "-q", "origin")
        self.assertEqual(
            _git(self.target, "rev-parse", "HEAD"),
            _git(self.target, "rev-parse", "origin/feature"),
        )

    def test_merge_queue_real_github_graphql_response_shape(self) -> None:
        """Preflight handles the real GitHub GraphQL JSON response shape with isInMergeQueue."""
        prescript_output = Path(self._tmp.name) / "prescript_output.txt"
        self._seed_json_fixture(f"pr_state_{PR_NUMBER}", "OPEN")
        self._seed_json_fixture(f"merge_queue_{PR_NUMBER}", "true")
        result = self._run(
            FULLSEND_PRESCRIPT_OUTPUT=str(prescript_output),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            "PR 123 is OPEN (isInMergeQueue: true); skipping pre-fix branch synchronization",
            result.stdout,
        )
        self.assertIn("skipped=true", prescript_output.read_text())

    def test_lease_failure_stays_one_workflow_command(self) -> None:
        """Multi-line git output cannot start a second ::command:: line."""
        self._assert_lease_failure_stays_one_workflow_command()

    def test_lease_failure_stays_one_workflow_command_with_leaked_graft_file(
        self,
    ) -> None:
        """A GIT_GRAFT_FILE leaked into the ambient environment is stripped.

        Git prints an 8-line deprecation hint to stderr on every invocation
        that reads a grafts file named by GIT_GRAFT_FILE (issue #1125). The
        fullsend post-script environment leaks such a variable, so this
        rebuilds the environment with GIT_GRAFT_FILE set in the ambient
        environment, the same way setUp reads os.environ in production,
        to prove without_untrusted_variables strips it before self.env is
        built.
        """
        with tempfile.NamedTemporaryFile(delete=False) as graft_file:
            graft_path = graft_file.name
        self.addCleanup(os.unlink, graft_path)

        self.env = self._build_env({**os.environ, "GIT_GRAFT_FILE": graft_path})
        self.assertNotIn("GIT_GRAFT_FILE", self.env)

        self._assert_lease_failure_stays_one_workflow_command()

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

    def test_second_rebase_conflict_hands_off_without_second_upstream_run(self) -> None:
        """A conflict in the second sync hands off; upstream runs only once."""
        before_remote = _git(self.origin, "rev-parse", "feature")
        before_head = _git(self.target, "rev-parse", "HEAD")
        stub_log = Path(self._tmp.name) / "stub-log"
        result = self._run(
            STUB_ADVANCE_CONFLICT=str(self.other),
            STUB_LOG=str(stub_log),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("moved while the upstream script ran", result.stdout)
        self.assertIn("handed to the fix agent", result.stdout)
        self.assertEqual(stub_log.read_text().splitlines(), ["run"])
        self.assertEqual(_git(self.origin, "rev-parse", "feature"), before_remote)
        self.assertEqual(_git(self.target, "rev-parse", "HEAD"), before_head)
        moved_base = _git(self.other, "rev-parse", "main")
        comments = self._handoff_comments()
        self.assertEqual(len(comments), 1)
        self.assertIn("attempt 1 of 3", comments[0])
        self.assertIn(moved_base, comments[0])
        self.assertEqual(self._handoff_labels(), ["needs-human"])

    def test_second_rebase_conflict_fails_closed_when_governed_paths_unreadable(
        self,
    ) -> None:
        """A second sync conflict aborts when the governed set cannot be read."""
        before_remote = _git(self.origin, "rev-parse", "feature")
        before_head = _git(self.target, "rev-parse", "HEAD")
        result = self._run(
            STUB_ADVANCE_CONFLICT=str(self.other),
            REVIEW_PROTECTED_PATHS_FILE=str(Path(self._tmp.name) / "nonexistent.yaml"),
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("governed paths", result.stderr)
        self.assertEqual(_git(self.origin, "rev-parse", "feature"), before_remote)
        self.assertEqual(_git(self.target, "rev-parse", "HEAD"), before_head)
        self.assertEqual(self._handoff_comments(), [])
        self.assertEqual(self._handoff_labels(), [])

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


if _BASH32 is not None:

    class BranchSyncTestsBash32(BranchSyncTests):
        """Re-run every BranchSyncTests case under Bash 3.2.

        macOS ships ``/bin/bash`` as 3.2.57, where older ``nounset``
        and array semantics can mask bugs a Bash 5.x-only run would
        never see (e.g., the unguarded empty-array expansion in commit
        7135e82d, caught only by human review in PR #1158; issue
        #1302). Subclassing re-executes all ~106 cases through
        setUp()/_run() with SHELL overridden, instead of duplicating
        each test body.
        """

        SHELL = _BASH32


if __name__ == "__main__":
    unittest.main()
