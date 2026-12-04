# Fullsend configuration

This directory holds the per-repo Fullsend configuration:
`config.yaml`, local harness overlays in `harness/`, standalone harness
specifications (such as `protobot-coordinator.yaml`), and `lock.yaml`, which
pins inherited base scripts. The committed lock is a hand-assembled partial
bootstrap pinning inherited `pre_script`/`post_script`, validation-loop, and
overlay scripts until the first `fullsend lock --all --update` replaces it with
a complete tool-generated lock. See the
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
other harnesses uses the lock file described in the next section (issue #646).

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

## Inherited script pins

Every local harness overlay except `harness/fix.yaml` sets no `pre_script` or
`post_script`, so the pinned base harness values apply. `harness/fix.yaml`
replaces the base `pre_script` with `scripts/pre-fix-branch-sync.sh`, whose
wrapper runs the pinned upstream script. A local `pre_script` replaces the base
value instead of chaining, so a new pre-script must run the base script itself.
Fullsend fetches the base `pre_script` from the pinned tag. The `#sha256=`
fragment covers the harness YAML only, not the script. `.fullsend/lock.yaml`
therefore pins each inherited `pre_script`/`post_script`, validation-loop,
overlay, and forge script by exact URL and SHA-256; Fullsend verifies those pins
when it composes a harness.
`scripts/check_harness_integrity.py` requires a fresh lock entry for every
inherited script and, with `--online`, reads the pinned base YAML to verify
declared paths and fetches each pinned script or directory manifest to compare
its bytes.

When Fullsend is upgraded, refresh `.fullsend/lock.yaml` with
`fullsend lock --all --update` (the `upgrade-fullsend` skill does this on
every `--write` unless `--skip-lock-refresh` is passed). The initial committed
lock is hand-assembled; after the first tool refresh, do not hand-edit it. Then run
`python3 scripts/check_harness_integrity.py --online` to verify the
refreshed lock and inherited scripts.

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
| Triage | Enforced for automatic paths. `TRIAGE_AUTO_CODE: off` stops promotion for every issue; the skip labels stop triage and keep promotion withheld. `/fs-triage` overrides the skip. | this configuration |
| Backlog and prioritization | No in-repo guard. Project #35 auto-add cannot exclude a label, so the issue can reappear in the backlog. Treat it as non-delivery. | accepted limitation |
| `ready-to-code` dispatch | Not enforced. A direct label or `/fs-code` has no guard. | #710 |
| `assignment-active` | Not enforced. | #369 |
| Source-issue closure | Not enforced. | #367 and #371 |
| Managed-implementation-issue closure | Not enforced. | #369 and #371 |

A human `/fs-triage` command overrides the skip labels. Do not run it on #705.
The override can apply `triaged` or category labels, remove the skip labels, or
close the issue as duplicate, not-planned, or completed. It can also split the
issue into sub-issues and close the original as completed. The Fullsend shim
and the triage and code harnesses have no status-issue guard today. Issue #710
tracks that guard.

`TRIAGE_SKIP_LABELS` replaces the base value. Re-read the base value when you
upgrade the Fullsend pin.

The pending exclusions are tracked in #367, #369, #371, and #710.
