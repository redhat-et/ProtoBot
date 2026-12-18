#!/usr/bin/env bash
# Trusted post-processing for the standalone repository-owned coordinator
# harness (issue #369; Architecture.md "Repository-owned coordinator
# and Fullsend integration" and "Completion and closure"). Runs on the
# trusted runner after the sandbox tears down, at
# `privilege_levels.post_script: write`
# (.fullsend/harness/protobot-coordinator.yaml).
#
# What this script does, in order:
#   1. Verifies a write-privileged GitHub token and the staged proposal and
#      snapshot are present, and re-verifies the coordinator status issue
#      (`FULLSEND_COORDINATOR_STATUS_ISSUE`) directly, live, independent of
#      what the pre-script already staged (2026-12-03 comment on #367;
#      .fullsend/README.md "Coordinator status issue").
#   2. Validates the coordinator agent's proposal (`agent-result.json`,
#      located per the three-step resolution below) against its strict
#      schema (scripts/validate_coordinator_proposal.py). A schema failure
#      applies zero *proposal-driven* mutations (Architecture.md,
#      "Repository-owned coordinator and Fullsend integration", item 5);
#      admission mutations from step 3 are unaffected. This runs before
#      admission so admission's proposal-derived skip list is read only
#      from an already-validated proposal; admission itself still runs
#      when validation fails.
#   3. Runs the deterministic admission wrapper
#      (scripts/coordinator_admission.py, issue #370) over the staged
#      snapshot alone -- independent of whether this run's coordinator
#      proposal is present, valid, or empty (.fullsend/README.md
#      "Coordinator admission and red-main repair"): dependency-cycle
#      detection, requirement-overlap-gated dispatch (`assignment-active` +
#      `ready-to-code`), and the red-main serialized repair assignment
#      lifecycle.
#   4. Runs the bounded re-dispatch and escalation wrapper
#      (scripts/coordinator_redispatch.py) over the staged snapshot and
#      live API state: resets retry counts on human intervention,
#      re-dispatches ended failed / no-PR-untested coder runs within
#      their caps (reapplying ready-to-code), initializes missing retry
#      markers (legacy-issue migration), and escalates to needs-human
#      at a cap or on an unreadable marker. Proposal-independent, like
#      admission.
#   5. Runs the deterministic wrapper (scripts/coordinator_mutations.py)
#      over the validated proposal and the staged snapshot
#      (.fullsend-coordinator-snapshot/) to check preconditions -- status
#      issue exclusion, requirement scope overlap, and the queued-only
#      rewrite rule -- and build an ordered mutation plan. A precondition
#      failure also applies zero proposal-driven mutations.
#   6. Applies each plan's issue mutations (create, label, comment, or
#      admission's own `admit_issue` dispatch) through a GitHub API helper
#      that is hard-restricted to issue endpoints, refusing anything else,
#      including any pull request write (Architecture.md, "Trusted
#      state and credential boundary").
#   7. For each closure candidate (`supersede`, once its replacement issues
#      exist and it is settled; admission's red-main `repair-fold`, once the
#      paused assignment it covers is settled; admission's
#      evidence-driven `completion` closure, once every scoped requirement
#      has adequate passing evidence and it is settled; or admission's
#      verified-source `source-completion` closure, once every approved ask
#      of the source issue is verified and it is settled -- see
#      scripts/coordinator_mutations.py's and
#      scripts/coordinator_admission.py's module docstrings for the scope
#      decisions), re-verifies current main HEAD and every replacement issue
#      live, immediately before closing, deferring instead of closing on any
#      mismatch (Architecture.md, "Completion and closure": "Recheck
#      HEAD before each issue closure, not just once per batch"), and posts
#      a closure comment recording the evaluated commit, the commit checks
#      link, and any reviewer links. A `completion` or `source-completion`
#      candidate
#      closes with no new coordination label (the four coordination labels
#      only mean something on a still-open issue) and `state_reason:
#      completed`, distinct from `supersede`/`repair-fold`'s `superseded`
#      label and `state_reason: not_planned`
#      (.fullsend/agents/protobot-coordinator.md, "Supersession and
#      replacement": "Propose marking the old managed issue superseded --
#      never completed").
#   8. Posts one status-issue summary comment carrying the
#      `<!-- protobot-coordinator:state-digest:sha256:<hex> -->` marker the
#      pre-script's early-exit check looks for (.fullsend/README.md,
#      "Staged-state digest and early exit").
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

log_info() {
  printf '%s\n' "$(sanitize_log_text "$*" 512)"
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

work_dir="$(mktemp -d)"
cleanup() {
  local status=$?
  rm -rf "${work_dir}" || :
  exit "${status}"
}
trap cleanup EXIT

# --- Locate the checkout (same convention as the sibling pre-script) -------
workspace_dir="${CI_PROJECT_DIR:-${GITHUB_WORKSPACE:-}}"
target_repo="${REPO_DIR:-${workspace_dir:-.}/target-repo}"
if ! git -C "${target_repo}" rev-parse --git-dir >/dev/null 2>&1; then
  log_error "Target repo not found at ${target_repo}"
  exit 1
fi

repo="${GITHUB_REPOSITORY:-}"
if [ -z "${repo}" ]; then
  log_error "GITHUB_REPOSITORY is not set; cannot apply coordinator mutations"
  exit 1
fi

# --- Write-privileged token check ------------------------------------------
# Existing phase privilege handling remints a write-level token for
# post_script and fails closed on the host if that level cannot be obtained
# (Architecture.md, "Trusted state and credential boundary"). This is a
# defensive restatement at the script level: refuse to proceed with no
# usable token at all, rather than letting every `gh api` call fail one at a
# time.
if [ -z "${GH_TOKEN:-}" ] && [ -z "${GITHUB_TOKEN:-}" ]; then
  log_error "No write-privileged GitHub token available (GH_TOKEN/GITHUB_TOKEN unset); failing closed"
  exit 1
fi

# --- Locate the coordinator agent's proposal and the staged snapshot -------
# `FULLSEND_OUTPUT_DIR` is exported only inside the sandbox (fullsend's
# bootstrapEnv); on the host, where this post-script runs, it is never set
# (issue #971). Resolve the proposal location in three steps instead of
# hard-requiring that variable:
#   1. `FULLSEND_OUTPUT_DIR`, if set (back-compat with any caller that does
#      set it).
#   2. Otherwise `FULLSEND_VALIDATED_ITERATION_DIR`, if set (harnesses with a
#      `validation_loop`; the coordinator harness has none today, but this
#      keeps parity with the upstream `post-retro.sh` resolution).
#   3. Otherwise the newest `iteration-*/output` directory under this
#      script's cwd that contains an `agent-result.json` (fullsend extracts
#      the agent's output to `iteration-N/output` under the run directory,
#      and this post-script's cwd is that run directory).
# A step-1 or step-2 variable that is set but whose `agent-result.json` does
# not exist fails closed immediately rather than falling through to a later
# step -- a misconfigured or stale environment variable must not be silently
# masked by an unrelated iteration directory.
output_dir="${FULLSEND_OUTPUT_DIR:-}"
proposal_source="FULLSEND_OUTPUT_DIR"
if [ -z "${output_dir}" ]; then
  output_dir="${FULLSEND_VALIDATED_ITERATION_DIR:-}"
  proposal_source="FULLSEND_VALIDATED_ITERATION_DIR"
fi

if [ -n "${output_dir}" ]; then
  proposal_path="${output_dir}/agent-result.json"
  if [ ! -f "${proposal_path}" ]; then
    log_error "No coordinator proposal found at ${proposal_path} (from ${proposal_source})"
    exit 1
  fi
else
  proposal_path=""
  shopt -s nullglob
  for candidate in ./iteration-*/output/agent-result.json; do
    if [ -z "${proposal_path}" ] || [ "${candidate}" -nt "${proposal_path}" ]; then
      proposal_path="${candidate}"
    fi
  done
  shopt -u nullglob

  if [ -z "${proposal_path}" ]; then
    log_error "cannot locate the coordinator proposal: searched FULLSEND_OUTPUT_DIR (unset), FULLSEND_VALIDATED_ITERATION_DIR (unset), and iteration-*/output/agent-result.json under $(pwd)"
    exit 1
  fi
  output_dir="${proposal_path%/agent-result.json}"
fi

snapshot_dir="${target_repo}/.fullsend-coordinator-snapshot"
if [ ! -d "${snapshot_dir}" ]; then
  log_error "No staged coordinator snapshot found at ${snapshot_dir}"
  exit 1
fi

# --- 1. Coordinator status issue: live re-verification, independent of the ----
# --- pre-script's already-staged check --------------------------------------
status_issue_raw="${FULLSEND_COORDINATOR_STATUS_ISSUE:-}"
if ! [[ "${status_issue_raw}" =~ ^[1-9][0-9]*$ ]]; then
  log_error "FULLSEND_COORDINATOR_STATUS_ISSUE is missing or not a plain positive integer: '${status_issue_raw}'"
  exit 1
fi

status_err_file="$(mktemp -p "${work_dir}")"
set +e
status_issue_json="$(gh api "repos/${repo}/issues/${status_issue_raw}" 2>"${status_err_file}")"
status_api_status=$?
set -e
if [ "${status_api_status}" -ne 0 ]; then
  log_error "FULLSEND_COORDINATOR_STATUS_ISSUE (#${status_issue_raw}) does not resolve in ${repo}: $(cat "${status_err_file}")"
  exit 1
fi
if echo "${status_issue_json}" | jq -e 'has("pull_request")' >/dev/null; then
  log_error "FULLSEND_COORDINATOR_STATUS_ISSUE (#${status_issue_raw}) is a pull request, not an issue"
  exit 1
fi
if [ "$(echo "${status_issue_json}" | jq -r '.state')" != "open" ]; then
  log_error "Coordinator status issue #${status_issue_raw} is not open"
  exit 1
fi

# --- Restricted GitHub API helper -------------------------------------------
# Every mutating call must resolve to an issue, its labels, its
# comments, or a single issue-comment id -- never a pull request --
# regardless of what any plan contains.
gh_issue_api() {
  local method="$1" path="$2"
  shift 2
  # Exactly one allowlist branch: issue-scoped writes to labels (any label
  # name) and digit-id issue comments only; nothing else, no pull_request
  # path. An existing comment is patched through the issue-comment endpoint
  # (REQ-COORD-00042); no other endpoint is writable.
  if ! [[ "${path}" =~ ^repos/[^/]+/[^/]+/issues(/[0-9]+)?(/labels(/[^/]+)?|/comments(/[0-9]+)?)?$ ]]; then
    log_error "Refusing restricted GitHub API call outside the issues allowlist: ${method} ${path}"
    exit 1
  fi
  local err_file
  err_file="$(mktemp -p "${work_dir:-${TMPDIR:-/tmp}}" gh_api_err.XXXXXX)"
  # An `if` condition exempts errexit without flipping global shell state
  # (a bare `set +e`/`set -e` here would leak into callers).
  local status
  if gh api --method "${method}" "${path}" "$@" 2>"${err_file}"; then
    status=0
  else
    status=$?
  fi
  if [ "${status}" -ne 0 ]; then
    local err_text
    err_text="$(cat "${err_file}")"
    rm -f "${err_file}"
    if [ "${method}" != "DELETE" ]; then
      log_error "GitHub API ${method} ${path} failed (${status}): ${err_text}"
    fi
    return "${status}"
  fi
  rm -f "${err_file}"
}

# The four coordination labels are mutually exclusive on a managed issue
# (Architecture.md, "Managed implementation issue": "Coordination
# label: queued, ready-to-code, needs-replan, or superseded"); admission
# (scripts/coordinator_admission.py, #370) promotes `queued` to
# `ready-to-code` on dispatch, so it is part of this rotation even though no
# coordinator proposal ever names it as a target
# (.fullsend/agents/protobot-coordinator.md, "Proposal output contract").
clear_coordination_labels() {
  local issue="$1" keep_label="${2:-}" label
  for label in queued needs-replan superseded ready-to-code; do
    if [ "${label}" != "${keep_label}" ]; then
      gh_issue_api DELETE "repos/${repo}/issues/${issue}/labels/${label}" >/dev/null 2>&1 || true
    fi
  done
}

set_coordination_label() {
  local issue="$1" new_label="$2"
  clear_coordination_labels "${issue}" "${new_label}"
  gh_issue_api POST "repos/${repo}/issues/${issue}/labels" -f "labels[]=${new_label}" >/dev/null
}

applied_file="${work_dir}/applied.ndjson"
: >"${applied_file}"

# Writes the retry marker comment for issue $1: updates the existing
# comment in place when $2 names its id, else posts a new comment
# (REQ-COORD-00042: one marker per issue, updated in place).
upsert_retry_marker() {
  local issue="$1" marker_id="$2" body_file="$3"
  if [ -n "${marker_id}" ]; then
    gh_issue_api PATCH "repos/${repo}/issues/comments/${marker_id}" -F "body=@${body_file}" >/dev/null
  else
    gh_issue_api POST "repos/${repo}/issues/${issue}/comments" -F "body=@${body_file}" >/dev/null
  fi
}

# Creates a zeroed retry marker for a freshly admitted managed issue
# (REQ-COORD-00042). Admission must not fail when marker
# initialization does: every failure is logged, recorded in
# `api_errors`, and swallowed -- the admission itself has already been
# applied by the caller.
initialize_retry_marker() {
  local issue="$1"
  local comments_file comments_err comments_status decision
  comments_file="${work_dir}/admit-marker-comments-${issue}.json"
  comments_err="$(mktemp -p "${work_dir}")"
  set +e
  gh api "repos/${repo}/issues/${issue}/comments?per_page=100" --paginate 2>"${comments_err}" \
    | jq -s 'add // []' >"${comments_file}"
  comments_status=$?
  set -e
  if [ "${comments_status}" -ne 0 ]; then
    log_error "Could not list comments for issue #${issue}; skipping retry marker initialization: $(cat "${comments_err}")"
    api_errors+=("Issue #${issue}: could not initialize the retry marker (comments query failed)")
    return 0
  fi
  set +e
  decision="$(python3 - "${target_repo}/scripts" "${comments_file}" <<'PYEOF'
import json, sys
sys.path.insert(0, sys.argv[1])
import coordinator_redispatch
with open(sys.argv[2], encoding="utf-8") as handle:
    comments = json.load(handle)
print("create" if coordinator_redispatch.read_retry_marker(comments).get("reason") == "absent" else "skip")
PYEOF
)"
  local decision_status=$?
  set -e
  if [ "${decision_status}" -ne 0 ]; then
    log_error "Could not read the retry marker for issue #${issue}; skipping marker initialization"
    api_errors+=("Issue #${issue}: could not initialize the retry marker (marker read failed)")
    return 0
  fi
  if [ "${decision}" != "create" ]; then
    return 0
  fi
  local body_file render_status upsert_status
  body_file="$(mktemp -p "${work_dir}")"
  set +e
  python3 "${target_repo}/scripts/coordinator_redispatch.py" render-marker \
    --preflight-retry-count 0 --no-pr-retry-count 0 >"${body_file}"
  render_status=$?
  set -e
  if [ "${render_status}" -ne 0 ]; then
    log_error "Could not render the retry marker for issue #${issue}; skipping marker initialization"
    api_errors+=("Issue #${issue}: could not initialize the retry marker (render failed)")
    return 0
  fi
  set +e
  upsert_retry_marker "${issue}" "" "${body_file}"
  upsert_status=$?
  set -e
  if [ "${upsert_status}" -ne 0 ]; then
    log_error "Could not post the retry marker comment for issue #${issue}"
    api_errors+=("Issue #${issue}: could not initialize the retry marker (comment post failed)")
    return 0
  fi
  log_info "Initialized coordinator retry marker for #${issue}"
  if ! jq -nc --argjson n "${issue}" '{op:"init_retry_marker", issue:$n}' >>"${applied_file}"; then
    log_error "Issue #${issue}: could not record the marker initialization in the run log"
    api_errors+=("Issue #${issue}: the marker initialization operation could not be recorded")
  fi
  return 0
}

