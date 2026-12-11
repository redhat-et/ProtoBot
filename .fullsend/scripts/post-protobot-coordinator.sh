#!/usr/bin/env bash
# Trusted post-processing for the standalone repository-owned coordinator
# harness (issue #369; docs/architecture.md "Repository-owned coordinator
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
#      applies zero *proposal-driven* mutations (docs/architecture.md,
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
#   4. Runs the deterministic wrapper (scripts/coordinator_mutations.py)
#      over the validated proposal and the staged snapshot
#      (.fullsend-coordinator-snapshot/) to check preconditions -- status
#      issue exclusion, requirement scope overlap, and the queued-only
#      rewrite rule -- and build an ordered mutation plan. A precondition
#      failure also applies zero proposal-driven mutations.
#   5. Applies each plan's issue mutations (create, label, comment, or
#      admission's own `admit_issue` dispatch) through a GitHub API helper
#      that is hard-restricted to issue endpoints, refusing anything else,
#      including any pull request write (docs/architecture.md, "Trusted
#      state and credential boundary").
#   6. For each closure candidate (`supersede`, once its replacement issues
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
#      mismatch (docs/architecture.md, "Completion and closure": "Recheck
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
#   7. Posts one status-issue summary comment carrying the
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
# (docs/architecture.md, "Trusted state and credential boundary"). This is a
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

# --- Coordinator status issue: live re-verification, independent of the ----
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
# Every mutating call must resolve to an issue, its labels, or its
# comments -- never a pull request -- regardless of what any plan contains.
gh_issue_api() {
  local method="$1" path="$2"
  shift 2
  if ! [[ "${path}" =~ ^repos/[^/]+/[^/]+/issues(/[0-9]+)?(/(labels|comments)(/[^/]+)?)?$ ]]; then
    log_error "Refusing restricted GitHub API call outside the issues allowlist: ${method} ${path}"
    exit 1
  fi
  local err_file
  err_file="$(mktemp -p "${work_dir:-${TMPDIR:-/tmp}}" gh_api_err.XXXXXX)"
  set +e
  gh api --method "${method}" "${path}" "$@" 2>"${err_file}"
  local status=$?
  set -e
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
# (docs/architecture.md, "Managed implementation issue": "Coordination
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

# Applies one `issue_mutations[]` entry, shared by the admission plan
# (step 3) and the proposal-driven plan (step 4) so both use the same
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
# and the proposal-driven plan's `supersede` candidates (step 4). Appends to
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
    # (docs/architecture.md, "Managed implementation issue"). Deliberately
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

# A schema-invalid proposal yields zero proposal-driven mutations; exit
# only after admission has run to completion above.
if [ "${validation_status}" -ne 0 ]; then
  log_error "Coordinator proposal failed schema validation; applying zero proposal-driven mutations: ${validation_output}"
  exit 1
fi

# --- 4. Deterministic preconditions + mutation plan -------------------------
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

# --- 5. Apply issue_mutations ------------------------------------------------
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

# --- 6. Closure candidates: live verification and closure -------------------
while IFS= read -r candidate; do
  apply_closure_candidate "${candidate}" "${evaluated_main_sha}"
done < <(jq -c '.closure_candidates[]' "${plan_file}")

# --- 7. Status-issue summary comment, carrying the state-digest marker -----
applied_json="${work_dir}/applied.json"
jq -s '.' "${applied_file}" >"${applied_json}"

api_errors_file="${work_dir}/api_errors.txt"
: >"${api_errors_file}"
for err in "${api_errors[@]+"${api_errors[@]}"}"; do
  [ -n "${err}" ] || continue
  printf '%s\n' "${err}" >>"${api_errors_file}"
done

status_comment_file="$(mktemp -p "${work_dir}")"
python3 "${target_repo}/scripts/coordinator_mutations.py" status-comment \
  --proposal "${proposal_path}" \
  --plan "${plan_file}" \
  --applied "${applied_json}" \
  --state-digest "${state_digest}" \
  --api-errors-file "${api_errors_file}" >"${status_comment_file}"
gh_issue_api POST "repos/${repo}/issues/${status_issue_raw}/comments" -F "body=@${status_comment_file}" >/dev/null
log_info "Posted coordinator run summary to status issue #${status_issue_raw}"
