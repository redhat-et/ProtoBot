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
    single pull request per test run). When the call passes
    ``--paginate``, ``comments_multipage_<n>.json`` / ``comments_multipage.json``
    (preferred over the single-page fixtures above, PR-specific fixture
    winning) instead serves a multi-page response: a JSON array of
    pages, each page itself an array of comment objects, concatenated
    back to back with no separators (``[...][...]``) -- the same raw
    stream shape ``gh api --paginate`` emits for a multi-page result
    without ``--jq`` (issue #1191). ``issue_<n>.json`` /
    ``issue.json`` (``repos/*/issues/<n>``, the plain issue lookup --
    distinct from the ``.../issues/<n>/comments`` path above, and
    gated by ``issue_body_fail`` / ``issue_body_fail_once`` or
    ``authoritative_labels_fail`` / ``authoritative_labels_fail_once``
    depending on whether ``--jq`` mentions ``labels``),
    ``issue_labels_<n>.json`` / ``issue_labels.json`` (an array of
    ``{"name": ...}`` objects served by ``repos/*/issues/<n>/labels``,
    gated by ``issue_labels_fail`` / ``issue_labels_fail_once``), or
    ``permission_<actor>.json`` / ``permission.json``
    (``repos/*/collaborators/<actor>/permission``). ``repos/*/pulls``
    is gated by ``pulls_fail`` / ``pulls_fail_once``.
    ``repos/*/actions/runs?status=<status>`` serves
    ``runs_<status>.json`` (default ``{"workflow_runs": []}``), or, when
    a ``run_transition.json`` fixture is present, the shared
    ``run_transition`` response-sequence primitive instead -- both the
    ``queued`` and ``in_progress`` status queries read the same
    sequence, modeling a run that is queued on the first poll and
    in progress by the second; gated by ``runs_fail`` /
    ``runs_fail_once``. A bare ``repos/<owner>/<name>`` (no further
    path) serves ``repo.json``; gated by ``repo`` under the generic
    fail primitive below.
    ``repos/<repo>/compare/<base>...<head>`` serves
    ``compare_<sanitized>.json``, where ``<sanitized>`` is the part
    after ``/compare/`` with every non-alphanumeric character mapped to
    ``_``; gated by ``compare``. ``repos/<repo>/pulls/<n>`` (no query)
    serves ``pull_<n>.json`` and exits 1 when the fixture is missing;
    gated by ``pull``. ``repos/<repo>/pulls/<n>/reviews`` serves
    ``reviews_<n>.json`` (default ``[]``); gated by ``reviews``. When
    the call passes ``--paginate``, ``reviews_multipage_<n>.json`` /
    ``reviews_multipage.json`` (preferred over the single-page fixture,
    PR-specific fixture winning) instead serves a multi-page response:
    a JSON array of pages, each page itself an array of review objects,
    concatenated back to back with no separators (``[...][...]``) -- the
    same raw stream shape ``gh api --paginate`` emits for a multi-page
    result without ``--jq``.
    ``repos/<repo>/issues/<n>/timeline`` serves ``timeline_<n>.json``
    (exits 1 when the fixture is missing, like ``compare`` and
    ``commits``); gated by ``timeline``.
    ``repos/<repo>/commits/<sha>`` serves ``commit_<sanitized-sha>.json``,
    sanitized like the compare fixture (exits 1 when missing); gated by
    ``commit``. ``repos/<repo>/commits/<sha>/check-runs`` serves
    ``check_runs_<sanitized-sha>.json`` (default ``{"check_runs": []}``),
    ignoring an optional ``?check_name=...`` query string (the fixture
    serves the same unfiltered list); gated by ``check_runs``.

    ``--jq EXPR`` filters the
    response through the real ``jq`` binary, matching ``gh api``'s own
    ``--jq`` semantics, so ``jq`` must be on ``PATH`` for tests that
    use it. ``-X POST`` supports
    ``repos/*/issues/*/comments`` (appends to ``comments_<n>.json``)
    and ``repos/*/actions/workflows/*/dispatches`` (appends to
    ``dispatches.jsonl``, reading the payload from stdin per
    ``--input -``). ``FAKE_GH_FAIL_COMMENT=1`` fails only a comment
    whose body contains ``conflict-dispatch``; ``FAKE_GH_FAIL_DISPATCH=1``
    fails the dispatch POST. On the ``GET`` side of the same path,
    ``FAKE_GH_FAIL_COMMENTS=1`` fails every comments fetch. The
    generic ``<name>_fail`` / ``<name>_fail_once`` fail primitive below
    additionally gates the comment POST under the ``comment_post`` name,
    independent of the body-marker check.
``gh api graphql``
    When the ``-f``/``-F`` ``query=`` argument contains
    ``enqueuePullRequest``, the merge-queue enqueue mutation path runs
    instead: ``pullRequestId`` and ``expectedHeadOid`` are parsed from
    the ``-F``/``-f`` arguments (``-f query=`` and ``-F query=`` are
    both recognized); ``enqueue_fail_once`` consumes one failure,
    ``enqueue_fail`` fails every call while present, and either prints
    a GraphQL-style ``{"errors": [...]}`` object to stderr and exits 1.
    Otherwise one line ``{"pullRequestId": ..., "expectedHeadOid": ...}``
    is appended to ``enqueued.jsonl`` in ``FAKE_GH_DIR`` and a canned
    ``{"data": {"enqueuePullRequest": {"mergeQueueEntry": {"id":
    "MQUE_fake", "state": "AWAITING_CHECKS", "position": 1}}}}`` response
    is printed (both exit 0). A missing ``pullRequestId`` or
    ``expectedHeadOid`` exits 1. A ``graphql_raw_enqueue`` fixture, if
    present, is printed verbatim instead, bypassing the canned response,
    the ``enqueued.jsonl`` append, and the argument requirement, for
    simulating an unexpected response shape. The ``isInMergeQueue`` path (query
    contains ``isInMergeQueue`` but not ``enqueuePullRequest``, or any
    other query) keeps the previous behavior: it serves
    ``{"data": {"repository": {"pullRequest": {"state": ...,
     "isInMergeQueue": ...}}}}``, reading ``state`` from the
    ``pr_state_<n>`` response-sequence primitive (default ``"OPEN"``)
    and ``isInMergeQueue`` from the ``merge_queue_<n>`` primitive
    (default ``"false"``, served as a JSON boolean like GitHub), where
    ``<n>`` is the ``pr`` field passed via
    ``-F pr=<n>``. ``--jq EXPR`` filters either response through the real
    ``jq`` binary. A ``graphql_raw_<n>`` fixture, if present, is
    printed verbatim instead, bypassing both the JSON response and
    ``--jq`` on the ``isInMergeQueue`` path, for simulating an unexpected
    response shape. ``graphql_fail`` / ``graphql_fail_once`` gate the
    whole call (both paths).
``gh pr view <n>``
    ``FAKE_GH_FAIL_VIEW=1`` forces failure regardless of ``--json``.
    With ``--json mergeable,baseRefName`` or ``--json mergeable``,
    serves the ``mergeable_<n>`` response-sequence primitive (default
    ``"CONFLICTING"``) and the ``base_ref_name_<n>`` primitive (default
    ``"main"``); gated by ``mergeable_view_fail`` /
    ``mergeable_view_fail_once``. With ``--json labels``, serves the
    names from the ``labels_<n>`` fixture (see ``gh pr edit`` below);
    gated by ``labels_view_fail`` / ``labels_view_fail_once``. Without
    ``--json``, or with any other field list, serves ``view_<n>.json``
    whole, falling back to the generic ``view.json`` fixture -- the
    contract every consumer predating issue #1225 relies on. ``--jq
    EXPR`` filters any of the above responses through the real ``jq``
    binary.
``gh pr edit <n> --add-label / --remove-label``
    Mutates a ``labels_<n>`` space-separated fixture file. Gated by
    ``label_edit_fail`` / ``label_edit_fail_once``.
``gh label create``
    Succeeds unless ``label_create_fail_once`` (consumed after one
    failure) or ``label_create_fail`` (its contents become stderr) is
    present in ``FAKE_GH_DIR`` -- the ``label_create`` name under the
    generic fail primitive below.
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

Generic primitives (issue #1225), used by the call sites documented
above and available to future consumers:

response-sequence
    ``sequence_value <name> <default>`` reads
    ``<FAKE_GH_DIR>/<name>.json``. A JSON array fixture is walked one
    element per call, persisting the position in a sibling
    ``.<name>.index`` file and repeating the last element once
    exhausted; a scalar fixture is returned unchanged on every call;
    a missing fixture yields ``<default>``. An array element (or a
    scalar fixture) that is a JSON object or array is re-serialized
    with ``json.dumps`` instead of printed via ``str()``, so a
    sequence can carry structured responses (e.g. a
    ``{"workflow_runs": [...]}`` page) and not just the string/number
    scalars the pr-view and graphql primitives above use.
fail-once / fail-always
    ``maybe_fail <name>`` fails the call if ``<FAKE_GH_DIR>/<name>_fail_once``
    exists (consumed after one failure) or ``<FAKE_GH_DIR>/<name>_fail``
    exists (fails every call while present); either fixture's content,
    if any, becomes the stderr message.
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

# Generic response-sequence primitive (issue #1225). See the module
# docstring for the fixture contract.
sequence_value() {
  local name="$1" default="$2" fixture idx_file idx next
  fixture="${FAKE_GH_DIR}/${name}.json"
  if [ ! -f "${fixture}" ]; then
    printf '%s' "${default}"
    return 0
  fi
  idx_file="${FAKE_GH_DIR}/.${name}.index"
  idx=0
  if [ -f "${idx_file}" ]; then idx="$(cat "${idx_file}")"; fi
  case "${idx}" in
    ''|*[!0-9]*) idx=0 ;;
  esac
  next=$((idx + 1))
  printf '%s' "${next}" > "${idx_file}"
  python3 -c '
import json, sys
fixture, pos, default = sys.argv[1], int(sys.argv[2]), sys.argv[3]
with open(fixture, encoding="utf-8") as fh:
    value = json.load(fh)
if isinstance(value, list):
    element = value[min(pos, len(value)) - 1] if value else default
else:
    element = value
# A structured element (object/array) is re-serialized so a caller can
# pipe it through jq; a string/number/bool/null scalar prints as before.
print(element if isinstance(element, str) else
      (json.dumps(element) if isinstance(element, (dict, list)) else str(element)),
      end="")
' "${fixture}" "${next}" "${default}"
}

# Generic fail-once / fail-always primitive (issue #1225). See the
# module docstring for the fixture contract.
maybe_fail() {
  local name="$1" once always msg
  once="${FAKE_GH_DIR}/${name}_fail_once"
  always="${FAKE_GH_DIR}/${name}_fail"
  if [ -f "${once}" ]; then
    msg="$(cat "${once}")"
    python3 -c 'import os, sys; os.remove(sys.argv[1])' "${once}"
    echo "${msg:-fake gh: ${name} failed}" >&2
    return 1
  fi
  if [ -f "${always}" ]; then
    msg="$(cat "${always}")"
    echo "${msg:-fake gh: ${name} failed}" >&2
    return 1
  fi
  return 0
}

# Multi-page response primitive (issue #1191). See the module docstring
# for the fixture contract. Prints each page's JSON array back to back
# (no separators), matching the raw concatenated-array stream `gh api
# --paginate` emits without `--jq`.
concat_pages() {
  local fixture="$1"
  python3 -c '
import json, sys
with open(sys.argv[1], encoding="utf-8") as fh:
    pages = json.load(fh)
sys.stdout.write("".join(json.dumps(page) for page in pages))
' "${fixture}"
}

# Slug for fixture names: every non-alphanumeric character in the
# argument maps to `_` (compare basehead, commit shas).
slug() {
  python3 -c 'import re, sys; print(re.sub(r"[^0-9A-Za-z]", "_", sys.argv[1]), end="")' "$1"
}

cmd="${1:-}"
case "$cmd" in
  api)
    shift
    if [ "${1:-}" = "graphql" ]; then
      shift
      pr_number=""
      query_string=""
      pull_request_id=""
      expected_head_oid=""
      jq_expr=""
      # -f and -F both carry query=/pullRequestId=/expectedHeadOid=;
      # -F pr=<n> selects the fixture for the isInMergeQueue path.
      while [ $# -gt 0 ]; do
        case "$1" in
          -F|-f)
            case "$2" in
              pr=*) pr_number="${2#pr=}" ;;
              query=*) query_string="${2#query=}" ;;
              pullRequestId=*) pull_request_id="${2#pullRequestId=}" ;;
              expectedHeadOid=*) expected_head_oid="${2#expectedHeadOid=}" ;;
            esac
            shift 2
            ;;
          --jq) jq_expr="$2"; shift 2 ;;
          --*) shift ;;
          *) shift ;;
        esac
      done
      if ! maybe_fail graphql; then
        exit 1
      fi
      case "${query_string}" in
        *enqueuePullRequest*)
          # GraphQL-style failure: one errors object on stderr, exit 1.
          # Mirrors maybe_fail's fixture names with GraphQL formatting.
          enqueue_fail_msg=""
          enqueue_failed=0
          if [ -f "${FAKE_GH_DIR}/enqueue_fail_once" ]; then
            enqueue_fail_msg="$(cat "${FAKE_GH_DIR}/enqueue_fail_once")"
            python3 -c 'import os, sys; os.remove(sys.argv[1])' "${FAKE_GH_DIR}/enqueue_fail_once"
            enqueue_failed=1
          elif [ -f "${FAKE_GH_DIR}/enqueue_fail" ]; then
            enqueue_fail_msg="$(cat "${FAKE_GH_DIR}/enqueue_fail")"
            enqueue_failed=1
          fi
          if [ "${enqueue_failed}" = "1" ]; then
            python3 -c 'import json, sys
msg = sys.argv[1] or "fake gh: enqueue_fail"
print(json.dumps({"errors": [{"message": msg}]}), file=sys.stderr)' "${enqueue_fail_msg}"
            exit 1
          fi
          # Verbatim raw response for the mutation: simulates an
          # unexpected response shape (e.g. null mergeQueueEntry).
          if [ -f "${FAKE_GH_DIR}/graphql_raw_enqueue" ]; then
            cat "${FAKE_GH_DIR}/graphql_raw_enqueue"
            exit 0
          fi
          if [ -z "${pull_request_id}" ] || [ -z "${expected_head_oid}" ]; then
            echo "fake gh: enqueuePullRequest requires pullRequestId and expectedHeadOid" >&2
            exit 1
          fi
          python3 -c 'import json, sys
line = {"pullRequestId": sys.argv[1], "expectedHeadOid": sys.argv[2]}
with open(sys.argv[3], "a", encoding="utf-8") as fh:
    fh.write(json.dumps(line) + "\n")' "${pull_request_id}" "${expected_head_oid}" "${FAKE_GH_DIR}/enqueued.jsonl"
          response='{"data":{"enqueuePullRequest":{"mergeQueueEntry":{"id":"MQUE_fake","state":"AWAITING_CHECKS","position":1}}}}'
          if [ -n "${jq_expr}" ]; then
            printf '%s' "${response}" | jq -r "${jq_expr}"
          else
            printf '%s\n' "${response}"
          fi
          exit 0
          ;;
      esac
      raw_fixture="${FAKE_GH_DIR}/graphql_raw_${pr_number}"
      if [ -f "${raw_fixture}" ]; then
        cat "${raw_fixture}"
        exit 0
      fi
      pr_state="$(sequence_value "pr_state_${pr_number}" "OPEN")"
      in_queue="$(sequence_value "merge_queue_${pr_number}" "false")"
      response="$(python3 -c '
import json, sys
state, in_queue = sys.argv[1], sys.argv[2]
# GitHub serves isInMergeQueue as a JSON boolean; normalize the
# fixture primitive to one (unknown scalars pass through unchanged).
value = {"true": True, "false": False}.get(in_queue.strip().lower(), in_queue)
print(json.dumps(
    {"data": {"repository": {"pullRequest": {"state": state, "isInMergeQueue": value}}}}
))
' "${pr_state}" "${in_queue}")"
      if [ -n "${jq_expr}" ]; then
        printf '%s' "${response}" | jq -r "${jq_expr}"
      else
        printf '%s\n' "${response}"
      fi
      exit 0
    fi
    method="GET"
    path=""
    body=""
    jq_expr=""
    paginate=0
    while [ $# -gt 0 ]; do
      case "$1" in
        --paginate) paginate=1; shift ;;
        --input) shift 2 ;;
        --jq) jq_expr="$2"; shift 2 ;;
        -X) method="$2"; shift 2 ;;
        -f) body="$2"; shift 2 ;;
        -F) shift 2 ;;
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
          if ! maybe_fail comment_post; then
            exit 1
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
      repos/*/compare/*)
        if ! maybe_fail compare; then
          exit 1
        fi
        part="${path#*/compare/}"
        slug="$(slug "${part}")"
        fixture="${FAKE_GH_DIR}/compare_${slug}.json"
        if [ ! -f "${fixture}" ]; then
          echo "fake gh: no compare fixture for ${part}" >&2
          exit 1
        fi
        response="$(cat "${fixture}")"
        ;;
      repos/*/commits/*/check-runs*)
        # Tolerate an optional query string (e.g. ?check_name=...); the
        # fixture still serves the same list, unfiltered.
        path_only="${path%%\?*}"
        rest="${path_only#*/commits/}"
        sha="${rest%/check-runs}"
        case "${sha}" in
          */*) echo "fake gh: unhandled api path: ${path}" >&2; exit 1 ;;
        esac
        if ! maybe_fail check_runs; then
          exit 1
        fi
        slug="$(slug "${sha}")"
        fixture="${FAKE_GH_DIR}/check_runs_${slug}.json"
        if [ -f "${fixture}" ]; then
          response="$(cat "${fixture}")"
        else
          response='{"check_runs": []}'
        fi
        ;;
      repos/*/commits/*)
        rest="${path#*/commits/}"
        case "${rest}" in
          */*) echo "fake gh: unhandled api path: ${path}" >&2; exit 1 ;;
        esac
        if ! maybe_fail commit; then
          exit 1
        fi
        slug="$(slug "${rest}")"
        fixture="${FAKE_GH_DIR}/commit_${slug}.json"
        if [ ! -f "${fixture}" ]; then
          echo "fake gh: no commit fixture for ${rest}" >&2
          exit 1
        fi
        response="$(cat "${fixture}")"
        ;;
      repos/*/pulls/*/reviews)
        rest="${path#*/pulls/}"
        n="${rest%/reviews}"
        case "${n}" in
          */*) echo "fake gh: unhandled api path: ${path}" >&2; exit 1 ;;
        esac
        if ! maybe_fail reviews; then
          exit 1
        fi
        if [ "${paginate}" = "1" ] && [ -f "${FAKE_GH_DIR}/reviews_multipage_${n}.json" ]; then
          response="$(concat_pages "${FAKE_GH_DIR}/reviews_multipage_${n}.json")"
        elif [ "${paginate}" = "1" ] && [ -f "${FAKE_GH_DIR}/reviews_multipage.json" ]; then
          response="$(concat_pages "${FAKE_GH_DIR}/reviews_multipage.json")"
        elif [ -f "${FAKE_GH_DIR}/reviews_${n}.json" ]; then
          response="$(cat "${FAKE_GH_DIR}/reviews_${n}.json")"
        else
          response='[]'
        fi
        ;;
      repos/*/issues/*/timeline)
        rest="${path#*/issues/}"
        n="${rest%/timeline}"
        case "${n}" in
          */*) echo "fake gh: unhandled api path: ${path}" >&2; exit 1 ;;
        esac
        if ! maybe_fail timeline; then
          exit 1
        fi
        fixture="${FAKE_GH_DIR}/timeline_${n}.json"
        if [ ! -f "${fixture}" ]; then
          echo "fake gh: unhandled api path: ${path}" >&2
          exit 1
        fi
        response="$(cat "${fixture}")"
        ;;
      repos/*/pulls\?*)
        if ! maybe_fail pulls; then
          exit 1
        fi
        response="$(cat "${FAKE_GH_DIR}/pulls.json")"
        ;;
      repos/*/actions/runs\?status=*)
        if ! maybe_fail runs; then
          exit 1
        fi
        status="${path#*status=}"
        status="${status%%&*}"
        if [ -f "${FAKE_GH_DIR}/run_transition.json" ]; then
          # Shared across both the queued and in_progress status queries
          # (same sequence name), so the run surfaces on whichever poll
          # the fixture's next element targets -- modeling a run that is
          # queued on the first poll and in progress by the second.
          response="$(sequence_value run_transition '{"workflow_runs": []}')"
        elif [ -f "${FAKE_GH_DIR}/runs_${status}.json" ]; then
          response="$(cat "${FAKE_GH_DIR}/runs_${status}.json")"
        else
          response='{"workflow_runs": []}'
        fi
        ;;
      repos/*/issues/*/labels)
        if ! maybe_fail issue_labels; then
          exit 1
        fi
        rest="${path#*/issues/}"
        n="${rest%/labels}"
        if [ -f "${FAKE_GH_DIR}/issue_labels_${n}.json" ]; then
          response="$(cat "${FAKE_GH_DIR}/issue_labels_${n}.json")"
        elif [ -f "${FAKE_GH_DIR}/issue_labels.json" ]; then
          response="$(cat "${FAKE_GH_DIR}/issue_labels.json")"
        else
          response='[]'
        fi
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
        if [ "${paginate}" = "1" ] && [ -f "${FAKE_GH_DIR}/comments_multipage_${n}.json" ]; then
          response="$(concat_pages "${FAKE_GH_DIR}/comments_multipage_${n}.json")"
        elif [ "${paginate}" = "1" ] && [ -f "${FAKE_GH_DIR}/comments_multipage.json" ]; then
          response="$(concat_pages "${FAKE_GH_DIR}/comments_multipage.json")"
        elif [ -f "${FAKE_GH_DIR}/comments_${n}.json" ]; then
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
        # The labels-list path above is more specific and matches first;
        # this bare issue lookup is reused for both the issue body and
        # the authoritative labels read, distinguished only by --jq, so
        # each gets its own fail gate. Bash case `*` matches `/`, so this
        # pattern also matches unhandled multi-segment sub-resources (e.g.
        # `issues/7/timeline`); reject a `/` in the extracted remainder
        # before falling back to a generic `issue.json` fixture.
        n="${path#*/issues/}"
        case "${n}" in
          */*)
            echo "fake gh: unhandled api path: ${path}" >&2
            exit 1
            ;;
        esac
        case "${jq_expr}" in
          *labels*)
            if ! maybe_fail authoritative_labels; then
              exit 1
            fi
            ;;
          *)
            if ! maybe_fail issue_body; then
              exit 1
            fi
            ;;
        esac
        if [ -f "${FAKE_GH_DIR}/issue_${n}.json" ]; then
          response="$(cat "${FAKE_GH_DIR}/issue_${n}.json")"
        else
          response="$(cat "${FAKE_GH_DIR}/issue.json")"
        fi
        ;;
      repos/*/pulls/*)
        rest="${path#*/pulls/}"
        case "${rest}" in
          */*) echo "fake gh: unhandled api path: ${path}" >&2; exit 1 ;;
        esac
        if ! maybe_fail pull; then
          exit 1
        fi
        fixture="${FAKE_GH_DIR}/pull_${rest}.json"
        if [ ! -f "${fixture}" ]; then
          echo "fake gh: no pull fixture for pr ${rest}" >&2
          exit 1
        fi
        response="$(cat "${fixture}")"
        ;;
      *)
        # Bare repository lookup: repos/<owner>/<name> exactly (one
        # slash after repos/). Anything deeper stays unhandled.
        rest="${path#repos/}"
        case "$path" in
          repos/*)
            case "$rest" in
              */*/*) ;;
              */*)
                if ! maybe_fail repo; then
                  exit 1
                fi
                if [ ! -f "${FAKE_GH_DIR}/repo.json" ]; then
                  echo "fake gh: no repo.json fixture for ${rest}" >&2
                  exit 1
                fi
                response="$(cat "${FAKE_GH_DIR}/repo.json")"
                ;;
            esac
            ;;
        esac
        if [ -z "${response+x}" ]; then
          echo "fake gh: unhandled api path: ${path}" >&2
          exit 1
        fi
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
      json_fields=""
      jq_expr=""
      while [ $# -gt 0 ]; do
        case "$1" in
          --repo) shift 2 ;;
          --json) json_fields="$2"; shift 2 ;;
          --jq) jq_expr="$2"; shift 2 ;;
          *) shift ;;
        esac
      done
      # Only the two structured field sets pre-fix-branch-sync.sh reads
      # (issue #1225) are synthesized from per-field fixtures; any other
      # --json field list -- including no --json at all -- falls back to
      # serving the whole view_<n>.json / view.json fixture verbatim, the
      # way every other consumer of this fake has always used it.
      case "${json_fields}" in
        mergeable,baseRefName)
          if ! maybe_fail mergeable_view; then
            exit 1
          fi
          mergeable="$(sequence_value "mergeable_${n}" "CONFLICTING")"
          base_ref_name="$(sequence_value "base_ref_name_${n}" "main")"
          response="$(python3 -c '