# Applies one `issue_mutations[]` entry, shared by the admission plan
# (step 3) and the proposal-driven plan (step 5) so both use the same
# restricted write path.
apply_issue_mutation_item() {
  local item="$1" op
  op="$(echo "${item}" | jq -r '.op')"
  case "${op}" in
  create_issue)
    local title body_file args
    title="$(echo "${item}" | jq -r '.title')"
    body_file="$(mktemp -p "${work_dir}")"
    echo "${item}" | jq -r '.body' >"${body_file}"
    args=(-f "title=${title}" -F "body=@${body_file}")
    while IFS= read -r label; do
      [ -n "${label}" ] || continue
      args+=(-f "labels[]=${label}")
    done < <(echo "${item}" | jq -r '.labels[]? // empty')
    gh_issue_api POST "repos/${repo}/issues" "${args[@]}" >/dev/null
    log_info "Created issue: ${title}"
    ;;
  update_issue)
    local issue body_file
    issue="$(echo "${item}" | jq -r '.issue')"
    body_file="$(mktemp -p "${work_dir}")"
    echo "${item}" | jq -r '.body' >"${body_file}"
    gh_issue_api PATCH "repos/${repo}/issues/${issue}" -F "body=@${body_file}" >/dev/null
    set_coordination_label "${issue}" "$(echo "${item}" | jq -r '.set_coordination_label')"
    log_info "Updated issue #${issue}"
    ;;
  relabel_issue)
    local issue label comment comment_file
    issue="$(echo "${item}" | jq -r '.issue')"
    label="$(echo "${item}" | jq -r '.set_coordination_label')"
    set_coordination_label "${issue}" "${label}"
    comment="$(echo "${item}" | jq -r '.comment // empty')"
    if [ -n "${comment}" ]; then
      comment_file="$(mktemp -p "${work_dir}")"
      echo "${comment}" >"${comment_file}"
      gh_issue_api POST "repos/${repo}/issues/${issue}/comments" -F "body=@${comment_file}" >/dev/null
    fi
    log_info "Relabeled issue #${issue}"
    ;;
  add_comment)
    local issue body_file
    issue="$(echo "${item}" | jq -r '.issue')"
    body_file="$(mktemp -p "${work_dir}")"
    echo "${item}" | jq -r '.body' >"${body_file}"
    gh_issue_api POST "repos/${repo}/issues/${issue}/comments" -F "body=@${body_file}" >/dev/null
    log_info "Commented on issue #${issue}"
    ;;
  admit_issue)
    local issue
    issue="$(echo "${item}" | jq -r '.issue')"
    gh_issue_api POST "repos/${repo}/issues/${issue}/labels" -f "labels[]=assignment-active" >/dev/null
    set_coordination_label "${issue}" "ready-to-code"
    initialize_retry_marker "${issue}"
    log_info "Admitted issue #${issue}: assignment-active + ready-to-code"
    ;;
  *)
    log_error "Unknown mutation op in plan: ${op}"
    exit 1
    ;;
  esac
  echo "${item}" >>"${applied_file}"
}

# Applies one `closure_candidates[]` entry against *evaluated_main_sha*,
# shared by the admission plan's red-main `repair-fold` candidates (step 3)
# and the proposal-driven plan's `supersede` candidates (step 5). Appends to
# the global `api_errors` array on any live-verification failure.
apply_closure_candidate() {
  local candidate="$1" evaluated_sha="$2" issue rationale

  issue="$(echo "${candidate}" | jq -r '.issue')"
  rationale="$(echo "${candidate}" | jq -r '.rationale')"

  # 1. Live main-HEAD recheck before each candidate closure.
  local main_err_file current_main_sha main_status
  main_err_file="$(mktemp -p "${work_dir}")"
  set +e
  current_main_sha="$(gh api "repos/${repo}/commits/main" --jq '.sha' 2>"${main_err_file}")"
  main_status=$?
  set -e
  if [ "${main_status}" -ne 0 ]; then
    local main_err
    main_err="$(cat "${main_err_file}")"
    log_error "Could not verify current main HEAD before closing #${issue}; deferring closure: ${main_err}"
    api_errors+=("Candidate #${issue}: main HEAD verification API error: ${main_err}")
    return 0
  fi
  if [ "${current_main_sha}" != "${evaluated_sha}" ]; then
    log_info "Deferring closure of #${issue}: main advanced (evaluated ${evaluated_sha}, now ${current_main_sha})"
    return 0
  fi

  # 2. Live replacement-issues existence check.
  local replacements_ok=1
  while IFS= read -r replacement; do
    [ -n "${replacement}" ] || continue
    local rep_err_file rep_err
    rep_err_file="$(mktemp -p "${work_dir}")"
    if ! gh api "repos/${repo}/issues/${replacement}" >/dev/null 2>"${rep_err_file}"; then
      rep_err="$(cat "${rep_err_file}")"
      log_error "Replacement issue #${replacement} for #${issue} does not exist or API error; deferring closure: ${rep_err}"
      api_errors+=("Candidate #${issue}: replacement issue #${replacement} verification failed: ${rep_err}")
      replacements_ok=0
      break
    fi
  done < <(echo "${candidate}" | jq -r '.replacement_issues[]? // empty')
  if [ "${replacements_ok}" -ne 1 ]; then
    return 0
  fi

  # 3. Live settled recheck: verify no active run or open PR is linked to
  # candidate or replacement issues.
  local live_prs_file prs_err_file prs_raw prs_status
  live_prs_file="$(mktemp -p "${work_dir}")"
  prs_err_file="$(mktemp -p "${work_dir}")"
  set +e
  prs_raw="$(gh api --paginate "repos/${repo}/pulls?state=open&per_page=100" 2>"${prs_err_file}")"
  prs_status=$?
  set -e
  if [ "${prs_status}" -ne 0 ]; then
    local prs_err
    prs_err="$(cat "${prs_err_file}")"
    log_error "Could not list open pull requests before closing #${issue}; deferring closure: ${prs_err}"
    api_errors+=("Candidate #${issue}: open pull requests query failed: ${prs_err}")
    return 0
  fi
  if ! printf '%s' "${prs_raw}" | jq -s 'add // []' >"${live_prs_file}" 2>"${prs_err_file}"; then
    local prs_parse_err
    prs_parse_err="$(cat "${prs_err_file}")"
    log_error "Failed to parse open pull requests JSON before closing #${issue}; deferring closure: ${prs_parse_err}"
    api_errors+=("Candidate #${issue}: open pull requests parse error: ${prs_parse_err}")
    return 0
  fi

  local live_runs_file runs_err_file in_progress_runs in_progress_status queued_runs queued_status
  live_runs_file="$(mktemp -p "${work_dir}")"
  runs_err_file="$(mktemp -p "${work_dir}")"
  set +e
  in_progress_runs="$(gh api --paginate "repos/${repo}/actions/runs?status=in_progress&per_page=100" 2>"${runs_err_file}")"
  in_progress_status=$?
  queued_runs="$(gh api --paginate "repos/${repo}/actions/runs?status=queued&per_page=100" 2>"${runs_err_file}")"
  queued_status=$?
  set -e
  if [ "${in_progress_status}" -ne 0 ] || [ "${queued_status}" -ne 0 ]; then
    local runs_err
    runs_err="$(cat "${runs_err_file}")"
    log_error "Could not list in-flight workflow runs before closing #${issue}; deferring closure: ${runs_err}"
    api_errors+=("Candidate #${issue}: in-flight workflow runs query failed: ${runs_err}")
    return 0
  fi
  if ! printf '%s\n%s\n' "${in_progress_runs}" "${queued_runs}" | jq -s '[.[].workflow_runs[]? // empty] | unique_by(.id)' >"${live_runs_file}" 2>"${runs_err_file}"; then
    local runs_parse_err
    runs_parse_err="$(cat "${runs_err_file}")"
    log_error "Failed to parse in-flight workflow runs JSON before closing #${issue}; deferring closure: ${runs_parse_err}"
    api_errors+=("Candidate #${issue}: in-flight workflow runs parse error: ${runs_parse_err}")
    return 0
  fi

  local settled_args settled_output settled_status
  settled_args=(--issue "${issue}")
  while IFS= read -r replacement; do
    [ -n "${replacement}" ] || continue
    settled_args+=(--replacement-issue "${replacement}")
  done < <(echo "${candidate}" | jq -r '.replacement_issues[]? // empty')

  set +e
  settled_output="$(python3 "${target_repo}/scripts/coordinator_mutations.py" check-settled \
    "${settled_args[@]}" \
    --pulls-file "${live_prs_file}" \
    --runs-file "${live_runs_file}" 2>&1)"
  settled_status=$?
  set -e
  if [ "${settled_status}" -ne 0 ]; then
    log_info "Deferring closure of #${issue}: ${settled_output}"
    return 0
  fi

  local reviewer_link_args=()
  while IFS= read -r rlink; do
    [ -n "${rlink}" ] || continue
    reviewer_link_args+=(--reviewer-link "${rlink}")
  done < <(echo "${candidate}" | jq -r '.reviewer_links[]? // empty')

  local evidence_link closure_comment_file closure_reason
  evidence_link="https://github.com/${repo}/commit/${evaluated_sha}/checks"
  closure_reason="$(echo "${candidate}" | jq -r '.reason // "supersede"')"
  closure_comment_file="$(mktemp -p "${work_dir}")"
  python3 "${target_repo}/scripts/coordinator_mutations.py" closure-comment \
    --evaluated-sha "${evaluated_sha}" \
    --evidence-link "${evidence_link}" \
    "${reviewer_link_args[@]+"${reviewer_link_args[@]}"}" \
    --rationale "${rationale}" >"${closure_comment_file}"
  gh_issue_api POST "repos/${repo}/issues/${issue}/comments" -F "body=@${closure_comment_file}" >/dev/null
  # One branch for both completion-style closures: `source-completion`
  # (REQ-COORD-00034, source issue verified) behaves exactly like
  # `completion` (REQ-COORD-00022, managed issue verified) -- both close
  # as `completed` with coordination labels cleared, unlike
  # `supersede`/`repair-fold`'s `superseded`/`not_planned`.
  if [ "${closure_reason}" = "completion" ] || [ "${closure_reason}" = "source-completion" ]; then
    # Evidence-driven completion (REQ-COORD-00022/REQ-COORD-00023): every
    # scoped requirement already passes, so no coordination label applies --
    # the four coordination labels only mean something on a still-open issue
    # (Architecture.md, "Managed implementation issue"). Deliberately
    # distinct from `supersede`/`repair-fold`'s `superseded` label and
    # `not_planned` state reason (.fullsend/agents/protobot-coordinator.md,
    # "Supersession and replacement": "Propose marking the old managed
    # issue superseded -- never completed").
    clear_coordination_labels "${issue}"
    gh_issue_api DELETE "repos/${repo}/issues/${issue}/labels/assignment-active" >/dev/null 2>&1 || true
    gh_issue_api PATCH "repos/${repo}/issues/${issue}" -f state=closed -f state_reason=completed >/dev/null
  else
    set_coordination_label "${issue}" "superseded"
    gh_issue_api DELETE "repos/${repo}/issues/${issue}/labels/assignment-active" >/dev/null 2>&1 || true
    gh_issue_api PATCH "repos/${repo}/issues/${issue}" -f state=closed -f state_reason=not_planned >/dev/null
  fi
  log_info "Closed #${issue}: ${rationale}"
  echo "${candidate}" | jq -c '{op: "close_issue", issue: .issue}' >>"${applied_file}"
}

api_errors=()

# --- 2. Schema validation: fail closed with zero proposal-driven mutations --
# Runs before admission so the admission skip list below is read from an
# already-validated proposal. Admission itself still runs when validation
# fails (it acts on the staged GitHub state alone); the run exits 1 after
# admission completes, with zero proposal-driven mutations.
set +e
validation_output="$(python3 "${target_repo}/scripts/validate_coordinator_proposal.py" "${proposal_path}" 2>&1)"
validation_status=$?
set -e

