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
# the result with a lease. A conflicting rebase or an upstream failure aborts
# the run before any push; an upstream failure also restores the original HEAD.
#
# UPSTREAM_TAG must equal the tag in the `base:` URL of harness/fix.yaml.
# When the tag changes, update UPSTREAM_SHA256 with:
#   curl -sfL "$UPSTREAM_URL" | sha256sum
# scripts/test_pre_fix_branch_sync.py enforces the tag match.
set -euo pipefail

UPSTREAM_TAG="v0.57.1"
UPSTREAM_URL="https://raw.githubusercontent.com/fullsend-ai/agents/${UPSTREAM_TAG}/scripts/pre-fix.sh"
UPSTREAM_SHA256="8457b72882bad5b79392d16d72e67e2215e8a040d7e6e875e441272d858a931f" # pragma: allowlist secret

log_error() {
  if [ "${GITHUB_ACTIONS:-}" = "true" ]; then
    echo "::error::$*" >&2
  else
    echo "error: $*" >&2
  fi
}

# Fail before any work: signed-commit mode cannot use the sync at all.
if [ "${GITHUB_SIGNED_COMMITS:-false}" = "true" ]; then
  log_error "Branch sync does not support GITHUB_SIGNED_COMMITS=true: a plain push would publish unsigned commits"
  exit 1
fi

work_dir="$(mktemp -d)"
trap 'rm -rf "${work_dir}"' EXIT

# --- 1. Fetch and verify the pinned upstream pre-script -------------------
upstream="${work_dir}/pre-fix.sh"
if ! curl --fail --silent --show-error --location --proto '=https' \
  --output "${upstream}" "${UPSTREAM_URL}"; then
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
if [ -n "$(git_repo status --porcelain --untracked-files=no)" ]; then
  log_error "The workspace has uncommitted changes; refusing to rebase"
  exit 1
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

# The rewrite must keep every commit on the remote pull request branch. If the
# checkout is behind the freshly fetched tip, a rebase of HEAD would publish a
# history that omits those commits, and the lease (taken from the fetch) would
# not catch it.
if ! git_repo merge-base --is-ancestor "refs/remotes/origin/${pr_branch}" HEAD; then
  log_error "origin/${pr_branch} has commits that the checkout lacks; refusing to rewrite the branch. Nothing was pushed."
  exit 1
fi

# --- 4. Rebase; a conflict stops the run before any push ------------------
original_head="$(git_repo rev-parse HEAD)"
rebased=false
if git_repo merge-base --is-ancestor "${base_ref}" HEAD; then
  echo "${pr_branch} already contains origin/${base_branch}; nothing to sync"
fi

if ! git_repo merge-base --is-ancestor "${base_ref}" HEAD; then
  # A local-only rewrite would be reverted by the post-script, which rebases
  # onto the unchanged remote branch, so refuse before rewriting anything.
  if [ -z "${PUSH_TOKEN:-}" ]; then
    log_error "PUSH_TOKEN is not set; a rebase that cannot be pushed would be reverted by the post-script. Nothing was rewritten."
    exit 1
  fi

  identity_name="${GIT_COMMITTER_NAME:-$(git_repo config user.name || true)}"
  identity_email="${GIT_COMMITTER_EMAIL:-$(git_repo config user.email || true)}"
  if ! git_repo -c "user.name=${identity_name:-fullsend-fix}" \
    -c "user.email=${identity_email:-fullsend-fix@users.noreply.github.com}" \
    rebase "${base_ref}"; then
    conflicts="$(git_repo diff --name-only --diff-filter=U || true)"
    git_repo rebase --abort || true
    log_error "Rebasing ${pr_branch} onto origin/${base_branch} conflicts in: ${conflicts:-unknown files}. Resolve the conflict by hand; nothing was pushed."
    exit 1
  fi
  rebased=true
fi

# --- 5. Run the pinned upstream pre-script on the synced tree -------------
# It resolves pre-commit tools from the checkout, so it must see the rebased
# tree. If it fails (for example the iteration cap), put the checkout back.
upstream_status=0
bash "${upstream}" || upstream_status=$?
if [ "${upstream_status}" -ne 0 ]; then
  if [ "${rebased}" = "true" ]; then
    git_repo reset --hard --quiet "${original_head}"
    log_error "Upstream pre-fix.sh failed (exit ${upstream_status}); restored ${pr_branch} to ${original_head}. Nothing was pushed."
  fi
  exit "${upstream_status}"
fi

# --- 6. Publish the rebased branch with a lease ---------------------------
if [ "${rebased}" = "true" ]; then
  if ! git_authed push \
    "--force-with-lease=refs/heads/${pr_branch}:${lease_sha}" \
    origin "HEAD:refs/heads/${pr_branch}"; then
    log_error "Pushing the rebased ${pr_branch} was refused; origin/${pr_branch} moved since the fetch"
    exit 1
  fi
  echo "Synced ${pr_branch} onto origin/${base_branch}"
fi
