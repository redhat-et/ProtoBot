#!/usr/bin/env bash
# Trusted preflight for the standalone repository-owned coordinator harness
# (issue #367; docs/architecture.md "Appendix C: Coordinator execution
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
#      completeness (docs/architecture.md "Evidence report").
#   5. Strips persisted Git credentials from the checkout before it is
#      staged for sandbox upload (Appendix C, "Trusted state and credential
#      boundary").
#   6. Assembles a credential-free snapshot (evidence report, open issues,
#      open pull requests, live runs, review comments, verified source-ask
#      exclusions discovered from open pull request checklists; issue #733;
#      docs/architecture.md "Source provenance"; .fullsend/README.md
#      "Source-ask exclusion verification") and exits early -- via the
#      pre-script output protocol -- when its digest matches the last
#      one a state-mutating run recorded, so an unchanged run skips model
#      inference (docs/architecture.md, "Repository-owned coordinator and
#      Fullsend integration", item 4, and its Notes).
#
# Documented scope decisions (see .fullsend/README.md "Coordinator
# preflight" for the long form):
#   * Harness digest pin: ProtoBot is this harness's origin, not a
#     prototype repository pinning someone else's copy (Appendix C), and
#     the registered `protobot-coordinator` agent does not configure a
#     `harness_digest` pin. There is therefore nothing to pin today;
#     the check is a documented no-op until an optional `harness_digest`
#     pin is configured. See scripts/verify_harness_digest.py.
#   * Triggering-event allowlisting (docs/architecture.md lines ~938-939)
#     is explicitly out of scope here: the native caller that would carry
#     the original GitHub event through the fixed `workflow_dispatch`
#     matrix entry does not exist yet (#371). Nothing here assumes its
#     env var contract.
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
trap 'rm -rf "${work_dir}"' EXIT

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
# docs/architecture.md "Source provenance": a specification pull request's
# source-ask checklist maps each ask to a requirement or to an exclusion
# that links an explicit human review or comment. "An author's claim or
# quoted approval is not sufficient" -- this fetches the linked review or
# comment and the linked author's repository permission through the GitHub
# API and verifies them before staging an exclusion (issue #733;
# .fullsend/README.md "Source-ask exclusion verification" for the checklist
# convention and the staged file shape). A claim that fails verification is
# simply not staged; it does not fail this script, since one malformed
# checklist entry in an unrelated open pull request must not block every
# coordinator run.
repo_owner="${repo%%/*}"
repo_name="${repo#*/}"

open_prs_with_body_file="${work_dir}/open-prs-with-body.json"
echo "${open_prs_stream}" | jq -s '[.[] | {number, body}]' >"${open_prs_with_body_file}"

exclusion_candidates_file="${work_dir}/exclusion-candidates.json"
python3 "${target_repo}/scripts/verify_source_exclusions.py" discover \
  "${open_prs_with_body_file}" --out "${exclusion_candidates_file}"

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
python3 "${target_repo}/scripts/verify_source_exclusions.py" verify \
  "${exclusion_candidates_fetched_file}" \
  --expected-owner "${repo_owner}" \
  --expected-repo "${repo_name}" \
  --out "${snapshot_dir}/source-exclusions.json" \
  --rejected-out "${rejected_exclusions_file}"

rejected_exclusion_count="$(jq 'length' "${rejected_exclusions_file}")"
if [ "${rejected_exclusion_count}" -gt 0 ]; then
  echo "WARNING: ${rejected_exclusion_count} source-ask exclusion claim(s) failed verification and were not staged" >&2
fi

# The digest covers only material content -- not `snapshot.json`'s
# wall-clock `generated_at` timestamp, which would otherwise make the
# digest differ on every run and defeat the early-exit comparison below.
content_digest() {
  sha256sum <"$1" | cut -d ' ' -f1
}
staged_digest_input="$(
  printf 'evidence-report.json:%s\n' "$(content_digest "${snapshot_dir}/evidence-report.json")"
  printf 'open-issues.json:%s\n' "$(content_digest "${snapshot_dir}/open-issues.json")"
  printf 'open-pull-requests.json:%s\n' "$(content_digest "${snapshot_dir}/open-pull-requests.json")"
  printf 'live-runs.json:%s\n' "$(content_digest "${snapshot_dir}/live-runs.json")"
  printf 'review-comments.json:%s\n' "$(content_digest "${snapshot_dir}/review-comments.json")"
  printf 'source-exclusions.json:%s\n' "$(content_digest "${snapshot_dir}/source-exclusions.json")"
  printf 'main_sha:%s\n' "${main_sha}"
  printf 'status_issue:%s\n' "${status_issue_raw}"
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