# --- 3. Admission: dependency cycles, dispatch, and red-main repair --------
# Independent of the coordinator proposal (scripts/coordinator_admission.py's
# module docstring): acts on the staged GitHub state alone, so it still runs
# when the proposal is empty or fails schema validation above.
# Issue numbers this run's coordinator proposal already targets are excluded
# from this admission pass entirely, so a same-run race between ordinary
# admission dispatch and a proposal-driven rewrite, relabel, or supersede of
# the same issue cannot happen (scripts/coordinator_admission.py's
# `build_admission_plan` docstring). The skip list is read only when the
# proposal passed schema validation above; a schema-invalid or unparseable
# proposal simply yields no skipped issues, so it cannot suppress admission.
admission_skip_args=()
if [ "${validation_status}" -eq 0 ]; then
  while IFS= read -r touched; do
    [ -n "${touched}" ] || continue
    admission_skip_args+=(--skip-issue "${touched}")
  done < <(jq -r '
      [.managed_issue_proposals[]? | (.issue, .source_issues[]?)]
      | map(select(. != null))
      | unique[]
    ' "${proposal_path}" 2>/dev/null || true)
else
  log_info "Proposal failed schema validation; admission runs without a skip list"
fi

admission_plan_file="${work_dir}/admission-plan.json"
admission_err_file="${work_dir}/admission-plan.err"
set +e
python3 "${target_repo}/scripts/coordinator_admission.py" plan \
  --snapshot-dir "${snapshot_dir}" \
  --status-issue "${status_issue_raw}" \
  "${admission_skip_args[@]+"${admission_skip_args[@]}"}" \
  >"${admission_plan_file}" 2>"${admission_err_file}"
admission_plan_status=$?
set -e
if [ "${admission_plan_status}" -ne 0 ]; then
  log_error "Coordinator admission planning failed; applying zero admission mutations this run: $(cat "${admission_err_file}")"
  echo '{"evaluated_main_sha": null, "issue_mutations": [], "closure_candidates": [], "notes": []}' >"${admission_plan_file}"
fi

admission_main_sha="$(jq -r '.evaluated_main_sha' "${admission_plan_file}")"
admission_mutation_count="$(jq '.issue_mutations | length' "${admission_plan_file}")"
admission_closure_count="$(jq '.closure_candidates | length' "${admission_plan_file}")"

if [ "${admission_main_sha}" != "null" ] && { [ "${admission_mutation_count}" -gt 0 ] || [ "${admission_closure_count}" -gt 0 ]; }; then
  admission_head_err_file="$(mktemp -p "${work_dir}")"
  set +e
  admission_current_main_sha="$(gh api "repos/${repo}/commits/main" --jq '.sha' 2>"${admission_head_err_file}")"
  admission_head_status=$?
  set -e
  if [ "${admission_head_status}" -ne 0 ]; then
    log_error "Could not verify current main HEAD before applying admission mutations; deferring: $(cat "${admission_head_err_file}")"
  elif [ "${admission_current_main_sha}" != "${admission_main_sha}" ]; then
    log_info "Deferring admission apply: main advanced (evaluated ${admission_main_sha}, now ${admission_current_main_sha})"
  else
    while IFS= read -r item; do
      apply_issue_mutation_item "${item}"
    done < <(jq -c '.issue_mutations[]' "${admission_plan_file}")

    while IFS= read -r candidate; do
      apply_closure_candidate "${candidate}" "${admission_main_sha}"
    done < <(jq -c '.closure_candidates[]' "${admission_plan_file}")
  fi
fi

while IFS= read -r note; do
  [ -n "${note}" ] || continue
  log_info "Admission: ${note}"
done < <(jq -r '.notes[]? // empty' "${admission_plan_file}")

# --- Live per-issue recheck before any write ----------
# Before any write for an issue (reset, migration, re-dispatch action, or
# escalation action), re-fetch the issue once per run and require it to be
# open and carrying `assignment-active`. The verdict is cached in a verdict
# file so the record loop (reset/migrate) and the apply phase (actions)
# share one GET per issue. On any failure, a closed issue, or a missing
# `assignment-active` label, the caller skips ALL of that issue's writes
# this run (log + `api_errors`).
issue_live_ok() {
  local issue="$1"
  local verdict_file="${work_dir}/live-issue-verdict-${issue}"
  if [ -f "${verdict_file}" ]; then
    if [ "$(cat "${verdict_file}")" = "ok" ]; then
      return 0
    else
      return 1
    fi
  fi
  local cache_file="${work_dir}/live-issue-${issue}.json" err_file state active
  err_file="$(mktemp -p "${work_dir}")"
  if ! gh api "repos/${repo}/issues/${issue}" >"${cache_file}" 2>"${err_file}"; then
    log_error "Could not fetch issue #${issue} live; skipping its writes this run: $(cat "${err_file}")"
    api_errors+=("Issue #${issue}: live issue fetch failed; its writes are skipped this run")
    printf 'bad' >"${verdict_file}"
    rm -f "${err_file}"
    return 1
  fi
  rm -f "${err_file}"
  state="$(jq -r '.state // empty' "${cache_file}" 2>/dev/null || true)"
  active="$(jq -r '[.labels[]? | (if type == "object" then .name else . end)] | index("assignment-active") != null' "${cache_file}" 2>/dev/null || true)"
  if [ "${state}" != "open" ] || [ "${active}" != "true" ]; then
    log_error "Skipping writes for issue #${issue} this run: it is closed or no longer carries assignment-active"
    api_errors+=("Issue #${issue}: live issue is closed or missing assignment-active; its writes are skipped this run")
    printf 'bad' >"${verdict_file}"
    return 1
  fi
  # Expose the live label set for the pre-toggle decision so it does not
  # re-fetch the issue.
  jq -r '[.labels[]? | (if type == "object" then .name else . end)] | .[]' "${cache_file}" >"${work_dir}/live-issue-labels-${issue}.txt" 2>/dev/null || : >"${work_dir}/live-issue-labels-${issue}.txt"
  printf 'ok' >"${verdict_file}"
  return 0
}

# Re-fetches the issue live and reports whether LABEL is present (0=present,
# 1=absent). On any read failure the caller's "label present" fallback
# applies (ready-to-code is re-applied only when the fresh read shows it).
issue_live_label_present_fresh() {
  local issue="$1" label="$2"
  local cache_file err_file
  cache_file="$(mktemp -p "${work_dir}")"
  err_file="$(mktemp -p "${work_dir}")"
  if ! gh api "repos/${repo}/issues/${issue}" >"${cache_file}" 2>"${err_file}"; then
    log_error "Issue #${issue}: could not re-fetch the issue live; treating ${label} as present"
    api_errors+=("Issue #${issue}: live issue re-fetch failed; ${label} could not be re-checked")
    rm -f "${cache_file}" "${err_file}"
    return 0
  fi
  rm -f "${err_file}"
  if jq -e --arg label "${label}" \
    '[.labels[]? | (if type == "object" then .name else . end)] | index($label) != null' \
    "${cache_file}" >/dev/null 2>&1; then
    rm -f "${cache_file}"
    return 0
  fi
  rm -f "${cache_file}"
  return 1
}

# Returns 0 when the live issue read above still carries LABEL, 1 otherwise
# (including when the label set could not be read: callers treat that as
# "absent", which matches the issue-label POST being idempotent).
issue_live_has_label() {
  local issue="$1" label="$2"
  local labels_file="${work_dir}/live-issue-labels-${issue}.txt"
  [ -f "${labels_file}" ] || return 1
  grep -qxF -- "${label}" "${labels_file}"
}

# Best-effort revert of the marker increment after a successful marker
# upsert but a failed ready-to-code toggle. Restores the marker values the
# increment consumed (post any reset/migration zeroing this run), leaving
# the run unconsumed so the next run re-evaluates it. On failure, records a
# manual-recovery note naming the issue and the source run.
revert_redispatch_marker() {
  local issue="$1" marker_id="$2" old_pre="$3" old_no_pr="$4" old_last_run_id="$5" source_run_id="$6"
  local body_file render_args=(--preflight-retry-count "${old_pre}" --no-pr-retry-count "${old_no_pr}")
  if [ -n "${old_last_run_id}" ] && [ "${old_last_run_id}" != "null" ]; then
    render_args+=(--last-run-id "${old_last_run_id}")
  fi
  body_file="$(mktemp -p "${work_dir}")"
  if python3 "${target_repo}/scripts/coordinator_redispatch.py" render-marker "${render_args[@]}" >"${body_file}" \
    && upsert_retry_marker "${issue}" "${marker_id}" "${body_file}"; then
    log_info "Reverted the retry marker for #${issue} to its pre-redispatch state after the failed ready-to-code toggle; the run stays unconsumed"
    return 0
  fi
  log_error "Issue #${issue}: could not revert the retry marker after the failed ready-to-code toggle; manual recovery is required (marker comment id ${marker_id}, source run ${source_run_id})"
  api_errors+=("Issue #${issue}: could not revert the retry marker after the failed ready-to-code toggle; manual recovery needed (marker comment id ${marker_id}, source run ${source_run_id})")
  # Never aborts the caller: the failure is recorded in api_errors.
  return 0
}

# --- 4. Bounded re-dispatch and escalation -----------------------------------
# Proposal-independent, like admission: reads the staged snapshot and live
# API state, never the proposal (scripts/coordinator_redispatch.py;
# Architecture.md "Re-dispatch and escalation", REQ-COORD-00037 through
# REQ-COORD-00043 and REQ-COORD-00046). The dispatched coder run for each
# managed assignment-active issue is identified from the
# `fullsend:agent-status:<run-id>` status comment the runner posts on the
# issue (authored by fullsend-ai-coder[bot]); the run is fetched by id.
# Liveness is a non-terminal coder status comment or a live fullsend run on
# the issue's branch. Classifies the coder run, resets the retry marker on
# human intervention, re-dispatches within the per-bucket caps (reapplying
# ready-to-code), initializes a missing retry marker for a pre-marker
# admitted issue, and escalates to needs-human at a cap or on an unreadable
# marker. Never exits non-zero: every failure is logged, recorded in
# `api_errors`, and skipped.
snapshot_main_sha="$(jq -r '.main_sha // empty' "${snapshot_dir}/snapshot.json" 2>/dev/null || true)"
if [ -z "${snapshot_main_sha}" ]; then
  log_error "Could not read main_sha from the staged snapshot; skipping the re-dispatch and escalation pass"
  api_errors+=("re-dispatch: could not read main_sha from the staged snapshot")
else
  redispatch_open_prs_file="${work_dir}/redispatch-open-prs.json"
  redispatch_closed_prs_file="${work_dir}/redispatch-closed-prs.json"
  open_prs_err="$(mktemp -p "${work_dir}")"
  closed_prs_err="$(mktemp -p "${work_dir}")"
  set +e
  open_prs_raw="$(gh api --paginate "repos/${repo}/pulls?state=open&per_page=100" 2>"${open_prs_err}")"
  open_prs_status=$?
  closed_prs_raw="$(gh api --paginate "repos/${repo}/pulls?state=closed&per_page=100" 2>"${closed_prs_err}")"
  closed_prs_status=$?
  set -e
  redispatch_fetch_failed=0
  # Set to 1 when any re-dispatch/escalation action in this section is
  # deferred or skipped for any reason; the status-comment step then
  # withholds the state-digest marker so the next pass re-evaluates the
  # still-eligible issues.
  redispatch_deferred=0
  if [ "${open_prs_status}" -ne 0 ]; then
    log_error "Could not list open pull requests; skipping the re-dispatch and escalation pass: $(cat "${open_prs_err}")"
    api_errors+=("re-dispatch: open pull requests query failed")
    redispatch_fetch_failed=1
    redispatch_deferred=1
  fi
  if [ "${closed_prs_status}" -ne 0 ]; then
    log_error "Could not list closed pull requests; skipping the re-dispatch and escalation pass: $(cat "${closed_prs_err}")"
    api_errors+=("re-dispatch: closed pull requests query failed")
    redispatch_fetch_failed=1
    redispatch_deferred=1
  fi
  if [ "${redispatch_fetch_failed}" -eq 0 ]; then
    if ! printf '%s\n' "${open_prs_raw}" | jq -s '[.[][] | {number, head: .head.ref, author: (.user.login // ""), author_association: (.author_association // ""), created_at, closed_at: null}]' >"${redispatch_open_prs_file}"; then
      log_error "Failed to parse the open pull requests JSON; skipping the re-dispatch and escalation pass"
      api_errors+=("re-dispatch: open pull requests parse error")
      redispatch_fetch_failed=1
      redispatch_deferred=1
    fi
    if ! printf '%s\n' "${closed_prs_raw}" | jq -s '[.[][] | {number, head: .head.ref, author: (.user.login // ""), created_at, closed_at}]' >"${redispatch_closed_prs_file}"; then
      log_error "Failed to parse the closed pull requests JSON; skipping the re-dispatch and escalation pass"
      api_errors+=("re-dispatch: closed pull requests parse error")
      redispatch_fetch_failed=1
      redispatch_deferred=1
    fi
  fi

  # Select the managed assignment-active issues from the staged snapshot.
  managed_active_file="${work_dir}/redispatch-managed-active.txt"
  : >"${managed_active_file}"
  if [ "${redispatch_fetch_failed}" -eq 0 ]; then
    set +e
    python3 - "${snapshot_dir}" "${status_issue_raw}" "${managed_active_file}" <<'PYEOF'
import json
import sys

snapshot_dir, status_issue_raw, out_file = sys.argv[1], int(sys.argv[2]), sys.argv[3]
with open(snapshot_dir + "/open-issues.json", encoding="utf-8") as handle:
    issues = json.load(handle)
selected = []
for issue in issues:
    if not isinstance(issue, dict):
        continue
    if issue.get("pull_request"):
        continue
    number = issue.get("number")
    if not isinstance(number, int) or number == status_issue_raw:
        continue
    if "assignment-active" not in (issue.get("labels") or []):
        continue
    selected.append(str(number))
with open(out_file, "w", encoding="utf-8") as handle:
    if selected:
        handle.write("\n".join(selected) + "\n")
PYEOF
    managed_status=$?
    set -e
    if [ "${managed_status}" -ne 0 ]; then
      log_error "Could not select the managed assignment-active issues; skipping the re-dispatch and escalation pass"
      api_errors+=("re-dispatch: managed issue selection failed")
      redispatch_fetch_failed=1
      redispatch_deferred=1
    fi
  fi

  # Re-dispatch and escalation act on the snapshot's evaluated main_sha; a
  # live main that advanced (or cannot be verified) invalidates the whole
  # evaluation, so defer the entire pass before any per-issue fetch or
  # write. One commits/main call covers the section; when no
  # managed assignment-active issue was selected there is nothing to
  # protect and no call is made.
  if [ "${redispatch_fetch_failed}" -eq 0 ] && [ -s "${managed_active_file}" ]; then
    redispatch_head_err="$(mktemp -p "${work_dir}")"
    set +e
    redispatch_main_sha="$(gh api "repos/${repo}/commits/main" --jq '.sha' 2>"${redispatch_head_err}")"
    redispatch_head_status=$?
    set -e
    if [ "${redispatch_head_status}" -ne 0 ]; then
      log_error "Could not verify current main HEAD before the re-dispatch pass; deferring it: $(cat "${redispatch_head_err}")"
      api_errors+=("re-dispatch: main HEAD verification API error")
      redispatch_fetch_failed=1
      redispatch_deferred=1
    elif [ "${redispatch_main_sha}" != "${snapshot_main_sha}" ]; then
      log_info "Deferring the re-dispatch and escalation pass: main advanced (evaluated ${snapshot_main_sha}, now ${redispatch_main_sha})"
      redispatch_fetch_failed=1
      redispatch_deferred=1
    fi
  fi

  # Fetch the live comments and events of each managed assignment-active
  # issue once, up front.
  if [ "${redispatch_fetch_failed}" -eq 0 ]; then
    while IFS= read -r issue; do
      [ -n "${issue}" ] || continue
      comments_file="${work_dir}/comments-${issue}.json"
      comments_err="$(mktemp -p "${work_dir}")"
      set +e
      gh api "repos/${repo}/issues/${issue}/comments?per_page=100" --paginate 2>"${comments_err}" \
        | jq -s 'add // []' >"${comments_file}"
      comments_status=$?
      set -e
      if [ "${comments_status}" -ne 0 ]; then
        log_error "Could not list comments for issue #${issue}; skipping its re-dispatch evaluation: $(cat "${comments_err}")"
        api_errors+=("Issue #${issue}: comments query failed; re-dispatch evaluation skipped")
        # A failed fetch must not leave `[]` behind: the record builder
        # would read the marker as absent and migrate a second one.
        rm -f "${comments_file}"
        redispatch_deferred=1
        continue
      fi
      events_file="${work_dir}/events-${issue}.json"
      events_err="$(mktemp -p "${work_dir}")"
      set +e
      gh api "repos/${repo}/issues/${issue}/events?per_page=100" --paginate 2>"${events_err}" \
        | jq -s 'add // []' >"${events_file}"
      events_status=$?
      set -e
      if [ "${events_status}" -ne 0 ]; then
        log_error "Could not list events for issue #${issue}; reset detection is skipped for it: $(cat "${events_err}")"
        api_errors+=("Issue #${issue}: events query failed; reset detection skipped")
        redispatch_deferred=1
        # Events are unavailable, not empty: the record builder treats a
        # missing events file as `events_ok=false` and defers cap-based
        # escalations.
        rm -f "${events_file}"
      fi
    done <"${managed_active_file}"
  fi

  # Pass 1 (selection, pure): identify the dispatched coder run per issue
  # from its status comments. Every Fullsend run posts a comment whose
  # body carries `<!-- fullsend:agent-status:<run-id> -->`; the coder's
  # comments are authored by fullsend-ai-coder[bot]. The latest such
  # comment names the current coder run (an issue's dispatch history is
  # the log of its coder runs).
  if [ "${redispatch_fetch_failed}" -eq 0 ]; then
    set +e
    python3 - "${work_dir}" "${managed_active_file}" <<'PYEOF'
import json
import re
import sys

work_dir, managed_active_file = sys.argv[1], sys.argv[2]
agent_status_re = re.compile(r"<!-- fullsend:agent-status:([0-9]+) -->")
terminal_status_re = re.compile(r"<!-- fullsend:status:terminal -->")
with open(managed_active_file, encoding="utf-8") as handle:
    issues = [line.strip() for line in handle if line.strip()]
for issue in issues:
    try:
        with open(f"{work_dir}/comments-{issue}.json", encoding="utf-8") as handle:
            comments = json.load(handle)
    except Exception:
        # The comments fetch failed already; the bash side recorded it.
        continue
    best_key = None
    best = None
    for comment in comments:
        if not isinstance(comment, dict):
            continue
        user = comment.get("user") or {}
        if user.get("type") != "Bot" or user.get("login") != "fullsend-ai-coder[bot]":
            continue
        match = agent_status_re.search(comment.get("body") or "")
        if not match:
            continue
        created = comment.get("created_at") or ""
        try:
            comment_id = int(comment.get("id"))
        except (TypeError, ValueError):
            comment_id = -1
        key = (created, comment_id)
        if best_key is None or key > best_key:
            best_key = key
            best = {
                "run_id": match.group(1),
                "comment_id": comment_id,
                "terminal": bool(terminal_status_re.search(comment.get("body") or "")),
            }
    if best is not None:
        with open(f"{work_dir}/redispatch-coder-selection-{issue}.json", "w", encoding="utf-8") as handle:
            json.dump(best, handle)
PYEOF
    selection_status=$?
    set -e
    if [ "${selection_status}" -ne 0 ]; then
      log_error "Could not select the coder runs; skipping the re-dispatch and escalation pass"
      api_errors+=("re-dispatch: coder run selection failed")
      redispatch_fetch_failed=1
      redispatch_deferred=1
    fi
  fi

  # Fetch each selected coder run by id. A failed fetch means no writes at
  # all for that issue this run: no reset, no migration, no marker PATCH,
  # no label toggle, no escalation.
  if [ "${redispatch_fetch_failed}" -eq 0 ]; then
    while IFS= read -r issue; do
      [ -n "${issue}" ] || continue
      selection_file="${work_dir}/redispatch-coder-selection-${issue}.json"
      [ -f "${selection_file}" ] || continue
      set +e
      selected_run_id="$(jq -r '.run_id // empty' "${selection_file}" 2>/dev/null)"
      selection_read_status=$?
      set -e
      if [ "${selection_read_status}" -ne 0 ] || ! [[ "${selected_run_id}" =~ ^[0-9]+$ ]]; then
        log_error "Issue #${issue}: the coder run selection is unreadable; skipping its re-dispatch handling this run"
        api_errors+=("Issue #${issue}: coder run selection unreadable; its writes are skipped this run")
        : >"${work_dir}/redispatch-run-failed-${issue}"
        redispatch_deferred=1
        continue
      fi
      run_err="$(mktemp -p "${work_dir}")"
      set +e
      gh api "repos/${repo}/actions/runs/${selected_run_id}" >"${work_dir}/coder-run-${issue}.json" 2>"${run_err}"
      run_fetch_status=$?
      set -e
      if [ "${run_fetch_status}" -ne 0 ]; then
        log_error "Issue #${issue}: could not fetch coder run ${selected_run_id}; skipping its re-dispatch handling this run: $(cat "${run_err}")"
        api_errors+=("Issue #${issue}: coder run ${selected_run_id} fetch failed; its writes are skipped this run")
        redispatch_deferred=1
        # Pass 2 emits nothing for the issue at all.
        : >"${work_dir}/redispatch-run-failed-${issue}"
        rm -f "${work_dir}/coder-run-${issue}.json"
      fi
      rm -f "${run_err}"
    done <"${managed_active_file}"
  fi

  # Build one record per managed assignment-active issue (ndjson) plus the
  # evaluate payload per issue that has an ended run.
  redispatch_records="${work_dir}/redispatch-records.ndjson"
  : >"${redispatch_records}"
  if [ "${redispatch_fetch_failed}" -eq 0 ]; then
    set +e
    python3 - "${target_repo}/scripts" "${snapshot_dir}" "${work_dir}" "${status_issue_raw}" "${managed_active_file}" >>"${redispatch_records}" <<'PYEOF'
import json
import os
import re
import sys
from datetime import datetime, timezone

scripts_dir, snapshot_dir, work_dir, status_issue = (
    sys.argv[1],
    sys.argv[2],
    sys.argv[3],
    int(sys.argv[4]),
)
sys.path.insert(0, scripts_dir)
import coordinator_redispatch
from parse_managed_issue_scope import parse_scope

# Same managed notion admission uses: non-PR, not the status issue, carrying
# a coordination label or assignment-active.
managed_labels = {"queued", "ready-to-code", "needs-replan", "superseded", "assignment-active"}
trusted = coordinator_redispatch.DEFAULT_TRUSTED_LOGINS
prefix = coordinator_redispatch.RETRY_MARKER_PREFIX
def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except Exception:
        return default


issues = load_json(f"{snapshot_dir}/open-issues.json", [])
open_prs = load_json(f"{work_dir}/redispatch-open-prs.json", [])
closed_prs = load_json(f"{work_dir}/redispatch-closed-prs.json", [])
live_runs = load_json(f"{snapshot_dir}/live-runs.json", [])
evidence_report = load_json(f"{snapshot_dir}/evidence-report.json", None)
open_prs = open_prs if isinstance(open_prs, list) else []
closed_prs = closed_prs if isinstance(closed_prs, list) else []
live_runs = live_runs if isinstance(live_runs, list) else []

managed_all_numbers = set()
active = []
for issue in issues:
    if not isinstance(issue, dict):
        continue
    if issue.get("pull_request"):
        continue
    number = issue.get("number")
    if not isinstance(number, int) or number == status_issue:
        continue
    labels = issue.get("labels") or []
    if managed_labels.intersection(labels):
        managed_all_numbers.add(number)
    if "assignment-active" in labels:
        active.append(issue)


def parse_ts(value):
    if not isinstance(value, str):
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


now = datetime.now(timezone.utc)
reset_label_names = {
    "queued",
    "ready-to-code",
    "needs-replan",
    "needs-human",
    "superseded",
    "assignment-active",
}
reset_event_actors = trusted | {"github-actions[bot]", "github-merge-queue[bot]"}

for issue in active:
    number = issue["number"]
    labels = issue.get("labels") or []
    scope = parse_scope(issue.get("body") or "")
    branch_re = re.compile(r"^(agent|issue)/%d-" % number)

    def branch_match(ref):
        return isinstance(ref, str) and bool(branch_re.match(ref))

    if os.path.exists(f"{work_dir}/redispatch-run-failed-{number}"):
        # The coder run fetch failed and the bash side recorded it; no
        # writes for this issue happen this run.
        continue
    comments = load_json(f"{work_dir}/comments-{number}.json", None)
    if comments is None:
        # The comments fetch already failed and the bash side recorded it;
        # there is nothing safe to evaluate for this issue.
        continue
    if not isinstance(comments, list):
        comments = []
    events_raw = load_json(f"{work_dir}/events-{number}.json", None)
    events_ok = isinstance(events_raw, list)
    events = events_raw if events_ok else []


    marker = coordinator_redispatch.read_retry_marker(comments)
    marker_ok = bool(marker.get("ok"))
    marker_comments = [
        c for c in comments
        if isinstance(c, dict)
        and prefix in (c.get("body") or "")
        and ((c.get("user") or {}).get("login")) in trusted
    ]
    last_marker = marker_comments[-1] if marker_comments else None
    marker_id = None
    if last_marker is not None:
        try:
            marker_id = int(last_marker.get("id"))
        except (TypeError, ValueError):
            marker_id = None
    marker_id_unusable = last_marker is not None and marker_id is None and marker_ok
    if marker_id_unusable:
        # A trusted marker whose comment id is unusable names no
        # updatable comment. Read it as unreadable-malformed so nothing is
        # migrated, appended, or re-rendered against it; the module
        # escalates per REQ-COORD-00046 and the marker stays untouched.
        marker_ok = False
        marker = {"ok": False, "reason": "malformed"}
        marker_unusable_note = (
            f"Issue {number}: the trusted retry marker comment id is unusable; "
            "the marker is treated as unreadable"
        )
    else:
        marker_unusable_note = None
    marker_updated_at = last_marker.get("updated_at") if last_marker else None

    selection = load_json(f"{work_dir}/redispatch-coder-selection-{number}.json", None)
    coder_status_present = isinstance(selection, dict) and bool(selection.get("run_id"))
    coder_non_terminal = coder_status_present and selection.get("terminal") is not True
    selected_id = selection.get("run_id") if coder_status_present else None

    run = None
    run_unusable = False
    coder_comment_unfinalized = False
    fetched = load_json(f"{work_dir}/coder-run-{number}.json", None)
    if selected_id is not None and isinstance(fetched, dict):
        fetched_id = None
        try:
            fetched_id = int(fetched.get("id"))
        except (TypeError, ValueError):
            fetched_id = None
        if (
            fetched.get("name") == "fullsend"
            and fetched_id is not None
            and str(fetched_id) == selected_id
        ):
            # Only a completed run is classifiable; a still-running one is
            # covered by run_is_live instead.
            if fetched.get("status") == "completed":
                run = fetched
                if coder_non_terminal:
                    # Completed run whose agent-status comment was never
                    # finalized: surface it, but never finalize it here
                    # (that is the runner reconciler's job).
                    coder_comment_unfinalized = True
        else:
            run_unusable = True
    run_info = None
    if run is not None:
        run_info = {
            "id": str(run["id"]),
            "conclusion": run.get("conclusion"),
            "created_at": run.get("created_at"),
            "event": run.get("event"),
            "head_branch": run.get("head_branch"),
        }

    dedup = bool(
        marker_ok
        and run is not None
        and str(run["id"]) == str(marker.get("last_run_id") or "")
    )

    reset = False
    reset_reason = None
    marker_updated = parse_ts(marker_updated_at) if marker_ok else None
    if marker_ok and marker_updated is not None:
        fs_code_re = re.compile(r"(?:^|\s)/fs-code(?:\s|$)")
        for comment in comments:
            if not isinstance(comment, dict):
                continue
            user = comment.get("user") or {}
            login = user.get("login") or ""
            user_type = user.get("type")
            if login in trusted:
                continue
            if isinstance(user_type, str) and user_type.lower() == "bot":
                continue
            if not fs_code_re.search(comment.get("body") or ""):
                continue
            created = parse_ts(comment.get("created_at"))
            if created and created > marker_updated:
                reset, reset_reason = True, "human /fs-code comment"
                break
        if not reset:
            for event in events:
                if not isinstance(event, dict):
                    continue
                if event.get("event") not in ("labeled", "unlabeled"):
                    continue
                label = (event.get("label") or {}).get("name")
                if label not in reset_label_names:
                    continue
                actor = event.get("actor") or {}
                login = actor.get("login") or ""
                actor_type = actor.get("type")
                if login in reset_event_actors:
                    continue
                if isinstance(actor_type, str) and actor_type.lower() == "bot":
                    continue
                created = parse_ts(event.get("created_at"))
                if created and created > marker_updated:
                    reset, reset_reason = True, "human coordination/assignment label edit"
                    break
        if not reset:
            for pr in open_prs:
                if not isinstance(pr, dict) or not branch_match(pr.get("head")):
                    continue
                if (pr.get("author") or "") not in trusted:
                    continue
                created = parse_ts(pr.get("created_at"))
                if created and created > marker_updated:
                    reset, reset_reason = True, "linked pull request opened or closed"
                    break
        if not reset:
            for pr in closed_prs:
                if not isinstance(pr, dict) or not branch_match(pr.get("head")):
                    continue
                if (pr.get("author") or "") not in trusted:
                    continue
                closed_at = parse_ts(pr.get("closed_at"))
                if closed_at and closed_at > marker_updated:
                    reset, reset_reason = True, "linked pull request opened or closed"
                    break

    migrate = (not marker_ok) and marker.get("reason") == "absent"

    evaluate_input_file = None
    if run is not None:
        run_created = parse_ts(run.get("created_at"))

        def pr_linked_to_run(pr):
            # A PR created before the run started cannot be that run's
            # linked PR. If either timestamp fails to parse, count the PR
            # as linked (the safer error: no re-dispatch rather than a
            # re-dispatch of an already-delivered run). Only the trusted
            # coder identity links to a run.
            if not isinstance(pr, dict) or not branch_match(pr.get("head")):
                return False
            if (pr.get("author") or "") not in trusted:
                return False
            pr_created = parse_ts(pr.get("created_at"))
            if pr_created is None or run_created is None:
                return True
            return pr_created >= run_created

        linked_pr = any(pr_linked_to_run(pr) for pr in (*open_prs, *closed_prs))
        # An open pull request holds the guard only when it plausibly is
        # the dispatched coder's work: the trusted coder identity, or a
        # repository member/owner/collaborator (e.g. a human opening the
        # follow-up). A non-member/fork pull request must not hold it.
        open_linked = any(
            isinstance(pr, dict)
            and branch_match(pr.get("head"))
            and (
                (pr.get("author") or "") in trusted
                or (pr.get("author_association") or "") in ("OWNER", "MEMBER", "COLLABORATOR")
            )
            for pr in open_prs
        )
        run_is_live = coder_non_terminal or any(
            isinstance(r, dict)
            and r.get("name") == "fullsend"
            and branch_match(r.get("head_branch"))
            for r in live_runs
        )
        dependencies = scope.get("dependencies") or []
        deps_satisfied = all(d not in managed_all_numbers for d in dependencies)
        created = run_created
        minutes = (now - created).total_seconds() / 60 if created else None
        eval_comments = comments
        if marker_id_unusable:
            eval_comments = [
                c for c in comments
                if not (
                    isinstance(c, dict)
                    and prefix in (c.get("body") or "")
                    and ((c.get("user") or {}).get("login")) in trusted
                )
            ]
        evaluate_input_file = f"{work_dir}/redispatch-input-{number}.json"
        evaluate_input = {
            "conclusion": run.get("conclusion"),
            "linked_pull_request": linked_pr,
            "evidence_report": evidence_report,
            "scoped_requirement_ids": scope.get("requirements") or [],
            "labels": labels,
            "marker_comments": eval_comments,
            "run_is_live": run_is_live,
            "open_pull_request_linked": open_linked,
            "dependencies_satisfied": deps_satisfied,
            "minutes_since_previous_dispatch": minutes,
        }
        with open(evaluate_input_file, "w", encoding="utf-8") as handle:
            json.dump(evaluate_input, handle)

    record = {
        "issue": number,
        "labels": labels,
        "marker_ok": marker_ok,
        "marker_reason": None if marker_ok else marker.get("reason"),
        "marker_id": marker_id,
        "marker_preflight_retry_count": (
            marker.get("preflight_retry_count", 0) if marker_ok else 0
        ),
        "marker_no_pr_retry_count": (
            marker.get("no_pr_retry_count", 0) if marker_ok else 0
        ),
        "marker_last_run_id": marker.get("last_run_id") if marker_ok else None,
        "marker_updated_at": marker_updated_at if marker_ok else None,
        "migrate": migrate,
        "reset": reset,
        "reset_reason": reset_reason,
        "run": run_info,
        "run_unusable": run_unusable,
        "coder_comment_unfinalized": coder_comment_unfinalized,
        "marker_unusable_note": marker_unusable_note,
        "dedup": dedup,
        "events_ok": events_ok,
        "evaluate_input_file": evaluate_input_file,
    }
    print(json.dumps(record))
PYEOF
    builder_status=$?
    set -e
    if [ "${builder_status}" -ne 0 ]; then
      log_error "Could not build the re-dispatch evaluation records; skipping the re-dispatch and escalation pass"
      api_errors+=("re-dispatch: evaluation record build failed")
      redispatch_fetch_failed=1
      redispatch_deferred=1
    fi
  fi

  # Reset or migrate each issue's marker locally, then evaluate its ended
  # run. Re-dispatch and escalation actions are collected, not applied, so
  # the up-front main-HEAD gate can defer them as one batch.
  redispatch_actions="${work_dir}/redispatch-actions.jsonl"
  : >"${redispatch_actions}"
  if [ "${redispatch_fetch_failed}" -eq 0 ]; then
    while IFS= read -r rec; do
      [ -n "${rec}" ] || continue
      extract_status=0
      set +e
      issue="$(jq -r '.issue' <<<"${rec}")" || extract_status=1
      reset="$(jq -r '.reset' <<<"${rec}")" || extract_status=1
      migrate="$(jq -r '.migrate' <<<"${rec}")" || extract_status=1
      events_ok="$(jq -r '.events_ok' <<<"${rec}")" || extract_status=1
      marker_ok="$(jq -r '.marker_ok' <<<"${rec}")" || extract_status=1
      marker_id="$(jq -r '.marker_id // empty' <<<"${rec}")" || extract_status=1
      marker_pre="$(jq -r '.marker_preflight_retry_count' <<<"${rec}")" || extract_status=1
      marker_no_pr="$(jq -r '.marker_no_pr_retry_count' <<<"${rec}")" || extract_status=1
      marker_last_run_id="$(jq -r '.marker_last_run_id // empty' <<<"${rec}")" || extract_status=1
      run_id="$(jq -r '.run.id // empty' <<<"${rec}")" || extract_status=1
      reset_reason="$(jq -r '.reset_reason // empty' <<<"${rec}")" || extract_status=1
      eval_input="$(jq -r '.evaluate_input_file // empty' <<<"${rec}")" || extract_status=1
      run_unusable="$(jq -r '.run_unusable // false' <<<"${rec}")" || extract_status=1
      coder_unfinalized="$(jq -r '.coder_comment_unfinalized // false' <<<"${rec}")" || extract_status=1
      marker_updated="$(jq -r '.marker_updated_at // empty' <<<"${rec}")" || extract_status=1
      marker_unusable_note="$(jq -r '.marker_unusable_note // empty' <<<"${rec}")" || extract_status=1
      set -e
      if [ "${extract_status}" -ne 0 ]; then
        log_error "Could not parse a re-dispatch record; skipping it"
        api_errors+=("re-dispatch: a record could not be parsed; skipped")
        redispatch_deferred=1
        continue
      fi
      if [ "${run_unusable}" = "true" ]; then
        log_info "Issue #${issue}: the fetched coder run failed the sanity check; skipping its evaluation this run"
        api_errors+=("Issue #${issue}: fetched coder run failed the sanity check; evaluation skipped")
      fi
      if [ -n "${marker_unusable_note}" ]; then
        log_error "${marker_unusable_note}"
        api_errors+=("${marker_unusable_note}")
      fi
      if [ "${coder_unfinalized}" = "true" ]; then
        log_error "Issue #${issue}: coder run ${run_id} completed but its agent-status comment was never finalized"
        api_errors+=("Issue #${issue}: coder run ${run_id} completed but its agent-status comment was never finalized")
      fi
      did_zero=0

      # Re-check the issue live before any of its writes this run; a
      # closed issue or a missing assignment-active label skips them all.
      if [ "${reset}" = "true" ] || [ "${migrate}" = "true" ]; then
        if ! issue_live_ok "${issue}"; then
          redispatch_deferred=1
          continue
        fi
      fi

      if [ "${reset}" = "true" ]; then
        body_file="$(mktemp -p "${work_dir}")"
        render_args=(--preflight-retry-count 0 --no-pr-retry-count 0)
        if [ -n "${marker_last_run_id}" ]; then
          render_args+=(--last-run-id "${marker_last_run_id}")
        fi
        set +e
        python3 "${target_repo}/scripts/coordinator_redispatch.py" render-marker "${render_args[@]}" >"${body_file}"
        render_status=$?
        set -e
        if [ "${render_status}" -ne 0 ]; then
          log_error "Issue #${issue}: could not render the zeroed retry marker; skipping its re-dispatch handling this run"
          api_errors+=("Issue #${issue}: retry marker reset render failed")
          redispatch_deferred=1
          continue
        fi
        if ! upsert_retry_marker "${issue}" "${marker_id}" "${body_file}"; then
          log_error "Issue #${issue}: could not update the retry marker for the reset; skipping its re-dispatch handling this run"
          api_errors+=("Issue #${issue}: retry marker reset update failed")
          redispatch_deferred=1
          continue
        fi
        log_info "Reset the coordinator retry marker for #${issue} (${reset_reason})"
        if ! jq -nc --argjson n "${issue}" '{op:"reset_retry_marker", issue:$n}' >>"${applied_file}"; then
          log_error "Issue #${issue}: could not record the reset retry marker in the run log"
          api_errors+=("Issue #${issue}: the reset retry marker operation could not be recorded")
        fi
        did_zero=1
        marker_pre=0
        marker_no_pr=0
      elif [ "${migrate}" = "true" ]; then
        body_file="$(mktemp -p "${work_dir}")"
        created_comment=""
        render_status=1
        migrate_status=1
        set +e
        python3 "${target_repo}/scripts/coordinator_redispatch.py" render-marker \
          --preflight-retry-count 0 --no-pr-retry-count 0 >"${body_file}"
        render_status=$?
        if [ "${render_status}" -eq 0 ]; then
          # This POST response is parsed for the new comment's id, so its
          # stdout is not redirected away.
          created_comment="$(gh_issue_api POST "repos/${repo}/issues/${issue}/comments" -F "body=@${body_file}" < /dev/null)"
          migrate_status=$?
        fi
        set -e
        marker_id=""
        if [ "${render_status}" -eq 0 ] && [ "${migrate_status}" -eq 0 ]; then
          marker_id="$(jq -r '.id // empty' <<<"${created_comment}" 2>/dev/null || true)"
        fi
        if [ -z "${marker_id}" ] && [ "${migrate_status}" -eq 0 ]; then
          # The marker comment exists but its id was not in the POST
          # response; re-fetch the comments once and recover it.
          recover_file="${work_dir}/migrate-recover-${issue}.json"
          recover_err="$(mktemp -p "${work_dir}")"
          set +e
          gh api "repos/${repo}/issues/${issue}/comments?per_page=100" --paginate 2>"${recover_err}" \
            | jq -s 'add // []' >"${recover_file}"
          recover_status=$?
          set -e
          if [ "${recover_status}" -eq 0 ]; then
            set +e
            marker_id="$(python3 - "${target_repo}/scripts" "${recover_file}" <<'PYEOF'
import json
import sys

sys.path.insert(0, sys.argv[1])
import coordinator_redispatch

with open(sys.argv[2], encoding="utf-8") as handle:
    comments = json.load(handle)
ids = [
    c.get("id")
    for c in comments
    if isinstance(c, dict)
    and coordinator_redispatch.RETRY_MARKER_PREFIX in (c.get("body") or "")
    and ((c.get("user") or {}).get("login")) in coordinator_redispatch.DEFAULT_TRUSTED_LOGINS
]
ids = [i for i in ids if i is not None]
print(ids[-1] if ids else "")
PYEOF
)"
            recover_py_status=$?
            set -e
            if [ "${recover_py_status}" -ne 0 ]; then
              marker_id=""
            fi
          fi
        fi
        if [ -n "${marker_id}" ]; then
          log_info "Initialized coordinator retry marker for #${issue} (migration of a pre-marker admitted issue)"
          if ! jq -nc --argjson n "${issue}" '{op:"init_retry_marker", issue:$n}' >>"${applied_file}"; then
            log_error "Issue #${issue}: could not record the marker initialization in the run log"
            api_errors+=("Issue #${issue}: the marker initialization operation could not be recorded")
          fi
          did_zero=1
          marker_pre=0
          marker_no_pr=0
        elif [ "${render_status}" -eq 0 ] && [ "${migrate_status}" -eq 0 ]; then
          # The zeroed marker was posted but its id is unknown. The
          # apply phase applies its "unknown marker id => do not toggle"
          # rule for this marker: the re-dispatch is skipped entirely,
          # the marker stays zeroed, and the run stays unconsumed, so
          # the next run re-evaluates.
          log_error "Issue #${issue}: initialized the retry marker but could not recover its comment id; this run's re-dispatch will be skipped"
          api_errors+=("Issue #${issue}: retry marker migration id recovery failed; re-dispatch will be skipped")
          did_zero=1
          marker_pre=0
          marker_no_pr=0
        else
          log_error "Issue #${issue}: could not post the retry marker comment for the pre-marker migration; skipping its re-dispatch handling this run"
          api_errors+=("Issue #${issue}: retry marker migration failed")
          redispatch_deferred=1
          continue
        fi
      fi

      # If this run zeroed the counts, the evaluation below must see the
      # zeroed marker, not the stale comments.
      if [ "${did_zero}" -eq 1 ] && [ -n "${eval_input}" ]; then
        zero_body_file="$(mktemp -p "${work_dir}")"
        zero_args=(--preflight-retry-count 0 --no-pr-retry-count 0)
        if [ "${reset}" = "true" ] && [ -n "${marker_last_run_id}" ]; then
          zero_args+=(--last-run-id "${marker_last_run_id}")
        fi
        set +e
        python3 "${target_repo}/scripts/coordinator_redispatch.py" render-marker "${zero_args[@]}" >"${zero_body_file}"
        zero_status=$?
        set -e
        if [ "${zero_status}" -ne 0 ]; then
          log_error "Issue #${issue}: could not render the zeroed retry marker; skipping its re-dispatch handling this run"
          api_errors+=("Issue #${issue}: re-dispatch evaluation skipped (marker render failed)")
          redispatch_deferred=1
          continue
        fi
        set +e
        now_iso="$(python3 -c 'import datetime; print(datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))')"
        now_status=$?
        set -e
        if [ "${now_status}" -ne 0 ]; then
          log_error "Issue #${issue}: could not compute the current time; skipping its re-dispatch evaluation"
          api_errors+=("Issue #${issue}: re-dispatch evaluation skipped (clock read failed)")
          redispatch_deferred=1
          continue
        fi
        # The zeroed marker starts its watermark clock at creation: any
        # fresh human /fs-code comment posted afterwards defers the
        # re-dispatch at apply time, as for a pre-existing marker.
        marker_updated="${now_iso}"
        merged_file="$(mktemp -p "${work_dir}")"
        set +e
        jq --arg body "$(cat "${zero_body_file}")" --arg now "${now_iso}" \
          '.marker_comments += [{body: $body, user: {login: "fullsend-ai[bot]", type: "Bot"}, created_at: $now, updated_at: $now}]' \
          "${eval_input}" >"${merged_file}"
        synthetic_status=$?
        set -e
        if [ "${synthetic_status}" -ne 0 ]; then
          log_error "Issue #${issue}: could not merge the zeroed retry marker into the evaluation input; skipping its re-dispatch handling this run"
          api_errors+=("Issue #${issue}: re-dispatch evaluation skipped (marker merge failed)")
          rm -f "${merged_file}"
          redispatch_deferred=1
          continue
        fi
        cat "${merged_file}" >"${eval_input}"
        rm -f "${merged_file}"
      fi

      readback_status=0
      set +e
      run_present="$(jq -r '.run != null' <<<"${rec}")" || readback_status=1
      dedup="$(jq -r '.dedup' <<<"${rec}")" || readback_status=1
      set -e
      if [ "${readback_status}" -ne 0 ]; then
        log_error "Could not read the re-dispatch decision inputs for issue #${issue}; skipping it"
        api_errors+=("Issue #${issue}: re-dispatch decision inputs could not be parsed; skipped")
        redispatch_deferred=1
        continue
      fi
      if [ "${run_present}" != "true" ]; then
        log_info "No ended coder run for #${issue}"
        continue
      fi
      if [ "${dedup}" = "true" ]; then
        log_info "Run ${run_id} was already evaluated for #${issue}; skipping"
        continue
      fi
      result_file="${work_dir}/redispatch-result-${issue}.json"
      result_err="${work_dir}/redispatch-result-${issue}.err"
      set +e
      python3 "${target_repo}/scripts/coordinator_redispatch.py" evaluate --input "${eval_input}" >"${result_file}" 2>"${result_err}"
      eval_status=$?
      set -e
      if [ "${eval_status}" -ne 0 ]; then
        log_error "Issue #${issue}: re-dispatch evaluation failed: $(cat "${result_err}")"
        api_errors+=("Issue #${issue}: re-dispatch evaluation failed")
        redispatch_deferred=1
        continue
      fi
      result_extract_status=0
      set +e
      eligible="$(jq -r '.redispatch.eligible' "${result_file}")" || result_extract_status=1
      if [ "${eligible}" != "true" ]; then
        log_info "Issue #${issue}: re-dispatch not eligible: $(jq -r '.redispatch.reason // "unknown"' "${result_file}")" || result_extract_status=1
      fi
      bucket="$(jq -r '.redispatch.bucket // empty' "${result_file}")" || result_extract_status=1
      set -e
      if [ "${result_extract_status}" -ne 0 ]; then
        log_error "Could not parse the re-dispatch evaluation for issue #${issue}; skipping it"
        api_errors+=("Issue #${issue}: the re-dispatch evaluation could not be parsed; skipped")
        redispatch_deferred=1
        continue
      fi
      if [ "${eligible}" = "true" ] && [ "${events_ok}" = "false" ]; then
        log_info "Issue #${issue}: re-dispatch deferred: the label events could not be read this run"
        api_errors+=("Issue #${issue}: re-dispatch deferred: the label events could not be read this run")
      elif [ "${eligible}" = "true" ]; then
        if [ "${bucket}" = "preflight" ]; then
          new_count=$((marker_pre + 1))
          new_pre="${new_count}"
          new_no_pr="${marker_no_pr}"
        else
          new_count=$((marker_no_pr + 1))
          new_pre="${marker_pre}"
          new_no_pr="${new_count}"
        fi
        set +e
        comment="$(jq -r '.redispatch.comment // empty' "${result_file}")"
        comment_status=$?
        set -e
        if [ "${comment_status}" -ne 0 ]; then
          log_error "Could not read the re-dispatch comment for issue #${issue}; skipping it"
          api_errors+=("Issue #${issue}: the re-dispatch comment could not be read; skipped")
          redispatch_deferred=1
          continue
        fi
        # old_pre/old_no_pr/old_last_run_id are the marker values the
        # increment consumes (post any reset/migration zeroing this run);
        # the apply phase's revert path restores exactly these if the
        # ready-to-code toggle fails.
        if ! jq -nc --argjson n "${issue}" --arg bucket "${bucket}" \
          --arg run_id "${run_id}" --arg comment "${comment}" \
          --arg mid "${marker_id}" \
          --argjson new_count "${new_count}" --argjson new_pre "${new_pre}" --argjson new_no_pr "${new_no_pr}" \
          --argjson old_pre "${marker_pre}" --argjson old_no_pr "${marker_no_pr}" --arg old_last_run_id "${marker_last_run_id}" \
          --arg marker_updated_at "${marker_updated}" \
          '{kind:"redispatch", issue:$n, bucket:$bucket, run_id:$run_id,
            comment: (if $comment == "" then null else $comment end),
            marker_id: (if $mid == "" then null else (($mid | tonumber?) // null) end),
            new_count:$new_count, new_pre:$new_pre, new_no_pr:$new_no_pr,
            old_pre:$old_pre, old_no_pr:$old_no_pr,
            marker_updated_at: (if $marker_updated_at == "" then null else $marker_updated_at end),
            old_last_run_id: (if $old_last_run_id == "" then null else $old_last_run_id end)}' \
          >>"${redispatch_actions}"; then
          log_error "Issue #${issue}: could not collect the re-dispatch action"
          api_errors+=("Issue #${issue}: the re-dispatch action could not be recorded")
        fi
      fi
      set +e
      escalate="$(jq -r '.escalation.escalate' "${result_file}")"
      escalate_extract_status=$?
      set -e
      if [ "${escalate_extract_status}" -ne 0 ]; then
        log_error "Could not read the escalation decision for issue #${issue}; skipping it"
        api_errors+=("Issue #${issue}: the escalation decision could not be parsed; skipped")
        redispatch_deferred=1
        continue
      fi
      if [ "${escalate}" = "true" ]; then
        if [ "${events_ok}" = "false" ] && [ "${marker_ok}" = "true" ]; then
          # A cap-based escalation trusts the recorded retry count, which
          # a human label edit might have reset if events were readable.
          # An unreadable-marker escalation proceeds regardless.
          log_error "Deferring the cap escalation of #${issue}: the label events could not be read this run"
          api_errors+=("Issue #${issue}: cap escalation deferred (the label events could not be read this run)")
        else
          esc_extract_status=0
          set +e
          remove_label="$(jq -r '.escalation.remove_label // empty' "${result_file}")" || esc_extract_status=1
          esc_comment="$(jq -r '.escalation.comment // empty' "${result_file}")" || esc_extract_status=1
          set -e
          if [ "${esc_extract_status}" -ne 0 ]; then
            log_error "Could not read the escalation payload for issue #${issue}; skipping it"
            api_errors+=("Issue #${issue}: the escalation payload could not be read; skipped")
            redispatch_deferred=1
            continue
          fi
          esc_unreadable="false"
          if [ "${marker_ok}" = "false" ]; then
            esc_unreadable="true"
          fi
          if ! jq -nc --argjson n "${issue}" --arg rl "${remove_label}" --arg c "${esc_comment}" \
            --arg run_id "${run_id}" --arg marker_updated_at "${marker_updated}" --arg unreadable "${esc_unreadable}" \
            '{kind:"escalate", issue:$n,
              remove_label: (if $rl == "" then null else $rl end),
              comment: (if $c == "" then null else $c end),
              run_id: (if $run_id == "" then null else $run_id end),
              marker_updated_at: (if $marker_updated_at == "" then null else $marker_updated_at end),
              unreadable: ($unreadable == "true")}' \
            >>"${redispatch_actions}"; then
            log_error "Issue #${issue}: could not collect the escalation action"
            api_errors+=("Issue #${issue}: the escalation action could not be recorded")
          fi
        fi
      fi
    done <"${redispatch_records}"
  fi

  # Apply the collected actions. This phase re-verifies main HEAD once
  # before applying any action, then re-verifies each issue live before
  # writing, and fetches the in-flight runs once for the batch (the staged
  # snapshot's live-runs view is stale by now). Re-dispatch actions defer
  # when the live fetch failed or a coder run is on the issue's branch
  # series; a main that advanced (or cannot be verified) defers every
  # remaining action, escalation actions included.
  if [ -s "${redispatch_actions}" ]; then
    # Marker reset/migration writes already applied in the record loop stay;
    # marker bookkeeping is main-independent; dispatch and escalation
    # decisions are main-dependent. One commits/main call gates them all.
    apply_head_err="$(mktemp -p "${work_dir}")"
    set +e
    apply_main_sha="$(gh api "repos/${repo}/commits/main" --jq '.sha' 2>"${apply_head_err}")"
    apply_head_status=$?
    set -e
    apply_main_ok=0
    if [ "${apply_head_status}" -ne 0 ]; then
      log_error "Could not verify current main HEAD before applying the re-dispatch and escalation actions; deferring them all: $(cat "${apply_head_err}")"
      api_errors+=("re-dispatch: main HEAD verification API error; the re-dispatch and escalation actions are deferred this run")
      redispatch_deferred=1
    elif [ "${apply_main_sha}" != "${snapshot_main_sha}" ]; then
      log_info "Deferring the re-dispatch and escalation actions: main advanced (evaluated ${snapshot_main_sha}, now ${apply_main_sha})"
      api_errors+=("re-dispatch: main advanced before the re-dispatch and escalation actions could be applied; they are deferred this run")
      redispatch_deferred=1
    else
      apply_main_ok=1
    fi
    rm -f "${apply_head_err}"
    # Drop the cached live-issue verdicts from the record loop: it may have
    # run minutes ago, so queued actions recheck the issue from scratch.
    rm -f "${work_dir}"/live-issue-verdict-* "${work_dir}"/live-issue-*.json "${work_dir}"/live-issue-labels-*.txt
    if [ "${apply_main_ok}" -eq 1 ]; then
      apply_in_progress_file="${work_dir}/apply-in-progress-runs.json"
      apply_queued_file="${work_dir}/apply-queued-runs.json"
      apply_live_runs_file="${work_dir}/apply-live-runs.json"
      apply_runs_err="$(mktemp -p "${work_dir}")"
      set +e
      # Query queued before in_progress: runs only move queued -> in_progress,
      # so checking the earlier state first closes the gap where a run is
      # queued during one query and has started before the other.
      gh api --paginate "repos/${repo}/actions/runs?status=queued&per_page=100" >"${apply_queued_file}" 2>"${apply_runs_err}"
      apply_queued_status=$?
      gh api --paginate "repos/${repo}/actions/runs?status=in_progress&per_page=100" >"${apply_in_progress_file}" 2>"${apply_runs_err}"
      apply_in_progress_status=$?
      set -e
      live_runs_failed=0
      if [ "${apply_in_progress_status}" -ne 0 ] || [ "${apply_queued_status}" -ne 0 ]; then
        log_error "Could not list in-flight workflow runs before applying re-dispatch actions; deferring them: $(cat "${apply_runs_err}")"
        api_errors+=("re-dispatch: in-flight workflow runs query failed; re-dispatch actions deferred")
        live_runs_failed=1
      elif ! jq -s '[.[].workflow_runs[]? // empty] | unique_by(.id)' "${apply_in_progress_file}" "${apply_queued_file}" >"${apply_live_runs_file}" 2>"${apply_runs_err}"; then
        log_error "Failed to parse in-flight workflow runs JSON before applying re-dispatch actions; deferring them: $(cat "${apply_runs_err}")"
        api_errors+=("re-dispatch: in-flight workflow runs parse error; re-dispatch actions deferred")
        live_runs_failed=1
      fi
      rm -f "${apply_runs_err}"
      while IFS= read -r action; do
          [ -n "${action}" ] || continue
          action_extract_status=0
          set +e
          kind="$(jq -r '.kind' <<<"${action}")" || action_extract_status=1
          issue="$(jq -r '.issue' <<<"${action}")" || action_extract_status=1
          set -e
          if [ "${action_extract_status}" -ne 0 ]; then
            log_error "Could not parse a collected action; skipping it"
            api_errors+=("re-dispatch: a collected action could not be parsed; skipped")
            redispatch_deferred=1
            continue
          fi
          # Live issue recheck before any write; cached per run.
          if ! issue_live_ok "${issue}"; then
            redispatch_deferred=1
            continue
          fi
          # Fresh-comments revalidation (once per issue, cached): for every
          # pending action, re-fetch the issue's comments and find the
          # latest Bot fullsend-ai-coder[bot] agent-status comment (ordered
          # by created_at, then comment id). Both action kinds are anchored
          # to the coder run recorded at evaluation time; they defer when a
          # NEWER coder run is recorded, or when the anchored run's status
          # comment is non-terminal. An unreadable-marker escalation does
          # not depend on counts and proceeds regardless.
          unreadable="$(jq -r '.unreadable // false' <<<"${action}")"
          case "${kind}" in
            redispatch) kind_label="re-dispatch" ;;
            escalate) kind_label="escalation" ;;
            *) kind_label="${kind}" ;;
          esac
          anchor_run_id="$(jq -r '.run_id // empty' <<<"${action}")"
          fresh_comments_file="${work_dir}/apply-comments-${issue}.json"
          fresh_cache="${work_dir}/apply-fresh-${issue}.json"
          if true; then
            if [ ! -f "${fresh_cache}" ]; then
              fresh_comments_err="$(mktemp -p "${work_dir}")"
              set +e
              gh api "repos/${repo}/issues/${issue}/comments?per_page=100" --paginate 2>"${fresh_comments_err}" \
                | jq -s 'add // []' >"${fresh_comments_file}"
              fresh_comments_status=$?
              set -e
              if [ "${fresh_comments_status}" -ne 0 ]; then
                log_error "Issue #${issue}: could not re-fetch the issue comments; deferring its re-dispatch and escalation actions"
                api_errors+=("Issue #${issue}: comments re-fetch failed; re-dispatch and escalation actions deferred")
                printf '{"ok": false}\n' >"${fresh_cache}"
                rm -f "${fresh_comments_err}"
              else
                rm -f "${fresh_comments_err}"
                set +e
                fresh_decision="$(python3 - "${target_repo}/scripts" "${fresh_comments_file}" <<'PYEOF'
