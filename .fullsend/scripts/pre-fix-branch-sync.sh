#!/usr/bin/env bash
# Pre-script for the fix harness (issue #549): bring the pull request branch
# up to date with its base branch before the fix agent starts.
#
# Runs on the trusted runner, before the sandbox exists, and may hold
# PUSH_TOKEN. A local `pre_script` replaces the base harness value instead of
# chaining, so this script runs the upstream pre-fix.sh itself, fetched from the
# pinned tag and verified against UPSTREAM_SHA256. It first rebases the
# workspace onto origin/<base>, so the upstream script resolves pre-commit tools
# from the rebased tree, then runs the upstream script, and only then publishes
# the result with a lease. If the upstream script moved origin/<base>, it
# rebases once more before publishing. A conflicting rebase that touches
# only paths outside the governed set is handed to the sandbox fix agent and
# restores the original HEAD. The agent reconciles the rebase with
# FIX_CONFLICT_UPDATE_STRATEGY: rebase. A conflicting rebase that touches a
# governed path, or an upstream failure, aborts the run before any push. The
# one exception (issue #1154): a stop whose unmerged files are all governed
# paths that the pull request branch leaves untouched, net of its fork point,
# keeps the base version and continues. A finished rebase, including a clean
# second rebase, must keep every commit and change no governed path against
# the base; a later stop outside governed paths aborts instead of handing off.
# No code path creates a merge commit.
#
# UPSTREAM_TAG must equal the tag in the `base:` URL of harness/fix.yaml.
# When the tag changes, update UPSTREAM_SHA256 with:
#   curl -sfL "$UPSTREAM_URL" | sha256sum
# scripts/test_pre_fix_branch_sync.py enforces the tag match.
set -euo pipefail

UPSTREAM_TAG="v0.58.0"
UPSTREAM_URL="https://raw.githubusercontent.com/fullsend-ai/agents/${UPSTREAM_TAG}/scripts/pre-fix.sh"
UPSTREAM_SHA256="f7112d5b3ed82279ec96007ee77e274d61dab93b465128223ebda9065753d1b3" # pragma: allowlist secret

# Messages can carry git output or file names. Fold every C0 control byte
# except tab, DEL, and the UTF-8 encoding of every C1 control character into a
# space, so that no part of one can start a second workflow command or spoof
# the log display. A lone byte in 0x80-0x9f stays, because it is a legitimate
# continuation byte of a UTF-8 character.
fold_control() {
  local LC_ALL=C text="$1"
  text="${text//[$'\001'-$'\010'$'\012'-$'\037'$'\177']/ }"
  text="${text//$'\302'[$'\200'-$'\237']/ }"
  printf '%s' "${text}"
}

log_error() {
  local message
  message="$(fold_control "$*")"
  if [ "${GITHUB_ACTIONS:-}" = "true" ]; then
    echo "::error::${message}" >&2
  else
    echo "error: ${message}" >&2
  fi
}

log_notice() {
  local message
  message="$(fold_control "$*")"
  if [ "${GITHUB_ACTIONS:-}" = "true" ]; then
    echo "::notice::${message}"
  else
    echo "notice: ${message}"
  fi
}

# Fail before any work: signed-commit mode cannot use the sync at all.
if [ "${GITHUB_SIGNED_COMMITS:-false}" = "true" ]; then
  log_error "Branch sync does not support GITHUB_SIGNED_COMMITS=true: a plain push would publish unsigned commits"
  exit 1
fi

work_dir="$(mktemp -d)"
cleanup() {
  local status=$?
  rm -rf "${work_dir}" || :
  exit "${status}"
}
trap cleanup EXIT

# --- 1. Fetch and verify the pinned upstream pre-script -------------------
upstream="${work_dir}/pre-fix.sh"
if ! curl --fail --silent --show-error --location --proto '=https' \
  --proto-redir '=https' --max-redirs 3 --output "${upstream}" "${UPSTREAM_URL}"; then
  log_error "Could not download ${UPSTREAM_URL}"
  exit 1
fi
actual_sha256="$(sha256sum "${upstream}")"
actual_sha256="${actual_sha256%% *}"
if [ "${actual_sha256}" != "${UPSTREAM_SHA256}" ]; then
  log_error "Upstream pre-fix.sh hash mismatch: expected ${UPSTREAM_SHA256}, got ${actual_sha256}"
  exit 1
fi

# --- 2. Locate the checkout and the base branch ---------------------------
workspace_dir="${CI_PROJECT_DIR:-${GITHUB_WORKSPACE:-}}"
target_repo="${REPO_DIR:-${workspace_dir:-.}/target-repo}"
if ! git -C "${target_repo}" rev-parse --git-dir >/dev/null 2>&1; then
  log_error "Target repo not found at ${target_repo}; cannot sync the branch"
  exit 1
fi

git_repo() {
  git -C "${target_repo}" "$@"
}

# --- Handoff helpers: governed paths and the handoff cap ------------------
# A rebase conflict that touches only paths outside the governed set is
# handed to the sandbox fix agent instead of stopping the run. The governed
# set is the REVIEW_PROTECTED_PATHS list from the review harness config.
handoff=false
handoff_attempt=0
handoff_cap_value=3
governed_paths_list=""

