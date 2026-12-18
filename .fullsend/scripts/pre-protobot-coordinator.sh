#!/usr/bin/env bash
# Trusted preflight for the standalone repository-owned coordinator harness
# (issue #367; Architecture.md "Appendix C: Coordinator execution
# contract" and "Repository-owned coordinator and Fullsend integration").
# Runs on the trusted runner before the sandbox exists, at
# `privilege_levels.pre_script: read` (.fullsend/harness/protobot-coordinator.yaml).
#
# What this script does, in order:
#   1. Verifies the coordinator harness files against their recorded digest
#      pin, before anything else runs (Appendix C, "Shared agent and
#      standalone harness").
#   2. Verifies caller `GITHUB_SHA`, the target checkout HEAD, and the
#      GitHub API's latest `main` commit all agree (Appendix C, "Trusted
#      state and credential boundary").
#   3. Verifies `FULLSEND_COORDINATOR_STATUS_ISSUE` names an open issue in
#      this repository (2026-12-03 comment on #367; .fullsend/README.md
#      "Coordinator status issue").
#   4. Identifies the latest completed main evidence run (the "CI Workflow"
#      / `evidence` job, .github/workflows/ci-workflow.yaml), downloads its
#      report artifact, and verifies the artifact's digest and the report's
#      completeness (Architecture.md "Evidence report").
#   5. Strips persisted Git credentials from the checkout before it is
#      staged for sandbox upload (Appendix C, "Trusted state and credential
#      boundary").
#   6. Assembles a credential-free snapshot (evidence report, open issues,
#      open pull requests, live runs, review comments, verified source-ask
#      exclusions and requirements discovered from open AND merged pull
#      request checklists, and the combined per-ask inventory; issues #733 and #983;
#      Architecture.md
#      "Source provenance"; .fullsend/README.md "Source-ask exclusion
#      verification" and "Source-ask requirement verification and
#      source-issue closure") and exits early -- via the
#      pre-script output protocol -- when its digest matches the last
#      one a state-mutating run recorded, so an unchanged run skips model
#      inference (Architecture.md, "Repository-owned coordinator and
#      Fullsend integration", item 4, and its Notes).
#
# Documented scope decisions (see .fullsend/README.md "Coordinator
# preflight" for the long form):
#   * Harness digest pin: The registered `protobot-coordinator` agent
#     configures a `harness_digest` pin in `.fullsend/config.yaml`; the
#     check verifies materialized files match the pin and fails closed on
#     mismatch. See `scripts/verify_harness_digest.py`.
#   * Triggering-event authorization is not done here: the matrix carries
#     only the status issue, so this script cannot see the original event.
#     The native caller's `prepare` job authorizes the triggering actor
#     (.github/workflows/protobot-coordinator.yaml, #371).
#   * The staged-state digest marker convention
#     (`<!-- protobot-coordinator:state-digest:sha256:<hex> -->` on a
#     coordinator status issue comment) is this script's own proposal for
#     the write-privileged post-script (#369) to adopt. Markers are
#     accepted from privileged authors (OWNER, MEMBER, COLLABORATOR) or
#     the trusted post-script bot identity (default fullsend-ai-retro[bot],
#     fullsend-ai-coder[bot], fullsend-ai[bot], or configured via
#     FULLSEND_COORDINATOR_BOT_LOGIN). Until the post-script posts one, no
#     prior digest is found, so the early exit fails open (never
#     incorrectly skips a run).
#   * "Exclude the status issue from every closure decision and closure
#      verification" is enforced by the post-script and coordinator agent,
#      not here: this script's job is to verify the configured issue and
#      stage its number so those trusted, write-privileged stages can
#      honor the exclusion.
set -euo pipefail

sanitize_log_text() {
  local raw="$1"
  local max_len="${2:-256}"
  if command -v python3 >/dev/null 2>&1; then
    python3 -c '
import re, sys
msg = sys.argv[1]
max_len = int(sys.argv[2])
msg = re.sub(r"\x1b\[[0-9;?]*[a-zA-Z]|\x1b\][^\x1b\x07]*(?:\x1b\\|\x07)", "", msg)
msg = re.sub(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]", " ", msg)
msg = re.sub(r"(?i)(bearer\s+|gh[pousr]_[A-Za-z0-9_]{10,}|token\s*[:=]\s*)[A-Za-z0-9_./+=:-]+", "[REDACTED]", msg)
print(msg[:max_len].strip())
' "${raw}" "${max_len}"
  else
    local clean="${raw//$'\r'/ }"
    clean="${clean//$'\n'/ }"
    printf '%s' "${clean:0:${max_len}}"
  fi
}

log_error() {
  local message
  message="$(sanitize_log_text "$*" 512)"
  if [ "${GITHUB_ACTIONS:-}" = "true" ]; then
    echo "::error::${message}" >&2
  else
    echo "error: ${message}" >&2
  fi
}

log_warning() {
  local message
  message="$(sanitize_log_text "$*" 512)"
  if [ "${GITHUB_ACTIONS:-}" = "true" ]; then
    echo "::warning::${message}" >&2
  else
    echo "warning: ${message}" >&2
  fi
}

require_tool() {
  command -v "$1" >/dev/null 2>&1 || {
    log_error "required tool not found on the runner: $1"
    exit 1
  }
}

require_tool gh
require_tool jq
require_tool git
require_tool python3
require_tool sha256sum

work_dir="$(mktemp -d)"
cleanup() {
  local status=$?
  rm -rf "${work_dir}" || :
  exit "${status}"
}
trap cleanup EXIT

# --- pre-script output protocol (fullsend-ai/fullsend docs/normative/prescript-output/v1) ---
prescript_output="${FULLSEND_PRESCRIPT_OUTPUT:-}"

defer_run() {
  local reason
  reason="$(sanitize_log_text "$1" 512)"
  echo "Deferring: ${reason}"
  if [ -n "${prescript_output}" ]; then
    {
      echo "skipped=true"
      echo "reason=${reason}"
    } >>"${prescript_output}"
  fi
  exit 0
}