import json
import re
import sys

comments_file = sys.argv[2]
agent_status_re = re.compile(r"<!-- fullsend:agent-status:([0-9]+) -->")
terminal_status_re = re.compile(r"<!-- fullsend:status:terminal -->")
fs_code_re = re.compile(r"(?:^|\s)/fs-code(?:\s|$)")

with open(comments_file, encoding="utf-8") as handle:
    comments = json.load(handle)

best_key = None
best = None
fs_code_after = None
for comment in comments:
    if not isinstance(comment, dict):
        continue
    user = comment.get("user") or {}
    user_type = user.get("type")
    login = user.get("login") or ""
    if isinstance(user_type, str) and user_type.lower() == "bot":
        if login == "fullsend-ai-coder[bot]":
            body = comment.get("body") or ""
            match = agent_status_re.search(body)
            if match:
                created = comment.get("created_at") or ""
                try:
                    comment_id = int(comment.get("id"))
                except (TypeError, ValueError):
                    comment_id = -1
                key = (created, comment_id)
                if best_key is None or key > best_key:
                    best_key = key
                    best = {
                        "run_id": match.group(1),
                        "terminal": bool(terminal_status_re.search(body)),
                    }
        continue
    body = comment.get("body") or ""
    if fs_code_re.search(body):
        created = comment.get("created_at")
        if isinstance(created, str) and (fs_code_after is None or created > fs_code_after):
            fs_code_after = created