# Print the governed path entries, one per line. Read the first line that
# holds REVIEW_PROTECTED_PATHS:. The key line must hold exactly one
# double-quoted scalar, with an optional YAML anchor and an optional
# trailing comment. Return non-zero when the file or the key cannot be
# read.
load_governed_paths() {
  local file raw key_line line value entry trimmed script_dir
  if [ -n "${REVIEW_PROTECTED_PATHS_FILE:-}" ]; then
    file="${REVIEW_PROTECTED_PATHS_FILE}"
  else
    # Resolve the script directory so a relative BASH_SOURCE works.
    if ! script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"; then
      log_error "Cannot resolve the script directory; the conflict is treated as governed. Nothing was pushed."
      return 1
    fi
    file="${script_dir}/../harness/review.yaml"
  fi
  if [ ! -r "${file}" ]; then
    log_error "Cannot read the governed paths file ${file}; the conflict is treated as governed. Nothing was pushed."
    return 1
  fi
  line=""
  while IFS= read -r raw || [ -n "${raw}" ]; do
    # Only a line whose first non-space text is the key counts. A comment
    # line such as "# REVIEW_PROTECTED_PATHS: ..." does not match.
    key_line="${raw#"${raw%%[![:space:]]*}"}"
    case "${key_line}" in
      REVIEW_PROTECTED_PATHS:*)
        line="${key_line}"
        break
        ;;
    esac
  done < "${file}"
  # Accept exactly one double-quoted scalar, with an optional YAML anchor
  # and an optional trailing comment. A flow sequence such as ["a", "b"]
  # would otherwise parse as only the first element. The pattern lives in
  # a variable because a raw quote inside [[ =~ ]] breaks tokenization.
  local key_re='^REVIEW_PROTECTED_PATHS:[[:space:]]*(&[A-Za-z0-9_-]+[[:space:]]+)?"([^"]*)"[[:space:]]*(#.*)?$'
  if [[ "${line}" =~ ${key_re} ]]; then
    value="${BASH_REMATCH[2]}"
  case "${value}" in
    *\\*)
      log_error "REVIEW_PROTECTED_PATHS in ${file} contains a backslash; escape sequences are not supported and only literal paths are read. Nothing was pushed."
      return 1
      ;;
  esac
  else
    log_error "REVIEW_PROTECTED_PATHS in ${file} must be one double-quoted scalar with an optional anchor; the conflict is treated as governed. Nothing was pushed."
    return 1
  fi
  governed_paths_list=""
  local IFS=','
  local -a entries=()
  read -ra entries <<< "${value}"
  for entry in "${entries[@]}"; do
    trimmed="${entry#"${entry%%[![:space:]]*}"}"
    trimmed="${trimmed%"${trimmed##*[![:space:]]}"}"
    [ -z "${trimmed}" ] && continue
    governed_paths_list="${governed_paths_list}${trimmed}
"
  done
  if [ -z "${governed_paths_list}" ]; then
    log_error "REVIEW_PROTECTED_PATHS in ${file} holds no entries; the conflict is treated as governed. Nothing was pushed."
    return 1
  fi
  return 0
}

# Return 0 when the path is governed. An entry that ends with / is a
# directory prefix. Any other entry is an exact path match.
is_governed() {
  local path="$1" entry
  while IFS= read -r entry; do
    [ -z "${entry}" ] && continue
    case "${entry}" in
      */)
        if [ "${path}" = "${entry%/}" ] || [[ "${path}" == "${entry}"* ]]; then
          return 0
        fi
        ;;
      *)
        if [ "${path}" = "${entry}" ]; then
          return 0
        fi
        ;;
    esac
  done <<< "${governed_paths_list}"
  return 1
}

# Print the handoff cap. The default is 3. FIX_HANDOFF_CAP sets an integer
# override. An invalid value fails closed: log the error and exit 1.
handoff_cap() {
  local cap="${FIX_HANDOFF_CAP:-3}"
  if ! [[ "${cap}" =~ ^[1-9][0-9]*$ ]] || ! [ "${cap}" -le 1000 ]; then
    log_error "FIX_HANDOFF_CAP must be a plain positive integer at most 1000"
    exit 1
  fi
  printf '%s' "$((10#${cap}))"
}

# Run gh with the token scoped to the command. PUSH_TOKEN is preferred
# because it carries contents: write, issues: write, and pull-requests:
# write per the upstream post-fix contract, so it can add labels and post
# comments. GH_TOKEN is the fallback for local runs. The token never
# reaches a file or a process argument list.
gh_authed() {
  GH_TOKEN="${PUSH_TOKEN:-${GH_TOKEN:-}}" gh "$@"
}

# Count the pull request comments that carry the handoff marker. With
# --paginate, gh applies --jq to each page, so emit one line per match and
# count the lines here.
count_handoff_comments() {
  local output line count=0
  if ! output="$(gh_authed api --paginate "repos/${REPO_FULL_NAME}/issues/${PR_NUMBER}/comments?per_page=100" --jq '.[] | select(.body | startswith("<!-- protobot:fix-handoff -->")) | .id')"; then
    return 1
  fi
  if [ -n "${output}" ]; then
    while IFS= read -r line; do
      [ -z "${line}" ] && continue
      count=$((count + 1))
    done <<< "${output}"
  fi
  printf '%s' "${count}"
}

# Read the forge open state and merge-queue status for the pull request.
# Used by the merge-queue preflight and the Step 6 push-time confirmation
# handler below.
forge_pr_merge_queue_state() {
  local owner="${REPO_FULL_NAME%%/*}"
  local repo="${REPO_FULL_NAME#*/}"
  # shellcheck disable=SC2016
  gh_authed api graphql -F owner="${owner}" -F repo="${repo}" -F pr="${PR_NUMBER}" -f query='
    query($owner: String!, $repo: String!, $pr: Int!) {
      repository(owner: $owner, name: $repo) {
        pullRequest(number: $pr) {
          state
          isInMergeQueue
        }
      }
    }
  ' --jq 'if .data.repository.pullRequest then "\(.data.repository.pullRequest.state) \(.data.repository.pullRequest.isInMergeQueue)" else empty end'
}

# Read the forge mergeable state and the base ref name for the pull
# request. Return non-zero on failure so callers fail closed.
forge_pr_state() {
  gh_authed pr view "${PR_NUMBER}" --repo "${REPO_FULL_NAME}" --json mergeable,baseRefName --jq '"\(.mergeable) \(.baseRefName)"'
}

