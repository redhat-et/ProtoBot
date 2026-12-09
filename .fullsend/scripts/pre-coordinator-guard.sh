#!/usr/bin/env bash
# Pre-script for the triage and code harnesses (issue #710): never let the
# coordinator status issue reach the triage or code agent, including through a
# human /fs-triage, a ready-to-code label, or /fs-code.
#
# Runs on the trusted runner, before the sandbox exists. Upstream lets a human
# /fs-triage override TRIAGE_SKIP_LABELS, and the code harness has no skip
# concept, so this guard runs first. A local `pre_script` replaces the base
# value instead of chaining, so the script then runs the upstream pre-script
# itself, fetched from the pinned tag and verified against its SHA-256.
#
# COORDINATOR_GUARD_UPSTREAM (set in env.runner of each harness) selects the
# upstream script: "triage" or "code".
#
# For COORDINATOR_GUARD_UPSTREAM=code, before the upstream script runs, the
# guard verifies the managed assignment (issue #372):
#
# - a managed issue (labels include queued, ready-to-code, needs-replan,
#   superseded, or assignment-active) must carry assignment-active, must not
#   carry needs-replan or superseded, must have exactly one Requirements:
#   line that parses with status ok, and must have no open pull request or
#   live (in_progress or queued) workflow run whose head branch matches
#   ^(agent|issue)/<issue-number>- and whose head repository is this
#   repository (compared case-insensitively; a fork PR, a fork run, or a null
#   head repository does not link). The current run (GITHUB_RUN_ID) is
#   ignored. /fs-code --force does not bypass these checks.
#   This script may have been copied outside the checkout, so the parser
#   (scripts/parse_managed_issue_scope.py) cannot be located relative to
#   BASH_SOURCE alone. Its path is resolved from the first existing
#   candidate: $REPO_DIR/scripts, then the target checkout
#   (${CI_PROJECT_DIR:-${GITHUB_WORKSPACE}}/target-repo/scripts), the path
#   relative to this script, the workspace, then the working directory; if
#   none exists the run stops. The upstream script is unchanged, so its
#   input, existing-pull-request, and sub-issue guards still run for every
#   dispatch that passes assignment. A stop is a failed run (non-zero) with
#   a reason, not a skipped=true defer.
# - an issue with none of those labels keeps the current behavior.
# - The triage harness never runs these checks.
#
# The issue is the status issue when its number equals
# FULLSEND_COORDINATOR_STATUS_ISSUE (when the runner has it) or when it carries
# the coordinator-status label. The guard fails closed: a label lookup that
# still fails after bounded retries, a labels read whose returned names do not
# match the issue's own label list (code harness only), or a CLI without the
# pre-script output protocol when the guard must skip, stops the run.
# LABEL_LOOKUP_DELAY (seconds, default 2) sets the pause between retries;
# it applies to all API reads.
#
# UPSTREAM_TAG must equal the tag in the `base:` URL of harness/triage.yaml and
# harness/code.yaml. When the tag changes, update both digests with:
#   curl -sfL "$URL" | sha256sum
# scripts/test_pre_coordinator_guard.py enforces the tag match.
set -euo pipefail

UPSTREAM_TAG="v0.58.0"
UPSTREAM_BASE="https://raw.githubusercontent.com/fullsend-ai/agents/${UPSTREAM_TAG}/scripts"
TRIAGE_SHA256="00f61f10b603c79a74eb2ca12c46e756d199dc171c576c2d9ac875c204f0b6bf" # pragma: allowlist secret
CODE_SHA256="5beea3c51b08f7e8a8979d0ad5682fa4acca08e15573a9dad200fed613f0328d" # pragma: allowlist secret
STATUS_LABEL="coordinator-status"
GH_API_ATTEMPTS=3
MANAGED_LABELS=(queued ready-to-code needs-replan superseded assignment-active)