out = {
    "ok": True,
    "run_id": (best or {}).get("run_id"),
    "terminal": (best or {}).get("terminal"),
    "fs_code_after": fs_code_after,
}
print(json.dumps(out))
PYEOF
)"
                fresh_decision_status=$?
                set -e
                if [ "${fresh_decision_status}" -ne 0 ]; then
                  log_error "Issue #${issue}: could not evaluate the refreshed comments; deferring its re-dispatch and escalation actions"
                  api_errors+=("Issue #${issue}: refreshed comments could not be evaluated; re-dispatch and escalation actions deferred")
                  printf '{"ok": false}\n' >"${fresh_cache}"
                else
                  printf '%s\n' "${fresh_decision}" >"${fresh_cache}"
                fi
              fi
            fi
            fresh_ok="$(jq -r '.ok // false' "${fresh_cache}")"
            latest_run_id="$(jq -r '.run_id // empty' "${fresh_cache}")"
            latest_terminal="$(jq -r '.terminal' "${fresh_cache}")"
            marker_updated_at="$(jq -r '.marker_updated_at // empty' <<<"${action}")"
            if [ "${kind}" = "escalate" ] && [ "${unreadable}" = "true" ]; then
              : # Unreadable-marker escalation does not depend on the run.
            elif [ "${fresh_ok}" != "true" ]; then
              redispatch_deferred=1
              continue
            elif [ "${latest_run_id}" != "${anchor_run_id}" ]; then
              log_info "Issue #${issue}: a newer coder run is recorded; deferring the ${kind_label}"
              api_errors+=("Issue #${issue}: ${kind_label} deferred: a newer coder run is recorded")
              redispatch_deferred=1
              continue
            elif [ "${latest_terminal}" != "true" ]; then
              log_info "Issue #${issue}: a coder run is live; deferring the ${kind_label}"
              api_errors+=("Issue #${issue}: ${kind_label} deferred: a coder run is live")
              redispatch_deferred=1
              continue
            elif [ -n "${marker_updated_at}" ]; then
              # C-3: a fresh human /fs-code comment posted since the
              # evaluation, or a fresh non-coordinator label edit on a
              # coordination/assignment label, defers both anchored kinds.
              fs_code_after="$(jq -r '.fs_code_after // empty' "${fresh_cache}")"
              if [ -n "${fs_code_after}" ] && [[ "${fs_code_after}" > "${marker_updated_at}" ]]; then
                log_info "Issue #${issue}: a fresh human intervention comment was posted; deferring the ${kind_label}"
                api_errors+=("Issue #${issue}: ${kind_label} deferred: a fresh human intervention comment was posted")
                redispatch_deferred=1
                continue
              fi
              events_cache="${work_dir}/apply-fresh-events-${issue}.json"
              if [ ! -f "${events_cache}" ]; then
                apply_events_file="${work_dir}/apply-events-${issue}.json"
                events_err="$(mktemp -p "${work_dir}")"
                set +e
                gh api "repos/${repo}/issues/${issue}/events?per_page=100" --paginate 2>"${events_err}" \
                  | jq -s 'add // []' >"${apply_events_file}"
                events_fresh_status=$?
                set -e
                if [ "${events_fresh_status}" -ne 0 ]; then
                  log_error "Issue #${issue}: could not re-fetch the issue events; deferring its re-dispatch and escalation actions"
                  api_errors+=("Issue #${issue}: events re-fetch failed; re-dispatch and escalation actions deferred")
                  printf '{"ok": false, "fresh": "events"}\n' >"${events_cache}"
                  rm -f "${events_err}"
                else
                  rm -f "${events_err}"
                  set +e
                  events_decision="$(python3 - "${target_repo}/scripts" "${apply_events_file}" "${marker_updated_at}" <<'PYEOF'
