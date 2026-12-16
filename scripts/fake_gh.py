#!/usr/bin/env python3
"""Shared hermetic fake ``gh`` CLI for repository gate test scripts.

``scripts/test_conflict_router.py`` and
``scripts/test_conflict_dispatch_workflow.py`` each embedded their own
multiline ``FAKE_GH`` shell stub (issue #1022). The two copies drifted:
one used a ``python3 -c`` implementation under ``bash``, the other used
``jq`` under ``/bin/sh``, and only the first supported ``gh pr edit``
and ``gh label create`` while only the second supported ``gh api
--jq``. Hardening one copy (PR #1009) did not propagate to the other,
so a sibling test kept masking the same production defect. This module
centralizes one canonical implementation so a future fix applies to
every consumer at once.

The fake serves canned GitHub API responses from fixture files written
into ``FAKE_GH_DIR`` by the caller, and logs every invocation to
``FAKE_GH_LOG`` (one line per call, the raw argument vector) when that
variable is set. No network access is used.

Supported commands:

``gh api``
    ``GET`` reads from ``pulls.json``, ``commits_<n>.json``,
    ``comments_<n>.json`` / ``comments.json`` (a PR-number-specific
    fixture wins; a generic fallback covers callers that query a
    single pull request per test run), ``issue_<n>.json`` /
    ``issue.json`` (``repos/*/issues/<n>``, the plain issue lookup --
    distinct from the ``.../issues/<n>/comments`` path above), or
    ``permission_<actor>.json`` / ``permission.json``
    (``repos/*/collaborators/<actor>/permission``). ``--jq EXPR``
    filters the
    response through the real ``jq`` binary, matching ``gh api``'s own
    ``--jq`` semantics, so ``jq`` must be on ``PATH`` for tests that
    use it. ``-X POST`` supports
    ``repos/*/issues/*/comments`` (appends to ``comments_<n>.json``)
    and ``repos/*/actions/workflows/*/dispatches`` (appends to
    ``dispatches.jsonl``, reading the payload from stdin per
    ``--input -``). ``FAKE_GH_FAIL_COMMENT=1`` fails only a comment
    whose body contains ``conflict-dispatch``; ``FAKE_GH_FAIL_DISPATCH=1``
    fails the dispatch POST. On the ``GET`` side of the same path,
    ``FAKE_GH_FAIL_COMMENTS=1`` fails every comments fetch.
``gh pr view <n>``
    Serves ``view_<n>.json``, falling back to the generic
    ``view.json`` fixture. ``FAKE_GH_FAIL_VIEW=1`` forces failure.
``gh pr edit <n> --add-label / --remove-label``
    Mutates a ``labels_<n>`` space-separated fixture file.
``gh label create``
    Succeeds unless ``label_create_fail_once`` (consumed after one
    failure) or ``label_create_fail`` (its contents become stderr) is
    present in ``FAKE_GH_DIR``.
``gh run list --branch``
    Serves ``runs_<workflow>.json`` or ``runs_<workflow>_<status>.json``,
    filtered by ``head_branch`` when ``--branch`` is given: a fixture
    entry missing ``head_branch`` is retained (backward compatibility),
    and ``workflow_dispatch``-only workflows (``conflict-dispatch.yaml``)
    always return ``[]`` for a branch query, mirroring GitHub Actions.
    ``FAKE_GH_FAIL_RUNLIST=1`` forces failure.
``gh workflow run``
    Succeeds unless ``FAKE_GH_FAIL_WORKFLOW_RUN=1``.

``FAKE_GH_FAIL=1`` forces every command to fail before it is parsed.
"""

from __future__ import annotations

from pathlib import Path

