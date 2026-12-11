#!/usr/bin/env bash
# Pre-script for the conflict-fix harness (issue #880): prepare the pull
# request workspace for the rebase.
#
# Runs on the trusted runner, before the sandbox exists, and may hold
# PUSH_TOKEN. The harness-run checkout lands at ${GITHUB_WORKSPACE}/target-repo
# on the default branch with depth 1, which cannot drive a rebase of the pull
# request branch. This script therefore builds a fresh clone with full history
# of the pull request head branch inside ${GITHUB_WORKSPACE}, moves it into
# place at ${GITHUB_WORKSPACE}/target-repo, and hands off to the branch-sync
# pre-script (scripts/pre-fix-branch-sync.sh), which rebases the branch, gates
# governed paths, and publishes with a lease. This script never pushes.
#
# The pull request head and base branches come from the forge, not from the
# matrix payload, so a retargeted pull request is reconciled against its
# current base. The token goes to git through GIT_CONFIG_* environment
# variables only; it never reaches .git/config or a process argument list.
set -euo pipefail

# Messages can carry forge output or branch names. Fold line breaks into
# spaces so that no part of one can start a second workflow command.
log_error() {
  local message="$*"
  message="${message//$'\r'/ }"
  message="${message//$'\n'/ }"
  if [ "${GITHUB_ACTIONS:-}" = "true" ]; then
    echo "::error::${message}" >&2
  else
    echo "error: ${message}" >&2
  fi
}

# --- 0. Clean up the work clone on any pre-move failure -------------------
moved=0
cleanup() {
  local status=$?
  if [ "${moved:-0}" = 0 ] && [ -n "${GITHUB_WORKSPACE:-}" ]; then
    rm -rf -- "${GITHUB_WORKSPACE}/target-repo.conflict-fix" || :
  fi
  exit "${status}"
}
trap cleanup EXIT

# --- 1. Validate the environment --------------------------------------------
PR_NUMBER="${PR_NUMBER:-${ISSUE_NUMBER:-}}"
if [ -z "${PR_NUMBER}" ] || ! [[ "${PR_NUMBER}" =~ ^[1-9][0-9]*$ ]]; then
  log_error "PR_NUMBER must be a plain positive integer"
  exit 1
fi
export PR_NUMBER
if [ -z "${GITHUB_WORKSPACE:-}" ]; then
  log_error "GITHUB_WORKSPACE is not set"
  exit 1
