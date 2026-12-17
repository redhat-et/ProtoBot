"""Integration tests for scripts/enqueue_eligible_pr.py (issue #1181).

Exercises the two real-Go split-gate classifier cases for the unattended
enqueue eligibility check (``go run ./validator/cmd/split-gate``). The
GitHub API is faked with the shared fake ``gh`` CLI (scripts/fake_gh.py)
backed by fixture files in ``FAKE_GH_DIR``. The Go toolchain is required:
``host_tool.require_host_binary`` makes these tests fail loudly when it
is missing. The pre-commit gate does not run this module (it deliberately
has no Go requirement); the CI configuration runs it where Go is on PATH.
"""

from __future__ import annotations

import glob
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

if __package__:
    from scripts import fake_gh, host_tool
else:
    import fake_gh
    import host_tool

COVERS = ("scripts/enqueue_eligible_pr.py",)

SCRIPT = Path(__file__).resolve().parent / "enqueue_eligible_pr.py"

HOST_TOOLS = ("bash", "cat", "python3", "jq")

PR = 7
HEAD_SHA = "deadbeef" * 5
DEFAULT_BRANCH = "main"
REPO = "owner/repo"
CODER = "fullsend-ai-coder[bot]"
REVIEW_BOT = "fullsend-ai-review[bot]"
REQUIRED_CHECK = "CI Workflow - Success"
LABEL = "ready-for-merge"

HEAD_DATE = "2026-12-10T00:00:00Z"
AFTER_HEAD = "2026-12-11T00:00:00Z"


def slug(text: str) -> str:
    return re.sub(r"[^0-9A-Za-z]", "_", text)


class RealGoClassifierTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        tmp = Path(self._tmp.name)

        self.fixtures = tmp / "fixtures"
        self.fixtures.mkdir()
        self.bin_dir = tmp / "bin"
        self.bin_dir.mkdir()
        for tool in HOST_TOOLS:
            (self.bin_dir / tool).symlink_to(host_tool.require_host_binary(tool))
        self.gh = fake_gh.write(self.bin_dir)

        self.log = tmp / "gh.log"
        self.log.write_text("", encoding="utf-8")

        self.env = {
            "PATH": str(self.bin_dir),
            "HOME": str(tmp),
            "FAKE_GH_DIR": str(self.fixtures),
            "FAKE_GH_LOG": str(self.log),
            "REPO": REPO,
            "GH_TOKEN_READ": "test-read-token",
        }
        self._write_eligible_fixtures()

    def _write_json(self, name: str, obj: object) -> None:
        (self.fixtures / name).write_text(json.dumps(obj), encoding="utf-8")

    def _run(
        self, *args: str, **env_overrides: str | None
    ) -> subprocess.CompletedProcess[str]:
        env = dict(self.env)
        for key, value in env_overrides.items():
            if value is None:
                env.pop(key, None)
            else:
                env[key] = value
        return subprocess.run(
            [sys.executable, str(SCRIPT), *args],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    def _run_with_go(self, *args: str) -> subprocess.CompletedProcess[str]:
        # Extend the hermetic PATH with the real Go toolchain directory;
        # the fake gh CLI must stay the same binary. go is a required
        # host binary for these tests: require_host_binary fails loudly
        # when it is missing (never skips). GitHub's actions/setup-go
        # installs under the runner tool cache, not at a fixed system
        # path, so glob it (newest version first).
        candidates = ["/usr/local/go/bin/go", "/usr/lib/go/bin/go", "/snap/bin/go"]
        matches = [
            match
            for pattern in (
                "/opt/hostedtoolcache/go/*/*/bin/go",
                "/opt/hostedtoolcache/go/*/bin/go",
            )
            for match in glob.glob(pattern)
        ]
        cache_root = os.environ.get("RUNNER_TOOL_CACHE")
        if cache_root:
            matches.extend(
                glob.glob(os.path.join(cache_root, "go", "*", "*", "bin", "go"))
            )
        # Glob matches embed the semver directory; descending full-path
        # order puts the newest version first.
        candidates += sorted(matches, reverse=True)
        go = host_tool.require_host_binary("go", candidates=tuple(candidates))
        return self._run(
            *args,
            PATH=f"{self.bin_dir}:{os.path.dirname(go)}",
        )

    def _reasons(self, result: subprocess.CompletedProcess[str]) -> str:
        report = json.loads(result.stdout)
        reasons = report.get("reasons")
        assert isinstance(reasons, list)
        return " ; ".join(str(reason) for reason in reasons)

    def _compare_fixture_name(self) -> str:
        return f"compare_{slug(f'{DEFAULT_BRANCH}...{HEAD_SHA}')}.json"

    def _write_eligible_fixtures(self) -> None:
        self._write_json("repo.json", {"default_branch": DEFAULT_BRANCH})
        self._write_json(
            f"pull_{PR}.json",
            {
                "user": {"login": CODER, "type": "Bot"},
                "state": "open",
                "draft": False,
                "node_id": "PR_kwFakeNodeId",
                "head": {"sha": HEAD_SHA, "repo": {"full_name": REPO}},
                "base": {"ref": DEFAULT_BRANCH, "repo": {"full_name": REPO}},
            },
        )
        self._write_json(
            self._compare_fixture_name(),
            {
                "merge_base_commit": {"sha": "mergebase123"},
                "files": [{"filename": "scripts/foo.py", "status": "modified"}],
            },
        )
        self._write_json(
            f"reviews_{PR}.json",
            [
                {
                    "user": {"login": REVIEW_BOT},
                    "state": "APPROVED",
                    "commit_id": HEAD_SHA,
                    "submitted_at": AFTER_HEAD,
                }
            ],
        )
        self._write_json(f"issue_labels_{PR}.json", [{"name": LABEL}])
        self._write_json(
            f"timeline_{PR}.json",
            [
                {"event": "committed", "sha": HEAD_SHA},
                {
                    "event": "labeled",
                    "label": {"name": LABEL},
                    "created_at": AFTER_HEAD,
                    "actor": {"login": REVIEW_BOT},
                },
            ],
        )
        self._write_json(
            f"commit_{HEAD_SHA}.json",
            {"commit": {"committer": {"date": HEAD_DATE}}},
        )
        self._write_json(
            f"check_runs_{HEAD_SHA}.json",
            {
                "check_runs": [
                    {
                        "name": REQUIRED_CHECK,
                        "status": "completed",
                        "conclusion": "success",
                        "app": {"slug": "github-actions"},
                        "started_at": AFTER_HEAD,
                        "completed_at": "2026-12-12T00:00:00Z",
                    }
                ]
            },
        )


class RealGoClassifierTests(RealGoClassifierTestCase):
    def test_real_go_classifier_process_path_ineligible(self) -> None:
        self._write_json(
            self._compare_fixture_name(),
            {
                "merge_base_commit": {"sha": "mergebase123"},
                "files": [{"filename": ".github/workflows/x.yml", "status": "added"}],
            },
        )
        result = self._run_with_go("--pr", str(PR))
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("Process", self._reasons(result))

    def test_real_go_classifier_implementation_path_eligible(self) -> None:
        self._write_json(
            self._compare_fixture_name(),
            {
                "merge_base_commit": {"sha": "mergebase123"},
                "files": [{"filename": "scripts/foo.py", "status": "modified"}],
            },
        )
        result = self._run_with_go("--pr", str(PR))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