# Check the handoff prerequisites and the cap before the upstream script
# runs. Set handoff_attempt and handoff_cap_value on success.
prepare_handoff() {
  local missing="" cap count forge_view mergeable base_ref_name
  [ -z "${PR_NUMBER:-}" ] && missing="${missing} PR_NUMBER"
  [ -z "${REPO_FULL_NAME:-}" ] && missing="${missing} REPO_FULL_NAME"
  if [ -z "${PUSH_TOKEN:-}" ] && [ -z "${GH_TOKEN:-}" ]; then
    missing="${missing} PUSH_TOKEN or GH_TOKEN"
  fi
  if [ -n "${missing}" ]; then
    log_error "Cannot hand off the conflict to the fix agent: missing${missing}. Nothing was pushed."
    return 1
  fi
  if ! forge_view="$(forge_pr_state)"; then
    log_error "Cannot read the forge pr state for PR ${PR_NUMBER}; the conflict is treated as governed. Nothing was pushed."
    return 1
  fi
  mergeable="${forge_view%% *}"
  base_ref_name="${forge_view#* }"
  if [ "${mergeable}" != "CONFLICTING" ]; then
    log_error "The forge reports ${mergeable} for PR ${PR_NUMBER}, not CONFLICTING; the conflict is not reconciled here. Rebase by hand with the rebase-pr procedure. Nothing was pushed."
    return 1
  fi
  if [ "${base_ref_name}" != "${base_branch}" ]; then
    log_error "The forge reports base branch ${base_ref_name} for PR ${PR_NUMBER}, but this run targets ${base_branch}; the pull request was retargeted. Rebase by hand with the rebase-pr procedure. Nothing was pushed."
    return 1
  fi
  if ! cap="$(handoff_cap)"; then
    return 1
  fi
  if ! count="$(count_handoff_comments)"; then
    log_error "Cannot count the handoff comments on PR ${PR_NUMBER}; nothing was pushed."
    return 1
  fi
  if [ "${count}" -ge "${cap}" ]; then
    log_error "The fix handoff cap of ${cap} is reached for PR ${PR_NUMBER}. Rebase by hand with the rebase-pr procedure. Nothing was pushed."
    return 1
  fi
  handoff_attempt=$((count + 1))
  handoff_cap_value="${cap}"
  return 0
}

# Record the handoff. Add the needs-human label first. Then post one comment
# that carries the handoff marker.
record_handoff() {
  local base_sha
  if ! base_sha="$(git_repo rev-parse --verify "${base_ref}")"; then
    log_error "Cannot read ${base_ref}; nothing was pushed."
    return 1
  fi
  # Keep a preexisting needs-human label. It is not ours to remove.
  local current_labels label_preexisting=false
  if ! current_labels="$(gh_authed pr view "${PR_NUMBER}" --repo "${REPO_FULL_NAME}" --json labels --jq '[.labels[].name] | join(",")')"; then
    log_error "Cannot read the labels of PR ${PR_NUMBER}; nothing was pushed."
    return 1
  fi
  case ",${current_labels}," in
    *,needs-human,*) label_preexisting=true ;;
  esac
  if [ "${label_preexisting}" = "true" ]; then
    :
  elif ! gh_authed pr edit "${PR_NUMBER}" --repo "${REPO_FULL_NAME}" --add-label needs-human; then
    log_error "Could not add the needs-human label to PR ${PR_NUMBER}; nothing was pushed."
    return 1
  fi
  # A file name can carry Markdown characters. Keep the names out of the
  # bot-authored comment. They stay in the log message.
  local body
  body="<!-- protobot:fix-handoff --> Fix handoff: attempt ${handoff_attempt} of ${handoff_cap_value}. The rebase onto ${base_sha} does not apply cleanly. The conflict is outside governed paths. The sandbox fix agent reconciles the rebase. A human must review the result or rebase by hand with the rebase-pr procedure."
  if ! gh_authed api -X POST "repos/${REPO_FULL_NAME}/issues/${PR_NUMBER}/comments" -f body="${body}"; then
    if [ "${label_preexisting}" = "true" ]; then
      log_error "Could not post the handoff comment on PR ${PR_NUMBER}; the needs-human label was already present and stays. Nothing was pushed."
      return 1
    fi
    log_error "Could not post the handoff comment on PR ${PR_NUMBER}; removing the needs-human label. Nothing was pushed."
    if ! gh_authed pr edit "${PR_NUMBER}" --repo "${REPO_FULL_NAME}" --remove-label needs-human; then
      log_error "Could not remove the needs-human label from PR ${PR_NUMBER}; a human must remove it by hand."
    fi
    return 1
  fi
}

# TARGET_BRANCH is the pull request base that the workflow dispatched and that
# the post-script uses, so both rebase onto the same branch.
base_branch="${TARGET_BRANCH:-main}"
if ! git check-ref-format --branch "${base_branch}" >/dev/null 2>&1; then
  log_error "Invalid base branch name: ${base_branch}"
  exit 1
fi

pr_branch="$(git_repo symbolic-ref --quiet --short HEAD || true)"
if [ -z "${pr_branch}" ]; then
  log_error "The workspace is on a detached HEAD; cannot sync a pull request branch"
  exit 1
fi
if [ "${pr_branch}" = "${base_branch}" ]; then
  log_error "The workspace is on the base branch ${base_branch}; refusing to rewrite it"
  exit 1
fi
# A same-repository pull request can have a default branch as its head, such as
# main into develop. The upstream post-script never pushes those branches, so
# the lease push below must not either.
default_branch="$(git_repo symbolic-ref --quiet --short refs/remotes/origin/HEAD 2>/dev/null || true)"
default_branch="${default_branch#origin/}"
if [ "${pr_branch}" = "main" ] || [ "${pr_branch}" = "master" ] \
  || { [ -n "${default_branch}" ] && [ "${pr_branch}" = "${default_branch}" ]; }; then
  log_error "The workspace is on ${pr_branch}, a default branch; refusing to rewrite it"
  exit 1