fi
if ! [[ "${REPO_FULL_NAME:-}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]]; then
  log_error "REPO_FULL_NAME must be in 'owner/repo' form"
  exit 1
fi
if [ -z "${PUSH_TOKEN:-}" ] && [ -z "${GH_TOKEN:-}" ]; then
  log_error "PUSH_TOKEN or GH_TOKEN is required"
  exit 1
fi
if [ -z "${TRIGGER_SOURCE:-}" ]; then
  export TRIGGER_SOURCE=conflict-dispatch
fi

# gh authenticates through GH_TOKEN. Prefer the push token when present.
gh_authed() {
  GH_TOKEN="${PUSH_TOKEN:-${GH_TOKEN:-}}" gh "$@"
}

# --- 2. Read the pull request from the forge -------------------------------
view_json="$(gh_authed pr view "${PR_NUMBER}" --repo "${REPO_FULL_NAME}" \
  --json headRefName,baseRefName,headRefOid,headRepository,headRepositoryOwner,isCrossRepository)" \
  || { log_error "Cannot read pull request #${PR_NUMBER} from the forge"; exit 1; }
head_ref="$(jq -r '.headRefName' <<<"${view_json}")"
base_ref_name="$(jq -r '.baseRefName' <<<"${view_json}")"
head_sha="$(jq -r '.headRefOid' <<<"${view_json}")"
is_cross="$(jq -r '.isCrossRepository' <<<"${view_json}")"
head_full="$(jq -r '[.headRepositoryOwner.login, .headRepository.name] | join("/")' <<<"${view_json}")"
if ! git check-ref-format --branch "${head_ref}" >/dev/null 2>&1; then
  log_error "The forge reported an unusable head branch name for PR #${PR_NUMBER}"
  exit 1
fi
if ! git check-ref-format --branch "${base_ref_name}" >/dev/null 2>&1; then
  log_error "The forge reported an unusable base branch name for PR #${PR_NUMBER}"
  exit 1
fi
if [ "${is_cross}" != "false" ]; then
  log_error "Pull request #${PR_NUMBER} comes from a fork; refusing to reconcile it"
  exit 1
fi
# Case-insensitive comparison that works on Bash 3.2 (macOS /bin/bash),
# which lacks Bash 4's lowercase expansion of a variable.
if [ "$(printf '%s' "${head_full}" | tr '[:upper:]' '[:lower:]')" != "$(printf '%s' "${REPO_FULL_NAME}" | tr '[:upper:]' '[:lower:]')" ]; then
  log_error "Pull request #${PR_NUMBER} head repository ${head_full} is not ${REPO_FULL_NAME}; refusing to reconcile it"
  exit 1
fi
if ! [[ "${head_sha}" =~ ^[0-9a-f]{40}$ ]]; then
  log_error "The forge reported an unusable head SHA for PR #${PR_NUMBER}"
  exit 1
fi

# --- 3. Build a fresh clone with full history -------------------------------
work_clone="${GITHUB_WORKSPACE}/target-repo.conflict-fix"
target_repo="${GITHUB_WORKSPACE}/target-repo"
origin_url="https://github.com/${REPO_FULL_NAME}.git"
prefix="${origin_url%/*}/"
rm -rf -- "${work_clone}"
mkdir -p "${work_clone}"
{
  git -C "${work_clone}" init -q
  git -C "${work_clone}" remote add origin "${origin_url}"
} || { log_error "Cannot initialize the fresh clone of ${REPO_FULL_NAME}"; exit 1; }

# Run git with the token scoped to the command. The first extraheader entry
# clears any extraheader a previous step persisted.
git_authed() {
  if [ -z "${PUSH_TOKEN:-}" ]; then
    git -C "${work_clone}" "$@"
    return
  fi
  local header
  header="AUTHORIZATION: basic $(printf 'x-access-token:%s' "${PUSH_TOKEN}" | base64 | tr -d '\n')"
  if [ "${GITHUB_ACTIONS:-}" = "true" ]; then
    echo "::add-mask::${PUSH_TOKEN}"
    echo "::add-mask::${header#AUTHORIZATION: basic }"
  fi
  GIT_CONFIG_COUNT=2 \
    GIT_CONFIG_KEY_0="http.${prefix}.extraheader" GIT_CONFIG_VALUE_0="" \
    GIT_CONFIG_KEY_1="http.${prefix}.extraheader" GIT_CONFIG_VALUE_1="${header}" \
    git -C "${work_clone}" "$@"
}

git_authed fetch --quiet --no-tags origin \
  "+refs/heads/${head_ref}:refs/heads/${head_ref}" \
  "+refs/heads/${base_ref_name}:refs/remotes/origin/${base_ref_name}" \
  || { log_error "Cannot fetch the head and base branches for PR #${PR_NUMBER}"; exit 1; }
git -C "${work_clone}" checkout -q -B "${head_ref}" "refs/heads/${head_ref}" \
  || { log_error "Cannot check out branch ${head_ref} in the fresh clone of ${REPO_FULL_NAME}"; exit 1; }
final_head="$(git -C "${work_clone}" rev-parse HEAD)"
if [ "${final_head}" != "${head_sha}" ]; then
  rm -rf -- "${work_clone}"
  log_error "The fresh clone is at ${final_head}, not the pull request head ${head_sha}; refusing to reconcile it"
  exit 1
fi

# The harness-run checkout at ${GITHUB_WORKSPACE}/target-repo is disposable
# on this runner; replace it with the fresh clone. Stage the swap through a
# backup so that a failed move leaves the workspace intact: the EXIT trap
# removes the fresh clone, and the original checkout is restored.
backup="${GITHUB_WORKSPACE}/target-repo.conflict-fix-backup"
rm -rf -- "${backup}"
if ! mv -- "${target_repo}" "${backup}"; then
  log_error "Cannot move ${target_repo} aside to ${backup}; nothing was moved."
  exit 1
fi
if ! mv -- "${work_clone}" "${target_repo}"; then
  log_error "Cannot move the fresh clone into place at ${target_repo}; restoring the backup."
  if ! mv -- "${backup}" "${target_repo}"; then
    log_error "Cannot restore the backup ${backup} to ${target_repo}"
    exit 1
  fi
  exit 1
fi
rm -rf -- "${backup}"
moved=1

# --- 4. Hand off to the branch-sync pre-script -----------------------------
export TARGET_BRANCH="${base_ref_name}"
export REPO_FULL_NAME
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
branch_sync="${PRE_FIX_BRANCH_SYNC:-${DIR}/pre-fix-branch-sync.sh}"
if [ ! -r "${branch_sync}" ]; then
  log_error "Branch-sync pre-script not found at ${branch_sync}"
  exit 1
fi
exec bash "${branch_sync}"