# --- Locate the checkout (same convention as pre-fix-branch-sync.sh) -------
workspace_dir="${CI_PROJECT_DIR:-${GITHUB_WORKSPACE:-}}"
target_repo="${REPO_DIR:-${workspace_dir:-.}/target-repo}"
if ! git -C "${target_repo}" rev-parse --git-dir >/dev/null 2>&1; then
  log_error "Target repo not found at ${target_repo}"
  exit 1
fi
git_repo() {
  git -C "${target_repo}" "$@"
}

repo="${GITHUB_REPOSITORY:-}"
if [ -z "${repo}" ]; then
  log_error "GITHUB_REPOSITORY is not set; cannot verify the caller, main, or evidence state"
  exit 1
fi
caller_sha="${GITHUB_SHA:-}"
if [ -z "${caller_sha}" ]; then
  log_error "GITHUB_SHA is not set; cannot verify the caller commit"
  exit 1
fi

# --- 1. Harness digest verification ----------------------------------------
# Must run before anything else (Appendix C, "Shared agent and standalone
# harness": "verifies that the materialized files match the recorded
# digest before anything trusted executes").
harness_files=(
  ".fullsend/harness/protobot-coordinator.yaml"
  ".fullsend/agents/protobot-coordinator.md"
  ".fullsend/scripts/pre-protobot-coordinator.sh"
  ".fullsend/scripts/post-protobot-coordinator.sh"
)
set +e
digest_output="$(python3 "${target_repo}/scripts/verify_harness_digest.py" \
  --config "${target_repo}/.fullsend/config.yaml" \
  --repo-root "${target_repo}" \
  --agent-name protobot-coordinator \
  "${harness_files[@]}" 2>&1)"
digest_status=$?
set -e
if [ "${digest_status}" -ne 0 ]; then
  log_error "Coordinator harness digest verification failed: ${digest_output}"
  exit 1
fi
echo "Harness digest check: ${digest_output}"
if [ "${digest_output}" = "NO_AGENT" ] || [ "${digest_output}" = "NO_PIN" ]; then
  echo "WARNING: Coordinator harness digest check is a no-op (${digest_output}); no pin configured" >&2
  if [ "${GITHUB_ACTIONS:-}" = "true" ]; then
    echo "::warning::Coordinator harness digest check is a no-op (${digest_output}); no pin configured"
  fi
fi

# --- 2. Caller / checkout / latest-main SHA alignment -----------------------
checkout_head="$(git_repo rev-parse HEAD)"

set +e
api_main_sha="$(gh api "repos/${repo}/commits/main" --jq '.sha' 2>&1)"
api_status=$?
set -e
if [ "${api_status}" -ne 0 ] || [ -z "${api_main_sha}" ]; then
  log_error "Could not read the latest main commit from the GitHub API: ${api_main_sha}"
  exit 1
fi

if [ "${caller_sha}" != "${checkout_head}" ] || [ "${caller_sha}" != "${api_main_sha}" ]; then
  defer_run "caller/checkout/main SHA mismatch (caller=${caller_sha}, checkout=${checkout_head}, api-main=${api_main_sha}); main likely advanced since dispatch"
fi
main_sha="${caller_sha}"
echo "SHA alignment verified at ${main_sha}"

# --- 3. Coordinator status issue exclusion ----------------------------------
status_issue_raw="${FULLSEND_COORDINATOR_STATUS_ISSUE:-}"
if ! [[ "${status_issue_raw}" =~ ^[1-9][0-9]*$ ]]; then
  log_error "FULLSEND_COORDINATOR_STATUS_ISSUE is missing or not a plain positive integer: '${status_issue_raw}'"
  exit 1
fi

set +e
status_issue_json="$(gh api "repos/${repo}/issues/${status_issue_raw}" 2>&1)"
status_api_status=$?
set -e
if [ "${status_api_status}" -ne 0 ]; then
  log_error "FULLSEND_COORDINATOR_STATUS_ISSUE (#${status_issue_raw}) does not resolve in ${repo}: ${status_issue_json}"
  exit 1
fi
if echo "${status_issue_json}" | jq -e 'has("pull_request")' >/dev/null; then
  log_error "FULLSEND_COORDINATOR_STATUS_ISSUE (#${status_issue_raw}) is a pull request, not an issue"
  exit 1
fi
status_issue_state="$(echo "${status_issue_json}" | jq -r '.state')"
if [ "${status_issue_state}" != "open" ]; then
  log_error "Coordinator status issue #${status_issue_raw} is not open (state: ${status_issue_state})"
  exit 1
fi
echo "Coordinator status issue verified: #${status_issue_raw} (open; excluded from reconciliation and closure)"

# --- 4. Latest completed main evidence run + report verification -----------
evidence_workflow_file="ci-workflow.yaml" # .github/workflows/ci-workflow.yaml, job "evidence"

set +e
runs_json="$(gh api "repos/${repo}/actions/workflows/${evidence_workflow_file}/runs?branch=main&status=completed&event=push&per_page=1" 2>&1)"
runs_status=$?
set -e
if [ "${runs_status}" -ne 0 ]; then
  log_error "Could not list CI Workflow runs: ${runs_json}"
  exit 1
fi

run_count="$(echo "${runs_json}" | jq '.workflow_runs | length')"
if [ "${run_count}" -eq 0 ]; then
  defer_run "no completed main evidence (CI Workflow) run found yet"
fi

run_id="$(echo "${runs_json}" | jq -r '.workflow_runs[0].id')"
run_repo="$(echo "${runs_json}" | jq -r '.workflow_runs[0].repository.full_name')"
run_branch="$(echo "${runs_json}" | jq -r '.workflow_runs[0].head_branch')"
run_sha="$(echo "${runs_json}" | jq -r '.workflow_runs[0].head_sha')"

if [ "${run_repo}" != "${repo}" ] || [ "${run_branch}" != "main" ]; then
  log_error "Latest main evidence run ${run_id} has an unexpected repository or branch: ${run_repo}/${run_branch}"
  exit 1
fi