fi
if [ -n "$(git_repo status --porcelain --untracked-files=no)" ]; then
  log_error "The workspace has uncommitted changes; refusing to rebase"
  exit 1
fi

# A pull request that GitHub Merge Queue has already queued rejects a
# protected-branch push with GH006, so rebasing and publishing it here would
# only race the queue for no benefit. Check the forge state up front and skip
# cleanly; a missing PR_NUMBER/REPO_FULL_NAME or a failed read does not block
# the sync here -- the Step 6 push-time GH006 handler remains the fallback.
if [ -z "${PR_NUMBER:-}" ] || [ -z "${REPO_FULL_NAME:-}" ]; then
  log_notice "Merge-queue preflight check bypassed: PR_NUMBER or REPO_FULL_NAME is not set"
else
  if queue_state="$(forge_pr_merge_queue_state 2>"${work_dir}/queue_state_err")"; then
    read -r -a queue_tokens <<< "${queue_state}"
    if [ "${#queue_tokens[@]}" -ne 2 ]; then
      log_error "Unexpected forge merge-queue state format for PR ${PR_NUMBER}: '${queue_state}'"
    else
      queue_pr_state="${queue_tokens[0]}"
      queue_in_merge_queue="${queue_tokens[1]}"
      if [ "${queue_pr_state}" != "OPEN" ] || [ "${queue_in_merge_queue}" = "true" ]; then
        echo "PR ${PR_NUMBER} is ${queue_pr_state} (isInMergeQueue: ${queue_in_merge_queue}); skipping pre-fix branch synchronization because it is locked in GitHub Merge Queue or no longer open."
        if [ -n "${FULLSEND_PRESCRIPT_OUTPUT:-}" ]; then
          printf 'skipped=true\nreason=PR %s is %s (isInMergeQueue: %s)\n' \
            "${PR_NUMBER}" "${queue_pr_state}" "${queue_in_merge_queue}" >> "${FULLSEND_PRESCRIPT_OUTPUT}"
        fi
        exit 0
      fi
    fi
  else
    queue_err="$(< "${work_dir}/queue_state_err")"
    log_notice "Merge-queue preflight check could not be read from forge (proceeding with sync): ${queue_err:-unknown error}"
  fi
fi