# Sanitize untrusted text before it reaches the log: an attacker-controlled
# value (branch, label, URL) must not forge a workflow command. Fold CR/LF
# to spaces, strip ANSI OSC/CSI sequences and control bytes (NUL-BS, VT-US,
# DEL; HT stays), escape '%' to '%25' FIRST and then '::' to '%3A%3A', and
# cap the result at max_len bytes.
sanitize_log_text() {
  local text="${1-}" max_len="${2:-512}"
  local esc bel
  esc=$'\x1b'
  bel=$'\a'
  text="${text//$'\r'/ }"
  text="${text//$'\n'/ }"
  # OSC sequences (ESC ] ... BEL or ST) and CSI sequences (ESC [ params
  # intermediates final-byte) are dropped whole; a lone ESC is caught by the
  # control-byte strip below.
  # LC_ALL=C keeps the bracket ranges byte-based; in a UTF-8 locale the
  # collation order makes [@-~] fail to match printable ASCII.
  text="$(printf '%s' "${text}" | LC_ALL=C sed \
    -e "s/${esc}][^${bel}${esc}]*${bel}//g" \
    -e "s/${esc}][^${esc}]*${esc}\\\\//g" \
    -e "s/${esc}\\[[0-9:;<=>?]*[ -/]*[@-~]//g")"
  text="$(printf '%s' "${text}" | LC_ALL=C tr -d '\000-\010\013-\037\177')"
  text="${text//%/%25}"
  text="${text//::/%3A%3A}"
  printf '%s' "${text:0:${max_len}}"
}

log_error() {
  local message
  message="$(sanitize_log_text "$*")"
  if [ "${GITHUB_ACTIONS:-}" = "true" ]; then
    echo "::error::${message}" >&2
  else
    echo "error: ${message}" >&2
  fi
}

# Case-insensitive repository comparison that works on Bash 3.2 (macOS
# /bin/bash): the guard avoids Bash 4's lowercase expansion of a variable.
# Branch matching stays case-sensitive.
repo_matches() {
  [ "$(printf '%s' "$1" | tr '[:upper:]' '[:lower:]')" = "$(printf '%s' "$2" | tr '[:upper:]' '[:lower:]')" ]
}

# Bounded retry for gh API reads. Fails closed with a clear reason after
# GH_API_ATTEMPTS attempts.
gh_api_retry() {
  local description="$1"
  shift
  local attempt=1 output
  until output="$(gh api "$@")"; do
    if [ "${attempt}" -ge "${GH_API_ATTEMPTS}" ]; then
      log_error "Could not read ${description} after ${attempt} attempts; refusing to run"
      exit 1
    fi
    attempt=$((attempt + 1))
    sleep "${LABEL_LOOKUP_DELAY:-2}"
  done
  printf '%s' "${output}"
}

case "${COORDINATOR_GUARD_UPSTREAM:-}" in
  triage) upstream_name="pre-triage.sh"; expected_sha256="${TRIAGE_SHA256}" ;;
  code) upstream_name="pre-code.sh"; expected_sha256="${CODE_SHA256}" ;;
  *)
    log_error "COORDINATOR_GUARD_UPSTREAM must be triage or code"
    exit 1
    ;;
esac

