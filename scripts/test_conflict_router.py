"""Tests for the conflict router (issue #755).

Exercises ``scripts/conflict_router.py`` against a hermetic fake ``gh`` CLI
that serves canned GitHub API responses from fixture files and logs every
invocation, following the pattern in ``test_pre_protobot_coordinator.py``.
The test runs the script as a subprocess with ``PATH`` pointing at the fake
and a dummy ``GH_TOKEN``. No network access is used.
"""

from __future__ import annotations

import json
import re
import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import ClassVar

if __package__:
    from scripts import host_tool
else:
    import host_tool

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "scripts" / "conflict_router.py"
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "conflict-router.yaml"

COVERS = ("scripts/conflict_router.py",)

REPO = "o/r"
HEAD_SHA = "a" * 40
BASE_SHA = "b" * 40
BASE_SHA_2 = "c" * 40
MARKER = f"<!-- protobot:conflict-router:{HEAD_SHA}:{BASE_SHA} -->"

HOST_TOOLS = ("bash", "cat", "python3")

FAKE_GH = r"""#!/usr/bin/env bash
set -euo pipefail
if [ -n "${FAKE_GH_LOG:-}" ]; then
  printf '%s\n' "$*" >> "${FAKE_GH_LOG}"
fi
if [ -n "${FAKE_GH_FAIL:-}" ]; then
  echo "fake gh: forced failure" >&2
  exit 1
fi
cmd="${1:-}"
case "$cmd" in
  api)
    shift
    method="GET"
    path=""
    body=""
    while [ $# -gt 0 ]; do
      case "$1" in
        --paginate) shift ;;
        --input) shift 2 ;;
        -X) method="$2"; shift 2 ;;
        -f) body="$2"; shift 2 ;;
        --*) shift ;;
        *) path="$1"; shift ;;
      esac
    done
    if [ "$method" = "POST" ]; then
      case "$path" in
        repos/*/issues/*/comments)
          # Fail only the dispatch marker comment when asked, so the
          # router comment still lands and the dispatch POST still runs.
          if [ "${FAKE_GH_FAIL_COMMENT:-0}" = "1" ]; then
            case "${body}" in
              *conflict-dispatch*)
                echo "fake gh: comment failed" >&2
                exit 1
                ;;
            esac
          fi
          rest="${path#*issues/}"
          n="${rest%%/comments*}"
          python3 -c '
import json, sys
path, body = sys.argv[1], sys.argv[2]
with open(path, "a", encoding="utf-8") as fh:
    comment = {"body": body, "user": {"login": "github-actions[bot]", "type": "Bot"}}
    fh.write(json.dumps([comment]))
' "${FAKE_GH_DIR}/comments_${n}.json" "${body#body=}"
          printf '{"id": 1}\n'
          exit 0
          ;;
        repos/*/actions/workflows/*/dispatches)
          if [ "${FAKE_GH_FAIL_DISPATCH:-0}" = "1" ]; then
            echo "fake gh: dispatch failed" >&2
            exit 1
          fi
          payload="$(cat)"
          python3 -c '
import json, os, sys
line = json.dumps(
    {"payload": json.loads(sys.argv[1]), "gh_token": os.environ.get("GH_TOKEN", "")}
)
with open(sys.argv[2], "a", encoding="utf-8") as fh:
    fh.write(line + "\n")
' "${payload}" "${FAKE_GH_DIR}/dispatches.jsonl"
          printf '{}\n'
          exit 0
          ;;
        *)
          echo "fake gh: unhandled POST path: ${path}" >&2
          exit 1
          ;;
      esac
    fi
    case "$path" in
      repos/*/pulls\?*)
        cat "${FAKE_GH_DIR}/pulls.json"
        ;;
      repos/*/pulls/*/commits\?*)
        rest="${path#*/pulls/}"
        n="${rest%%/commits*}"
        cat "${FAKE_GH_DIR}/commits_${n}.json"
        ;;
      repos/*/issues/*/comments\?*)
        rest="${path#*issues/}"
        n="${rest%%/comments*}"
        cat "${FAKE_GH_DIR}/comments_${n}.json"
        ;;
      *)
        echo "fake gh: unhandled api path: ${path}" >&2
        exit 1
        ;;
    esac
    ;;
  pr)
    shift
    sub="${1:-}"
    shift || true
    if [ "$sub" = "view" ]; then
      n="${1:-}"
      shift || true
      cat "${FAKE_GH_DIR}/view_${n}.json"
      exit 0
    fi
    if [ "$sub" != "edit" ]; then
      echo "fake gh: unsupported pr subcommand: ${sub}" >&2
      exit 1
    fi
    n="${1:-}"
    shift
    add=""
    remove=""
    while [ $# -gt 0 ]; do
      case "$1" in
        --repo) shift 2 ;;
        --add-label) add="$2"; shift 2 ;;
        --remove-label) remove="$2"; shift 2 ;;
        *) shift ;;
      esac
    done
    python3 -c '
import sys
path, add, remove = sys.argv[1], sys.argv[2], sys.argv[3]
try:
    with open(path, encoding="utf-8") as fh:
        labels = [l for l in fh.read().split() if l]
except FileNotFoundError:
    labels = []
if add:
    for name in add.split(","):
        if name and name not in labels:
            labels.append(name)
if remove:
    drop = {name for name in remove.split(",") if name}
    labels = [l for l in labels if l not in drop]
with open(path, "w", encoding="utf-8") as fh:
    fh.write(" ".join(labels))
' "${FAKE_GH_DIR}/labels_${n}" "$add" "$remove"
    ;;
  label)
    shift
    sub="${1:-}"
    shift || true
    if [ "$sub" != "create" ]; then
      echo "fake gh: unsupported label subcommand: ${sub}" >&2
      exit 1
    fi
    if [ -f "${FAKE_GH_DIR}/label_create_fail_once" ]; then
      python3 -c 'import os, sys; os.remove(sys.argv[1])' \
        "${FAKE_GH_DIR}/label_create_fail_once"
      echo "api error: 500 Internal Server Error" >&2
      exit 1
    fi
    if [ -f "${FAKE_GH_DIR}/label_create_fail" ]; then
      cat "${FAKE_GH_DIR}/label_create_fail" >&2
      exit 1
    fi
    exit 0
    ;;
  run)
    shift
    sub="${1:-}"
    shift || true
    if [ "$sub" != "list" ]; then
      echo "fake gh: unsupported run subcommand: ${sub}" >&2
      exit 1
    fi
    if [ "${FAKE_GH_FAIL_RUNLIST:-0}" = "1" ]; then
      echo "fake gh: run list failed" >&2
      exit 1
    fi
    workflow=""
    status=""
    branch=""
    while [ $# -gt 0 ]; do
      case "$1" in
        --repo) shift 2 ;;
        --workflow) workflow="$2"; shift 2 ;;
        --branch) branch="$2"; shift 2 ;;
        --status) status="$2"; shift 2 ;;
        --limit) shift 2 ;;
        --json) shift 2 ;;
        *) shift ;;
      esac
    done
    if [ -z "${status}" ]; then
      fixture="${FAKE_GH_DIR}/runs_${workflow}.json"
    else
      fixture="${FAKE_GH_DIR}/runs_${workflow}_${status}.json"
    fi
    if [ -f "${fixture}" ]; then
      runs="$(cat "${fixture}")"
    else
      runs='[]'
    fi
    if [ -n "${branch}" ]; then
      case "${workflow}" in
        conflict-dispatch.yaml)
          # A workflow_dispatch run carries head_branch "main"; GitHub
          # Actions returns empty for a --branch query against it, so
          # the fake must not fall back to the canned fixture. Note:
          # conflict_router does not currently query conflict-dispatch.yaml
          # with --branch; this handling is forward-guarding for future
          # workflow_dispatch workflows.
          runs='[]'
          ;;
        *)
          runs="$(python3 -c '
import json, sys
runs, branch = json.loads(sys.argv[1]), sys.argv[2]
print(json.dumps([r for r in runs if r.get("head_branch", branch) == branch]))
' "${runs}" "${branch}")"
          ;;
      esac
    fi
    printf '%s' "${runs}"
    ;;
  *)
    echo "fake gh: unsupported command: ${cmd}" >&2
    exit 1
    ;;
esac
"""