# --- 3. Fetch with the token scoped to the command ------------------------
# The credential goes through GIT_CONFIG_* environment variables, so it never
# reaches .git/config, which the sandbox mounts, or a process argument list.
# The first entry clears any extraheader the checkout step persisted.
git_authed() {
  local origin_url prefix header
  origin_url="$(git_repo remote get-url origin)"
  if [ -z "${PUSH_TOKEN:-}" ] || [[ "${origin_url}" != https://* ]]; then
    git_repo "$@"
    return
  fi
  prefix="${origin_url#https://}"
  prefix="https://${prefix%%/*}/"
  header="AUTHORIZATION: basic $(printf 'x-access-token:%s' "${PUSH_TOKEN}" | base64 | tr -d '\n')"
  if [ "${GITHUB_ACTIONS:-}" = "true" ]; then
    echo "::add-mask::${PUSH_TOKEN}"
    echo "::add-mask::${header#AUTHORIZATION: basic }"
  fi
  GIT_CONFIG_COUNT=2 \
    GIT_CONFIG_KEY_0="http.${prefix}.extraheader" GIT_CONFIG_VALUE_0="" \
    GIT_CONFIG_KEY_1="http.${prefix}.extraheader" GIT_CONFIG_VALUE_1="${header}" \
    git -C "${target_repo}" "$@"
}

echo "Syncing ${pr_branch} onto origin/${base_branch}"
git_authed fetch --quiet origin \
  "+refs/heads/${base_branch}:refs/remotes/origin/${base_branch}" \
  "+refs/heads/${pr_branch}:refs/remotes/origin/${pr_branch}"
base_ref="refs/remotes/origin/${base_branch}"
lease_sha="$(git_repo rev-parse --verify "refs/remotes/origin/${pr_branch}")"

# The rewrite must keep the remote pull request branch's history. If the
# checkout is behind the freshly fetched tip, a rebase of HEAD would publish a
# history that omits those commits, and the lease (taken from the fetch) would
# not catch it. Commits that the rebase would leave empty are kept with
# --empty=keep, so the published branch still carries each of them.
if ! git_repo merge-base --is-ancestor "refs/remotes/origin/${pr_branch}" HEAD; then
  log_error "origin/${pr_branch} has commits that the checkout lacks; refusing to rewrite the branch. Nothing was pushed."
  exit 1
fi

# --- 4. Rebase; a governed conflict stops the run before any push ----------
original_head="$(git_repo rev-parse HEAD)"
rebased=false

# Put the checkout back after a failure that follows a rewrite, and say so
# when that fails, because the checkout would still hold the rebased history.
restore_original_head() {
  [ "${rebased}" = "true" ] || return 0
  if git_repo reset --hard --quiet "${original_head}"; then
    echo "Restored ${pr_branch} to ${original_head}" >&2
  else
    log_error "Could not restore ${pr_branch} to ${original_head}; the checkout still holds the rebased history. Nothing was pushed."
    return 1
  fi
}

# A governed path that the pull request branch leaves untouched, net of its
# fork point, is not a pull request change: sequential replay can still stop on
# an intermediate edit that a later commit reverted. The helpers below resolve
# a stop whose unmerged files are all such paths; such a stop is a phantom
# stop. Any failure to read the net
# diff counts as touched, so the check fails closed. Only the unmerged files
# get this relaxation; the stopped-commit and later-commit checks still treat
# any governed path as governed. phantom_resolved holds the reconciled paths of
# the whole run, across both rebases. A rebase that finishes after any
# reconciliation must change no governed path against the base, and one that
# stops again outside governed paths is not handed off, because the abort
# discards the reconciled stops.
net_fork_point=""
net_original_tip=""
governed_loaded=false
governed_failed=false
rebase_args=()
unmerged_files=()
phantom_resolved=()
phantom_max_stops=0
stop_diff_failed=false
stop_remaining_failed=false
stop_stopped_failed=false
remaining_list="${work_dir}/remaining-paths"
stopped_list="${work_dir}/stopped-paths"
no_hooks_dir="${work_dir}/no-hooks"

# Load the governed paths once; a failure is logged once and stays failed.
ensure_governed_paths() {
  [ "${governed_failed}" = "false" ] || return 1
  [ "${governed_loaded}" = "true" ] && return 0
  if load_governed_paths; then
    governed_loaded=true
    return 0
  fi
  governed_failed=true
  return 1
}

# Fill rebase_args with the committer identity for rebase commits and a
# core.hooksPath that points at an empty directory. git rebase runs
# prepare-commit-msg and post-commit for every replayed commit and
# post-checkout once, and the path checkout that keeps the base version runs
# post-checkout too, so without that directory a hook of the checkout could
# stop or change the sync. The setting covers every rebase of the run, not
# only the reconciled commits (see the README).
init_rebase_args() {
  local name email
  name="${GIT_COMMITTER_NAME:-$(git_repo config user.name || true)}"
  email="${GIT_COMMITTER_EMAIL:-$(git_repo config user.email || true)}"
  mkdir -p "${no_hooks_dir}"
  rebase_args=(-c "user.name=${name:-fullsend-fix}"
    -c "user.email=${email:-fullsend-fix@users.noreply.github.com}"
    -c "core.hooksPath=${no_hooks_dir}")
}

# Return 0 while a rebase is stopped or running in the checkout. --git-path is
# relative to the checkout, so ask for an absolute path.
rebase_in_progress() {
  [ -d "$(git_repo rev-parse --path-format=absolute --git-path rebase-merge)" ] \
    || [ -d "$(git_repo rev-parse --path-format=absolute --git-path rebase-apply)" ]
}

# Return 0 when the branch's net diff changes the path, or cannot be read. A
# path that is missing from the fork point or the branch tip, such as the
# destination of a rename that the base made, cannot be shown untouched: the
# branch may have deleted its source, and the unmerged path names only the
# destination. Such a path counts as touched.
pr_net_touches() {
  local status=0
  git_repo cat-file -e "${net_fork_point}:$1" 2>/dev/null || return 0
  git_repo cat-file -e "${net_original_tip}:$1" 2>/dev/null || return 0
  git_repo diff --quiet "${net_fork_point}" "${net_original_tip}" -- ":(literal)$1" || status=$?
  [ "${status}" -ne 0 ]
}

# Return 0 when the path is governed and the pull request branch changes it.
governed_net_hit() {
  is_governed "$1" && pr_net_touches "$1"
}

# Read the unmerged paths of the stopped rebase, NUL-delimited, into
# unmerged_files. Return non-zero when git fails.
read_unmerged_paths() {
  local list="${work_dir}/unmerged-paths" file
  unmerged_files=()
  git_repo diff -z --no-renames --name-only --diff-filter=U > "${list}" || return 1
  while IFS= read -r -d '' file; do
    unmerged_files+=("${file}")
  done < "${list}"
}

# Return 0 when the stop has unmerged files and every one is a governed path
# that the pull request branch leaves untouched.
stop_is_phantom() {
  local file
  read_unmerged_paths || return 1
  [ "${#unmerged_files[@]}" -gt 0 ] || return 1
  for file in "${unmerged_files[@]}"; do
    governed_net_hit "${file}" && return 1
    is_governed "${file}" || return 1
  done
}

# Record a resolved path once.
note_phantom_resolved() {
  local seen
  # The guard keeps an empty array from tripping set -u on Bash < 4.4.
  if [ "${#phantom_resolved[@]}" -gt 0 ]; then
    for seen in "${phantom_resolved[@]}"; do
      [ "${seen}" = "$1" ] && return 0
    done
  fi
  phantom_resolved+=("$1")
}

# Return 0 when origin/<base> holds the file, 1 when it does not, and 2 when
# git cannot tell, so a transient failure never removes a path that the base
# holds. The listing is exact: a directory of that name does not match.
base_holds_path() {
  local file="$1" listing="${work_dir}/base-entry" entry="" output
  output="$(git_repo ls-tree -r --name-only -z "${base_ref}" -- "${file}" 2>&1 > "${listing}")" || {
    log_error "Cannot read ${file} in origin/${base_branch}: ${output:-git printed no reason}"
    return 2
  }
  IFS= read -r -d '' entry < "${listing}" || :
  [ "${entry}" = "${file}" ] || return 1
}

# Keep the base version of one unmerged path, or remove it when the base
# deleted it. Report a failure through log_error, which folds line breaks.
keep_base_version() {
  local file="$1" output holds=0
  base_holds_path "${file}" || holds=$?
  [ "${holds}" -ne 2 ] || return 1
  if [ "${holds}" -eq 0 ]; then
    output="$(git_repo "${rebase_args[@]}" checkout "${base_ref}" -- ":(literal)${file}" 2>&1)" || {
      log_error "Cannot keep the base version of ${file}: ${output}"
      return 1
    }
    output="$(git_repo "${rebase_args[@]}" add -- ":(literal)${file}" 2>&1)" || {
      log_error "Cannot stage ${file}: ${output}"
      return 1
    }
  else
    output="$(git_repo "${rebase_args[@]}" rm -q -- ":(literal)${file}" 2>&1)" || {
      log_error "Cannot remove ${file}: ${output}"
      return 1
    }
  fi
  note_phantom_resolved "${file}"
}

# Resolve the current phantom stop and continue the rebase. The stopped
# commit is committed with --allow-empty first, because rebase --continue
# drops a commit that resolution left empty, and the published branch must
# keep every commit of the pull request branch. -C REBASE_HEAD keeps the
# original author, date and message, without the "# Conflicts:" trailer git
# adds to the default message; --cleanup=verbatim keeps the message bytes as
# git replays them, and --allow-empty-message replays an empty message as
# rebase does. rebase_args runs no hook of the checkout.
resolve_phantom_stop() {
  local file output
  for file in "${unmerged_files[@]}"; do
    keep_base_version "${file}" || return 1
  done
  output="$(git_repo "${rebase_args[@]}" \
    commit --allow-empty --allow-empty-message --cleanup=verbatim \
    -C REBASE_HEAD 2>&1)" || {
    log_error "Cannot commit the reconciled stop: ${output:-git printed no reason}"
    return 1
  }
  # A new stop with unmerged files is expected and is classified by the
  # caller's loop. Every other failed continue is logged here, so the run has a
  # reason: a rebase that ended is proven or refused by the commit-count
  # verification, and one that is still stopped with no unmerged file ends the
  # loop in the caller's classification.
  output="$(GIT_EDITOR=: git_repo "${rebase_args[@]}" rebase --continue 2>&1)" || {
    if ! rebase_in_progress \
      || { read_unmerged_paths && [ "${#unmerged_files[@]}" -eq 0 ]; }; then
      log_error "Cannot continue the rebase of ${pr_branch}: ${output:-git printed no reason}"
    fi
    return 0
  }
}

# Print the governed paths of a NUL-delimited path list, joined with ", ".
governed_in_list() {
  local path hits=""
  while IFS= read -r -d '' path; do
    if [ -n "${path}" ] && is_governed "${path}"; then
      hits="${hits}${hits:+, }${path}"
    fi
  done < "$1"
  printf '%s' "${hits}"
}

# After the rebase finished, prove that it kept every commit and that it
# changes no governed path against the base. A rebase that stopped anywhere
# keeps criterion 4 for every governed path, including one that a cleanly
# applied commit changes; each reconciled path must match the base. Restore
# the original HEAD otherwise. $1 is the tip of the branch before the rebase
# that just finished.
verify_phantom_rebase() {
  local expected actual net_list="${work_dir}/phantom-net-paths" hits
  expected="$(git_repo rev-list --count "${base_ref}..$1" 2>/dev/null || true)"
  actual="$(git_repo rev-list --count "${base_ref}..HEAD" 2>/dev/null || true)"
  if [ -z "${expected}" ] || [ "${expected}" != "${actual}" ]; then
    log_error "After reconciling ${pr_branch}, it holds ${actual:-an unknown number of} commits instead of ${expected:-an unknown number of}. Nothing was pushed."
    restore_original_head || true
    return 1
  fi
  if ! git_repo diff -z --no-renames --name-only "${base_ref}" HEAD -- > "${net_list}"; then
    log_error "After reconciling ${pr_branch}, cannot list the paths it changes against origin/${base_branch}; the conflict is treated as governed. Nothing was pushed."
    restore_original_head || true
    return 1
  fi
  hits="$(governed_in_list "${net_list}")"
  if [ -n "${hits}" ]; then
    log_error "After reconciling governed paths of ${pr_branch}, the rebased branch changes governed paths: ${hits}. Resolve the conflict by hand; nothing was pushed."
    restore_original_head || true
    return 1
  fi
}

# Read the net diff endpoints, the governed paths, the rebase arguments and
# the stop bound before reconciling. phantom_resolved keeps its paths from
# any earlier rebase of the run. Each stop consumes at least one commit,
# so the commit count bounds the loop. Return non-zero when any is unreadable.
init_phantom_reconcile() {
  net_original_tip="$(git_repo rev-parse --verify "${pr_branch}" 2>/dev/null || true)"
  net_fork_point="$(git_repo merge-base "${base_ref}" "${net_original_tip}" 2>/dev/null || true)"
  [ -n "${net_original_tip}" ] && [ -n "${net_fork_point}" ] || return 1
  ensure_governed_paths || return 1
  init_rebase_args
  phantom_max_stops="$(git_repo rev-list --count "${base_ref}..${net_original_tip}" 2>/dev/null || true)"
  [ -n "${phantom_max_stops}" ] || return 1
}

# While the rebase is stopped only on governed files that the pull request
# leaves untouched, keep the base version of each and continue. Return 0 when
# the rebase finished, 1 when it is still stopped (or never could be resolved)
# for the caller to classify, and 2 after a failed verification.
reconcile_phantom_governed_conflicts() {
  local attempt
  init_phantom_reconcile || return 1
  for ((attempt = 0; attempt < phantom_max_stops; attempt++)); do
    stop_is_phantom || return 1
    resolve_phantom_stop || return 1
    if ! rebase_in_progress; then
      rebased=true
      verify_phantom_rebase "${net_original_tip}" || return 2
      log_notice "Rebasing ${pr_branch} onto origin/${base_branch} stopped only on governed paths that the pull request branch leaves untouched (${phantom_resolved[*]}); kept the base version and continued."
      return 0
    fi
  done
  return 1
}

# Write the paths that every commit after the stopped commit $1 touches,
# NUL-delimited, to the file $2. Return non-zero when the stopped commit is
# unknown, is not on the branch, or git fails.
list_remaining_paths() {
  local rebase_head="$1" out="$2" found=false commit revlist
  : > "${out}"
  [ -n "${rebase_head}" ] && [ -n "${net_original_tip}" ] || return 1
  revlist="$(git_repo rev-list --reverse "${base_ref}..${net_original_tip}")" || return 1
  while IFS= read -r commit; do
    if [ "${found}" = "true" ]; then
      # --root covers a root commit; without it diff-tree prints nothing.
      git_repo diff-tree -r --root --no-renames --name-only --no-commit-id -z \
        "${commit}" >> "${out}" || return 1
    elif [ -n "${commit}" ] && [ "${commit}" = "${rebase_head}" ]; then
      found=true
    fi
  done <<< "${revlist}"
  [ "${found}" = "true" ]
}

# Record the unmerged, stopped-commit and remaining-commit paths of a stopped
# rebase, then abort it, so the stop can be classified once HEAD is back. A
# path list that git could not read sets its stop_*_failed flag. Return
# non-zero, after logging, when the abort fails.
snapshot_and_abort_stop() {
  local rebase_head="" abort_output=""
  stop_diff_failed=false
  stop_remaining_failed=false
  stop_stopped_failed=false
  # Read the unmerged paths as NUL-delimited raw bytes. git quotes non-ASCII,
  # quote, tab, and newline characters in the default format, which would hide
  # a governed path from the prefix match. Keep the list in a file so the git
  # exit status is known.
  read_unmerged_paths || stop_diff_failed=true
  # Git stops at the first conflicting commit. A later commit in the same
  # rebase could still touch a governed path. Prove that no remaining commit
  # does, while the rebase is still stopped.
  rebase_head="$(git_repo rev-parse --verify REBASE_HEAD 2>/dev/null || true)"
  list_remaining_paths "${rebase_head}" "${remaining_list}" || stop_remaining_failed=true
  : > "${stopped_list}"
  if [ -n "${rebase_head}" ]; then
    git_repo diff-tree -r --root --no-renames --name-only --no-commit-id -z \
      "${rebase_head}" > "${stopped_list}" || stop_stopped_failed=true
  fi
  if ! abort_output="$(git_repo rebase --abort 2>&1)"; then
    log_error "Could not abort the rebase: ${abort_output}. The checkout may still hold a rebase state. Nothing was pushed."
    return 1
  fi
}

# Fail closed unless the snapshot of an aborted stop proves that the conflict
# is outside governed paths. Every unmerged path must be outside the governed
# set, with no net-diff exception: the exception belongs to the phantom path
# alone. Set handoff on success.
classify_aborted_stop() {
  local file joined="" governed_hits="" stopped_hits remaining_hits
  if [ "${stop_diff_failed}" = "true" ] || [ "${#unmerged_files[@]}" -eq 0 ]; then
    log_error "Cannot determine the conflicting files; the conflict is treated as governed. Nothing was pushed."
    return 1
  fi
  if [ "${stop_remaining_failed}" = "true" ]; then
    log_error "Cannot determine the remaining commits of the rebase; the conflict is treated as governed. Nothing was pushed."
    return 1
  fi
  if [ "${stop_stopped_failed}" = "true" ]; then
    log_error "Cannot determine the stopped commit paths; the conflict is treated as governed. Nothing was pushed."
    return 1
  fi
  ensure_governed_paths || return 1
  for file in "${unmerged_files[@]}"; do
    joined="${joined}${joined:+, }${file}"
    if is_governed "${file}"; then
      governed_hits="${governed_hits}${governed_hits:+, }${file}"
    fi
  done
  if [ -n "${governed_hits}" ]; then
    log_error "Rebasing ${pr_branch} onto origin/${base_branch} conflicts in governed paths: ${governed_hits}. Resolve the conflict by hand; nothing was pushed."
    return 1
  fi
  stopped_hits="$(governed_in_list "${stopped_list}")"
  if [ -n "${stopped_hits}" ]; then
    log_error "The stopped commit touches governed paths: ${stopped_hits}. Resolve the conflict by hand; nothing was pushed."
    return 1
  fi
  remaining_hits="$(governed_in_list "${remaining_list}")"
  if [ -n "${remaining_hits}" ]; then
    log_error "A later commit in the rebase touches governed paths: ${remaining_hits}. Resolve the conflict by hand; nothing was pushed."
    return 1
  fi
  # The abort discarded the reconciled stops. The fix agent would replay them
  # and stop on, or resolve, a governed conflict, so do not hand off.
  if [ "${#phantom_resolved[@]}" -gt 0 ]; then
    log_error "Rebasing ${pr_branch} onto origin/${base_branch} reconciled governed paths that the pull request branch leaves untouched (${phantom_resolved[*]}), then stopped outside governed paths. A handoff would replay the governed conflicts, so the conflict is treated as governed. Rebase by hand with the rebase-pr procedure; nothing was pushed."
    return 1
  fi
  handoff=true
  echo "Rebasing ${pr_branch} onto origin/${base_branch} conflicts in: $(fold_control "${joined}"). The conflict is outside governed paths and is handed to the fix agent."
}

# Rebase the checkout onto the current origin/<base> unless one already
# contains the other. Returns non-zero after logging when it must stop the run.
rebase_onto_base() {
  if git_repo merge-base --is-ancestor "${base_ref}" HEAD; then
    echo "${pr_branch} already contains origin/${base_branch}; nothing to sync"
    return 0
  fi
  if git_repo merge-base --is-ancestor HEAD "${base_ref}"; then
    # The base holds every commit of the branch, so no pull request content is
    # at risk, and rewriting would only fast-forward and force-push the branch.
    echo "${pr_branch} is already contained in origin/${base_branch}; nothing to sync"
    return 0
  fi

  # A plain rebase does not replay merge commits, so any conflict resolution
  # that a merge commit recorded would vanish without a conflict. The overlay
  # sets FIX_CONFLICT_UPDATE_STRATEGY to `rebase`, so such commits are not
  # expected; hand them back.
  if [ -n "$(git_repo rev-list --merges "${base_ref}..HEAD")" ]; then
    log_error "${pr_branch} has merge commits that are not in origin/${base_branch}; a plain rebase drops merge commits and any conflict resolutions they record. Rebase or merge by hand; nothing was pushed."
    return 1
  fi

  # A local-only rewrite would be reverted by the post-script, which rebases
  # onto the unchanged remote branch, so refuse before rewriting anything.
  if [ -z "${PUSH_TOKEN:-}" ]; then
    log_error "PUSH_TOKEN is not set; a rebase that cannot be pushed would be reverted by the post-script. Nothing was rewritten."
    return 1
  fi

  local rebase_status=0 rebase_output pass_start
  pass_start="$(git_repo rev-parse HEAD 2>/dev/null || true)"
  if [ -z "${pass_start}" ]; then
    log_error "Cannot read the HEAD of ${pr_branch} before rebasing it, so the rebase could not be verified. Nothing was rewritten or pushed."
    return 1
  fi
  init_rebase_args
  # --reapply-cherry-picks keeps a commit whose patch the base already holds
  # in its history, for example one that the base cherry-picked and reverted.
  # Without it, git drops that commit before replaying and exits 0.
  rebase_output="$(git_repo "${rebase_args[@]}" \
    rebase --empty=keep --reapply-cherry-picks "${base_ref}" 2>&1)" || rebase_status=$?
  if [ "${rebase_status}" -ne 0 ]; then
    if rebase_in_progress; then
      local phantom_status=0
      reconcile_phantom_governed_conflicts || phantom_status=$?
      if [ "${phantom_status}" -eq 0 ]; then
        return 0
      elif [ "${phantom_status}" -eq 2 ]; then
        return 1
      fi
      snapshot_and_abort_stop || return 1
      classify_aborted_stop
      return
    else
      log_error "Rebasing ${pr_branch} onto origin/${base_branch} failed: ${rebase_output}. Nothing was pushed."
    fi
    return 1
  fi
  rebased=true
  # A clean rebase can still change governed content against the new base, for
  # example when the base moved under a branch whose reconciled stops it no
  # longer matches. Prove the result, as for a stopped rebase.
  if [ "${#phantom_resolved[@]}" -gt 0 ]; then
    verify_phantom_rebase "${pass_start}" || return 1
  fi
}

rebase_onto_base || exit 1
synced_base_sha="$(git_repo rev-parse --verify "${base_ref}")"

# --- 5. Sync, then run the pinned upstream pre-script; hand off on conflict -
# A first-conflict handoff checks the forge state and the cap before the
# upstream script runs. The upstream script runs only once. Before every
# recorded handoff the same check runs again, so a base that moved under the
# run is reclassified with a fresh forge state.
if [ "${handoff}" = "true" ]; then
  if ! prepare_handoff; then
    exit 1
  fi
fi

# Run the pinned upstream pre-script on the synced tree. It resolves
# pre-commit tools from the checkout, so it must see the rebased tree. If
# it fails (for example the iteration cap), put the checkout back.
upstream_status=0
bash "${upstream}" || upstream_status=$?
if [ "${upstream_status}" -ne 0 ]; then
  log_error "Upstream pre-fix.sh failed (exit ${upstream_status}); nothing was pushed."
  restore_original_head
  exit "${upstream_status}"
fi

# When the forge reports a conflict, the upstream script fetches the base
# branch itself. If that moved origin/<base>, the sync above is stale, so sync
# again before publishing. A handoff whose base moved rebases again and
# reclassifies the result. The sandbox agent does the rebase.
if [ "$(git_repo rev-parse --verify "${base_ref}")" != "${synced_base_sha}" ]; then
  echo "origin/${base_branch} moved while the upstream script ran; syncing again"
  if [ "${handoff}" = "true" ]; then
    handoff=false
  fi
  if ! rebase_onto_base; then
    restore_original_head
    exit 1
  fi
  if [ "${handoff}" = "true" ]; then
    # The second sync conflicted only in paths outside the governed set.
    # Put the checkout back first. A failed restore cannot record a handoff.
    # Check the cap and the forge state again. Record the handoff. Do not
    # run the upstream script again.
    restore_original_head || exit 1
    if ! prepare_handoff; then
      exit 1
    fi
    if ! record_handoff; then
      exit 1
    fi
    exit 0
  fi
elif [ "${handoff}" = "true" ]; then
  # The base did not move. Check the cap and the forge state again. Record
  # the handoff and stop.
  if ! prepare_handoff; then
    exit 1
  fi
  if ! record_handoff; then
    exit 1
  fi
  exit 0
fi

# --- 6. Publish the rebased branch with a lease ---------------------------
if [ "${rebased}" = "true" ]; then
  push_status=0
  push_output="$(git_authed push \
    "--force-with-lease=refs/heads/${pr_branch}:${lease_sha}" \
    origin "HEAD:refs/heads/${pr_branch}" 2>&1)" || push_status=$?
  if [ "${push_status}" -ne 0 ]; then
    if [[ "${push_output}" == *"GH006: Protected branch update failed for refs/heads/${pr_branch}"* ]] && \
       { [[ "${push_output}" == *"added to a merge queue"* ]] || \
         [[ "${push_output}" == *"queued for merging"* ]] || \
         [[ "${push_output}" == *"merge queue"* ]]; }; then
      if [ -n "${PR_NUMBER:-}" ] && [ -n "${REPO_FULL_NAME:-}" ]; then
        if queue_state="$(forge_pr_merge_queue_state 2>/dev/null)"; then
          read -r -a queue_tokens <<< "${queue_state}"
          if [ "${#queue_tokens[@]}" -eq 2 ] && { [ "${queue_tokens[0]}" != "OPEN" ] || [ "${queue_tokens[1]}" = "true" ]; }; then
            echo "PR branch ${pr_branch} is locked in GitHub Merge Queue (isInMergeQueue: ${queue_tokens[1]}, state: ${queue_tokens[0]}); skipping pre-fix branch synchronization."
            restore_original_head || exit 1
            if [ -n "${FULLSEND_PRESCRIPT_OUTPUT:-}" ]; then
              printf 'skipped=true\nreason=PR branch %s is locked in GitHub Merge Queue\n' "${pr_branch}" >> "${FULLSEND_PRESCRIPT_OUTPUT}"
            fi
            exit 0
          fi
        fi
      fi
    fi
    log_error "Pushing the rebased ${pr_branch} failed: ${push_output}"
    exit 1
  fi
  echo "Synced ${pr_branch} onto origin/${base_branch}"
fi
