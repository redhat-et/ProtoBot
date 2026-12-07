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
# The issue is the status issue when its number equals
# FULLSEND_COORDINATOR_STATUS_ISSUE (when the runner has it) or when it carries
# the coordinator-status label. The guard fails closed: a label lookup that
# still fails after bounded retries, or a CLI without the pre-script output
# protocol when the guard must skip, stops the run.
# LABEL_LOOKUP_DELAY (seconds, default 2) sets the pause between retries.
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
LABEL_LOOKUP_ATTEMPTS=3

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
if [[ ! "${issue_url}" =~ ^https://[^/]+/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/issues/([0-9]+)$ ]]; then
  log_error "ISSUE_URL is not an issue URL: ${issue_url}"
  exit 1
fi
repo="${BASH_REMATCH[1]}"
number="${BASH_REMATCH[2]}"

reason=""
if [ -n "${FULLSEND_COORDINATOR_STATUS_ISSUE:-}" ] \
  && [ "${number}" = "${FULLSEND_COORDINATOR_STATUS_ISSUE}" ]; then
  reason="issue ${number} is the coordinator status issue"
else
  # The code harness had no label read before this guard, so a transient
  # API error (rate limit, 5xx) retries a bounded number of times before the
  # guard fails closed.
  labels=""
  attempt=1
  until labels="$(gh api "repos/${repo}/issues/${number}/labels" --paginate --jq '.[].name')"; do
    if [ "${attempt}" -ge "${LABEL_LOOKUP_ATTEMPTS}" ]; then
      log_error "Could not read the labels of issue ${number} after ${attempt} attempts; refusing to run"
      exit 1
    fi
    attempt=$((attempt + 1))
    sleep "${LABEL_LOOKUP_DELAY:-2}"
  done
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
trap 'rm -rf "${work_dir}"' EXIT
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