set +e
artifacts_json="$(gh api "repos/${repo}/actions/runs/${run_id}/artifacts" 2>&1)"
artifacts_status=$?
set -e
if [ "${artifacts_status}" -ne 0 ]; then
  log_error "Could not list artifacts for evidence run ${run_id}: ${artifacts_json}"
  exit 1
fi

artifact_name="evidence-report-${run_sha}"
artifact_id="$(echo "${artifacts_json}" | jq -r --arg name "${artifact_name}" \
  '[.artifacts[] | select(.name == $name and (.expired | not))][0].id // empty')"
artifact_digest="$(echo "${artifacts_json}" | jq -r --arg name "${artifact_name}" \
  '[.artifacts[] | select(.name == $name and (.expired | not))][0].digest // empty')"
if [ -z "${artifact_id}" ]; then
  defer_run "no non-expired ${artifact_name} artifact found on evidence run ${run_id}"
fi
if [ -z "${artifact_digest}" ]; then
  defer_run "evidence artifact ${artifact_id} (${artifact_name}) has no reported digest yet"
fi

artifact_zip="${work_dir}/evidence-report.zip"
set +e
gh api "repos/${repo}/actions/artifacts/${artifact_id}/zip" >"${artifact_zip}" 2>"${work_dir}/artifact-download.err"
download_status=$?
set -e
if [ "${download_status}" -ne 0 ]; then
  download_err="$(sanitize_log_text "$(cat "${work_dir}/artifact-download.err")" 256)"
  defer_run "could not download evidence artifact ${artifact_id}: ${download_err}"
fi

report_json="${work_dir}/evidence-report.json"
set +e
verify_output="$(python3 "${target_repo}/scripts/verify_evidence_artifact.py" "${artifact_zip}" \
  --expected-digest "${artifact_digest}" \
  --expected-commit-sha "${main_sha}" \
  --out "${report_json}" 2>&1)"
verify_status=$?
set -e

verify_output="$(sanitize_log_text "${verify_output}" 256)"

case "${verify_status}" in
0)
  echo "Evidence report verified: ${verify_output}"
  ;;
2)
  defer_run "evidence report is not usable yet: ${verify_output#INCOMPLETE:}"
  ;;
*)
  log_error "Evidence artifact failed integrity verification: ${verify_output}"
  exit 1
  ;;
esac

# --- 5. Strip persisted credentials before the checkout is staged ----------
# Appendix C, "Trusted state and credential boundary": "exclude or strip
# persisted Git checkout credentials, token-bearing configuration or
# helper files, and host credential files" before upload.
#
# Stripped credential persistence mechanisms:
#   1. http.*.extraheader configuration entries (e.g. Authorization headers)
#   2. credential.helper configuration entries
#   3. url.*.insteadOf and url.*.pushInsteadOf URL rewrites
#   4. Embedded credentials in remote URLs (remote.*.url, remote.*.pushurl)
#   5. Stray credential files (.git-credentials, .netrc, _netrc,
#      .git/credentials, runner CLI config files)
while read -r extraheader_key; do
  [ -n "${extraheader_key}" ] || continue
  git_repo config --unset-all "${extraheader_key}" || true
done < <(git_repo config --name-only --get-regexp '^http\..*\.extraheader$' 2>/dev/null || true)
git_repo config --unset-all credential.helper >/dev/null 2>&1 || true

while read -r insteadof_key; do
  [ -n "${insteadof_key}" ] || continue
  git_repo config --unset-all "${insteadof_key}" || true
done < <(git_repo config --name-only --get-regexp '^url\..*\.(insteadOf|pushInsteadOf)$' 2>/dev/null || true)