# ISSUE_URL is the issue's HTML URL. The pinned upstream pre-triage.sh requires
# it (`: "${ISSUE_URL:?...}"`) and pre-code.sh validates it, so every run that
# reaches this guard already has it; a missing or malformed value would make
# the upstream script fail anyway. Fail closed here too: without the issue
# identity the guard cannot tell whether this is the status issue.
issue_url="${ISSUE_URL:-}"
if [[ ! "${issue_url}" =~ ^https://[^/]+/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/issues/([1-9][0-9]*)$ ]]; then
  log_error "ISSUE_URL is not an issue URL: ${issue_url}"
  exit 1
fi
repo="${BASH_REMATCH[1]}"
number="${BASH_REMATCH[2]}"

reason=""
labels=""
if [ -n "${FULLSEND_COORDINATOR_STATUS_ISSUE:-}" ] \
  && [ "${number}" = "${FULLSEND_COORDINATOR_STATUS_ISSUE}" ]; then
  reason="issue ${number} is the coordinator status issue"
else
  # The code harness had no label read before this guard, so a transient
  # API error (rate limit, 5xx) retries a bounded number of times before the
  # guard fails closed.
  labels="$(gh_api_retry "the labels of issue ${number}" \
    "repos/${repo}/issues/${number}/labels" --paginate --jq '.[].name')"
  if grep -qxF "${STATUS_LABEL}" <<<"${labels}"; then
    reason="issue ${number} carries the ${STATUS_LABEL} label"
  fi
fi

if [ -n "${reason}" ]; then
  if [ -z "${FULLSEND_PRESCRIPT_OUTPUT:-}" ]; then
    log_error "Coordinator status guard cannot skip: the CLI lacks the pre-script output protocol"
    exit 1
  fi
  printf 'skipped=true\nreason=%s\n' "${reason}" >> "${FULLSEND_PRESCRIPT_OUTPUT}"
  echo "Skipping ${COORDINATOR_GUARD_UPSTREAM}: ${reason}"
  exit 0
fi

work_dir="$(mktemp -d)"
cleanup() {
  local status=$?
  rm -rf "${work_dir}"
  exit "${status}"
}
trap cleanup EXIT

# Assignment scope guard (issue #372): code harness only, and it runs
# before the pinned upstream script so a stop never reaches the sandbox or
# upstream. /fs-code --force does not bypass these checks. A stop is a
# failed run (non-zero) with a reason, not a skipped=true defer.
if [ "${COORDINATOR_GUARD_UPSTREAM}" = "code" ]; then
  managed=0
  for label in "${MANAGED_LABELS[@]}"; do
    if grep -qixF "${label}" <<<"${labels}"; then
      managed=1
      break
    fi
  done
  # The labels read must match the issue's own label list (a second,
  # independent read of the same issue endpoint), so a partial read (one
  # that omits every managed label, or omits needs-replan/superseded)
  # cannot silently disable or weaken the gate. The comparison is exact;
  # GitHub returns canonical label names. Both empty means unmanaged.
  authoritative_labels="$(gh_api_retry "the labels of issue ${number}" \
    "repos/${repo}/issues/${number}" --jq '.labels[].name')"
  if [ "$(printf '%s\n' "${labels}" | LC_ALL=C sort)" != "$(printf '%s\n' "${authoritative_labels}" | LC_ALL=C sort)" ]; then
    log_error "The labels read for issue ${number} does not match the issue's own label list; refusing to run"
    exit 1
  fi
  # An unmanaged issue falls through to the upstream script unchanged.
  if [ "${managed}" -eq 1 ]; then
    if ! grep -qixF "assignment-active" <<<"${labels}"; then
      log_error "Issue ${number} is managed but lacks the assignment-active label; refusing to dispatch"
      exit 1
    fi
    for label in needs-replan superseded; do
      if grep -qixF "${label}" <<<"${labels}"; then
        log_error "Issue ${number} carries ${label}; refusing to dispatch"
        exit 1
      fi
    done

    body="$(gh_api_retry "the body of issue ${number}" \
      "repos/${repo}/issues/${number}" --jq '.body // ""')"
    body_file="${work_dir}/issue-body.txt"
    printf '%s' "${body}" > "${body_file}"

    # Exactly one Requirements: line is required before parsing; the parser
    # remains the authority on validity.
    requirements_lines="$(grep -cE '^Requirements:[[:space:]]*' "${body_file}" || true)"
    if [ "${requirements_lines}" != "1" ]; then
      log_error "Issue ${number} has ${requirements_lines} Requirements: lines (expected exactly one); refusing to dispatch"
      exit 1
    fi

    # Fullsend may materialize or copy this script outside the checkout, so
    # the parser cannot be located relative to BASH_SOURCE alone. The
    # repository checkout is ${REPO_DIR:-${CI_PROJECT_DIR:-${GITHUB_WORKSPACE}}/target-repo}
    # (the same convention as pre-fix-branch-sync.sh and
    # pre-protobot-coordinator.sh). Resolve the first existing candidate.
    workspace_dir="${CI_PROJECT_DIR:-${GITHUB_WORKSPACE:-}}"
    parser_candidates=()
    if [ -n "${REPO_DIR:-}" ]; then
      parser_candidates+=("${REPO_DIR}/scripts/parse_managed_issue_scope.py")
    fi
    if [ -n "${workspace_dir}" ]; then
      parser_candidates+=("${workspace_dir}/target-repo/scripts/parse_managed_issue_scope.py")
    fi
    parser_candidates+=(
      "$(dirname "${BASH_SOURCE[0]}")/../../scripts/parse_managed_issue_scope.py"
    )
    if [ -n "${workspace_dir}" ]; then
      parser_candidates+=("${workspace_dir}/scripts/parse_managed_issue_scope.py")
    fi
    parser_candidates+=("$(pwd)/scripts/parse_managed_issue_scope.py")
    parser_path=""
    for candidate in "${parser_candidates[@]}"; do
      if [ -f "${candidate}" ]; then
        parser_path="${candidate}"
        break
      fi
    done
    if [ -z "${parser_path}" ]; then
      log_error "Could not locate scripts/parse_managed_issue_scope.py; refusing to dispatch"
      exit 1
    fi
    if ! command -v python3 >/dev/null 2>&1; then
      log_error "python3 is not available; refusing to dispatch"
      exit 1
    fi
    if scope_status="$(python3 "${parser_path}" --status "${body_file}")"; then
      :
    else
      parser_rc=$?
      log_error "Could not parse the requirement scope of issue ${number} (parser exited ${parser_rc}); refusing to dispatch"
      exit 1
    fi
    if [ "${scope_status}" != "ok" ]; then
      log_error "Issue ${number} has no valid requirement scope (parse status: ${scope_status}); refusing to dispatch"
      exit 1
    fi

    branch_pattern="^(agent|issue)/${number}-"
    # Only entries whose head repository is this repository describe a real
    # assignment. A fork PR or fork run cannot hold the issue's assignment; a
    # deleted fork has a null head repository and is excluded too. The
    # comparison is case-insensitive.
    pulls="$(gh_api_retry "the open pull requests of ${repo}" \
      "repos/${repo}/pulls?state=open&per_page=100" --paginate \
      --jq '.[] | [.head.ref, (.head.repo.full_name // "")] | @tsv')"
    while IFS=$'\t' read -r ref head_repo; do
      repo_matches "${head_repo}" "${repo}" || continue
      if [ -n "${ref}" ] && [[ "${ref}" =~ ${branch_pattern} ]]; then
        log_error "Issue ${number} has an open pull request on branch ${ref}; refusing to dispatch"
        exit 1
      fi
    done <<<"${pulls}"

    # Query queued before in_progress: runs only move queued -> in_progress,
    # so checking the earlier state first closes the gap where a run is
    # queued during one query and has started before the other.
    for run_status in queued in_progress; do
      runs="$(gh_api_retry "the ${run_status} workflow runs of ${repo}" \
        "repos/${repo}/actions/runs?status=${run_status}&per_page=100" \
        --paginate --jq '.workflow_runs[] | [.id, .head_branch, (.head_repository.full_name // "")] | @tsv')"
      while IFS=$'\t' read -r run_id head_branch head_repo; do
        if [ -z "${run_id}" ]; then
          continue
        fi
        # Ignore this run so a live run on the same branch does not stop itself.
        if [ "${run_id}" = "${GITHUB_RUN_ID:-}" ]; then
          continue
        fi
        repo_matches "${head_repo}" "${repo}" || continue
        if [[ "${head_branch}" =~ ${branch_pattern} ]]; then
          log_error "Issue ${number} has a live (${run_status}) workflow run on branch ${head_branch}; refusing to dispatch"
          exit 1
        fi
      done <<<"${runs}"
    done
  fi
fi

upstream="${work_dir}/${upstream_name}"
url="${UPSTREAM_BASE}/${upstream_name}"
if ! curl --fail --silent --show-error --location --proto '=https' \
  --proto-redir '=https' --max-redirs 3 --output "${upstream}" "${url}"; then
  log_error "Could not download ${url}"
  exit 1
fi
actual_sha256="$(sha256sum "${upstream}")"
actual_sha256="${actual_sha256%% *}"
if [ "${actual_sha256}" != "${expected_sha256}" ]; then
  log_error "Upstream ${upstream_name} hash mismatch: expected ${expected_sha256}, got ${actual_sha256}"
  exit 1
fi

bash "${upstream}"