import json
import re
import sys
from datetime import datetime, timezone

scripts_dir, events_file, marker_updated = sys.argv[1], sys.argv[2], sys.argv[3]
sys.path.insert(0, scripts_dir)
import coordinator_redispatch

trusted = coordinator_redispatch.DEFAULT_TRUSTED_LOGINS
reset_label_names = {
    "queued",
    "ready-to-code",
    "needs-replan",
    "needs-human",
    "superseded",
    "assignment-active",
}
reset_event_actors = trusted | {"github-actions[bot]", "github-merge-queue[bot]"}

with open(events_file, encoding="utf-8") as handle:
    events = json.load(handle)

def parse_ts(value):
    if not isinstance(value, str):
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None

marker_ts = parse_ts(marker_updated)
hit = None
for event in events:
    if not isinstance(event, dict):
        continue
    if event.get("event") not in ("labeled", "unlabeled"):
        continue
    label = (event.get("label") or {}).get("name")
    if label not in reset_label_names:
        continue
    actor = event.get("actor") or {}
    login = actor.get("login") or ""
    actor_type = actor.get("type")
    if login in reset_event_actors:
        continue
    if isinstance(actor_type, str) and actor_type.lower() == "bot":
        continue
    created = parse_ts(event.get("created_at"))
    if created and (marker_ts is None or created > marker_ts):
        hit = "labeled/unlabeled event by a non-coordinator actor"
        break