while read -r remote_key remote_url; do
  [ -n "${remote_key}" ] || continue
  if [[ "${remote_url}" =~ ^([a-zA-Z]+://)[^/@]+@(.*)$ ]]; then
    sanitized_url="${BASH_REMATCH[1]}${BASH_REMATCH[2]}"
    if [ -n "${sanitized_url}" ] && [ "${sanitized_url}" != "${remote_url}" ]; then
      git_repo config "${remote_key}" "${sanitized_url}" || true
    fi
  fi
done < <(git_repo config --get-regexp '^remote\..*\.(url|pushurl)$' 2>/dev/null || true)

rm -f "${target_repo}/.git-credentials"
rm -f "${target_repo}/.netrc"
rm -f "${target_repo}/_netrc"
rm -f "${target_repo}/.git/credentials"
rm -rf "${target_repo}/.gh"
rm -rf "${target_repo}/.config/gh"
echo "Stripped persisted Git credentials from the staged checkout"

# --- 6. Assemble the staged snapshot and check for an unchanged state ------
# Staged snapshot files in .fullsend-coordinator-snapshot/:
#   - snapshot.json: metadata ({main_sha, status_issue_number, generated_at})
#   - evidence-report.json: verified evidence report from CI
#   - open-issues.json: open issues ([{number, title, state, labels, pull_request, body}])
#     `body` is staged so the deterministic admission wrapper
#     (scripts/coordinator_admission.py, issue #370) can parse each managed
#     issue's `Requirements:`/`Dependencies:` lines
#     (scripts/parse_managed_issue_scope.py) without a live API call. Full
#     evidence-driven completion closure beyond admission's own use remains
#     out of scope here (#371).
#   - open-pull-requests.json: open PRs ([{number, title, state, head, base, draft}])
#   - live-runs.json: in-progress/queued workflow runs ([{id, name, head_branch, head_sha, status, conclusion, workflow_id, created_at, updated_at, html_url}])
#   - review-comments.json: pull request review comments with author identity ([{id, pull_request_number, pull_request_url, path, line, author, user, author_association, body, created_at, updated_at, html_url}])
#   - source-exclusions.json: verified source-ask exclusion claims ([{source_issue, pull_request, ask_id, ask_text, link, reviewer}])
#   - source-requirements.json: verified requirements-mapped source-ask claims ([{source_issue, pull_request, ask_id, ask_text, kind, requirements, verified, reason}])
#   - source-ask-inventory.json: EVERY discovered ask of both kinds with per-item verdicts
#     ([{kind: "exclusion"|"requirements", ..., verified, reason}]); consumed by
#     admission's source-issue closure pass (issue #983); unlike
#     source-exclusions.json, unverified items are staged here so closure
#     fails closed. Not written at all when the merged-PR search or any discovery/verification leg fails
#   - state-digest.txt: sha256 of material snapshot inputs (for early-exit detection)
snapshot_dir="${target_repo}/.fullsend-coordinator-snapshot"
rm -rf "${snapshot_dir}"
mkdir -p "${snapshot_dir}"
cp "${report_json}" "${snapshot_dir}/evidence-report.json"

set +e
open_issues_stream="$(gh api "repos/${repo}/issues?state=open&per_page=100" --paginate --jq '.[]' 2>&1)"
issues_status=$?
set -e
if [ "${issues_status}" -ne 0 ]; then
  log_error "Could not list open issues: ${open_issues_stream}"
  exit 1
fi
echo "${open_issues_stream}" | jq -s --arg status_issue "${status_issue_raw}" \
  '[.[] | select((.number | tostring) != $status_issue) | {number, title, state, labels: [.labels[].name], pull_request: has("pull_request"), body: (.body // "")}]' \
  >"${snapshot_dir}/open-issues.json"

# Windows the merged-pull-request search below (issue #1054): the oldest
# creation date among currently open source issues (excluding the status
# issue itself and anything that is actually an open pull request). A
# source-ask claim can only bind a currently open source issue, and a
# pull request cannot reference an issue before that issue was created,
# so no merged pull request older than this date can carry a claim this
# run would ever act on (coordinator_admission.py's
# `_source_issue_closure_candidates` already skips any inventory entry
# naming an issue that is not open). Empty when no open source issue
# exists, which leaves the search unbounded below -- with nothing open,
# no inventory entry can match anything regardless of window size.
#
# Known limitation: If any single source issue remains open indefinitely
# (e.g., an epic, tracking issue, or stale backlog item), the window
# collapses to that old date, leaving the query covering most of the
# repository's history. The 10-page / 1,000-result cap below and the
# page-8 warning protect against silent truncation in that scenario.
set +e
min_date_failed=0
open_issues_min_date="$(echo "${open_issues_stream}" | jq -s -r --arg status_issue "${status_issue_raw}" \
  '[.[] | select((.number | tostring) != $status_issue) | select(has("pull_request") | not) | .created_at] | map(select(type == "string")) | map(select(test("^[0-9]{4}-[0-9]{2}-[0-9]{2}"))) | if length > 0 then (min | sub("T.*$"; "")) else empty end' 2>&1)"
min_date_status=$?
set -e
if [ "${min_date_status}" -ne 0 ]; then
  log_warning "Could not compute open issues minimum creation date; source-issue closure disabled this run (${open_issues_min_date})"
  open_issues_min_date=""
  min_date_failed=1
else
  # jq exits 0 with empty output when every open source issue's
  # created_at is unusable (non-string or non-date-shaped). That is a
  # failure to window the search, not a valid zero-result bound.
  source_issue_count="$(echo "${open_issues_stream}" | jq -s --arg status_issue "${status_issue_raw}" \
    '[.[] | select((.number | tostring) != $status_issue) | select(has("pull_request") | not)] | length' 2>&1)" || source_issue_count=0
  if [ -z "${open_issues_min_date}" ] && [ "${source_issue_count}" != "0" ]; then
    log_warning "Could not compute open issues minimum creation date; source-issue closure disabled this run (no open source issue has a usable created_at)"
    open_issues_min_date=""
    min_date_failed=1
  fi
fi

set +e
open_prs_stream="$(gh api "repos/${repo}/pulls?state=open&per_page=100" --paginate --jq '.[]' 2>&1)"
prs_status=$?
set -e
if [ "${prs_status}" -ne 0 ]; then
  log_error "Could not list open pull requests: ${open_prs_stream}"
  exit 1
fi
echo "${open_prs_stream}" | jq -s \
  '[.[] | {number, title, state, head: .head.ref, base: .base.ref, draft}]' \
  >"${snapshot_dir}/open-pull-requests.json"

set +e
live_runs_stream="$(gh api "repos/${repo}/actions/runs?status=in_progress&per_page=100" --paginate --jq '.workflow_runs[]' 2>&1)"
live_runs_status=$?
queued_runs_stream="$(gh api "repos/${repo}/actions/runs?status=queued&per_page=100" --paginate --jq '.workflow_runs[]' 2>&1)"
queued_runs_status=$?
set -e
if [ "${live_runs_status}" -ne 0 ]; then
  log_error "Could not list in-progress workflow runs: ${live_runs_stream}"
  exit 1
fi
if [ "${queued_runs_status}" -ne 0 ]; then
  log_error "Could not list queued workflow runs: ${queued_runs_stream}"
  exit 1
fi
printf '%s\n%s\n' "${live_runs_stream}" "${queued_runs_stream}" | jq -s \
  '[.[] | {id, name, head_branch, head_sha, status, conclusion, workflow_id, created_at, updated_at, html_url}] | unique_by(.id)' \
  >"${snapshot_dir}/live-runs.json"

set +e
review_comments_stream="$(gh api "repos/${repo}/pulls/comments?sort=created&direction=desc&per_page=100" --paginate --jq '.[]' 2>&1)"
review_comments_status=$?
set -e
if [ "${review_comments_status}" -ne 0 ]; then
  log_error "Could not list pull request review comments: ${review_comments_stream}"
  exit 1
fi
echo "${review_comments_stream}" | jq -s \
  '[.[] | {
    id,
    pull_request_number: ((.pull_request_url // "") | split("/") | last | (try tonumber catch null)),
    pull_request_url,
    path,
    line,
    author: (.user.login // ""),
    user: (.user.login // ""),
    author_association,
    body,
    created_at,
    updated_at,
    html_url
  }]' \
  >"${snapshot_dir}/review-comments.json"

# --- 6b. Source-ask exclusion discovery and verification -------------------
# Architecture.md "Source provenance": a specification pull request's
# source-ask checklist maps each ask to a requirement or to an exclusion
# that links an explicit human review or comment. "An author's claim or
# quoted approval is not sufficient" -- this fetches the linked review or
# comment and the linked author's repository permission through the GitHub
# API and verifies them before staging an exclusion (issue #733;
# .fullsend/README.md "Source-ask exclusion verification" for the checklist
# convention and the staged file shape). A claim that fails verification is
# simply not staged; it does not fail this script, since one malformed
# checklist entry in an unrelated open pull request must not block every
# coordinator run. Exclusion discovery parses the combined open+merged pull
# request list; requirements discovery (6c) consumes the merged list only.
repo_owner="${repo%%/*}"
repo_name="${repo#*/}"

# Only asks from open pull requests whose author holds a repository role
# can bind an ask to a source issue: a fork pull request from an
# unaffiliated contributor must not be able to stall every closure
# decision (issue #983 review; the merge gate is the authorization for
# merged pull requests, but an open pull request's body is otherwise
# attacker-controlled). Trusted authors are those GitHub classes as
# OWNER, MEMBER, or COLLABORATOR.
trusted_open_prs_file="${work_dir}/trusted-open-prs-with-body.json"
echo "${open_prs_stream}" | jq -s \
  '[.[] | select((.author_association == "OWNER") or (.author_association == "MEMBER") or (.author_association == "COLLABORATOR")) | {number, body}]' \
  >"${trusted_open_prs_file}"
untrusted_open_pr_count="$(echo "${open_prs_stream}" | jq -s '[.[] | select(((.author_association == "OWNER") or (.author_association == "MEMBER") or (.author_association == "COLLABORATOR")) | not)] | length')"
if [ "${untrusted_open_pr_count}" -ne 0 ]; then
  echo "WARNING: ${untrusted_open_pr_count} open pull request(s) from non-owner/member/collaborator authors carry no source-ask authority and were excluded from ask discovery (exclusions and requirements)" >&2
fi
open_prs_with_body_file="${trusted_open_prs_file}"

# Merged pull requests also feed discovery (issue #983): a specification
# pull request may already be merged, and its checklist still binds the
# asks. The search requests results in a stable order (sort=created,
# order=asc; per_page=100, at most 10 pages) and keeps only
# {number, body}, windowed to `merged:>=${open_issues_min_date}` (issue
# #1054) -- the unbounded query has no lower date bound, so the set of
# historical merged pull requests matching `ASK-` grows without limit over
# the repository's lifetime, and GitHub Search API hard-caps any single
# query at 1,000 total results (10 pages of 100). If an old source issue
# remains open indefinitely, the window remains broad; as the page count
# approaches that cap, a warning diagnostic is emitted so an operator
# sees the risk before it becomes the hard failure below. A failed
# request, an unparseable response (including a missing or non-boolean
# `incomplete_results` field), an `incomplete_results=true` response, or
# a result set that fills the ten-page (1000-result) bound means the
# merged inventory is unknown -- so the staged source-ask inventory is
# not written at all and admission fails source-issue closure closed for
# this run. A bound-truncated or partial merged list must never be
# presented as a complete inventory. A failure is a warning, never fatal
# to the run itself. The open-issue snapshot is taken at the start of
# the script while this windowed search runs later; if an issue closes or
# a new older issue opens between the two, the bound is stale -- the race
# is accepted as a residual risk (the page-8 warning and the 10-page
# fail-closed cap remain the protections).
merged_prs_search_query="repo:${repo} is:pr is:merged ASK- in:body"
if [ -n "${open_issues_min_date}" ]; then
  merged_prs_search_query="${merged_prs_search_query} merged:>=${open_issues_min_date}"
fi
merged_prs_search_failed=0
merged_pages_file="${work_dir}/merged-prs-pages.jsonl"
: >"${merged_pages_file}"
if [ "${min_date_failed}" -eq 1 ]; then
  # Fail closed exactly as a failed search does: when the min-date
  # computation failed, do not run the merged-PR search unbounded (it
  # would risk the 1,000-result cap the window exists to avoid) and do
  # not stage an inventory; the existing downstream path disables
  # source-issue closure for this run.
  merged_prs_search_failed=1
else
search_page=1
while [ "${search_page}" -le 10 ]; do
  if [ "${search_page}" -ge 8 ]; then
    log_warning "merged pull request search is approaching the GitHub Search API's 1,000-result cap (requesting page ${search_page} of 10)"
  fi
  set +e
  search_response="$(gh api -X GET search/issues -f "q=${merged_prs_search_query}" -f per_page=100 -f page="${search_page}" -f sort=created -f order=asc 2>&1)"
  search_status=$?
  set -e
  if [ "${search_status}" -ne 0 ]; then
    log_error "Could not search merged pull requests for ASK- checklist items: $(sanitize_log_text "${search_response}" 256)"
    echo "WARNING: merged pull request search failed; source-ask inventory not staged, source-issue closure disabled this run" >&2
    merged_prs_search_failed=1
    break
  fi
  set +e
  incomplete="$(printf '%s' "${search_response}" | jq -r 'if (.incomplete_results | type) == "boolean" then (.incomplete_results | tostring) else "missing" end' 2>&1)"
  incomplete_status=$?
  set -e
  if [ "${incomplete_status}" -ne 0 ] || [ "${incomplete}" != "false" ]; then
    log_error "Merged pull request search is incomplete or unreadable (incomplete_results=${incomplete}); refusing to stage a partial inventory"
    echo "WARNING: merged pull request search incomplete; source-ask inventory not staged, source-issue closure disabled this run" >&2
    merged_prs_search_failed=1
    break
  fi
  set +e
  page_items="$(printf '%s' "${search_response}" | jq -c '[.items[] | {number, body}]' 2>&1)"
  page_status=$?
  set -e
  if [ "${page_status}" -ne 0 ]; then
    log_error "Could not parse merged pull request search results: $(sanitize_log_text "${page_items}" 256)"
    echo "WARNING: merged pull request search results unreadable; source-ask inventory not staged, source-issue closure disabled this run" >&2
    merged_prs_search_failed=1
    break
  fi
  printf '%s\n' "${page_items}" >>"${merged_pages_file}"
  page_count="$(printf '%s' "${page_items}" | jq 'length')"
  if [ "${page_count}" -lt 100 ]; then
    break
  fi
  search_page=$((search_page + 1))
done
fi
if [ "${merged_prs_search_failed}" -eq 0 ] && [ "${search_page}" -gt 10 ]; then
  log_error "Merged pull request search exceeded 1000 results; refusing to stage a partial inventory"
  echo "WARNING: merged pull request search exceeded the page bound; source-ask inventory not staged, source-issue closure disabled this run" >&2
  merged_prs_search_failed=1
fi
merged_prs_with_body_file="${work_dir}/merged-prs-with-body.json"
if [ "${merged_prs_search_failed}" -eq 1 ]; then
  # Do not feed partial pages into the agent-facing discovery either:
  # a partial merged list is still a merged list the asks depend on.
  printf '[]\n' >"${merged_prs_with_body_file}"
else
  jq -s 'add // [] | sort_by(.number)' "${merged_pages_file}" \
    >"${merged_prs_with_body_file}.tmp"
  if jq -e 'type == "array"' "${merged_prs_with_body_file}.tmp" >/dev/null 2>&1; then
    mv "${merged_prs_with_body_file}.tmp" "${merged_prs_with_body_file}"
  else
    log_error "Could not parse the combined pull request list; source-issue closure disabled this run"
    echo "WARNING: could not build the combined pull request list; source-ask inventory not staged, source-issue closure disabled this run" >&2
    merged_prs_search_failed=1
    printf '[]\n' >"${merged_prs_with_body_file}"
    rm -f "${merged_prs_with_body_file}.tmp"
  fi
fi

# Accepted residual risk (issue #983 review, yyualvin B1): a merged
# pull request's body is editable after the merge with no new review,
# approval, or CI re-run, and GitHub's REST issue events API and timeline
# API do not report issue or pull request body edits, so a claim in a
# merged body cannot be bound to the state at merge time from here. The
# maintainer accepts this residual risk (2026-12-11, under review): merged
# pull requests are trusted at face value for ask attribution, the same
# "merge is approval" model the specification flow already uses. An
# unverified ask still keeps the issue open (REQ-COORD-00024); the
# independent reviewer's adequacy review of the specification pull request
# is the remaining control on mapping fidelity. A post-merge body edit can
# therefore add or change an ask mapping; see .fullsend/README.md,
# "Source-ask requirement verification and source-issue closure".

combined_prs_with_body_file="${work_dir}/combined-prs-with-body.json"
jq -s 'add' "${open_prs_with_body_file}" "${merged_prs_with_body_file}" >"${combined_prs_with_body_file}"

exclusion_discovery_failed=0
exclusion_candidates_file="${work_dir}/exclusion-candidates.json"
set +e
python3 "${target_repo}/scripts/verify_source_exclusions.py" discover \
  "${combined_prs_with_body_file}" --out "${exclusion_candidates_file}"
exclusion_discover_status=$?
set -e
if [ "${exclusion_discover_status}" -ne 0 ]; then
  log_error "Exclusion checklist discovery failed; exclusion claims this run are unavailable"
  echo "WARNING: exclusion checklist discovery failed; source-ask inventory not staged, source-issue closure disabled this run" >&2
  exclusion_discovery_failed=1
  echo '[]' >"${exclusion_candidates_file}"
fi

exclusion_candidates_fetched_file="${work_dir}/exclusion-candidates-fetched.json"
echo '[]' >"${exclusion_candidates_fetched_file}"

candidate_count="$(jq 'length' "${exclusion_candidates_file}")"
for ((candidate_index = 0; candidate_index < candidate_count; candidate_index++)); do
  candidate_json="$(jq -c ".[${candidate_index}]" "${exclusion_candidates_file}")"
  link_kind="$(echo "${candidate_json}" | jq -r '.link_kind // empty')"
  comment_body=""
  author_login=""
  author_type=""
  permission=""
  comment_html_url=""
  comment_issue_url=""
  comment_pull_request_url=""
  if [ -n "${link_kind}" ]; then
    link_owner="$(echo "${candidate_json}" | jq -r '.link_owner')"
    link_repo="$(echo "${candidate_json}" | jq -r '.link_repo')"
    link_number="$(echo "${candidate_json}" | jq -r '.link_number')"
    link_id="$(echo "${candidate_json}" | jq -r '.link_id')"
    if [ "${link_owner}" = "${repo_owner}" ] && [ "${link_repo}" = "${repo_name}" ]; then
      link_api_path=""
      case "${link_kind}" in
      review_comment) link_api_path="repos/${repo_owner}/${repo_name}/pulls/comments/${link_id}" ;;
      issue_comment) link_api_path="repos/${repo_owner}/${repo_name}/issues/comments/${link_id}" ;;
      review) link_api_path="repos/${repo_owner}/${repo_name}/pulls/${link_number}/reviews/${link_id}" ;;
      esac
      if [ -n "${link_api_path}" ]; then
        set +e
        link_fetched_json="$(gh api "${link_api_path}" 2>/dev/null)"
        link_fetch_status=$?
        set -e
        if [ "${link_fetch_status}" -eq 0 ] && [ -n "${link_fetched_json}" ]; then
          comment_body="$(echo "${link_fetched_json}" | jq -r '.body // ""')"
          author_login="$(echo "${link_fetched_json}" | jq -r '.user.login // ""')"
          author_type="$(echo "${link_fetched_json}" | jq -r '.user.type // ""')"
          comment_html_url="$(echo "${link_fetched_json}" | jq -r '.html_url // ""')"
          comment_issue_url="$(echo "${link_fetched_json}" | jq -r '.issue_url // ""')"
          comment_pull_request_url="$(echo "${link_fetched_json}" | jq -r '.pull_request_url // ""')"
          if [ -n "${author_login}" ]; then
            set +e
            link_permission_json="$(gh api "repos/${repo_owner}/${repo_name}/collaborators/${author_login}/permission" 2>/dev/null)"
            link_permission_status=$?
            set -e
            if [ "${link_permission_status}" -eq 0 ]; then
              permission="$(echo "${link_permission_json}" | jq -r '.permission // ""')"
            fi
          fi
        fi
      fi
    fi
  fi
  fetched_candidate_json="$(echo "${candidate_json}" | jq -c \
    --arg comment_body "${comment_body}" \
    --arg author_login "${author_login}" \
    --arg author_type "${author_type}" \
    --arg permission "${permission}" \
    --arg html_url "${comment_html_url}" \
    --arg issue_url "${comment_issue_url}" \
    --arg pull_request_url "${comment_pull_request_url}" \
    '.
    | if ($comment_body | length > 0) then .comment_body = $comment_body else . end
    | if ($author_login | length > 0) then .author_login = $author_login else . end
    | if ($author_type | length > 0) then .author_type = $author_type else . end
    | if ($permission | length > 0) then .permission = $permission else . end
    | if ($html_url | length > 0) then .html_url = $html_url else . end
    | if ($issue_url | length > 0) then .issue_url = $issue_url else . end
    | if ($pull_request_url | length > 0) then .pull_request_url = $pull_request_url else . end')"
  jq --argjson candidate "${fetched_candidate_json}" '. + [$candidate]' \
    "${exclusion_candidates_fetched_file}" >"${exclusion_candidates_fetched_file}.tmp"
  mv "${exclusion_candidates_fetched_file}.tmp" "${exclusion_candidates_fetched_file}"
done

rejected_exclusions_file="${work_dir}/source-exclusions-rejected.json"
exclusion_inventory_file="${work_dir}/source-exclusion-inventory.json"
set +e
python3 "${target_repo}/scripts/verify_source_exclusions.py" verify \
  "${exclusion_candidates_fetched_file}" \
  --expected-owner "${repo_owner}" \
  --expected-repo "${repo_name}" \
  --out "${snapshot_dir}/source-exclusions.json" \
  --rejected-out "${rejected_exclusions_file}" \
  --inventory-out "${exclusion_inventory_file}"
exclusion_verify_status=$?
set -e
if [ "${exclusion_verify_status}" -ne 0 ]; then
  log_error "Exclusion checklist verification failed; exclusion claims this run are unavailable"
  echo "WARNING: exclusion checklist verification failed; source-ask inventory not staged, source-issue closure disabled this run" >&2
  exclusion_discovery_failed=1
  echo '[]' >"${snapshot_dir}/source-exclusions.json"
  echo '[]' >"${rejected_exclusions_file}"
  echo '[]' >"${exclusion_inventory_file}"
fi

rejected_exclusion_count="$(jq 'length' "${rejected_exclusions_file}")"
if [ "${rejected_exclusion_count}" -gt 0 ]; then
  echo "WARNING: ${rejected_exclusion_count} source-ask exclusion claim(s) failed verification and were not staged" >&2
fi

# --- 6c. Source-ask requirement discovery and verification ------------------
# REQ-COORD-00024/REQ-COORD-00034: an approved ask mapped to requirement
# IDs is verified when every named ID passes in the complete latest-main
# evidence report (.fullsend/README.md "Source-ask requirement
# verification and source-issue closure"). Unlike exclusion claims, a
# requirements-mapped claim carries no human-approval artifact: the only
# authority behind attributing an ask to a source issue is the claimant's
# own PR body, so merged pull requests are the only claims eligible for
# verification -- a merge is the authorization for a claim's attribution
# (the repository merge gate stood behind it), while an open pull
# request's body is attacker-controlled. The open list is scanned too,
# tagged `open_pr`: its candidates are never verified, but its asks are
# preserved in the inventory as unverified so an open specification pull
# request carrying an approved-but-unmapped ask withholds closure
# (REQ-COORD-00024). Exclusion discovery keeps the combined open+merged
# list because each exclusion claim is authorized by a verified human
# approval. One malformed checklist entry must not block the run, so a
# failure here is a warning, never fatal.
requirement_discovery_failed=0
requirement_candidates_file="${work_dir}/requirement-candidates.json"
set +e
python3 "${target_repo}/scripts/verify_source_requirements.py" discover \
  "${merged_prs_with_body_file}" --out "${requirement_candidates_file}"
requirement_discover_status=$?
if [ "${requirement_discover_status}" -eq 0 ]; then
  python3 "${target_repo}/scripts/verify_source_requirements.py" discover \
    "${open_prs_with_body_file}" --open-pr --out "${work_dir}/requirement-candidates-open.json"
  requirement_discover_status=$?
  if [ "${requirement_discover_status}" -eq 0 ]; then
    jq -s 'add' "${requirement_candidates_file}" "${work_dir}/requirement-candidates-open.json" \
      >"${requirement_candidates_file}.tmp" \
      && mv "${requirement_candidates_file}.tmp" "${requirement_candidates_file}"
    requirement_discover_status=$?
  fi
fi
set -e
if [ "${requirement_discover_status}" -ne 0 ]; then
  log_error "Requirement checklist discovery failed; requirement mappings this run are unavailable"
  echo "WARNING: requirement checklist discovery failed; source-ask inventory not staged, source-issue closure disabled this run" >&2
  requirement_discovery_failed=1
  echo '[]' >"${requirement_candidates_file}"
fi

rejected_requirements_file="${work_dir}/rejected-requirements.json"
requirement_inventory_file="${work_dir}/requirement-inventory.json"
set +e
python3 "${target_repo}/scripts/verify_source_requirements.py" verify \
  "${requirement_candidates_file}" \
  --evidence-report "${snapshot_dir}/evidence-report.json" \
  --out "${snapshot_dir}/source-requirements.json" \
  --inventory-out "${requirement_inventory_file}" \
  --rejected-out "${rejected_requirements_file}"
requirement_verify_status=$?
set -e
if [ "${requirement_verify_status}" -ne 0 ]; then
  log_error "Requirement checklist verification failed; requirement mappings this run are unavailable"
  echo "WARNING: requirement checklist verification failed; source-ask inventory not staged, source-issue closure disabled this run" >&2
  requirement_discovery_failed=1
  echo '[]' >"${snapshot_dir}/source-requirements.json"
  echo '[]' >"${rejected_requirements_file}"
  echo '[]' >"${requirement_inventory_file}"
fi

rejected_requirement_count="$(jq 'length' "${rejected_requirements_file}")"
if [ "${rejected_requirement_count}" -gt 0 ]; then
  echo "WARNING: ${rejected_requirement_count} source-ask claim(s) mapped to requirements or unmapped failed verification and were not staged" >&2
  jq -r '.[] | "  - pull_request=\(.pull_request) ask_id=\(.ask_id): \(.reason)"' "${rejected_requirements_file}" >&2 || true
fi

# The combined source-ask inventory is what the closure decision consumes:
# every approved ask of both kinds, with its per-item verdict. A missing
# inventory fails source-issue closure closed (admission notes it and
# closes nothing); it never blocks the run.
if [ "${merged_prs_search_failed}" -eq 1 ] || [ "${exclusion_discovery_failed}" -eq 1 ] || [ "${requirement_discovery_failed}" -eq 1 ]; then
  echo "WARNING: source-ask inventory not staged (merged pull request search, exclusion discovery, or requirement discovery failed); no source issue will be closed this run" >&2
else
  jq -s 'add // []' "${exclusion_inventory_file}" "${requirement_inventory_file}" \
    >"${snapshot_dir}/source-ask-inventory.json"
fi

# The digest covers only material content -- not `snapshot.json`'s
# wall-clock `generated_at` timestamp, which would otherwise make the
# digest differ on every run and defeat the early-exit comparison below.
content_digest() {
  sha256sum <"$1" | cut -d ' ' -f1
}
# Material change: an elapsed 60-minute backoff on a pending re-dispatch of an
# assignment-active managed issue is a material change for the digest
# comparison (Architecture.md, "Staged-state digest and early exit";
# REQ-COORD-00039/00040). No staged input changes when that backoff
# elapses, so roll an hourly bucket into the digest whenever at least
# one assignment-active managed issue exists. The bucket fires for any
# non-pull-request open issue labelled assignment-active -- not only
# issues with a pending re-dispatch (issues carrying needs-human,
# queued, or superseded, or with a live run or an open PR, also match).
# Refining the signal to pending re-dispatches only would require the
# retry marker comments in the preflight and is a larger change. This
# yields at most one extra coordinator run per hour while such an issue
# exists and none while the repository is quiescent.
assignment_active_count="$(jq '[.[] | select((.pull_request // false) | not) | select((.labels // []) | index("assignment-active"))] | length' "${snapshot_dir}/open-issues.json")"
staged_digest_input="$(
  printf 'evidence-report.json:%s\n' "$(content_digest "${snapshot_dir}/evidence-report.json")"
  printf 'open-issues.json:%s\n' "$(content_digest "${snapshot_dir}/open-issues.json")"
  printf 'open-pull-requests.json:%s\n' "$(content_digest "${snapshot_dir}/open-pull-requests.json")"
  printf 'live-runs.json:%s\n' "$(content_digest "${snapshot_dir}/live-runs.json")"
  printf 'review-comments.json:%s\n' "$(content_digest "${snapshot_dir}/review-comments.json")"
  printf 'source-exclusions.json:%s\n' "$(content_digest "${snapshot_dir}/source-exclusions.json")"
  printf 'source-requirements.json:%s\n' "$(content_digest "${snapshot_dir}/source-requirements.json")"
  if [ -f "${snapshot_dir}/source-ask-inventory.json" ]; then
    printf 'source-ask-inventory.json:%s\n' "$(content_digest "${snapshot_dir}/source-ask-inventory.json")"
  fi
  printf 'main_sha:%s\n' "${main_sha}"
  printf 'status_issue:%s\n' "${status_issue_raw}"
  if [ "${assignment_active_count}" -gt 0 ]; then
    printf 'hour_bucket:%s\n' "$(date -u +%Y-%m-%dT%H)"
  fi
)"
staged_digest="sha256:$(printf '%s' "${staged_digest_input}" | sha256sum | cut -d ' ' -f1)"

jq -n --arg main_sha "${main_sha}" --arg status_issue "${status_issue_raw}" \
  --arg generated_at "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
  '{main_sha: $main_sha, status_issue_number: ($status_issue | tonumber), generated_at: $generated_at}' \
  >"${snapshot_dir}/snapshot.json"

set +e
status_comments_stream="$(gh api "repos/${repo}/issues/${status_issue_raw}/comments?per_page=100" --paginate --jq '.[]' 2>&1)"
comments_status=$?
set -e
coordinator_bot_login="${FULLSEND_COORDINATOR_BOT_LOGIN:-${FULLSEND_POST_SCRIPT_BOT_LOGIN:-}}"
last_recorded_digest=""
if [ "${comments_status}" -eq 0 ] && [ -n "${status_comments_stream}" ]; then
  last_recorded_digest="$(echo "${status_comments_stream}" | jq -s -r --arg configured_bot "${coordinator_bot_login}" '
      map(
        select(
          (
            ((.author_association // "") as $a | ["OWNER", "MEMBER", "COLLABORATOR"] | index($a)) or
            ((.user.login // "") as $u |
              ($u != "" and (
                ($configured_bot != "" and $u == $configured_bot) or
                ($u == "fullsend-ai-retro[bot]" or $u == "fullsend-ai-coder[bot]" or $u == "fullsend-ai[bot]")
              ))
            )
          ) and
          ((.body // "") | test("<!-- protobot-coordinator:state-digest:sha256:[0-9a-f]{64} -->"))
        )
      )
      | sort_by(.created_at)
      | (last // null)
      | if . != null then (.body | capture("<!-- protobot-coordinator:state-digest:(?<digest>sha256:[0-9a-f]{64}) -->") | .digest) else "" end
    ' 2>/dev/null || true)"
fi

if [ -n "${last_recorded_digest}" ] && [ "${last_recorded_digest}" = "${staged_digest}" ]; then
  defer_run "staged coordinator state unchanged since the last processed run (digest ${staged_digest})"
fi

echo "${staged_digest}" >"${snapshot_dir}/state-digest.txt"
echo "Staged coordinator snapshot written to ${snapshot_dir} (digest ${staged_digest})"
