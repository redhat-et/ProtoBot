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
# rebases once more before publishing. A conflicting rebase or an upstream
# failure aborts the run before any push and restores the original HEAD.
#
# UPSTREAM_TAG must equal the tag in the `base:` URL of harness/fix.yaml.
# When the tag changes, update UPSTREAM_SHA256 with:
#   curl -sfL "$UPSTREAM_URL" | sha256sum
# scripts/test_pre_fix_branch_sync.py enforces the tag match.
set -euo pipefail

UPSTREAM_TAG="v0.58.0"
UPSTREAM_URL="https://raw.githubusercontent.com/fullsend-ai/agents/${UPSTREAM_TAG}/scripts/pre-fix.sh"
UPSTREAM_SHA256="f7112d5b3ed82279ec96007ee77e274d61dab93b465128223ebda9065753d1b3" # pragma: allowlist secret

# Messages can carry git output or file names. Fold line breaks into spaces so
# that no part of one can start a second workflow command.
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

# --- 4. Rebase; a conflict stops the run before any push ------------------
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
  fi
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

  local identity_name identity_email rebase_status=0 rebase_output conflicts
  identity_name="${GIT_COMMITTER_NAME:-$(git_repo config user.name || true)}"
  identity_email="${GIT_COMMITTER_EMAIL:-$(git_repo config user.email || true)}"
  # --reapply-cherry-picks keeps a commit whose patch the base already holds
  # in its history, for example one that the base cherry-picked and reverted.
  # Without it, git drops that commit before replaying and exits 0.
  rebase_output="$(git_repo -c "user.name=${identity_name:-fullsend-fix}" \
    -c "user.email=${identity_email:-fullsend-fix@users.noreply.github.com}" \
    rebase --empty=keep --reapply-cherry-picks "${base_ref}" 2>&1)" || rebase_status=$?
  if [ "${rebase_status}" -ne 0 ]; then
    # --git-path is relative to the checkout, so ask for an absolute path.
    if [ -d "$(git_repo rev-parse --path-format=absolute --git-path rebase-merge)" ] \
      || [ -d "$(git_repo rev-parse --path-format=absolute --git-path rebase-apply)" ]; then
      conflicts="$(git_repo diff --name-only --diff-filter=U || true)"
      git_repo rebase --abort || true
      log_error "Rebasing ${pr_branch} onto origin/${base_branch} conflicts in: ${conflicts:-unknown files}. Resolve the conflict by hand; nothing was pushed."
    else
      log_error "Rebasing ${pr_branch} onto origin/${base_branch} failed: ${rebase_output}. Nothing was pushed."
    fi
    return 1
  fi
  rebased=true
}

rebase_onto_base || exit 1
synced_base_sha="$(git_repo rev-parse --verify "${base_ref}")"

# --- 5. Run the pinned upstream pre-script on the synced tree -------------
# It resolves pre-commit tools from the checkout, so it must see the rebased
# tree. If it fails (for example the iteration cap), put the checkout back.
upstream_status=0
bash "${upstream}" || upstream_status=$?
if [ "${upstream_status}" -ne 0 ]; then
  log_error "Upstream pre-fix.sh failed (exit ${upstream_status}); nothing was pushed."
  restore_original_head
  exit "${upstream_status}"
fi

# When the forge reports a conflict, the upstream script fetches the base
# branch itself. If that moved origin/<base>, the sync above is stale, so sync
# again before publishing.
if [ "$(git_repo rev-parse --verify "${base_ref}")" != "${synced_base_sha}" ]; then
  echo "origin/${base_branch} moved while the upstream script ran; syncing again"
  if ! rebase_onto_base; then
    restore_original_head
    exit 1
  fi
fi

# --- 6. Publish the rebased branch with a lease ---------------------------
if [ "${rebased}" = "true" ]; then
  push_status=0
  push_output="$(git_authed push \
    "--force-with-lease=refs/heads/${pr_branch}:${lease_sha}" \
    origin "HEAD:refs/heads/${pr_branch}" 2>&1)" || push_status=$?
  if [ "${push_status}" -ne 0 ]; then
    log_error "Pushing the rebased ${pr_branch} failed: ${push_output}"
    exit 1
  fi
  echo "Synced ${pr_branch} onto origin/${base_branch}"
fi