print(json.dumps({"ok": True, "fresh_event": hit}))
PYEOF
)"
                  events_decision_status=$?
                  set -e
                  if [ "${events_decision_status}" -ne 0 ]; then
                    log_error "Issue #${issue}: could not evaluate the refreshed events; deferring its re-dispatch and escalation actions"
                    api_errors+=("Issue #${issue}: refreshed events could not be evaluated; re-dispatch and escalation actions deferred")
                    printf '{"ok": false, "fresh": "events"}\n' >"${events_cache}"
                  else
                    printf '%s\n' "${events_decision}" >"${events_cache}"
                  fi
                fi
              fi
              events_ok_fresh="$(jq -r '.ok // false' "${events_cache}")"
              fresh_event="$(jq -r '.fresh_event // empty' "${events_cache}")"
              if [ "${events_ok_fresh}" != "true" ]; then
                redispatch_deferred=1
                continue
              elif [ -n "${fresh_event}" ]; then
                log_info "Issue #${issue}: a fresh label event postdates the evaluation; deferring the ${kind_label}"
                api_errors+=("Issue #${issue}: ${kind_label} deferred: a fresh label event postdates the evaluation")
                redispatch_deferred=1
                continue
              fi
              # (b) A trusted-coder-authored pull request branch-matched to
              # the issue, opened or closed after the marker was updated,
              # defers both anchored kinds.
              prs_cache="${work_dir}/apply-fresh-prs-${issue}.json"
              if [ ! -f "${prs_cache}" ]; then
                open_prs_file="${work_dir}/apply-open-prs-${issue}.json"
                closed_prs_file="${work_dir}/apply-closed-prs-${issue}.json"
                open_err="$(mktemp -p "${work_dir}")"
                closed_err="$(mktemp -p "${work_dir}")"
                set +e
                gh api --paginate "repos/${repo}/pulls?state=open&per_page=100" 2>"${open_err}" \
                  | jq -s '[.[][] | {number, head: .head.ref, author: (.user.login // ""), created_at, closed_at: null}]' >"${open_prs_file}"
                open_prs_status=$?
                gh api --paginate "repos/${repo}/pulls?state=closed&per_page=100" 2>"${closed_err}" \
                  | jq -s '[.[][] | {number, head: .head.ref, author: (.user.login // ""), created_at, closed_at}]' >"${closed_prs_file}"
                closed_prs_status=$?
                set -e
                if [ "${open_prs_status}" -ne 0 ] || [ "${closed_prs_status}" -ne 0 ]; then
                  log_error "Issue #${issue}: could not re-fetch the issue pull requests; deferring its re-dispatch and escalation actions"
                  api_errors+=("Issue #${issue}: pull requests re-fetch failed; re-dispatch and escalation actions deferred")
                  printf '{"ok": false, "fresh": "prs"}
' >"${prs_cache}"
                  rm -f "${open_err}" "${closed_err}"
                else
                  rm -f "${open_err}" "${closed_err}"
                  branch_re="^(agent|issue)/${issue}-"
                  set +e
                  prs_decision="$(python3 - "${target_repo}/scripts" "${open_prs_file}" "${closed_prs_file}" "${marker_updated_at}" "${branch_re}" <<'PYEOF'
import json
import re
import sys
from datetime import datetime, timezone

scripts_dir, open_file, closed_file, marker_updated, pattern = sys.argv[1:6]
sys.path.insert(0, scripts_dir)
import coordinator_redispatch

trusted = coordinator_redispatch.DEFAULT_TRUSTED_LOGINS
branch_re = re.compile(pattern)

def parse_ts(value):
    if not isinstance(value, str):
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None

marker_ts = parse_ts(marker_updated)
hit = None
for pr in json.load(open(open_file, encoding="utf-8")):
    author = pr.get("author") or ""
    if not branch_re.match(pr.get("head") or ""):
        continue
    if author not in trusted:
        continue
    created = parse_ts(pr.get("created_at"))
    if created and (marker_ts is None or created > marker_ts):
        hit = "trusted-coder pull request opened"
        break
if hit is None:
    for pr in json.load(open(closed_file, encoding="utf-8")):
        author = pr.get("author") or ""
        if not branch_re.match(pr.get("head") or ""):
            continue
        if author not in trusted:
            continue
        closed_at = parse_ts(pr.get("closed_at"))
        if closed_at and (marker_ts is None or closed_at > marker_ts):
            hit = "trusted-coder pull request closed"
            break
print(json.dumps({"ok": True, "fresh_pr": hit}))
PYEOF
)"
                  prs_decision_status=$?
                  set -e
                  if [ "${prs_decision_status}" -ne 0 ]; then
                    log_error "Issue #${issue}: could not evaluate the refreshed pull requests; deferring its re-dispatch and escalation actions"
                    api_errors+=("Issue #${issue}: refreshed pull requests could not be evaluated; re-dispatch and escalation actions deferred")
                    printf '{"ok": false, "fresh": "prs"}
' >"${prs_cache}"
                  else
                    printf '%s
' "${prs_decision}" >"${prs_cache}"
                  fi
                fi
              fi
              prs_ok_fresh="$(jq -r '.ok // false' "${prs_cache}")"
              fresh_pr="$(jq -r '.fresh_pr // empty' "${prs_cache}")"
              if [ "${prs_ok_fresh}" != "true" ]; then
                redispatch_deferred=1
                continue
              elif [ -n "${fresh_pr}" ]; then
                log_info "Issue #${issue}: a fresh trusted-coder pull request postdates the marker; deferring the ${kind_label}"
                api_errors+=("Issue #${issue}: ${kind_label} deferred: a fresh trusted-coder pull request postdates the marker")
                redispatch_deferred=1
                continue
              fi
            fi
          fi
          if [ "${kind}" = "redispatch" ]; then
            extract_status=0
            set +e
            bucket="$(jq -r '.bucket' <<<"${action}")" || extract_status=1
            run_id="$(jq -r '.run_id' <<<"${action}")" || extract_status=1
            comment="$(jq -r '.comment // empty' <<<"${action}")" || extract_status=1
            marker_id="$(jq -r '.marker_id // empty' <<<"${action}")" || extract_status=1
            new_count="$(jq -r '.new_count' <<<"${action}")" || extract_status=1
            new_pre="$(jq -r '.new_pre' <<<"${action}")" || extract_status=1
            new_no_pr="$(jq -r '.new_no_pr' <<<"${action}")" || extract_status=1
            set -e
            if [ "${extract_status}" -ne 0 ]; then
              log_error "Could not parse a collected re-dispatch action; skipping it"
              api_errors+=("re-dispatch: a collected re-dispatch action could not be parsed; skipped")
              redispatch_deferred=1
              continue
            fi
            if [ "${live_runs_failed}" -eq 1 ]; then
              log_info "Deferring re-dispatch of #${issue}: in-flight workflow runs could not be verified this run"
              redispatch_deferred=1
              continue
            fi
            if jq -e --arg branch_re "^(agent|issue)/${issue}-" '[.[] | select(.name == "fullsend") | select((.head_branch // "") | test($branch_re))] | length > 0' "${apply_live_runs_file}" >/dev/null; then
              log_info "Deferring re-dispatch of #${issue}: a coder run is live"
              api_errors+=("Issue #${issue}: re-dispatch deferred: a coder run is live")
              redispatch_deferred=1
              continue
            fi
            # Marker first: the incremented marker is persisted before ready-to-code
            # is re-applied, so an upsert failure leaves the run unconsumed and the
            # ready-to-code state untouched for the next run to re-evaluate.
            # Unknown marker id (a migration whose comment id could not be
            # recovered) skips the re-dispatch entirely, not just the increment.
            if [ -z "${marker_id}" ]; then
              log_error "Issue #${issue}: skipping the re-dispatch: the retry marker's comment id is unknown"
              api_errors+=("Issue #${issue}: re-dispatch skipped (unknown retry marker comment id)")
              redispatch_deferred=1
              continue
            fi
            # No-PR notice comment FIRST, so the action is atomic: if the
            # notice fails the action is aborted before anything is
            # incremented or toggled and stays retryable next run.
            if [ "${bucket}" = "no_pr" ] && [ -n "${comment}" ]; then
              comment_file="$(mktemp -p "${work_dir}")"
              printf '%s' "${comment}" >"${comment_file}"
              if ! gh_issue_api POST "repos/${repo}/issues/${issue}/comments" -F "body=@${comment_file}" >/dev/null; then
                log_error "Issue #${issue}: no-PR re-dispatch comment failed; action aborted (retryable)"
                api_errors+=("Issue #${issue}: no-PR re-dispatch comment failed; action aborted (retryable)")
                redispatch_deferred=1
                continue
              fi
            fi
            body_file="$(mktemp -p "${work_dir}")"
            if python3 "${target_repo}/scripts/coordinator_redispatch.py" render-marker \
                 --preflight-retry-count "${new_pre}" --no-pr-retry-count "${new_no_pr}" \
                 --last-run-id "${run_id}" >"${body_file}"; then
              :
            else
              log_error "Issue #${issue}: could not render the incremented retry marker"
              api_errors+=("Issue #${issue}: re-dispatch skipped (retry marker render after re-dispatch failed)")
              redispatch_deferred=1
              continue
            fi
            if ! upsert_retry_marker "${issue}" "${marker_id}" "${body_file}"; then
              log_error "Issue #${issue}: could not update the retry marker after the re-dispatch; leaving ready-to-code unchanged"
              api_errors+=("Issue #${issue}: re-dispatch skipped (retry marker update after re-dispatch failed)")
              redispatch_deferred=1
              continue
            fi
            # Marker persisted: the run is consumed only if ready-to-code is
            # fully re-applied. Extract the pre-increment marker values for the
            # revert path before touching the labels.
            old_extract_status=0
            set +e
            old_pre="$(jq -r '.old_pre' <<<"${action}")" || old_extract_status=1
            old_no_pr="$(jq -r '.old_no_pr' <<<"${action}")" || old_extract_status=1
            old_last_run_id="$(jq -r '.old_last_run_id // empty' <<<"${action}")" || old_extract_status=1
            set -e
            if [ "${old_extract_status}" -ne 0 ]; then
              # The action cannot be trusted as a whole, so the marker
              # stays incremented: the run is recorded as consumed and
              # must not be half-applied. Manual recovery is required.
              log_error "Issue #${issue}: could not parse the collected re-dispatch action's retry marker state; its re-apply is skipped; manual recovery may be required"
              api_errors+=("Issue #${issue}: the re-dispatch action could not be parsed; its toggle is skipped (manual recovery may be required)")
              redispatch_deferred=1
              continue
            fi
            toggle_ok=1
            if gh_issue_api DELETE "repos/${repo}/issues/${issue}/labels/ready-to-code" >/dev/null 2>&1; then
              :
            elif issue_live_label_present_fresh "${issue}" "ready-to-code"; then
              # The DELETE failed and the label is still present (fresh
              # re-read): re-applying it would be a no-op that looks like
              # a toggle. Skip the POST; this is a failed toggle, so the
              # marker is reverted below.
              toggle_ok=0
              log_error "Issue #${issue}: could not remove ready-to-code and it is still present; skipping the re-apply"
              api_errors+=("Issue #${issue}: re-dispatch aborted: ready-to-code could not be removed (still present live)")
            else
              # The DELETE failed but the label is absent live (e.g. already
              # gone): proceed with the re-apply.
              log_error "Issue #${issue}: could not remove ready-to-code before re-applying it (it is absent live; proceeding with the re-apply)"
              api_errors+=("Issue #${issue}: re-dispatch could not remove ready-to-code")
            fi
            if [ "${toggle_ok}" -eq 1 ]; then
              if gh_issue_api POST "repos/${repo}/issues/${issue}/labels" -f "labels[]=ready-to-code" >/dev/null; then
                :
              else
                toggle_ok=0
                log_error "Issue #${issue}: could not re-apply ready-to-code for the re-dispatch"
                api_errors+=("Issue #${issue}: re-dispatch failed to re-apply ready-to-code")
              fi
            fi
            if [ "${toggle_ok}" -ne 1 ]; then
              # The marker increment already persisted; undo it (best effort)
              # so the run stays unconsumed and re-evaluates next run.
              revert_redispatch_marker "${issue}" "${marker_id}" "${old_pre}" "${old_no_pr}" "${old_last_run_id}" "${run_id}"
            fi
            # The applied op is recorded only after the toggle succeeded fully;
            # on toggle failure no applied op is recorded, and the reverted
            # marker keeps the run unconsumed and retryable.
            if [ "${toggle_ok}" -eq 1 ]; then
              if ! jq -nc --argjson n "${issue}" --arg bucket "${bucket}" --argjson rc "${new_count}" \
                '{op:"redispatch_issue", issue:$n, bucket:$bucket, retry_count:$rc}' >>"${applied_file}"; then
                log_error "Issue #${issue}: could not record the re-dispatch in the run log"
                api_errors+=("Issue #${issue}: the re-dispatch operation could not be recorded")
              fi
              log_info "Re-dispatched issue #${issue}: ready-to-code re-applied, ${bucket} retry count ${new_count}"
            fi
          elif [ "${kind}" = "escalate" ]; then
            # C-6: re-read the marker from the fresh comments: if the
            # marker now reads OK the escalation is skipped entirely; if
            # the read cannot be verified, the escalation is skipped with
            # an error; otherwise it proceeds.
            if [ "${unreadable}" = "true" ]; then
              set +e
              marker_read="$(python3 - "${target_repo}/scripts" "${fresh_comments_file}" <<'PYEOF'