def _regular_commit(sha: str = "e" * 40) -> dict:
    return {"sha": sha, "parents": [sha]}


def _merge_commit(sha: str = "f" * 40) -> dict:
    return {"sha": sha, "parents": ["e" * 40, "0" * 40]}


class ConflictRouterTests(unittest.TestCase):
    def setUp(self) -> None:
        """Build a temp fixture directory, a fake `gh`, and a minimal env."""
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        tmp = Path(self._tmp.name)

        self.fixtures = tmp / "fixtures"
        self.fixtures.mkdir()
        bin_dir = tmp / "bin"
        bin_dir.mkdir()
        for tool in HOST_TOOLS:
            (bin_dir / tool).symlink_to(host_tool.require_host_binary(tool))
        (bin_dir / "gh").write_text(FAKE_GH, encoding="utf-8")
        (bin_dir / "gh").chmod(0o755)

        self.log = tmp / "gh.log"
        self.log.write_text("", encoding="utf-8")

        self._write_json("pulls.json", [])

        self.env = {
            "PATH": str(bin_dir),
            "HOME": str(tmp),
            "GH_TOKEN": "test-token",  # pragma: allowlist secret
            "GH_REPO": REPO,
            "FAKE_GH_DIR": str(self.fixtures),
            "FAKE_GH_LOG": str(self.log),
        }

    # -- fixture helpers ---------------------------------------------------

    def _write_json(self, name: str, obj: object) -> None:
        (self.fixtures / name).write_text(json.dumps(obj), encoding="utf-8")

    def _open_prs(self, prs: list[dict]) -> None:
        self._write_json("pulls.json", prs)

    def _pr_summary(self, number: int, ref: str, head_repo: str | None = "o/r") -> dict:
        head: dict = {"ref": ref, "sha": HEAD_SHA}
        if head_repo is not None:
            head["repo"] = {"full_name": head_repo}
        return {
            "number": number,
            "state": "open",
            "head": head,
            "base": {"ref": "main", "sha": BASE_SHA},
        }

    def _detail(
        self,
        number: int,
        *,
        mergeable: object,
        head_sha: str = HEAD_SHA,
        base_sha: str = BASE_SHA,
        base_ref: str = "main",
        labels: tuple[str, ...] = (),
        state: str = "OPEN",
        head_ref: str = "agent/7-fix",
        is_cross_repository: bool = False,
    ) -> None:
        self._write_json(
            f"view_{number}.json",
            {
                "state": state,
                "headRefName": head_ref,
                "isCrossRepository": is_cross_repository,
                "mergeable": mergeable,
                "headRefOid": head_sha,
                "baseRefOid": base_sha,
                "baseRefName": base_ref,
                "labels": [{"name": name} for name in labels],
            },
        )

    def _commits(self, number: int, commits: list[dict]) -> None:
        self._write_json(f"commits_{number}.json", commits)

    def _comments(self, number: int) -> list[dict]:
        """Parse the concatenated comment arrays the fake appends."""
        path = self.fixtures / f"comments_{number}.json"
        if not path.exists():
            return []
        text = path.read_text(encoding="utf-8")
        comments: list[dict] = []
        decoder = json.JSONDecoder()
        index = 0
        while index < len(text):
            while index < len(text) and text[index] in " \t\r\n":
                index += 1
            if index >= len(text):
                break
            value, index = decoder.raw_decode(text, index)
            comments.extend(value)
        return comments

    def _write_comments(self, number: int, comments: list[dict]) -> None:
        self._write_json(f"comments_{number}.json", comments)

    def _seed_labels(self, number: int, labels: tuple[str, ...]) -> None:
        (self.fixtures / f"labels_{number}").write_text(
            " ".join(labels), encoding="utf-8"
        )

    def _labels(self, number: int) -> list[str]:
        path = self.fixtures / f"labels_{number}"
        if not path.exists():
            return []
        return path.read_text(encoding="utf-8").split()

    def _log(self) -> str:
        return self.log.read_text(encoding="utf-8")

    def _write_runs(self, workflow: str, status: str, runs: list[dict]) -> None:
        self._write_json(f"runs_{workflow}_{status}.json", runs)

    def _dispatches(self) -> list[dict]:
        return [entry["payload"] for entry in self._dispatch_entries()]

    def _dispatch_tokens(self) -> list[str]:
        return [entry["gh_token"] for entry in self._dispatch_entries()]

    def _dispatch_entries(self) -> list[dict]:
        path = self.fixtures / "dispatches.jsonl"
        if not path.exists():
            return []
        return [
            json.loads(line)
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    def _run(self, **extra: str | None) -> subprocess.CompletedProcess[str]:
        """Run the script. A value of ``None`` removes the variable from the env."""
        env = {
            key: value
            for key, value in {**self.env, **extra}.items()
            if value is not None
        }
        return subprocess.run(
            [host_tool.require_host_binary("python3"), str(SCRIPT)],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    def _run_gh(self, *args: str) -> subprocess.CompletedProcess[str]:
        """Invoke the fake ``gh`` binary directly, bypassing conflict_router.py."""
        gh = Path(self.env["PATH"]) / "gh"
        return subprocess.run(
            [str(gh), *args],
            env=self.env,
            capture_output=True,
            text=True,
            check=False,
        )

    # -- behavior tests ------------------------------------------------------

    def test_conflicting_agent_pr_gets_labels_and_one_comment(self) -> None:
        """A conflicting agent pull request is routed to a human."""
        self._open_prs([self._pr_summary(7, "agent/7-fix")])
        self._detail(7, mergeable="CONFLICTING")
        self._commits(7, [_regular_commit()])
        self._write_comments(7, [])

        result = self._run()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(sorted(self._labels(7)), ["merge-conflict", "needs-human"])
        self.assertIn("add-label merge-conflict,needs-human", self._log())
        comments = self._comments(7)
        self.assertEqual(len(comments), 1)
        body = comments[0]["body"]
        self.assertIn(MARKER, body)
        self.assertIn(BASE_SHA, body)
        self.assertIn("main", body)
        self.assertIn("rebase-pr", body)

    def test_second_run_posts_no_second_comment(self) -> None:
        """A repeated run is idempotent: no second comment, no label errors."""
        self._open_prs([self._pr_summary(7, "agent/7-fix")])
        self._detail(7, mergeable="CONFLICTING")
        self._commits(7, [_regular_commit()])
        self._write_comments(7, [])

        first = self._run()
        second = self._run()

        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(len(self._comments(7)), 1)
        self.assertEqual(sorted(self._labels(7)), ["merge-conflict", "needs-human"])
        post_count = len(re.findall(r"^api -X POST ", self._log(), re.MULTILINE))
        self.assertEqual(post_count, 1)

    def test_mergeable_pr_loses_merge_conflict_keeps_needs_human(self) -> None:
        """A mergeable pull request loses `merge-conflict` and gets no comment."""
        self._open_prs([self._pr_summary(7, "agent/7-fix")])
        self._detail(7, mergeable="MERGEABLE", labels=("merge-conflict", "needs-human"))
        self._commits(7, [_regular_commit()])
        self._write_comments(7, [])
        self._seed_labels(7, ("merge-conflict", "needs-human"))

        result = self._run()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--remove-label merge-conflict", self._log())
        self.assertNotIn("merge-conflict", self._labels(7))
        self.assertIn("needs-human", self._labels(7))
        self.assertEqual(self._comments(7), [])

    def test_merge_commit_routes_pr_even_when_mergeable(self) -> None:
        """A commit with two parents routes the pull request to a human."""
        self._open_prs([self._pr_summary(7, "agent/7-fix")])
        self._detail(7, mergeable="MERGEABLE")
        self._commits(7, [_regular_commit(), _merge_commit()])
        self._write_comments(7, [])

        result = self._run()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(sorted(self._labels(7)), ["merge-conflict", "needs-human"])
        comments = self._comments(7)
        self.assertEqual(len(comments), 1)
        self.assertIn("merge commit", comments[0]["body"])

    def test_conflicting_human_pr_is_ignored(self) -> None:
        """A pull request whose head is not `agent/` gets no action."""
        self._open_prs([self._pr_summary(8, "docs/typo-fix")])

        result = self._run()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("pulls/8", self._log())
        self.assertIn("checked=0", result.stdout)

    def test_new_base_sha_produces_a_new_comment(self) -> None:
        """Marker de-duplication is per (head SHA, base SHA) pair."""
        self._open_prs([self._pr_summary(7, "agent/7-fix")])
        self._detail(7, mergeable="CONFLICTING")
        self._commits(7, [_regular_commit()])
        self._write_comments(7, [])

        first = self._run()
        self.assertEqual(first.returncode, 0, first.stderr)

        self._detail(7, mergeable="CONFLICTING", base_sha=BASE_SHA_2)
        second = self._run()

        self.assertEqual(second.returncode, 0, second.stderr)
        comments = self._comments(7)
        self.assertEqual(len(comments), 2)
        self.assertIn(f"conflict-router:{HEAD_SHA}:{BASE_SHA_2}", comments[1]["body"])

    def test_unknown_mergeable_leaves_label_in_place(self) -> None:
        """`UNKNOWN` mergeable state takes no label or comment action."""
        self._open_prs([self._pr_summary(7, "agent/7-fix")])
        self._detail(7, mergeable="UNKNOWN", labels=("merge-conflict",))
        self._write_comments(7, [])
        self._seed_labels(7, ("merge-conflict",))

        result = self._run()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("merge-conflict", self._labels(7))
        self.assertNotIn("--remove-label", self._log())
        self.assertNotIn("--add-label", self._log())
        self.assertEqual(self._comments(7), [])

    def test_closed_event_removes_label_and_skips_scan(self) -> None:
        """A closed pull request loses `merge-conflict`; no open scan runs."""
        self._open_prs([self._pr_summary(7, "agent/7-fix")])
        self._detail(
            7,
            mergeable="MERGEABLE",
            labels=("merge-conflict", "needs-human"),
            state="CLOSED",
        )
        self._seed_labels(7, ("merge-conflict", "needs-human"))

        result = self._run(
            EVENT_NAME="pull_request", EVENT_ACTION="closed", EVENT_PR="7"
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("pulls?state=open", self._log())
        self.assertIn("--remove-label merge-conflict", self._log())
        self.assertNotIn("merge-conflict", self._labels(7))
        self.assertIn("needs-human", self._labels(7))

    def test_closed_human_pull_request_keeps_label(self) -> None:
        """A closed human pull request keeps its `merge-conflict` label."""
        self._open_prs([self._pr_summary(7, "docs/typo-fix")])
        self._detail(
            7,
            mergeable="MERGEABLE",
            labels=("merge-conflict",),
            head_ref="docs/typo-fix",
            is_cross_repository=False,
            state="CLOSED",
        )
        self._seed_labels(7, ("merge-conflict",))

        result = self._run(
            EVENT_NAME="pull_request", EVENT_ACTION="closed", EVENT_PR="7"
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("--remove-label", self._log())
        self.assertEqual(self._labels(7), ["merge-conflict"])

    def test_reopened_pull_request_keeps_label(self) -> None:
        """A reopened agent pull request keeps its `merge-conflict` label."""
        self._open_prs([self._pr_summary(7, "agent/7-fix")])
        self._detail(
            7,
            mergeable="MERGEABLE",
            labels=("merge-conflict",),
            head_ref="agent/7-fix",
            state="OPEN",
        )
        self._seed_labels(7, ("merge-conflict",))

        result = self._run(
            EVENT_NAME="pull_request", EVENT_ACTION="closed", EVENT_PR="7"
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("--remove-label", self._log())
        self.assertEqual(self._labels(7), ["merge-conflict"])

    def test_closed_fork_pull_request_keeps_label(self) -> None:
        """A closed fork pull request keeps its `merge-conflict` label."""
        self._open_prs([self._pr_summary(7, "agent/7-fix", head_repo="fork/r")])
        self._detail(
            7,
            mergeable="MERGEABLE",
            labels=("merge-conflict",),
            head_ref="agent/7-fix",
            is_cross_repository=True,
            state="CLOSED",
        )
        self._seed_labels(7, ("merge-conflict",))

        result = self._run(
            EVENT_NAME="pull_request", EVENT_ACTION="closed", EVENT_PR="7"
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("--remove-label", self._log())
        self.assertEqual(self._labels(7), ["merge-conflict"])

    def test_user_marker_comment_does_not_suppress_router_comment(self) -> None:
        """Only a router-authored comment with the marker deduplicates."""
        self._open_prs([self._pr_summary(7, "agent/7-fix")])
        self._detail(7, mergeable="CONFLICTING")
        self._commits(7, [_regular_commit()])
        self._write_comments(
            7,
            [
                {
                    "body": f"Someone quoted the marker: {MARKER}",
                    "user": {"login": "docs-author"},
                }
            ],
        )

        result = self._run()

        self.assertEqual(result.returncode, 0, result.stderr)
        comments = self._comments(7)
        self.assertEqual(len(comments), 2)
        router_comments = [
            c
            for c in comments
            if c.get("user", {}).get("login") == "github-actions[bot]"
        ]
        self.assertEqual(len(router_comments), 1)
        self.assertIn(MARKER, router_comments[0]["body"])

    def test_gh_failure_exits_non_zero(self) -> None:
        """A `gh` failure makes the run exit with a non-zero status."""
        self._open_prs([self._pr_summary(7, "agent/7-fix")])

        result = self._run(FAKE_GH_FAIL="1")

        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("test-token", result.stderr)

    def test_mergeable_at_commit_cap_keeps_label(self) -> None:
        """250 commits with no merge commit keeps the existing label."""
        self._open_prs([self._pr_summary(7, "agent/7-fix")])
        self._detail(7, mergeable="MERGEABLE", labels=("merge-conflict", "needs-human"))
        self._commits(7, [_regular_commit(f"{i:040x}") for i in range(250)])
        self._write_comments(7, [])
        self._seed_labels(7, ("merge-conflict", "needs-human"))

        result = self._run()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("--remove-label", self._log())
        self.assertIn("merge-conflict", self._labels(7))
        self.assertEqual(self._comments(7), [])

    def test_mergeable_below_commit_cap_removes_label(self) -> None:
        """249 commits with no merge commit removes the stale label."""
        self._open_prs([self._pr_summary(7, "agent/7-fix")])
        self._detail(7, mergeable="MERGEABLE", labels=("merge-conflict", "needs-human"))
        self._commits(7, [_regular_commit(f"{i:040x}") for i in range(249)])
        self._write_comments(7, [])
        self._seed_labels(7, ("merge-conflict", "needs-human"))

        result = self._run()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--remove-label merge-conflict", self._log())
        self.assertNotIn("merge-conflict", self._labels(7))
        self.assertIn("needs-human", self._labels(7))

    def test_missing_gh_token_exits_non_zero(self) -> None:
        """A missing GH_TOKEN is a configuration error."""
        result = self._run(GH_TOKEN=None)

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("GH_TOKEN", result.stderr)

    def test_malformed_gh_repo_exits_non_zero(self) -> None:
        """A GH_REPO that is not owner/repo is a configuration error."""
        result = self._run(GH_REPO="bad")

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("GH_REPO", result.stderr)

    def test_closed_event_with_non_numeric_pr_exits_non_zero(self) -> None:
        """A non-numeric EVENT_PR on a closed pull_request event is an error."""
        result = self._run(
            EVENT_NAME="pull_request", EVENT_ACTION="closed", EVENT_PR="abc"
        )

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("EVENT_PR", result.stderr)

    def test_unsafe_base_ref_is_omitted_from_comment(self) -> None:
        """A base ref with Markdown-breaking characters is left out of the body."""
        self._open_prs([self._pr_summary(7, "agent/7-fix")])
        self._detail(7, mergeable="CONFLICTING", base_ref="main`@team")
        self._commits(7, [_regular_commit()])
        self._write_comments(7, [])

        result = self._run()

        self.assertEqual(result.returncode, 0, result.stderr)
        comments = self._comments(7)
        self.assertEqual(len(comments), 1)
        body = comments[0]["body"]
        self.assertNotIn("main`@team", body)
        self.assertIn(BASE_SHA, body)
        self.assertIn("rebase-pr", body)

    def test_second_run_makes_no_add_label_call(self) -> None:
        """Labels the pull request already has are not applied again."""
        self._open_prs([self._pr_summary(7, "agent/7-fix")])
        self._detail(7, mergeable="CONFLICTING")
        self._commits(7, [_regular_commit()])
        self._write_comments(7, [])

        first = self._run()
        self.assertEqual(first.returncode, 0, first.stderr)

        self._detail(
            7, mergeable="CONFLICTING", labels=("merge-conflict", "needs-human")
        )
        second = self._run()

        self.assertEqual(second.returncode, 0, second.stderr)
        add_label_calls = len(
            re.findall(r"^pr edit .*--add-label", self._log(), re.MULTILINE)
        )
        self.assertEqual(add_label_calls, 1)
        self.assertEqual(len(self._comments(7)), 1)

    def test_label_created_once_per_scan(self) -> None:
        """Two actionable pull requests create the label only once."""
        self._open_prs(
            [self._pr_summary(7, "agent/7-fix"), self._pr_summary(9, "agent/9-fix")]
        )
        self._detail(7, mergeable="CONFLICTING")
        self._detail(9, mergeable="CONFLICTING")
        self._commits(7, [_regular_commit()])
        self._commits(9, [_regular_commit()])
        self._write_comments(7, [])
        self._write_comments(9, [])

        result = self._run()

        self.assertEqual(result.returncode, 0, result.stderr)
        create_calls = len(re.findall(r"^label create ", self._log(), re.MULTILINE))
        self.assertEqual(create_calls, 1)

    def test_non_open_pull_request_gets_no_action(self) -> None:
        """A view that reports a closed pull request gets no labels or comment."""
        self._open_prs([self._pr_summary(7, "agent/7-fix")])
        self._detail(7, mergeable="CONFLICTING", state="CLOSED")
        self._commits(7, [_regular_commit()])
        self._write_comments(7, [])

        result = self._run()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("--add-label", self._log())
        self.assertNotIn("--remove-label", self._log())
        self.assertEqual(self._comments(7), [])
        self.assertEqual(self._labels(7), [])

    def test_conflicting_pr_skips_commits_endpoint(self) -> None:
        """CONFLICTING is actionable without the commits endpoint answering."""
        self._open_prs([self._pr_summary(7, "agent/7-fix")])
        self._detail(7, mergeable="CONFLICTING")
        # No commits fixture: the commits call would fail.
        self._write_comments(7, [])

        result = self._run()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("pulls/7/commits", self._log())
        self.assertEqual(sorted(self._labels(7)), ["merge-conflict", "needs-human"])
        self.assertEqual(len(self._comments(7)), 1)

    def test_label_create_is_retried_after_transient_failure(self) -> None:
        """A failed label create is retried for the next actionable pull request."""
        self._open_prs(
            [self._pr_summary(7, "agent/7-fix"), self._pr_summary(9, "agent/9-fix")]
        )
        self._detail(7, mergeable="CONFLICTING")
        self._detail(9, mergeable="CONFLICTING")
        self._commits(7, [_regular_commit()])
        self._commits(9, [_regular_commit()])
        self._write_comments(7, [])
        self._write_comments(9, [])
        (self.fixtures / "label_create_fail_once").write_text("", encoding="utf-8")

        result = self._run()

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("pull request #7:", result.stderr)
        self.assertEqual(self._labels(7), [])
        self.assertEqual(sorted(self._labels(9)), ["merge-conflict", "needs-human"])
        self.assertEqual(len(self._comments(9)), 1)
        create_calls = len(re.findall(r"^label create ", self._log(), re.MULTILINE))
        self.assertEqual(create_calls, 2)

    def test_label_create_already_exists_is_tolerated(self) -> None:
        """Label creation that fails only because the label exists continues."""
        self._open_prs([self._pr_summary(7, "agent/7-fix")])
        self._detail(7, mergeable="CONFLICTING")
        self._commits(7, [_regular_commit()])
        self._write_comments(7, [])
        (self.fixtures / "label_create_fail").write_text(
            'label with name "merge-conflict" already exists\n', encoding="utf-8"
        )

        result = self._run()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(sorted(self._labels(7)), ["merge-conflict", "needs-human"])

    def test_label_create_other_failure_is_an_error(self) -> None:
        """A label creation failure other than "already exists" exits non-zero."""
        self._open_prs([self._pr_summary(7, "agent/7-fix")])
        self._detail(7, mergeable="CONFLICTING")
        self._commits(7, [_regular_commit()])
        self._write_comments(7, [])
        (self.fixtures / "label_create_fail").write_text(
            "api error: 500 Internal Server Error\n", encoding="utf-8"
        )

        result = self._run()

        self.assertNotEqual(result.returncode, 0)

    def test_script_calls_pr_view_with_expected_fields(self) -> None:
        """The detail fetch uses `gh pr view` with the expected field list."""
        self._open_prs([self._pr_summary(7, "agent/7-fix")])
        self._detail(7, mergeable="CONFLICTING")
        self._commits(7, [_regular_commit()])
        self._write_comments(7, [])

        result = self._run()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            "pr view 7 --repo o/r"
            " --json mergeable,headRefOid,baseRefOid,baseRefName,labels,state",
            self._log(),
        )

    def test_closed_event_calls_pr_view_with_cleanup_fields(self) -> None:
        """The closed handler fetches the fields it needs for the scope check."""
        self._open_prs([self._pr_summary(7, "agent/7-fix")])
        self._detail(
            7, mergeable="MERGEABLE", labels=("merge-conflict",), state="CLOSED"
        )
        self._seed_labels(7, ("merge-conflict",))

        result = self._run(
            EVENT_NAME="pull_request", EVENT_ACTION="closed", EVENT_PR="7"
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            "pr view 7 --repo o/r --json labels,headRefName,isCrossRepository,state",
            self._log(),
        )

    def test_null_mergeable_takes_no_action_and_keeps_label(self) -> None:
        """`mergeable: null` leaves an existing label in place, posts nothing."""
        self._open_prs([self._pr_summary(7, "agent/7-fix")])
        self._detail(7, mergeable=None, labels=("merge-conflict",))
        self._write_comments(7, [])
        self._seed_labels(7, ("merge-conflict",))

        result = self._run()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("merge-conflict", self._labels(7))
        self.assertNotIn("--remove-label", self._log())
        self.assertNotIn("--add-label", self._log())
        self.assertEqual(self._comments(7), [])

    def test_router_never_applies_fullsend_no_fix(self) -> None:
        """The router never applies the `fullsend-no-fix` label."""
        self._open_prs([self._pr_summary(7, "agent/7-fix")])
        self._detail(7, mergeable="CONFLICTING")
        self._commits(7, [_regular_commit()])
        self._write_comments(7, [])

        result = self._run()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("fullsend-no-fix", self._labels(7))
        self.assertNotIn("fullsend-no-fix", self._log())

    def test_list_parses_concatenated_page_arrays(self) -> None:
        """Two concatenated JSON arrays on the list endpoint parse fully."""
        first = self._pr_summary(7, "agent/7-fix")
        second = self._pr_summary(9, "agent/9-fix")
        (self.fixtures / "pulls.json").write_text(
            json.dumps([first]) + json.dumps([second]), encoding="utf-8"
        )
        self._detail(7, mergeable="CONFLICTING")
        self._detail(9, mergeable="CONFLICTING")
        self._commits(7, [_regular_commit()])
        self._commits(9, [_regular_commit()])
        self._write_comments(7, [])
        self._write_comments(9, [])

        result = self._run()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("pr view 7", self._log())
        self.assertIn("pr view 9", self._log())
        self.assertIn("checked=2", result.stdout)

    def test_fork_and_missing_repo_list_entries_are_skipped(self) -> None:
        """Fork or repo-less list entries get no `pr view` call."""
        self._open_prs(
            [
                self._pr_summary(7, "agent/7-fix"),
                self._pr_summary(9, "agent/9-fix", head_repo="fork/r"),
                self._pr_summary(11, "agent/11-fix", head_repo=None),
            ]
        )
        self._detail(7, mergeable="CONFLICTING")
        self._commits(7, [_regular_commit()])
        self._write_comments(7, [])

        result = self._run()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("pr view 7", self._log())
        self.assertNotIn("pr view 9", self._log())
        self.assertNotIn("pr view 11", self._log())
        self.assertIn("checked=1", result.stdout)

    # -- dispatch tests -------------------------------------------------------

    DISPATCH_ENV: ClassVar[dict[str, str]] = {
        "DISPATCH_TOKEN": "test-dispatch-token",  # pragma: allowlist secret
    }
    DISPATCH_MARKER: ClassVar[str] = (
        f"<!-- protobot:conflict-dispatch:{HEAD_SHA}:{BASE_SHA} -->"
    )

    def _conflicting_pr(self) -> None:
        self._open_prs([self._pr_summary(7, "agent/7-fix")])
        self._detail(7, mergeable="CONFLICTING")
        self._commits(7, [_regular_commit()])

    def test_dispatch_requested_for_actionable_pr(self) -> None:
        """An actionable pull request gets one dispatch with the PR payload."""
        self._conflicting_pr()
        self._write_comments(7, [])

        result = self._run(**self.DISPATCH_ENV)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            self._dispatches(),
            [{"ref": "refs/heads/main", "inputs": {"pr_number": "7"}}],
        )
        self.assertIn("dispatched=1", result.stdout)
        marker_comments = [
            c for c in self._comments(7) if self.DISPATCH_MARKER in c.get("body", "")
        ]
        self.assertEqual(len(marker_comments), 1)
        self.assertEqual(marker_comments[0]["user"]["login"], "github-actions[bot]")

    def test_mergeable_merge_commit_pr_gets_no_dispatch(self) -> None:
        """A merge-commit-only actionable pull request is labeled, not dispatched."""
        self._open_prs([self._pr_summary(7, "agent/7-fix")])
        self._detail(7, mergeable="MERGEABLE")
        self._commits(7, [_regular_commit(), _merge_commit()])
        self._write_comments(7, [])

        result = self._run(**self.DISPATCH_ENV)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(sorted(self._labels(7)), ["merge-conflict", "needs-human"])
        self.assertEqual(len(self._comments(7)), 1)
        self.assertEqual(self._dispatches(), [])
        marker_comments = [
            c for c in self._comments(7) if self.DISPATCH_MARKER in c.get("body", "")
        ]
        self.assertEqual(marker_comments, [])
        self.assertIn("dispatched=0", result.stdout)

    def test_dispatch_user_quoted_marker_does_not_suppress(self) -> None:
        """Only a router-authored dispatch marker suppresses the dispatch."""
        self._conflicting_pr()
        self._write_comments(
            7,
            [
                {
                    "body": f"Someone quoted the marker: {self.DISPATCH_MARKER}",
                    "user": {"login": "docs-author", "type": "User"},
                }
            ],
        )

        result = self._run(**self.DISPATCH_ENV)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self._dispatches()), 1)
        self.assertIn("dispatched=1", result.stdout)

    def test_valid_fix_handoff_cap_override_is_honored(self) -> None:
        """A valid FIX_HANDOFF_CAP override raises the cap above the default."""
        self._conflicting_pr()
        self._write_comments(
            7,
            [
                {
                    "body": f"<!-- protobot:fix-handoff --> attempt {n}",
                    "user": {"login": "github-actions[bot]", "type": "Bot"},
                }
                for n in (1, 2, 3)
            ],
        )

        result = self._run(**self.DISPATCH_ENV, FIX_HANDOFF_CAP="4")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self._dispatches()), 1)

    def test_user_authored_handoff_comments_do_not_count(self) -> None:
        """A third party cannot switch the handoff cap off with forged comments."""
        self._conflicting_pr()
        self._write_comments(
            7,
            [
                {
                    "body": f"<!-- protobot:fix-handoff --> attempt {n}",
                    "user": {"login": "docs-author", "type": "User"},
                }
                for n in (1, 2, 3)
            ],
        )

        result = self._run(**self.DISPATCH_ENV)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self._dispatches()), 1)

    def test_run_list_failure_skips_dispatch_with_exit_zero(self) -> None:
        """A failing `gh run list` probe fails closed and dispatches nothing."""
        self._conflicting_pr()
        self._write_comments(7, [])

        result = self._run(**self.DISPATCH_ENV, FAKE_GH_FAIL_RUNLIST="1")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self._dispatches(), [])
        self.assertIn("dispatched=0", result.stdout)

    def test_dispatch_api_call_uses_dispatch_token(self) -> None:
        """The dispatch subprocess sees GH_TOKEN as DISPATCH_TOKEN, not the ambient one."""
        self._conflicting_pr()
        self._write_comments(7, [])

        result = self._run(**self.DISPATCH_ENV)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            self._dispatch_tokens(),
            ["test-dispatch-token"],  # pragma: allowlist secret
        )

    def test_dispatch_skipped_when_marker_comment_present(self) -> None:
        """A dispatch marker comment suppresses the dispatch."""
        self._conflicting_pr()
        self._write_comments(
            7,
            [
                {
                    "body": f"{self.DISPATCH_MARKER} Fix run dispatch requested",
                    "user": {"login": "github-actions[bot]", "type": "Bot"},
                }
            ],
        )

        result = self._run(**self.DISPATCH_ENV)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self._dispatches(), [])
        self.assertIn("dispatched=0", result.stdout)

    def test_dispatch_skipped_at_handoff_cap(self) -> None:
        """The handoff cap suppresses the dispatch."""
        self._conflicting_pr()
        self._write_comments(
            7,
            [
                {
                    "body": f"<!-- protobot:fix-handoff --> attempt {n}",
                    "user": {"login": "github-actions[bot]", "type": "Bot"},
                }
                for n in (1, 2, 3)
            ],
        )

        result = self._run(**self.DISPATCH_ENV)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self._dispatches(), [])

    def test_dispatch_skipped_when_fix_run_is_active(self) -> None:
        """An active dispatch run on the pull request suppresses the dispatch."""
        self._conflicting_pr()
        self._write_comments(7, [])
        self._write_runs(
            "conflict-dispatch.yaml",
            "in_progress",
            [
                {
                    "databaseId": 555555,
                    "displayTitle": "conflict-dispatch #7",
                    "status": "in_progress",
                }
            ],
        )

        result = self._run(**self.DISPATCH_ENV)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self._dispatches(), [])
        self.assertIn("dispatched=0", result.stdout)

    def test_dispatch_skipped_when_dispatch_run_is_queued(self) -> None:
        """A queued dispatch run for the pull request suppresses the dispatch."""
        self._conflicting_pr()
        self._write_comments(7, [])
        self._write_runs(
            "conflict-dispatch.yaml",
            "queued",
            [
                {
                    "databaseId": 555555,
                    "displayTitle": "conflict-dispatch #7",
                    "status": "queued",
                }
            ],
        )

        result = self._run(**self.DISPATCH_ENV)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self._dispatches(), [])

    def test_dispatch_skipped_when_fullsend_status_comment_is_in_flight(self) -> None:
        """A non-terminal Bot fullsend status comment suppresses the dispatch."""
        self._conflicting_pr()
        self._write_comments(
            7,
            [
                {
                    "body": "<!-- fullsend:agent-status:123456789 -->\n"
                    "🤖 Fix · Started 1:00 PM UTC",
                    "user": {"login": "fullsend-ai[bot]", "type": "Bot"},
                }
            ],
        )

        result = self._run(**self.DISPATCH_ENV)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self._dispatches(), [])
        self.assertIn("dispatched=0", result.stdout)
        # The status-comment signal fires before any run-list probe.
        self.assertNotIn("run list", self._log())

    def test_dispatch_not_skipped_when_fullsend_status_comment_is_terminal(
        self,
    ) -> None:
        """A terminal Bot fullsend status comment does not suppress the dispatch."""
        self._conflicting_pr()
        self._write_comments(
            7,
            [
                {
                    "body": "<!-- fullsend:agent-status:123456789 -->\n"
                    "🤖 Fix · Started 1:00 PM UTC\n"
                    "<!-- fullsend:status:terminal -->",
                    "user": {"login": "fullsend-ai[bot]", "type": "Bot"},
                }
            ],
        )

        result = self._run(**self.DISPATCH_ENV)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self._dispatches()), 1)

    def test_dispatch_not_skipped_when_status_comment_is_human_authored(self) -> None:
        """A human comment quoting the status markers does not suppress."""
        self._conflicting_pr()
        self._write_comments(
            7,
            [
                {
                    "body": "<!-- fullsend:agent-status:123456789 -->\n"
                    "🤖 Fix · Started 1:00 PM UTC",
                    "user": {"login": "mallory", "type": "User"},
                }
            ],
        )

        result = self._run(**self.DISPATCH_ENV)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self._dispatches()), 1)

    def test_dispatch_not_skipped_when_comment_lacks_agent_status_marker(self) -> None:
        """A Bot comment without the agent-status marker does not suppress."""
        self._conflicting_pr()
        self._write_comments(
            7,
            [
                {
                    "body": "🤖 Fix · Started 1:00 PM UTC",
                    "user": {"login": "fullsend-ai[bot]", "type": "Bot"},
                }
            ],
        )

        result = self._run(**self.DISPATCH_ENV)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self._dispatches()), 1)

    def test_dispatch_run_for_a_different_pr_does_not_suppress(self) -> None:
        """A dispatch run for another pull request does not suppress the dispatch."""
        self._conflicting_pr()
        self._write_comments(7, [])
        self._write_runs(
            "conflict-dispatch.yaml",
            "queued",
            [
                {
                    "databaseId": 555555,
                    "displayTitle": "conflict-dispatch #8",
                    "status": "queued",
                }
            ],
        )

        result = self._run(**self.DISPATCH_ENV)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self._dispatches()), 1)

    def test_finished_dispatch_run_does_not_suppress(self) -> None:
        """A completed dispatch run for the pull request does not suppress the dispatch."""
        self._conflicting_pr()
        self._write_comments(7, [])
        self._write_runs(
            "conflict-dispatch.yaml",
            "in_progress",
            [
                {
                    "databaseId": 555555,
                    "displayTitle": "conflict-dispatch #7",
                    "status": "completed",
                }
            ],
        )

        result = self._run(**self.DISPATCH_ENV)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self._dispatches()), 1)

    def test_dispatch_run_probes_run_name_not_branch(self) -> None:
        """The dispatch probe matches run names; the fullsend probe uses the branch."""
        self._conflicting_pr()
        self._write_comments(7, [])
        # No active dispatch run; suppression comes from the fullsend probe.
        self._write_runs(
            "conflict-dispatch.yaml",
            "in_progress",
            [
                {
                    "databaseId": 555555,
                    "displayTitle": "conflict-dispatch #7",
                    "status": "completed",
                }
            ],
        )
        # No queued runs (fixture absent); the in_progress probe finds one.
        self._write_runs("fullsend.yaml", "in_progress", [{"status": "in_progress"}])

        result = self._run(**self.DISPATCH_ENV)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self._dispatches(), [])
        log = self._log()
        dispatch_lines = [
            line for line in log.splitlines() if "conflict-dispatch.yaml" in line
        ]
        expected_queued = (
            "run list --repo o/r --workflow conflict-dispatch.yaml"
            " --status queued --limit 20 --json databaseId,displayTitle,status"
        )
        expected_in_progress = (
            "run list --repo o/r --workflow conflict-dispatch.yaml"
            " --status in_progress --limit 20 --json databaseId,displayTitle,status"
        )
        # The probe runs once per status, in order.
        self.assertEqual(dispatch_lines, [expected_queued, expected_in_progress])
        for line in dispatch_lines:
            self.assertNotIn("--branch", line)
        fullsend_lines = [line for line in log.splitlines() if "fullsend.yaml" in line]
        # Queued finds nothing, so the in_progress probe also runs.
        self.assertEqual(len(fullsend_lines), 2)
        for line in fullsend_lines:
            self.assertIn("--branch agent/7-fix", line)

    def test_fake_gh_run_list_honors_branch_filtering(self) -> None:
        """Verify fake_gh faithfully models GitHub Actions branch query behavior.

        1. When ``gh run list`` is called with ``--branch`` for a workflow
           that supports branch filtering (e.g. ``fullsend.yaml``), returned
           runs must match ``head_branch == queried branch``; non-matching
           runs must be excluded.
        2. When a fixture entry omits ``head_branch``, fake_gh retains it for
           backward compatibility with pre-existing fixtures that do not set
           the key.
        3. When ``gh run list`` is called with ``--branch`` for
           ``workflow_dispatch``-only workflows (e.g. ``conflict-dispatch.yaml``)
           where GitHub Actions returns empty results in production, fake_gh
           must return empty results rather than returning canned fixture runs.
        """
        self._write_runs(
            "fullsend.yaml",
            "in_progress",
            [
                {"status": "in_progress", "head_branch": "agent/7-fix"},
                {"status": "in_progress", "head_branch": "agent/9-fix"},
                {"status": "in_progress"},
            ],
        )

        result = self._run_gh(
            "run",
            "list",
            "--repo",
            REPO,
            "--workflow",
            "fullsend.yaml",
            "--branch",
            "agent/7-fix",
            "--status",
            "in_progress",
            "--json",
            "status",
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            json.loads(result.stdout),
            [
                {"status": "in_progress", "head_branch": "agent/7-fix"},
                {"status": "in_progress"},
            ],
        )

        # Fixture entries with no head_branch key are returned even when the
        # queried branch matches no entry with an explicit head_branch.
        result_unmatched = self._run_gh(
            "run",
            "list",
            "--repo",
            REPO,
            "--workflow",
            "fullsend.yaml",
            "--branch",
            "agent/other",
            "--status",
            "in_progress",
            "--json",
            "status",
        )

        self.assertEqual(result_unmatched.returncode, 0, result_unmatched.stderr)
        self.assertEqual(
            json.loads(result_unmatched.stdout),
            [{"status": "in_progress"}],
        )

        # When all fixture entries specify head_branch and none match the
        # queried branch, the generic filter returns an empty array.
        self._write_runs(
            "fullsend.yaml",
            "in_progress",
            [
                {"status": "in_progress", "head_branch": "agent/7-fix"},
                {"status": "in_progress", "head_branch": "agent/9-fix"},
            ],
        )

        result_none_matching = self._run_gh(
            "run",
            "list",
            "--repo",
            REPO,
            "--workflow",
            "fullsend.yaml",
            "--branch",
            "agent/other",
            "--status",
            "in_progress",
            "--json",
            "status",
        )

        self.assertEqual(
            result_none_matching.returncode, 0, result_none_matching.stderr
        )
        self.assertEqual(json.loads(result_none_matching.stdout), [])

        self._write_runs(
            "conflict-dispatch.yaml",
            "in_progress",
            [
                {
                    "databaseId": 555555,
                    "displayTitle": "conflict-dispatch #7",
                    "status": "in_progress",
                }
            ],
        )

        result = self._run_gh(
            "run",
            "list",
            "--repo",
            REPO,
            "--workflow",
            "conflict-dispatch.yaml",
            "--branch",
            "main",
            "--status",
            "in_progress",
            "--json",
            "databaseId,displayTitle,status",
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), [])

    def test_dispatch_skipped_when_fullsend_run_is_queued(self) -> None:
        """An active fullsend run on the branch suppresses the dispatch."""
        self._conflicting_pr()
        self._write_comments(7, [])
        self._write_runs("fullsend.yaml", "queued", [{"status": "queued"}])

        result = self._run(**self.DISPATCH_ENV)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self._dispatches(), [])

    def test_dispatch_api_failure_counts_as_error(self) -> None:
        """A failed dispatch call is an error and posts no marker comment."""
        self._conflicting_pr()
        self._write_comments(7, [])

        result = self._run(**self.DISPATCH_ENV, FAKE_GH_FAIL_DISPATCH="1")

        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self._dispatches(), [])
        self.assertIn("dispatch", result.stderr)
        self.assertNotIn("test-dispatch-token", result.stderr)
        marker_comments = [
            c for c in self._comments(7) if self.DISPATCH_MARKER in c.get("body", "")
        ]
        self.assertEqual(marker_comments, [])
        # The labels and the router comment are still applied.
        self.assertEqual(sorted(self._labels(7)), ["merge-conflict", "needs-human"])

    def test_marker_comment_failure_fails_and_next_scan_redispatches(self) -> None:
        """A failed marker comment post fails the run; a later scan dispatches."""
        self._conflicting_pr()
        self._write_comments(7, [])

        first = self._run(**self.DISPATCH_ENV, FAKE_GH_FAIL_COMMENT="1")

        self.assertNotEqual(first.returncode, 0)
        self.assertEqual(len(self._dispatches()), 1)
        self.assertIn("pull request #7: dispatch", first.stderr)
        marker_comments = [
            c for c in self._comments(7) if self.DISPATCH_MARKER in c.get("body", "")
        ]
        self.assertEqual(marker_comments, [])
        # The labels and the router comment are still applied.
        self.assertEqual(sorted(self._labels(7)), ["merge-conflict", "needs-human"])

        second = self._run(**self.DISPATCH_ENV)

        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(len(self._dispatches()), 2)

    def test_dispatch_disabled_without_token(self) -> None:
        """Without DISPATCH_TOKEN no dispatch call happens at all."""
        self._conflicting_pr()
        self._write_comments(7, [])

        result = self._run()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self._dispatches(), [])
        self.assertNotIn("dispatches", self._log())
        self.assertIn("dispatched=0", result.stdout)

    def test_invalid_fix_handoff_cap_is_an_error(self) -> None:
        """An invalid FIX_HANDOFF_CAP fails the run and dispatches nothing."""
        self._conflicting_pr()
        self._write_comments(7, [])

        result = self._run(**self.DISPATCH_ENV, FIX_HANDOFF_CAP="abc")

        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self._dispatches(), [])
        self.assertIn("FIX_HANDOFF_CAP", result.stderr)

    def test_handoff_cap_above_1000_is_an_error(self) -> None:
        """A FIX_HANDOFF_CAP above 1000 fails the run and dispatches nothing."""
        self._conflicting_pr()
        self._write_comments(7, [])

        result = self._run(**self.DISPATCH_ENV, FIX_HANDOFF_CAP="1001")

        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self._dispatches(), [])
        self.assertIn("1000", result.stderr)

    # -- workflow content ----------------------------------------------------

    def test_workflow_content(self) -> None:
        """The workflow exists, triggers on the three events, and is safe."""
        text = WORKFLOW.read_text(encoding="utf-8")

        self.assertIn("name: conflict-router", text)
        self.assertRegex(text, r"(?m)^on:")
        self.assertRegex(text, r"(?m)^  push:")
        self.assertRegex(text, r"branches:\s*\[main\]")
        self.assertRegex(text, r"(?m)^  schedule:")
        self.assertIn('cron: "*/15 * * * *"', text)
        self.assertRegex(text, r"(?m)^  pull_request:")
        self.assertIn("synchronize", text)
        self.assertIn("closed", text)

        self.assertNotIn("pull_request_target:", text)
        self.assertNotRegex(text, r"(?m)^pull_request_target:")
        match = re.search(r"(?m)^    permissions:\n((?:^      \S[^\n]*\n)+)", text)
        self.assertIsNotNone(match, "job-level permissions block not found")
        job_permissions = dict(
            re.findall(r"(?m)^      ([a-z-]+): (\w+)", match.group(1))
        )
        self.assertEqual(
            job_permissions,
            {
                "actions": "read",
                "contents": "read",
                "issues": "write",
                "pull-requests": "write",
            },
        )
        self.assertNotRegex(text, r"(?m)^permissions:")

        self.assertIn("actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1", text)
        mint = re.search(
            r"(?ms)^      - name: Mint the dispatch App token\n"
            r".*?(?=^      - name: )",
            text,
        )
        self.assertIsNotNone(mint, "Mint the dispatch App token step not found")
        for permission in (
            "permission-actions: write",
            "permission-issues: write",
            "permission-pull-requests: write",
            "permission-contents: read",
        ):
            self.assertIn(permission, mint.group(0))
        check_app = re.search(
            r"(?ms)^      - name: Check dispatch App secrets\n"
            r".*?(?=^      - name: )",
            text,
        )
        self.assertIsNotNone(check_app, "Check dispatch App secrets step not found")
        mint_if = (
            "if: steps.check-app.outputs.present == 'true' && !(github.event_name"
            " == 'pull_request' && github.event.action == 'closed')"
        )
        self.assertIn(mint_if, mint.group(0))
        self.assertIn("continue-on-error: true", mint.group(0))
        router_step = re.search(
            r"(?ms)^      - name: Run the conflict router\n.*?(?=^      - name: |\Z)",
            text,
        )
        self.assertIsNotNone(router_step, "Run the conflict router step not found")
        self.assertIn("if: always()", router_step.group(0))
        self.assertIn("persist-credentials: false", text)
        self.assertIn(
            "format('refs/heads/{0}', github.event.pull_request.base.ref)", text
        )
        self.assertNotIn("base.sha", text)
        self.assertIn("-f scripts/conflict_router.py", text)
        self.assertIn("not found on checkout; skipping.", text)
        self.assertIn("python3 scripts/conflict_router.py", text)
        self.assertIn("runs-on: ubuntu-latest", text)
        self.assertIn("timeout-minutes: 10", text)
        self.assertIn("github.event.action == 'closed'", text)
        self.assertIn("format('closed-{0}', github.event.pull_request.number)", text)
        self.assertIn("'scan'", text)
        self.assertIn(
            "github.event.pull_request.head.repo.id != github.repository_id",
            text,
        )
        self.assertIn("format('fork-{0}', github.event.pull_request.number)", text)
        self.assertIn("github.event_name == 'pull_request'", text)
        self.assertIn(
            "cancel-in-progress: ${{ github.event.action != 'closed' }}", text
        )
        self.assertIn(
            "github.event.pull_request.head.repo.id == github.repository_id", text
        )
        self.assertIn("|| github.sha", text)

        for name in ("EVENT_NAME", "EVENT_ACTION", "EVENT_PR"):
            self.assertIn(f"{name}: ${{{{ github.event", text)
        self.assertIn("DISPATCH_TOKEN: ${{ steps.dispatch-token.outputs.token }}", text)
        self.assertIn("FIX_HANDOFF_CAP: ${{ vars.FIX_HANDOFF_CAP }}", text)
        block_indent = None
        for line in text.splitlines():
            stripped = line.strip()
            indent = len(line) - len(line.lstrip(" "))
            if block_indent is not None:
                if stripped == "" or indent > block_indent:
                    self.assertNotIn("${{", line)
                    continue
                block_indent = None
            if stripped.startswith("run:"):
                self.assertNotIn("${{", line)
                if stripped in ("run: |", "run: >-"):
                    block_indent = indent
        run_block = re.search(
            r"(?ms)^        run: \|\n((?:^          [^\n]*\n)+)",
            check_app.group(0),
        )
        self.assertIsNotNone(
            run_block, "Check dispatch App secrets run block not found"
        )
        self.assertNotIn("${{", run_block.group(1))


if __name__ == "__main__":
    unittest.main()