SCRIPT = r"""#!/usr/bin/env bash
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
    jq_expr=""
    while [ $# -gt 0 ]; do
      case "$1" in
        --paginate) shift ;;
        --input) shift 2 ;;
        --jq) jq_expr="$2"; shift 2 ;;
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
        response="$(cat "${FAKE_GH_DIR}/pulls.json")"
        ;;
      repos/*/pulls/*/commits\?*)
        rest="${path#*/pulls/}"
        n="${rest%%/commits*}"
        response="$(cat "${FAKE_GH_DIR}/commits_${n}.json")"
        ;;
      repos/*/issues/*/comments\?*)
        if [ "${FAKE_GH_FAIL_COMMENTS:-0}" = "1" ]; then
          echo "fake gh: comments fetch failed" >&2
          exit 1
        fi
        rest="${path#*issues/}"
        n="${rest%%/comments*}"
        if [ -f "${FAKE_GH_DIR}/comments_${n}.json" ]; then
          response="$(cat "${FAKE_GH_DIR}/comments_${n}.json")"
        elif [ -f "${FAKE_GH_DIR}/comments.json" ]; then
          response="$(cat "${FAKE_GH_DIR}/comments.json")"
        else
          response='[]'
        fi
        ;;
      repos/*/collaborators/*/permission)
        rest="${path#*/collaborators/}"
        actor="${rest%/permission}"
        if [ -f "${FAKE_GH_DIR}/permission_${actor}.json" ]; then
          response="$(cat "${FAKE_GH_DIR}/permission_${actor}.json")"
        else
          response="$(cat "${FAKE_GH_DIR}/permission.json")"
        fi
        ;;
      repos/*/issues/*)
        n="${path#*/issues/}"
        if [ -f "${FAKE_GH_DIR}/issue_${n}.json" ]; then
          response="$(cat "${FAKE_GH_DIR}/issue_${n}.json")"
        else
          response="$(cat "${FAKE_GH_DIR}/issue.json")"
        fi
        ;;
      *)
        echo "fake gh: unhandled api path: ${path}" >&2
        exit 1
        ;;
    esac
    if [ -n "${jq_expr}" ]; then
      printf '%s' "${response}" | jq -r "${jq_expr}"
    else
      printf '%s' "${response}"
    fi
    ;;
  pr)
    shift
    sub="${1:-}"
    shift || true
    if [ "$sub" = "view" ]; then
      if [ "${FAKE_GH_FAIL_VIEW:-0}" = "1" ]; then
        echo "fake gh: pr view failed" >&2
        exit 1
      fi
      n="${1:-}"
      shift || true
      if [ -n "$n" ] && [ -f "${FAKE_GH_DIR}/view_${n}.json" ]; then
        cat "${FAKE_GH_DIR}/view_${n}.json"
      elif [ -f "${FAKE_GH_DIR}/view.json" ]; then
        cat "${FAKE_GH_DIR}/view.json"
      else
        echo "fake gh: no view fixture for pr ${n}" >&2
        exit 1
      fi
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
  workflow)
    shift
    sub="${1:-}"
    shift || true
    if [ "$sub" != "run" ]; then
      echo "fake gh: unsupported workflow subcommand: ${sub}" >&2
      exit 1
    fi
    if [ "${FAKE_GH_FAIL_WORKFLOW_RUN:-0}" = "1" ]; then
      echo "fake gh: workflow run failed" >&2
      exit 1
    fi
    exit 0
    ;;
  *)
    echo "fake gh: unsupported command: ${cmd}" >&2
    exit 1
    ;;
esac
"""


def write(bin_dir: Path, *, name: str = "gh") -> Path:
    """Write the fake ``gh`` script into *bin_dir* and make it executable.

    Returns the path to the written file. The caller is responsible
    for putting *bin_dir* on ``PATH`` and for symlinking the host
    tools the script shells out to (``bash`` is the interpreter;
    ``python3`` runs the JSON helpers; ``jq`` is required only by
    tests that pass ``gh api --jq``).
    """
    path = bin_dir / name
    path.write_text(SCRIPT, encoding="utf-8")
    path.chmod(0o755)
    return path
