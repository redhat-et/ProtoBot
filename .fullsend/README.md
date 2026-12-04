# Fullsend configuration

This directory holds the per-repo Fullsend configuration:
`config.yaml`, local harness overlays in `harness/`, and standalone
harness specifications (such as `protobot-coordinator.yaml`). See the
[per-repo installation mode ADR](https://github.com/fullsend-ai/fullsend/blob/v0.58.0/docs/ADRs/0033-per-repo-installation-mode.md)
in the Fullsend repository.

## Offline lint runs

Agent sandboxes deny VCS access and reach PyPI. The sandbox gate command is the
direct `pre-commit run --files <changed files>` invocation against the gate
configuration, `.pre-commit-config.yaml`. The gate holds only `repo: local`
hooks, so it needs no VCS clone. A cold gate run also installs the gate's
pinned Python hook dependencies from PyPI.

The wrapper script `scripts/lint.py` runs every existing configuration. The CI
configuration, `.github/pre-commit-ci.yaml`, holds hooks that need a VCS clone.
Therefore a `scripts/lint.py` run needs VCS access or a warm hook cache. The
`--online` flag allows zizmor's online audits only. When the cache is cold and
VCS access is unavailable while PyPI stays reachable, run the direct gate
command instead of `scripts/lint.py`.

A developer who wants a warm cache runs `pre-commit install-hooks` for the
gate configuration and
`pre-commit install-hooks --config .github/pre-commit-ci.yaml` for the CI
configuration with network access. The `--check-parity` flag validates both
configurations and needs no cache.

## Branch-sync pre-script

`harness/fix.yaml` sets `pre_script` to `scripts/pre-fix-branch-sync.sh`
(issue #549). A local `pre_script` replaces the base value instead of
chaining, so the wrapper runs the upstream `scripts/pre-fix.sh` itself. It
downloads that script from the pinned tag, checks it against
`UPSTREAM_SHA256`, and runs it. A hash mismatch stops the run before anything
else happens. An upstream failure, such as the iteration cap, stops the run
before the push and restores the original `HEAD`. The `#sha256=` fragment on
the harness `base:` covers the harness YAML only, so this hash is what pins
the script content for the `fix` harness. The `upgrade-fullsend` skill updates
the harness `base:` pin. It does not update the wrapper's `UPSTREAM_TAG` and
`UPSTREAM_SHA256`; update those by hand. Pinning the inherited script for
other harnesses is tracked in
[issue #646](https://github.com/redhat-et/ProtoBot/issues/646).

Upstream `docs/fix.md` reserves rebasing for a human `/fs-fix rebase` request
and leaves history rewrites to the post-script. This pre-script deliberately
deviates from that:
[issue #549](https://github.com/redhat-et/protobot/issues/549) authorizes the
experiment, and its `needs-human` label records that the decision is pending.
The check that origin's pull request branch is an ancestor of the checkout is
the guard that preserves remote commits.

The wrapper fetches the pull request base branch and the pull request branch,
then rebases the workspace onto `origin/<base>` with `--empty=keep` and
`--reapply-cherry-picks`. The second flag keeps a commit whose patch the base
already holds, for example one that the base cherry-picked and reverted, which
a default rebase drops without a conflict. It then runs the upstream script on
the rebased tree, so that it resolves pre-commit tools from the synced
checkout. When the upstream script moved `origin/<base>`, which it does for a
forge-reported conflict, the wrapper rebases once more. Only after that does it
publish the result with `--force-with-lease` on the fetched pull request branch
tip. A conflicting rebase aborts, pushes nothing, restores the original `HEAD`,
and fails the run with the conflicting files. This is intended by criterion 4
of issue #549, and it replaces upstream's default of letting the fix agent
reconcile a `CONFLICTING` pull request with a merge.

`harness/fix.yaml` sets `FIX_CONFLICT_UPDATE_STRATEGY` to `rebase` for the
runner and the sandbox, replacing the upstream default `merge`. A merge commit
that the agent created would otherwise make the next sync refuse the branch.

The wrapper leaves the branch alone, and runs only the upstream script, when
the branch already contains the base. It does the same when the base already
contains the branch. In that second case the branch holds no pull request
content, and rewriting it would only fast-forward and force-push it, so the
agent starts on a tree behind the base. That deviates from criterion 1 of
issue #549 on purpose.

Before it rewrites the branch, the wrapper fails closed on:

- a detached HEAD or uncommitted changes;
- a checkout on the base branch, `main`, `master`, or the forge default
  branch, because the upstream post-script never pushes those either;
- an empty `PUSH_TOKEN`, because the post-script would revert a rebase that
  was never pushed;
- a checkout that lacks commits already on the remote pull request branch;
- a merge commit between the base and `HEAD`, because a plain rebase drops
  merge commits and any conflict resolutions they record.

It also refuses `GITHUB_SIGNED_COMMITS=true` before any work, because it
publishes with a plain `git push`. An upstream failure on any path logs a
wrapper message, and a failed restore of the original `HEAD` is reported.

It reads the base branch from `TARGET_BRANCH`, the value that the post-script
uses. It limits the upstream download to HTTPS, including redirects. It
passes `PUSH_TOKEN` to git through `GIT_CONFIG_*` environment variables, so
the token never reaches `.git/config` in the checkout that the sandbox mounts.

When the `base:` tag in `harness/fix.yaml` changes, update `UPSTREAM_TAG` and
`UPSTREAM_SHA256` in the wrapper. `scripts/test_pre_fix_branch_sync.py` fails
when the tags differ. The rebase and push behavior needs one live `/fs-fix`
run on a stale branch, which the local tests cannot cover.

Standalone harnesses (such as `protobot-coordinator.yaml`) omit `base:` and
define their own `pre_script`, `post_script`, and runner configuration
(`policy`, `image`, `providers`, `privilege_levels`) directly, distinct
from the overlay inheritance model described above.

## Version pin

`FULLSEND_PRE_COMMIT_VERSION` in `scripts/lint.py` must equal the
`PRECOMMIT_VERSION` in Fullsend's `images/sandbox/Containerfile`. Update the
constant when Fullsend changes the sandbox pre-commit version.

## Coordinator status issue

The repository has one stable coordinator status issue, #705. It is runner
execution context, never delivery work. Do not apply `triaged`,
`ready-for-triage`, `ready-to-code`, or `assignment-active` to it, and never
close it.

`coordinator-status` is a custom label. Create it before you create the status
issue; Fullsend does not create custom labels. Apply `coordinator-status` and
`skip-triage` when you create the issue. Adding a skip label later does not
stop a triage run that already started.

Store the issue number in the repository variable
`FULLSEND_COORDINATOR_STATUS_ISSUE`. No workflow reads the variable yet. The
caller (#371) will read it and pass `status_number` in the dispatch payload. Do
not hard-code the number in workflows or scripts.

### Exclusions

| Exclusion | Status today | Owner |
| --- | --- | --- |
| Triage | Enforced. `TRIAGE_AUTO_CODE: off` stops promotion for every issue; the skip labels stop automatic triage. The triage harness guard also skips a human `/fs-triage`. | this configuration |
| Backlog and prioritization | No in-repo guard. Project #35 auto-add cannot exclude a label, so the issue can reappear in the backlog. Treat it as non-delivery. | accepted limitation |
| `ready-to-code` dispatch | Enforced. The code harness guard skips the issue for a direct label or `/fs-code`. | this configuration |
| `assignment-active` | Not enforced. | #369 |
| Source-issue closure | Not enforced. | #367 and #371 |
| Managed-implementation-issue closure | Not enforced. | #369 and #371 |

### Status issue guard

Upstream lets a human `/fs-triage` override the skip labels, and the code
harness has no skip concept. `scripts/pre-coordinator-guard.sh` closes both
gaps. `harness/triage.yaml` and `harness/code.yaml` set it as `pre_script`,
and `COORDINATOR_GUARD_UPSTREAM` in `env.runner` selects `triage` or `code`.
A local `pre_script` replaces the base value, so the guard runs the upstream
`pre-triage.sh` or `pre-code.sh` itself, downloaded from the pinned tag and
checked against a SHA-256 in the script, as `pre-fix-branch-sync.sh` does.
Update `UPSTREAM_TAG` and both digests by hand when the `base:` tag changes;
`scripts/test_pre_coordinator_guard.py` fails when the tags differ.

The guard treats an issue as the status issue when it carries the
`coordinator-status` label, or when its number equals
`FULLSEND_COORDINATOR_STATUS_ISSUE` and the runner environment has it. The
shim does not forward repository variables today, so the label is the working
signal; apply it when you create the status issue. For a status issue the
guard writes `skipped=true` through the pre-script output protocol before any
label change or sandbox creation, so the run mutates nothing. It fails closed
when the label lookup fails or the CLI lacks that protocol. The guard needs no
`.github/workflows/` change. A scaffold reinstall does not touch it.

Test it on a scratch issue, never on #705: label the issue
`coordinator-status`, then comment `/fs-triage`, add `ready-to-code`, and
comment `/fs-code`. Each run must end as skipped with no issue change.

`TRIAGE_SKIP_LABELS` replaces the base value. Re-read the base value when you
upgrade the Fullsend pin.

The pending exclusions are tracked in #367, #369, and #371.