import json, sys
print(json.dumps({"mergeable": sys.argv[1], "baseRefName": sys.argv[2]}))
' "${mergeable}" "${base_ref_name}")"
          ;;
        mergeable)
          if ! maybe_fail mergeable_view; then
            exit 1
          fi
          mergeable="$(sequence_value "mergeable_${n}" "CONFLICTING")"
          response="$(python3 -c '
import json, sys
print(json.dumps({"mergeable": sys.argv[1]}))
' "${mergeable}")"
          ;;
        labels)
          if ! maybe_fail labels_view; then
            exit 1
          fi
          response="$(python3 -c '
import json, sys
path = sys.argv[1]
try:
    with open(path, encoding="utf-8") as fh:
        names = fh.read().split()
except FileNotFoundError:
    names = []
print(json.dumps({"labels": [{"name": name} for name in names]}))
' "${FAKE_GH_DIR}/labels_${n}")"
          ;;
        *)
          if [ -n "$n" ] && [ -f "${FAKE_GH_DIR}/view_${n}.json" ]; then
            response="$(cat "${FAKE_GH_DIR}/view_${n}.json")"
          elif [ -f "${FAKE_GH_DIR}/view.json" ]; then
            response="$(cat "${FAKE_GH_DIR}/view.json")"
          else
            echo "fake gh: no view fixture for pr ${n}" >&2
            exit 1
          fi
          ;;
      esac
      if [ -n "${jq_expr}" ]; then
        printf '%s' "${response}" | jq -r "${jq_expr}"
      else
        printf '%s\n' "${response}"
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
    if ! maybe_fail label_edit; then
      exit 1
    fi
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
    if ! maybe_fail label_create; then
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