import json
import sys

sys.path.insert(0, sys.argv[1])
import coordinator_redispatch

with open(sys.argv[2], encoding="utf-8") as handle:
    comments = json.load(handle)
trusted = coordinator_redispatch.DEFAULT_TRUSTED_LOGINS
prefix = coordinator_redispatch.RETRY_MARKER_PREFIX
trusted_markers = [
    c for c in comments
    if isinstance(c, dict)
    and prefix in (c.get("body") or "")
    and ((c.get("user") or {}).get("login")) in trusted
]
if not trusted_markers:
    print("absent")
    raise SystemExit(0)
bad_id = False
for comment in trusted_markers:
    try:
        int(comment.get("id"))
    except (TypeError, ValueError):
        bad_id = True
        break
marker = coordinator_redispatch.read_retry_marker(comments)
if bad_id or not marker.get("ok"):
    print("unreadable")
else:
    print("ok")
PYEOF
)"
              marker_read_status=$?
              set -e
              if [ "${marker_read_status}" -ne 0 ]; then
                log_error "Issue #${issue}: could not re-read the retry marker for the escalation; skipping it"
                api_errors+=("Issue #${issue}: the retry marker could not be re-read; the escalation is skipped this run")
                redispatch_deferred=1
                continue
              fi
              if [ "${marker_read}" = "ok" ]; then
                log_info "Issue #${issue}: the retry marker now reads OK; skipping the unreadable-marker escalation"
                redispatch_deferred=1
                continue
              fi
            fi
            esc_extract_status=0
            set +e
            remove_label="$(jq -r '.remove_label // empty' <<<"${action}")" || esc_extract_status=1
            esc_comment="$(jq -r '.comment // empty' <<<"${action}")" || esc_extract_status=1
            set -e
            if [ "${esc_extract_status}" -ne 0 ]; then
              log_error "Could not parse a collected escalation action; skipping it"
              api_errors+=("re-dispatch: a collected escalation action could not be parsed; skipped")
              redispatch_deferred=1
              continue
            fi
            # R7-4: revalidate a cap-reached escalation against fresh
            # state BEFORE posting the comment. An unreadable-marker
            # escalation proceeds regardless (it does not depend on counts).
            if [ "${unreadable}" != "true" ]; then
              # (a) Fresh labels (via the issue_live_ok cache fetched in
              # this loop): a human intervened since the evaluation.
              intervention=""
              for gate_label in needs-human needs-replan queued superseded; do
                if issue_live_has_label "${issue}" "${gate_label}"; then
                  intervention="${gate_label}"
                  break
                fi
              done
              if [ -n "${intervention}" ]; then
                log_info "Issue #${issue}: the issue now carries ${intervention}; deferring the escalation"
                api_errors+=("Issue #${issue}: the issue now carries ${intervention}; the escalation is deferred")
                redispatch_deferred=1
                continue
              fi
              # (b) Fresh comments: a human /fs-code postdates the marker.
              marker_updated_at="$(jq -r '.marker_updated_at // empty' <<<"${action}")"
              fs_code_after="$(jq -r '.fs_code_after // empty' "${fresh_cache}" 2>/dev/null || true)"
              if [ -n "${marker_updated_at}" ] && [ -n "${fs_code_after}" ] \
                && [[ "${fs_code_after}" > "${marker_updated_at}" ]]; then
                log_info "Issue #${issue}: a human /fs-code comment postdates the evaluation; deferring the escalation"
                api_errors+=("Issue #${issue}: a human /fs-code comment postdates the evaluation; the escalation is deferred")
                redispatch_deferred=1
                continue
              fi
            fi
            # C-10: if the fresh comments already carry a trusted
            # escalation notice, skip the comment POST and proceed to the
            # label steps (the notice was posted by an earlier attempt
            # whose needs-human POST failed; retry would duplicate it).
            skip_notice=0
            set +e
            resume_notice="$(python3 - "${target_repo}/scripts" "${fresh_comments_file}" <<'PYEOF'
import json
import sys

sys.path.insert(0, sys.argv[1])
import coordinator_redispatch

with open(sys.argv[2], encoding="utf-8") as handle:
    comments = json.load(handle)
trusted = coordinator_redispatch.DEFAULT_TRUSTED_LOGINS
found = False
for comment in comments:
    if not isinstance(comment, dict):
        continue
    if ((comment.get("user") or {}).get("login")) not in trusted:
        continue
    body = comment.get("body") or ""
    if "Automatic re-dispatch is halted:" in body and "cap" in body:
        found = True
        break
print("found" if found else "missing")
PYEOF
)"
            resume_status=$?
            set -e
            if [ "${resume_status}" -ne 0 ]; then
              log_error "Issue #${issue}: could not re-scan the issue comments for an escalation notice; skipping the escalation this run"
              api_errors+=("Issue #${issue}: escalation notice re-scan failed; the escalation is skipped this run")
              redispatch_deferred=1
              continue
            fi
            if [ "${resume_notice}" = "found" ]; then
              skip_notice=1
              log_info "Issue #${issue}: the escalation notice is already present; skipping the comment POST"
            fi
            # 1) The escalation comment goes FIRST: needs-human never
            #    appears without its comment. An escalation action with no
            #    comment is aborted entirely (defense in depth; the module
            #    always emits one today), as is one whose comment POST
            #    fails. Stays retryable next run.
            if [ "${skip_notice}" -eq 1 ]; then
              : # The notice is already on the issue; go straight to labels.
            elif [ -z "${esc_comment}" ]; then
              log_error "Issue #${issue}: the escalation action carries no comment; the escalation is aborted this run"
              api_errors+=("Issue #${issue}: escalation action carries no comment; the escalation is aborted this run")
              redispatch_deferred=1
              continue
            else
              comment_file="$(mktemp -p "${work_dir}")"
              printf '%s' "${esc_comment}" >"${comment_file}"
              if ! gh_issue_api POST "repos/${repo}/issues/${issue}/comments" -F "body=@${comment_file}" >/dev/null; then
                log_error "Issue #${issue}: could not post the escalation comment; the escalation is aborted this run"
                api_errors+=("Issue #${issue}: escalation comment failed; the escalation is aborted this run")
                redispatch_deferred=1
                continue
              fi
            fi
            # 2) Remove the prior coordination label; a failure is
            #    tolerated (log + api_errors) and the escalation proceeds.
            if [ -n "${remove_label}" ]; then
              if ! gh_issue_api DELETE "repos/${repo}/issues/${issue}/labels/${remove_label}" >/dev/null 2>&1; then
                log_error "Issue #${issue}: could not remove ${remove_label} for the escalation"
                api_errors+=("Issue #${issue}: escalation could not remove ${remove_label}")
              fi
            fi
            # 3) Apply needs-human.
            if gh_issue_api POST "repos/${repo}/issues/${issue}/labels" -f "labels[]=needs-human" >/dev/null; then
              label_ok=1
            else
              label_ok=0
              log_error "Issue #${issue}: could not apply needs-human for the escalation"
              api_errors+=("Issue #${issue}: escalation failed to apply needs-human")
            fi
            if [ "${label_ok}" -ne 1 ]; then
              continue
            fi
            # 4) Record the applied op only now.
            if ! jq -nc --argjson n "${issue}" '{op:"escalate_needs_human", issue:$n}' >>"${applied_file}"; then
              log_error "Issue #${issue}: could not record the escalation in the run log"
              api_errors+=("Issue #${issue}: the escalation operation could not be recorded")
            fi
            log_info "Escalated issue #${issue} to needs-human"
          fi
      done <"${redispatch_actions}"
    fi
  fi
fi

# A schema-invalid proposal yields zero proposal-driven mutations; exit
# only after admission has run to completion above.
if [ "${validation_status}" -ne 0 ]; then
  log_error "Coordinator proposal failed schema validation; applying zero proposal-driven mutations: ${validation_output}"
  exit 1
fi

# --- 5. Deterministic preconditions + mutation plan -------------------------
plan_file="${work_dir}/plan.json"
plan_err_file="${work_dir}/plan.err"
set +e
python3 "${target_repo}/scripts/coordinator_mutations.py" plan \
  --proposal "${proposal_path}" \
  --snapshot-dir "${snapshot_dir}" \
  --status-issue "${status_issue_raw}" \
  >"${plan_file}" 2>"${plan_err_file}"
plan_status=$?
set -e
if [ "${plan_status}" -ne 0 ]; then
  log_error "Coordinator proposal failed precondition checks; applying zero proposal-driven mutations: $(cat "${plan_err_file}")"
  exit 1
fi

evaluated_main_sha="$(jq -r '.evaluated_main_sha' "${plan_file}")"
state_digest="$(jq -r '.state_digest' "${plan_file}")"

# --- 6. Apply issue_mutations ------------------------------------------------
main_err_file="$(mktemp -p "${work_dir}")"
set +e
current_main_sha="$(gh api "repos/${repo}/commits/main" --jq '.sha' 2>"${main_err_file}")"
main_status=$?
set -e
if [ "${main_status}" -ne 0 ]; then
  log_error "Could not verify current main HEAD before applying mutations; deferring apply: $(cat "${main_err_file}")"
  exit 0
fi
if [ "${current_main_sha}" != "${evaluated_main_sha}" ]; then
  log_info "Deferring coordinator apply: main advanced (evaluated ${evaluated_main_sha}, now ${current_main_sha})"
  exit 0
fi

while IFS= read -r item; do
  apply_issue_mutation_item "${item}"
done < <(jq -c '.issue_mutations[]' "${plan_file}")

# --- Log deferred items (unsettled at snapshot time; no live recheck needed) -
while IFS= read -r deferred; do
  issue="$(echo "${deferred}" | jq -r '.issue')"
  reason="$(echo "${deferred}" | jq -r '.reason')"
  log_info "Deferring action on #${issue}: ${reason}"
done < <(jq -c '.deferred[]' "${plan_file}")

# --- 7. Closure candidates: live verification and closure -------------------
while IFS= read -r candidate; do
  apply_closure_candidate "${candidate}" "${evaluated_main_sha}"
done < <(jq -c '.closure_candidates[]' "${plan_file}")

# --- 8. Status-issue summary comment, carrying the state-digest marker -----
applied_json="${work_dir}/applied.json"
jq -s '.' "${applied_file}" >"${applied_json}"

api_errors_file="${work_dir}/api_errors.txt"
: >"${api_errors_file}"
for err in "${api_errors[@]+"${api_errors[@]}"}"; do
  [ -n "${err}" ] || continue
  printf '%s\n' "${err}" >>"${api_errors_file}"
done

digest_arg="${state_digest}"
if [ "${redispatch_deferred}" -eq 1 ]; then
  log_info "the re-dispatch section deferred at least one action; the state-digest marker is withheld this run so the next pass re-evaluates the still-eligible issues"
  digest_arg=""
fi

status_comment_file="$(mktemp -p "${work_dir}")"
python3 "${target_repo}/scripts/coordinator_mutations.py" status-comment \
  --proposal "${proposal_path}" \
  --plan "${plan_file}" \
  --applied "${applied_json}" \
  --state-digest "${digest_arg}" \
  --api-errors-file "${api_errors_file}" >"${status_comment_file}"
gh_issue_api POST "repos/${repo}/issues/${status_issue_raw}/comments" -F "body=@${status_comment_file}" >/dev/null
log_info "Posted coordinator run summary to status issue #${status_issue_raw}"
