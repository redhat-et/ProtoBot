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
Therefore a default `scripts/lint.py` run needs VCS access or a warm hook cache.
The `--gate-only` flag restricts the wrapper to the gate configuration alone, so
it needs no VCS clone. The `--online` flag allows zizmor's online audits only.
When the cache is cold and VCS access is unavailable while PyPI stays
reachable, run `scripts/lint.py --gate-only` or the direct gate command instead
of a default `scripts/lint.py` run.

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
the harness `base:` pin and the wrapper's `UPSTREAM_TAG` and
`UPSTREAM_SHA256` in the same run (issue #725). Pinning the inherited script for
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
a default rebase drops without a conflict. Every rebase of the run and
every reconciled commit run with a `core.hooksPath` that points at an empty
directory, because `git rebase` runs the `prepare-commit-msg` and `post-commit`
hooks for each replayed commit and the `post-checkout` hook once, and a hook of
the checkout must not stop or change the sync. The setting is deliberately not
limited to the reconciled commits, so a checkout hook cannot block the
automated sync rebase either (issue #1154). It then runs the upstream script on
the rebased tree, so that it resolves pre-commit tools from the synced
checkout. When the upstream script moved `origin/<base>`, which it does for a
forge-reported conflict, the wrapper rebases once more. Only after that does it
publish the result with `--force-with-lease` on the fetched pull request branch
tip. Issue #755 amends criterion 4 of issue #549. Criterion 4 now covers
governed-path conflicts, and non-governed conflicts hand off to the sandbox
fix agent. On a rebase conflict, the wrapper reads the governed set from
`REVIEW_PROTECTED_PATHS` in `.fullsend/harness/review.yaml`. The
`REVIEW_PROTECTED_PATHS` line must use one double-quoted scalar, with an
optional YAML anchor and comment. The list must use literal paths. The wrapper
rejects YAML escape sequences and any other form, and fails closed. The default
path is the review harness config, resolved as `../harness/review.yaml` from
the script's directory. `REVIEW_PROTECTED_PATHS_FILE` overrides that path. A
trailing `/` entry matches a directory prefix, and any other entry matches one
exact path. If the wrapper cannot read the governed set, cannot determine the
conflicting files, or cannot prove that the remaining commits avoid governed
paths, it fails closed. It treats the conflict as governed, pushes nothing,
and exits non-zero.

A conflict that touches any governed path keeps criterion 4 of issue #549.
The wrapper checks the conflicting paths, the full diff of the stopped
commit, and every later commit in the replay. A governed path in any of them
keeps criterion 4. The wrapper aborts the rebase, restores `HEAD`, pushes
nothing, and fails the run. The error names the conflicting governed files. A
human resolves a governed-path conflict with the `rebase-pr` procedure.

One case is reconciled instead (issue #1154). When every unmerged file of a
stop is a governed path that the pull request branch leaves untouched, net of
its fork point from the base branch (an intermediate edit that a later commit
reverts), the wrapper keeps the base version of each file (or removes a file
the base deleted), commits the stop with `--allow-empty`,
`--allow-empty-message`, `--cleanup=verbatim`, and `-C REBASE_HEAD` (original
author, date, and message bytes kept), and continues. A path that is missing
from the fork point or the branch tip, such as the destination of a rename that
the base made, cannot be shown untouched, so it keeps criterion 4. The wrapper
reads the governed set once per run, for both rebases.
After a rebase that reconciled a stop, and after any later clean rebase of the
same run, it verifies that the branch kept every commit and that the
rebased branch changes no governed path against the base, so each reconciled
path matches the base and a governed change that a later or bundled commit
applied cleanly still keeps criterion 4. On a failed verification it restores
`HEAD`, pushes nothing, and fails the run. A stop that mixes such a path with
a non-governed conflict still aborts, because the stopped commit touches a
governed path. When any later rebase of the run, including the second rebase
after the upstream script moved the base, stops outside governed paths, the
abort discards the reconciled stops, so the wrapper treats the conflict as
governed and records no handoff. An unreadable net diff counts as a net
change and fails closed.

A conflict that touches only non-governed paths hands off to the sandbox fix
agent. On a first-rebase conflict, the wrapper aborts the local rebase,
restores `HEAD`, and checks the forge state and handoff cap before running
`pre-fix.sh`. The wrapper requires the forge to report the pull request
`CONFLICTING`. If the forge reports `MERGEABLE` or `UNKNOWN`, the wrapper
stops and points to `rebase-pr` without running `pre-fix.sh` or recording an
attempt. This covers a rebase that conflicts on an intermediate commit while
the tips merge cleanly. The wrapper then runs the pinned upstream
`pre-fix.sh` so the sandbox checkout has the base branch. After `pre-fix.sh`
succeeds, the wrapper rechecks the base. If the base did not move, the wrapper
rechecks the forge state and handoff cap, adds the `needs-human` label, posts
one handoff comment, and exits 0. Whenever the upstream script moves the base,
whether the first rebase succeeded or handed off, the wrapper rechecks and
reclassifies the second rebase. A governed conflict stops the run, unless
the wrapper reconciles a governed path that the pull request branch leaves
untouched (see above). A non-governed conflict aborts that rebase and
restores `HEAD`. The wrapper rechecks the forge state and handoff cap, and
records the handoff without a second `pre-fix.sh` run. A clean rebase follows
the normal publish path. The sandbox starts with
`FIX_CONFLICT_UPDATE_STRATEGY: rebase`. The agent rebases and resolves the
conflict, and the post-script publishes the result. No handoff creates a merge
commit.

The handoff cap is three attempts per pull request. One
`<!-- protobot:fix-handoff -->` comment counts as one attempt. The wrapper
records the `needs-human` label and the handoff comment only after the
upstream script succeeds. At the cap, the wrapper logs an error, pushes
nothing, and fails the run. A human then rebases with `rebase-pr`.
`FIX_HANDOFF_CAP` overrides the cap. An invalid value fails closed; see
"Conflict dispatch" below.

The wrapper uses `PUSH_TOKEN` for the label and comment calls. The pinned
upstream `scripts/post-fix.sh` at
`https://github.com/fullsend-ai/agents/blob/v0.58.0/scripts/post-fix.sh`
documents `PUSH_TOKEN` with `contents: write`, `issues: write`, and
`pull-requests: write`. `PUSH_TOKEN` is required for this workflow. With only
`GH_TOKEN`, the wrapper refuses a divergent branch before the handoff and
never reaches the fallback.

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

When the `base:` tag in `harness/fix.yaml` changes, `upgrade-fullsend` updates
`UPSTREAM_TAG` and `UPSTREAM_SHA256` in the wrapper; update them by hand only
for a manual `base:` edit. `scripts/test_pre_fix_branch_sync.py` fails
when the tags differ. The rebase and push behavior needs one live `/fs-fix`
run on a stale branch, which the local tests cannot cover. The live conflict
trial is still pending. PR #685 is a same-repository candidate for the trial;
confirm its merge state before the trial. Until that trial runs, the local
tests are the current evidence.

## Merge-conflict router

`.github/workflows/conflict-router.yaml` runs on a `push` to `main`, a
15-minute schedule (`*/15 * * * *`), and same-repository `pull_request`
`synchronize` and `closed` events. The workflow checks out the trusted base
(`refs/heads/<base.ref>`, the base branch in the base repository, for pull
request events, or `github.sha` for other events) with
`persist-credentials: false`, and runs `scripts/conflict_router.py` when the
file exists in that checkout; otherwise it logs a skip message and exits
successfully.

The router checks open pull requests whose head branch starts with `agent/`
and whose head repository is this repository. It acts when `mergeable` is
`CONFLICTING` or when the branch holds a merge commit that is not in the base
branch (the delayed "Update branch" case). The commits endpoint stops at 250
commits. When the router reaches that cap without finding a merge commit, it
treats the state as unknown and keeps `merge-conflict`. When `mergeable` is
`UNKNOWN` or `null`, the router takes no action and leaves any existing
`merge-conflict` label in place.

For an actionable pull request, the router creates the `merge-conflict` label
if it is missing and applies `merge-conflict` and `needs-human`. `needs-human`
is a required repository label. The router and handoff do not create it.
Create it before enabling the workflow. The router does not apply
`fullsend-no-fix`. It posts one comment per `(head SHA, base SHA)` pair
with the hidden marker `<!-- protobot:conflict-router:<head>:<base> -->`. The
body names the base branch (when the ref matches `[A-Za-z0-9._/-]+`) and base
commit, and sends the reader to `rebase-pr`. The body omits conflicting file
names because the router runs no git probe. Repeat runs with the same
`(head SHA, base SHA)` pair post no second comment. The router labels and
comments. When the two dispatch App secrets are present, it also requests a
fix run through conflict dispatch (see "Conflict dispatch" below). A fix run
otherwise starts from the fullsend shim's pull request or comment triggers.

When a pull request becomes `MERGEABLE` and holds no merge commit, the router
removes `merge-conflict` and keeps `needs-human`. On a `pull_request`
`closed` event, the router removes `merge-conflict` from that pull request
when it is an `agent/*` pull request in this repository, and skips the open
pull request scan. GitHub does not run `pull_request` workflows on a pull
request that has a merge conflict. A conflicting pull request that closes
can therefore keep `merge-conflict` and `needs-human`. The labels are
harmless, and a maintainer can remove them.

The workflow skips fork pull requests for `pull_request` events when
`head.repo.id` differs from `github.repository_id`, and uses `pull_request`
instead of `pull_request_target`. During the scan, the router also skips any
pull request whose head repository is not this repository. Job permissions are
`actions: read`, `contents: read`, `pull-requests: write`, and `issues: write`
with `GITHUB_TOKEN`. The workflow does not trigger on comments or labels, so
its writes cannot start a loop.

### Conflict recovery instructions

For a conflicting pull request, use the `rebase-pr` procedure. Do not
post `/fs-fix ... rebase and resolve conflicts` as the recovery
instruction. A governed-path conflict stops the run before the agent
starts, unless the branch-sync gate reconciles a governed path that the
pull request branch leaves untouched (see above). A non-governed conflict
needs no such instruction, because the handoff lets the agent reconcile the
branch.

Keep `/fs-fix rebase` for a stale but mergeable branch. If a fix run is
already in flight on a conflicting pull request, the branch-sync handoff lets
the agent reconcile a non-governed conflict. A governed-path conflict still
stops the run, unless the gate reconciles a governed path that the pull
request leaves untouched.

## Conflict dispatch

The router can also start a fix run by itself. Issue #880 adds this
chain: the router labels an actionable `agent/*` pull request, then requests
a fix run through a `workflow_dispatch` on `conflict-dispatch.yaml`. The
request is a `gh api` call to
`repos/{repo}/actions/workflows/conflict-dispatch.yaml/dispatches` with
`ref: refs/heads/main` and `pr_number` as the input. The call goes out with a
scoped GitHub App token. `GITHUB_TOKEN` is never used for the dispatch.

The App token comes from `actions/create-github-app-token`, pinned in
`.github/workflows/conflict-router.yaml` to the same action and SHA as the
Renovate workflow. The mint step requests `actions: write`, `issues: write`,
`pull-requests: write`, and `contents: read`. The App must grant all four, or
the mint fails. The `CONFLICT_DISPATCH_APP_CLIENT_ID` and
`CONFLICT_DISPATCH_APP_PRIVATE_KEY` secrets hold the App credentials. An
administrator must create the App and place the two secrets in the repository
before dispatch works. Until the two secrets are present, the router skips
the dispatch with a notice. Labels and comments are still applied, identical
to the behavior before #880. Secrets that are present but invalid fail the
token mint with an error annotation; the router still labels and comments
with dispatch disabled. The mint is skipped on a `pull_request` `closed`
event, and cleanup of `merge-conflict` on close happens on `GITHUB_TOKEN`
alone. The workflow mints the token for one run and passes it as
`DISPATCH_TOKEN` to the router step. The script redacts the value like
`GH_TOKEN`.

The router does not dispatch twice for the same pair. After a successful
dispatch call, it posts one comment with the hidden marker
`<!-- protobot:conflict-dispatch:<head-sha>:<base-sha> -->`. A later run that
sees that marker (authored by `github-actions[bot]`) posts no second request.
The marker comment is a request record, not a guarantee that a run started;
see the failure behavior below. Two guards also stop a dispatch: the handoff
cap and an active-run check.
The handoff cap counts comments that start with `<!-- protobot:fix-handoff -->`
authored by a Bot account on the pull request. The cap is three by default,
and `FIX_HANDOFF_CAP` overrides it. The value must be a plain positive
integer at most 1000; an invalid `FIX_HANDOFF_CAP` fails closed in all
three places: the router fails the run before dispatching, the prepare job
skips the dispatch with a notice, and the branch-sync pre-script fails the
handoff. `FIX_HANDOFF_CAP` does not reach the branch-sync gate on
this path, so the gate keeps its fixed default cap of three handoffs. The
branch-sync gate's own count applies no author filter. The active-run
check lists queued and in-progress `conflict-dispatch.yaml` runs (up to 20
each) matched by run name (`conflict-dispatch #<number>`) minus the current
run, which is excluded by `databaseId`, with no branch filter — a
`workflow_dispatch` run carries `head_branch: main`; it also lists queued
and in-progress `fullsend.yaml` runs on the head branch. The branch probe
sees only `pull_request`-triggered `fullsend.yaml` runs; comment-triggered
`/fs-fix` runs also carry `head_branch: main` and are not
visible to it. Both dispatch paths also treat a Bot-authored fullsend status
comment on the pull request that has not reached the terminal state as an
in-flight run. Fullsend posts one status comment per agent run when it
starts. On completion it usually edits that comment in place to add the
`<!-- fullsend:status:terminal -->` marker. When other discussion has pushed
the start comment down the timeline, it posts the completion as a new
comment, and its post-job reconciler marks the start comment terminal at
job end. A non-terminal status comment therefore means a run is in flight,
whatever the event that triggered it. This status-comment
check is the only guard that sees comment-triggered `/fs-fix` runs, and a
human-authored comment quoting the markers does not satisfy it. The check
relies on `status_notifications.comment.start: enabled` in
`.fullsend/config.yaml`; with `disabled` no non-terminal status comment is
posted and the check cannot match. The trust boundary is the Bot account
type: any Bot-authored comment carrying the marker counts, so the guard
trusts the repository's installed-app review, the same model as the
handoff cap. An unexpected skip can be diagnosed from the pull request
comments (look for a non-terminal `<!-- fullsend:agent-status:… -->`
comment) and resolved by deleting an orphaned or forged status comment.
The check runs at scan or prepare time. A run that starts after the check
but before the fix harness starts is not seen by any guard; that window is
accepted, and the worst case is a duplicate run whose push is rejected. The
run-name probe is how a router-dispatched fix run for
the same pull request is detected; it serializes the pair together with
the caller's queueing group and the router's marker. Same-pull-request
serialization has two layers. The `conflict-dispatch.yaml` caller's own
concurrency group for one pull request queues a new run behind the running
one (`cancel-in-progress: false`). The reusable workflow's per-(agent,
status_number) harness-run group is last-wins and is not configurable here.
The router's marker comment is what stops a repeat dispatch for the same
pair; same-pair serialization
relies on the run-name probe, the queueing group, and the marker. The router
requests a dispatch
only when both guards pass, and only for a pull request whose `mergeable` is
`CONFLICTING`; a merge-commit-only actionable pull request gets labels and
the router comment but no dispatch.

`conflict-dispatch.yaml` runs only on `workflow_dispatch` from `main`, with
only a `pr_number` input. It has no checkout and no App token in any native
job. Fullsend mints inside the reusable-dispatch call, mirroring the
coordinator caller. Its `prepare` job skips the dispatch on any failed
check. The pull request is not open, the head branch is not `agent/*`, the
pull request comes from a fork, `mergeable` is not `CONFLICTING`, the
`merge-conflict` label is missing, the handoff cap is reached, `FIX_HANDOFF_CAP`
is not a plain positive integer (a skip here, not an error), an in-flight
fullsend run exists, or an active fix run exists. In all these cases the
job prints a notice and dispatches nothing.
A malformed `pr_number` fails the run.

The dispatch starts the `conflict-fix` agent
(`.fullsend/harness/conflict-fix.yaml`, `agent: agents/conflict-fix.md`).
The harness composes the pinned upstream
`fix.yaml` base and replaces `pre_script` with `scripts/pre-conflict-fix.sh`.
That script builds a fresh clone of the pull request head branch with full
history, moves it into place at `${GITHUB_WORKSPACE}/target-repo`, and hands
off to `pre-fix-branch-sync.sh`. The branch-sync gate still applies: a
conflict in a governed path stops the run before the agent starts, and
nothing is pushed, unless the gate reconciles a governed path that the pull
request leaves untouched (see above). The agent rebases onto the base
branch and resolves the conflict outside governed paths. The upstream
`post-fix.sh` then pushes the branch. The agent's rebase rewrote history,
so the plain push is rejected and the retry pushes with
`--force-with-lease`.

Failure behavior: if the App secrets are absent, the dispatch is skipped with
a notice (labels and comments are still applied). If the dispatch token mint
fails, the run continues with dispatch disabled (an error annotation is
printed); labels and comments are still applied. The mint is skipped on a
`pull_request` `closed` event, and cleanup runs on `GITHUB_TOKEN` alone.
If the run-list lookup fails, the dispatch is skipped with a warning and no
fix run is requested; labels and comments are still applied. If the dispatch
API call fails, the router run fails and no marker comment is posted, so a
later scan can retry. If the dispatched workflow's `prepare` job skips
(transient or deterministic), the pair still carries the marker and no
harness run starts. If the dispatch API call succeeded but the marker
comment post failed, the router run fails; a later scan may dispatch the
same pair again. The router posts no second dispatch request for a pair
whose marker comment exists. If the harness run fails, the failure is
visible as a failed `conflict-dispatch` workflow run. Re-dispatch a pair
manually with `gh workflow run conflict-dispatch.yaml -f pr_number=N` when
needed. A manual re-dispatch is still subject to the
in-flight guard: if a status comment
is left in a non-terminal state after its run ended (for example the job
was cancelled before the post-job reconciler could finalize it), the guard
keeps blocking until the orphan is resolved. Fullsend's post-job reconciler
normally finalizes such orphans to `Interrupted` with the terminal marker
automatically. If one persists, confirm from `gh run view <run-id>` that
the owning run is over, delete the orphaned status comment on the pull
request, and re-dispatch.

## Human fix-iteration cap override (#548)

The pinned upstream `scripts/pre-fix.sh` stops a human `/fs-fix` request at
`ITERATION_CAP_HUMAN`, which defaults to 10. The upstream script does not
count the commits. The pinned upstream `reusable-dispatch.yml` in
`fullsend-ai/fullsend`, pinned by the `uses:` SHA in
`.github/workflows/fullsend.yaml`, counts them with
`.github/scripts/count-fix-commits.jq` and passes the count plus one as
`FIX_ITERATION`. No `with:` input, environment variable, or label in this
repository changes that count. It counts every commit the bot authored,
including merge commits and commits copied from the base branch, so the cap
arrives early.
[fullsend-ai/fullsend#9562](https://github.com/fullsend-ai/fullsend/issues/9562)
tracks only the merge-commit exclusion. No upstream issue tracks the commits
copied from the base branch yet.

`harness/fix.yaml` raises the cap to 20 under `env.runner` and `env.sandbox`.
Fullsend passes `env.runner` to host-side pre-scripts and keeps `env.sandbox`
in the sandbox, so the override must appear in both. The upstream script
enforces the cap, and the fix agent reads the sandbox value when it tells a
maintainer how many attempts remain. The bot cap stays at the upstream
default of 5.

The override hides the counting defect. Remove it when the upstream counter
excludes merge commits and commits copied from the base branch, and this
repository upgrades the Fullsend pin. If either exclusion is still missing on
2027-03-01, review by that date whether to keep or remove the override. On
every pin bump, re-check that `pre-fix.sh` still reads
`ITERATION_CAP_HUMAN` from `env.runner`, that the agent still reads the
sandbox value, that `count-fix-commits.jq` excludes both commit classes, and
that the status-comment markers `<!-- fullsend:agent-status:` and
`<!-- fullsend:status:terminal -->` still match the pinned status-comment
contract used by the conflict-dispatch in-flight guard (issue #991).
The post-job reconciler is `internal/cli/reconcilestatus.go` (lines 61-62
describe the markers it matches). The marker constants live at
`internal/statuscomment/statuscomment.go:32` (terminal tag) and
`internal/tracker/tracker.go:165` (agent-status prefix) in
`fullsend-ai/fullsend` at the pinned `reusable-dispatch.yml` commit
`c34159a7bda2872758778b456b6fb9b9e211bd62` (v0.58.0); re-check each
location on every bump.

The override does not unblock a branch that is behind its base and holds a
merge commit between the base and `HEAD`. The branch-sync pre-script refuses
that branch before the cap check. Such a branch needs a manual rebase or
merge. The merge-conflict router labels an `agent/*` pull request in that
state with `merge-conflict` and `needs-human`, so it does not sit unmarked.
The router ignores a pull request on any other head branch. After merge, one
human `/fs-fix` run with 10 to 19 counted commits must pass the cap check; this
proves the raised cap. One bot-triggered run at iteration 6 must stop at the
bot cap; this proves the bot cap. The local tests pin the configuration only.

Editing the harness changes its bytes, so the `harnesses.fix` `sha256` in
`lock.yaml` must be refreshed. `scripts/check_harness_integrity.py` rejects a
stale entry and names the refresh command.
`scripts/test_pre_fix_branch_sync.py` pins both contexts, the value, and the
absence of a bot-cap override in `env.runner`.

## Inherited script pins

Every local harness overlay except `harness/fix.yaml`,
`harness/triage.yaml`, `harness/code.yaml`, and `harness/conflict-fix.yaml`
sets no `pre_script` or `post_script`, so the pinned base harness values
apply. `harness/fix.yaml` and `harness/conflict-fix.yaml` replace the base
`pre_script` with `scripts/pre-fix-branch-sync.sh` and
`scripts/pre-conflict-fix.sh`. The latter hands off to the former; that
branch-sync wrapper runs the pinned upstream script. `harness/triage.yaml` and
`harness/code.yaml` replace it with `scripts/pre-coordinator-guard.sh`; the
guard runs the pinned upstream script itself (see "Status issue guard"). A
local `pre_script` replaces the base value instead of chaining, so a new
pre-script must run the base script itself.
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
lock is hand-assembled; after the first tool refresh, do not hand-edit it.
Then run `python3 scripts/check_harness_integrity.py --online` to verify the
refreshed lock, inherited scripts, and standalone harness pins.

A standalone harness (such as `protobot-coordinator.yaml`) omits `base:` and
defines its own `pre_script`, `post_script`, and runner configuration
(`policy`, `image`, `providers`, `privilege_levels`) directly, distinct
from the overlay inheritance model. On `--write`, the upgrade skill's pin
updater rewrites the standalone harness `image:` digest and `policy:` pin from
`harness/<role>.yaml` and `policies/base.yaml`. Offline, the integrity check
(`scripts/check_harness_integrity.py`) makes no network call and does not
check these pins. With `--online`, or `--online-if-ci` when `CI=true`, the
online integrity check compares them with the pinned `fullsend-ai/agents`
release and reports a stale digest, a stale policy hash, or a policy tag that
differs from the other harness files' `base:` pins.

## Agent definition integrity

Every `.fullsend/agents/*.md` file must be named by at least one harness
file's top-level `agent:` field under `.fullsend/harness/` (issue #814).
`scripts/check_harness_integrity.py` rejects an unreferenced agent
definition outright, since it serves no operational purpose. Today
`.fullsend/agents/` holds four files: `protobot-coordinator.md`,
`code.md` and `fix.md`, and `conflict-fix.md`, named by
`harness/protobot-coordinator.yaml`, `harness/code.yaml`,
`harness/fix.yaml`, and `harness/conflict-fix.yaml`. The `code.md` and
`fix.md` copies reproduce the upstream v0.58.0 agent definitions and add
a "ProtoBot override" section covering non-closing issue references
(issue #384). All four files add the `tools` frontmatter declaration
that `scripts/check_harness_integrity.py` requires and that upstream
omits. Re-sync `code.md` and `fix.md` from upstream when the base pin
moves, then re-apply the provenance comment, the `tools` line, and the
override section, and let the formatter re-wrap.

A harness that declares a local `agent:` must also declare a local
`privilege_levels` block, and that block must declare a recognized
`runtime` privilege level (`read` or `write`, matched case-insensitively).
The offline gate makes no network call, so it cannot resolve
`privilege_levels` inherited from a pinned `base:`; rather than default
to an unrestricted runtime when it cannot determine one, the gate reports a
diagnostic and fails closed. A local block that declares no truthy `runtime`
(for example, only `pre_script` and `post_script`), or whose value is a
YAML falsy or null literal (`false`, `null`, `~`, `none`, `no`, `off`),
is rejected because the runtime cannot be determined. An unrecognized value
(such as `disabled`, `invalid`, or a typo like `raed`) is likewise
rejected with an explicit diagnostic (`expected 'read' or 'write'`).
The other three harness files set `base:` and no local `agent:`
(`retro.yaml`, `review.yaml`, and `triage.yaml`), so this requirement
applies to every harness that declares a local agent:
`harness/protobot-coordinator.yaml` and `harness/conflict-fix.yaml`, and
also `harness/code.yaml` and `harness/fix.yaml` (`runtime: write`). When the
same agent is named by more than one harness, its tools are restricted if
any naming harness resolves `privilege_levels.runtime: read`.

## Coordinator preflight

`harness/protobot-coordinator.yaml` sets `pre_script` to
`scripts/pre-protobot-coordinator.sh` (issue #367), implementing the trusted
preflight from Architecture.md "Appendix C: Coordinator execution
contract" and "Repository-owned coordinator and Fullsend integration". It
runs at `privilege_levels.pre_script: read` and, in order: verifies the
coordinator harness files against a recorded digest pin; verifies caller
`GITHUB_SHA`, the checkout `HEAD`, and the GitHub API's latest `main` commit
all agree; verifies `FULLSEND_COORDINATOR_STATUS_ISSUE` (see "Coordinator
status issue" below); downloads and verifies the latest completed main
evidence run's report; strips persisted Git credentials from the checkout;
and assembles a credential-free snapshot (evidence report, open issues, open
pull requests, live workflow runs, review comments, verified source-ask
exclusions and requirements, and the combined source-ask inventory) for
sandbox upload.
It uses the pre-script output protocol (`FULLSEND_PRESCRIPT_OUTPUT`,
`skipped=true`) to defer -- not fail -- a run that is merely stale or whose
evidence is not ready yet, and fails closed (non-zero exit) only on
integrity or configuration problems. Pure,
network-free verification logic lives in `scripts/verify_harness_digest.py`,
`scripts/verify_evidence_artifact.py`, `scripts/verify_source_exclusions.py`,
and `scripts/verify_source_requirements.py`
so it can be unit tested without a GitHub API double;
`scripts/test_pre_protobot_coordinator.py` exercises the wrapper itself
against a fake `gh` CLI.

Three design decisions this script makes, where the architecture document
leaves an implementation detail open, are documented here rather than in
`Architecture.md` because they are process detail, not specification:

- **Harness digest pin.** Appendix C describes a prototype repository
  recording "the digest of the harness version it runs" on its registered
  agent. ProtoBot is this harness's origin, not a prototype pinning someone
  else's copy. The registered `protobot-coordinator` agent configures a
  `harness_digest` pin in `.fullsend/config.yaml`; the check verifies
  materialized files match the pin and fails closed on mismatch. A
  registered agent may set an optional `harness_digest: "sha256:<hex>"`
  field; when absent the check is a documented no-op (`NO_AGENT` /
  `NO_PIN`) -- the same "nothing pinned to verify" treatment
  `scripts/check_harness_integrity.py` gives an approved standalone harness
  that omits `base:` in offline mode. Every harness file (the harness YAML,
  the agent definition, and the pre/post scripts) must exist and match the
  pin, or the run fails closed. See `scripts/verify_harness_digest.py` for
  the digest format. `--config`, `--repo-root`, `--agent-name`, and the
  harness file paths all default to this repository's own
  `protobot-coordinator` registration, so bare
  `scripts/verify_harness_digest.py --update` re-pins `harness_digest` in
  `.fullsend/config.yaml` after a deliberate harness file change;
  explicit arguments still override these defaults for any other target.
- **Triggering-event authorization** is not done by this script: the fixed
  matrix entry carries the status issue and the real event name in
  `event_type`, not the original GitHub event. The native caller's
  `prepare` job authorizes the triggering actor and fails closed (#371).
- **Staged-state digest and early exit.** The script computes a digest over
  the material parts of the staged snapshot (not the snapshot's own
  generation timestamp) and looks for a marker comment,
  `<!-- protobot-coordinator:state-digest:sha256:<hex> -->`, on the
  coordinator status issue. Markers are accepted from privileged authors
  (`OWNER`, `MEMBER`, `COLLABORATOR`) or the trusted post-script bot
  identity (by default `fullsend-ai-retro[bot]`, `fullsend-ai-coder[bot]`,
  `fullsend-ai[bot]`, or configured via `FULLSEND_COORDINATOR_BOT_LOGIN`).
  A match defers the run without invoking inference (Architecture.md,
  "Repository-owned coordinator and Fullsend integration", item 4 and its
  Notes). Only a write-privileged stage can post that marker; the
  post-script (`scripts/post-protobot-coordinator.sh`, #369) adopts this
  convention and writes the marker comment so subsequent runs with identical
  staged state exit early.

The preflight verifies the configured status issue and stages its number so
the write-privileged post-script and the coordinator agent can honor the
exclusion; it does not itself enforce closure or label exclusions
(#370, #371) -- see the exclusions table below.

### Staged snapshot files

The preflight writes the credential-free snapshot to
`.fullsend-coordinator-snapshot/`:

- `snapshot.json`: Top-level metadata (`main_sha`, `status_issue_number`,
  `generated_at`).
- `evidence-report.json`: The verified evidence report JSON from the latest
  completed main evidence run.
- `open-issues.json`: Open repository issues excluding the coordinator status
  issue (`number`, `title`, `state`, `labels`, `pull_request`).
- `open-pull-requests.json`: Open repository pull requests (`number`, `title`,
  `state`, `head`, `base`, `draft`).
- `live-runs.json`: Active workflow runs in progress or queued (`id`, `name`,
  `head_branch`, `head_sha`, `status`, `conclusion`, `workflow_id`,
  `created_at`, `updated_at`, `html_url`).
- `review-comments.json`: Pull request review comments with author identity
  (`id`, `pull_request_number`, `pull_request_url`, `path`, `line`, `author`,
  `user`, `author_association`, `body`, `created_at`, `updated_at`, `html_url`).
- `source-exclusions.json`: Verified source-ask exclusion claims
  (`source_issue`, `pull_request`, `ask_id`, `ask_text`, `link`, `reviewer`).
  See "Source-ask exclusion verification" below.
- `source-requirements.json`: Verified requirements-mapped source-ask claims
  (`source_issue`, `pull_request`, `ask_id`, `ask_text`, `kind`,
  `requirements`, `verified`, `reason`).
  See "Source-ask requirement verification and source-issue closure" below.
- `source-ask-inventory.json`: EVERY ask discovered from the open and
  merged pull request checklists, with its per-item verdict; consumed by
  admission's source-issue closure pass. Discovery applies no approval
  filter, so an ask on a not-yet-approved open pull request is staged
  too. Not written at all when the merged-pull-request search or any
  discovery or verification leg fails (source-issue closure is then disabled
  for the run). Unlike `source-exclusions.json`, unverified items are
  staged here so closure fails closed.
- `state-digest.txt`: SHA-256 digest over the material snapshot inputs
  (`evidence-report.json`, `open-issues.json`, `open-pull-requests.json`,
  `live-runs.json`, `review-comments.json`, `source-exclusions.json`,
  `source-requirements.json`, `source-ask-inventory.json` when staged,
  `main_sha`, `status_issue`), used for early-exit comparison against the
  status issue's recorded digest marker.

### Source-ask exclusion verification

Architecture.md "Source provenance" requires that every source ask in a
specification pull request's source-ask checklist map to a new or existing
active requirement or to an explicit human-approved exclusion, and that an
exclusion link an explicit GitHub human review or comment identifying the
exact ask and the exclusion: "An author's claim or quoted approval is not
sufficient." Issue #733 defines the checklist convention this preflight
parses, since none existed before it, and adds the verification step.

**Checklist convention.** A specification pull request's source-ask checklist
is a GitHub task list in the pull request body. An item that maps an ask to
an exclusion, rather than to a requirement, names an ask ID, the ask text,
and a link to the GitHub review or comment that approved the exclusion:

```markdown
- [ ] ASK-3: Support bulk import — exclusion: https://github.com/o/r/pull/12#issuecomment-4567
```

The linked URL must be a GitHub review-comment (`#discussion_r<id>`),
issue-comment (`#issuecomment-<id>`, pointing to the claiming pull request
via either `/pull/<pr-number>#issuecomment-<id>` or
`/issues/<pr-number>#issuecomment-<id>`), or review
(`#pullrequestreview-<id>`) permalink. The pull request's own
`Closes`/`Fixes`/`Resolves`/`Related to #<N>` reference supplies the source
issue recorded alongside each of that pull request's exclusion claims. When
multiple references appear, closing keywords take precedence over `Related to`,
and the first matching reference is used under the convention of a single
primary source issue per specification pull request.

**Discovery scope.** The preflight parses every open pull request's body for
exclusion-linked checklist items, not only pull requests it can independently
classify as specification pull requests -- no in-repo path-taxonomy
classifier is available to the preflight today. A checklist item outside a
true specification pull request simply will not correspond to anything the
coordinator agent or post-script treats as an ask.

**Verification.** For each discovered claim, the preflight fetches the linked
review or comment and the linked author's repository permission
(`GET /repos/{owner}/{repo}/collaborators/{username}/permission`) through the
GitHub API, then rejects the claim unless all of the following hold:

- The link resolves to one of the three recognized GitHub permalink shapes
  and points at this repository.
- The link points to the claiming pull request, and the fetched review or
  comment belongs to that pull request.
- The linked review or comment was fetched successfully.
- The linked author's GitHub `user.type` is `User`, not `Bot`.
  `author_association` cannot prove write access, so it is not used here.
- The linked author's repository permission is `admin`, `maintain`, or
  `write`.
- The linked review or comment's text contains the exact ask ID.
- The linked review or comment's text states an exclusion (contains a word
  from a small fixed vocabulary: "exclud", "out of scope", "won't
  implement", "wont implement", "not required", "no requirement") in the
  statement concerning the cited ask ID.

A claim that fails any check is not staged in `source-exclusions.json` and
is logged as a warning; it does not fail the preflight, since one malformed
checklist entry in an unrelated open pull request must not block every
coordinator run. The pure, network-free parsing and verification logic
lives in `scripts/verify_source_exclusions.py` so it can be unit tested
without a GitHub API double, matching the existing split for
`scripts/verify_harness_digest.py` and `scripts/verify_evidence_artifact.py`.

Discovery also spans merged specification pull requests, because an ask can
be approved after its pull request merged. The preflight runs a bounded
GitHub search for merged pull requests whose body mentions ASK-
(`gh api -X GET search/issues` with `q="repo:<owner>/<repo> is:pr is:merged
ASK- in:body"`, dynamically bounded with
`merged:>=<oldest open source issue creation date>`
(`merged:>=${open_issues_min_date}`) when open source issues exist,
`per_page=100`). A malformed `created_at` on any single open issue is
skipped when computing the oldest date; if the computation itself fails,
the preflight logs a warning and does not run the merged-PR search at all
(source-issue closure is disabled for that run, the same as when the
merged-PR search itself fails). Because the bound is pinned to the oldest
currently open source issue, a long-lived open issue keeps the query
window broad; the search warns if pagination reaches 8 pages and fails
closed if it hits the 10-page (1,000-result) GitHub Search API cap. The
combined open+merged list feeds the exclusion discovery. The requirements
discovery consumes the
merged list for verification (a requirements claim carries no human-approval
artifact, so an open pull request's attacker-controlled body must not
attribute asks to a source issue; the merge gate is the authorization for a
merged claim's attribution) and the open list as well, tagged `open_pr`,
only to preserve uncovered asks in the inventory as unverified. If the
search fails, the preflight logs a warning and stages no source-ask
inventory at all; source-issue closure is then disabled for that run
(admission fails closed), and the run itself still succeeds. The same is
true when exclusion or requirement discovery or verification fails this
run.

### Source-ask requirement verification and source-issue closure

Architecture.md "Source provenance" and the "Completion and closure"
section require that a source issue closes only when every approved ask is
adequately implemented on current main, or is covered by an exclusion verified
by trusted preflight. REQ-COORD-00024 (keep the source issue open while an
approved ask is unverified) and REQ-COORD-00034 (close it once every approved
ask is verified) implement that rule. Issue #983 groups the coordinator
requirements REQ-COORD-00022, REQ-COORD-00023, REQ-COORD-00024, and
REQ-COORD-00034; this section covers the source-issue pair.

**Checklist convention.** A requirements-mapped checklist item uses the same
line shape as the exclusion form, with the keyword `requirements:` (the
singular `requirement:` is also accepted). The ask text is captured up to
the last marker on the line, so it may itself contain an em dash followed by
a marker-shaped word. One em dash, hyphen, or run of hyphens MUST separate
the ask text from the marker. Lines may carry optional indentation and
optional blockquoting, so nested checklist items are recognized too:

```markdown
- [ ] ASK-2: Add bulk export — requirements: REQ-COORD-00022, REQ-COORD-00023
```

IDs are split on commas and/or whitespace and upper-cased. A token that does
not match the requirement-record ID shape is recorded as malformed and fails
that item's verification loudly; an item naming no usable ID at all is also
unverified. Exclusion-mapped lines are not matched by this check.

**Discovery scope.** Discovery parses merged pull requests whose body
mentions ASK- (the bounded search above) for verification, and the open
pull request list as well, tagged `open_pr`, only to preserve uncovered
asks in the inventory as unverified -- an open specification pull request
carrying an approved-but-unmapped ask must withhold closure
(REQ-COORD-00024). Unlike exclusion claims, a requirements-mapped claim
carries no human-approval artifact -- the only authority behind
attributing an ask to a source issue is the claimant's own PR body -- so
open-PR candidates are never verified, whatever the evidence report says.

**Accepted residual risk.** A merged pull request's body is editable
after the merge with no new review, approval, or CI re-run, and GitHub
does not report issue or pull request body edits through the issue
events API or the timeline API, so a claim in a merged body cannot be
bound to the state at merge time. The maintainer accepts this residual
risk (2026-12-11, under review discussion): the repository's merge gate
is trusted to have authorized the claim as merged, and the independent
reviewer's adequacy review of the specification pull request is the
remaining control on mapping fidelity. The closing decision must not
rest on attacker-controlled open-PR text, which is why open-PR
candidates are never verified. Exclusion discovery keeps the combined
open+merged list because each exclusion claim is authorized by a verified
human approval.

**Verification semantics.** An ask counts as verified when EVERY requirement
ID it names is `passing` in a `complete` latest-main evidence report -- the
same report the preflight stages as `evidence-report.json`. A failing,
missing, or skipped per-requirement status, an incomplete or absent report,
malformed tokens, or a well-formed but otherwise unknown ID all mean the ask
is not verified; the closure decision fails closed. The coordinator agent's
own assertion that an ask is satisfied is never consulted -- only the staged
evidence report is. No per-ask reviewer comment is required for this
mechanical check; reviewer adequacy links (from the staged review comments
naming the source issue, or posted on an ask's own pull request and naming
that ask ID) ride along in the closure comment.

**Staged files.** The preflight writes `source-requirements.json` (the
verified requirements-mapped asks, same entry shape as the inventory) and
`source-ask-inventory.json` (EVERY discovered ask of both kinds --
`kind: "exclusion" | "requirements"` -- each with `verified: true|false`
and a `reason` string, empty when verified).
`source-exclusions.json` still stages verified exclusions only, unchanged.
The inventory is what admission's source-issue closure pass consumes: unverified
items must be visible to it, unlike the agent-facing verified lists, so a
source issue closes only when every inventory entry naming it is verified.

**Closure behavior.** `scripts/coordinator_admission.py` groups the
inventory by source issue. Source issues are open, non-pull-request,
non-status issues. An issue that is ALSO managed (carries coordination
labels or is assignment-active) is not source-closed -- managed closure rules
apply. An issue named in this run's `--skip-issue` set is never source-closed
this run, and an unsettled source issue (live run or open pull request
linked via the `agent/<N>-` or `issue/<N>-` branch convention) defers
closure, the same machinery completion closure uses. A source issue with an
unverified ask stays open with a note; agent assertions do not authorize
closure. A missing inventory disables source-issue closure for the run and
is noted; it never blocks the run, and managed-issue completion closure
still applies. A malformed inventory, or an inventory entry that cannot be
attributed to a source issue, is noted and withholds every adequacy-asserting
closure candidate -- `completion` and `source-completion` alike;
retirement-style closures (`supersede`, `repair-fold`) still apply. An
unverified ask attributed to a managed issue likewise withholds that issue's
completion closure. A verified source issue emits a closure
candidate with reason `source-completion`, which the post-script applies
exactly like `completion`: state_reason=`completed`, coordination labels
cleared, `assignment-active` deleted, and a closure comment recording the
evaluated main SHA, the commit checks link, and the reviewer adequacy links.

The pure, network-free parsing and verification logic lives in
`scripts/verify_source_requirements.py` so it can be unit tested without a
GitHub API double, matching the exclusion verifier. The registered
`protobot-coordinator` agent's `harness_digest` pin in `.fullsend/config.yaml`
covers the harness file set (the harness YAML, the agent definition, and the
pre/post scripts) and was recomputed when these scripts changed.

## Coordinator post-processing

`harness/protobot-coordinator.yaml` sets `post_script` to
`scripts/post-protobot-coordinator.sh` (issue #369), implementing the trusted
post-processing from Architecture.md "Repository-owned coordinator and
Fullsend integration" and "Completion and closure". It runs at
`privilege_levels.post_script: write` and, in order: verifies a
write-privileged GitHub token and the staged proposal
(`$FULLSEND_OUTPUT_DIR/agent-result.json`) and snapshot
(`.fullsend-coordinator-snapshot/`) are present; re-verifies the coordinator
status issue live, independent of what the pre-script already staged; validates
the proposal
against its strict schema
(`scripts/validate_coordinator_proposal.py`), applying zero
proposal-driven mutations (admission and the bounded re-dispatch pass
still run and may write labels and marker comments) on failure; runs
the proposal-independent admission wrapper
(`scripts/coordinator_admission.py`, "Coordinator admission and red-main
repair" below) over the staged snapshot alone, initializing each admitted
managed issue's retry marker comment (zeroed counts,
`scripts/coordinator_redispatch.py`; if that initialization fails, the
failure is recorded in the run summary ('API verification failures') and
the bounded pass initializes the marker on a later run); runs the bounded
re-dispatch and
escalation wrapper (`scripts/coordinator_redispatch.py`) over the staged
snapshot and live API state -- resetting retry counts on human intervention,
re-dispatching failed or no-PR-untested coder runs within their
per-bucket caps (reapplying `ready-to-code`); the dispatched coder run is
identified from the `fullsend:agent-status:<run-id>` status comment the
runner posts on the issue (authored by `fullsend-ai-coder[bot]`), and the
run is then fetched by id (production runs are `head_branch: main`,
`event: issue_comment`). The comment contract relies on
`status_notifications.comment.start: enabled` in `.fullsend/config.yaml`;
with `disabled` no agent-status comment is posted and the discovery
cannot match. Liveness is a non-terminal coder status comment
or a live `fullsend` run on the issue's branch; linked pull requests for
classification must be authored by the trusted coder identity, and an open
pull request holds the guard only when authored by the trusted coder
identity or a repository owner, member, or collaborator (author_association
OWNER/MEMBER/COLLABORATOR). Initializing a missing retry
marker for a pre-marker admitted issue happens in place of escalating.
This diverges from REQ-COORD-00046 as written; tracked in issue #1310.
The wrapper also escalates to `needs-human` at a cap or on an unreadable
marker -- deferring the whole re-dispatch batch if main advanced; runs the
deterministic wrapper
(`scripts/coordinator_mutations.py`) to check preconditions (status issue
exclusion, requirement references against the staged evidence report, scope
overlap within the proposal and against existing managed issues,
current-evidence gap-accounting completeness, and the queued-only rewrite rule)
over the already-staged snapshot and build an ordered mutation plan, again
applying zero mutations on any precondition failure; applies the plan's issue
mutations through a GitHub API helper hard-restricted to issue endpoints,
refusing any pull request write; and, for each closure candidate, re-verifies
current main HEAD and every replacement issue live immediately before
closing, deferring instead of closing on any mismatch, and posts a closure
comment recording the evaluated commit, the commit checks link, and any
reviewer adequacy links. It finishes by posting one status-issue summary
comment carrying the `<!-- protobot-coordinator:state-digest:sha256:<hex> -->`
marker the pre-script's early-exit check looks for ("Staged-state digest and
early exit" above), closing that documented convention's loop (a pre-apply
deferral when main advances or fails verification skips the summary comment
so stale state is not marked evaluated). Pure,
network-free validation and planning logic lives in
`scripts/validate_coordinator_proposal.py` and
`scripts/coordinator_mutations.py`, and `scripts/coordinator_redispatch.py`
so it can be unit tested without a GitHub
API double; `scripts/test_post_protobot_coordinator.py` exercises the wrapper
itself against a fake `gh` CLI, following the same pattern
`scripts/test_pre_protobot_coordinator.py` uses for the sibling pre-script.

Three scope decisions this script makes, where the architecture document
leaves implementation details open, are documented here rather than in
`Architecture.md` because they are process details, not specification:

1. The coordinator agent definition (`agents/protobot-coordinator.md`,
   "Non-goals") is planning-only and never proposes closing a managed issue
   for _completion_ -- only `supersede` carries an implied closure, once its
   replacement issues exist. `scripts/coordinator_mutations.py` therefore
   implements the closure _mechanics_ (HEAD recheck, settled check,
   evaluated-SHA/evidence/reviewer-link comment) completely and applies them
   to the one case the current proposal schema supports end to end for a
   coordinator-agent proposal: `supersede`. Full evidence-driven completion
   closure (Architecture.md, "Completion and closure": "A managed issue
   closes only when every still-active scoped requirement has adequate
   tests"; REQ-COORD-00022, REQ-COORD-00023) evaluates the scope of
   `assignment-active` issues. The proposal schema `requirements` fields carry
   only new scope for a queued/new issue, never the evaluated scope of an
   assignment-active issue; no proposal action is a completion closure and
   `update`/`split`/`combine`/`supersede` reject assignment-active targets --
   that, not missing scope, is why the proposal path never closes for
   completion. `scripts/coordinator_admission.py`
   (issue #370) already parses that body scope independently of any
   proposal (using the staged `open-issues.json` snapshot's `body` field),
   so it implements completion closure for `assignment-active` issues,
   reusing `coordinator_mutations.py`'s settled check and the post-script's
   shared closure-comment mechanics with its own `reason: "completion"`
   closure candidates -- see that module's docstring, "Evidence-driven
   completion closure", for the scope decision. A `queued` issue only
   becomes a completion candidate once admission's ordinary dispatch makes
   it `assignment-active`.
2. Admission and dispatch (`assignment-active`, `ready-to-code`) are
   implemented by a separate, proposal-independent wrapper,
   `scripts/coordinator_admission.py` (issue #370), described in
   "Coordinator admission and red-main repair" below.
3. For `relabel` proposals, scope fields (`intent`, `requirements`,
   `dependencies`, `evidence_links`) must be omitted entirely rather than
   echoed unchanged: `scripts/validate_coordinator_proposal.py` validates
   proposal shape only and never reads the staged snapshot, so nothing
   cross-checks an echoed field against the issue's existing body; requiring
   omission avoids accepting drifted scope on a label-only action.

## Coordinator admission and red-main repair

`scripts/coordinator_admission.py` (issue #370) implements [Scoped parallel
admission and assignment
lifetime](../Architecture.md#scoped-parallel-admission-and-assignment-lifetime).
The post-script runs it unconditionally, right after the live status-issue
check and the schema-validation pass, so it still runs when this run's
coordinator proposal is empty or invalid -- admission acts on the staged
GitHub state alone, never on the proposal's contents. The proposal's skip
list (issue numbers the proposal targets) is read only after the proposal
passes schema validation, so a schema-invalid proposal cannot suppress
admission. Pure, network-free
planning logic lives in `scripts/coordinator_admission.py` and
`scripts/parse_managed_issue_scope.py` so it is unit-testable without a
GitHub API double, the same convention `scripts/coordinator_mutations.py`
uses; `scripts/test_post_protobot_coordinator.py`'s
`CoordinatorAdmissionIntegrationTests` exercise it through the real
post-script against the fake `gh` CLI.

In order, each run:

1. Parses every open, non-pull-request, non-status issue carrying a
   coordination label (`queued`, `ready-to-code`, `needs-replan`,
   `superseded`) or `assignment-active` into a managed issue's
   requirement/dependency scope, from the `body` the pre-script now stages
   (`scripts/parse_managed_issue_scope.py`, reading the same
   `Requirements:`/`Dependencies:` convention
   `scripts/coordinator_mutations.py`'s `_issue_body` renders). An issue
   with no body or no valid `Requirements:` line (requirement IDs are held
   to `REQUIREMENT_ID_PATTERN`) stays in the dependency graph but is never
   dispatched and claims nothing; an `assignment-active` issue in that
   state fails closed -- ordinary dispatch and red-main repair intake halt
   until a human repairs its body.
2. Detects dependency cycles among those issues and relabels every cycle
   member `needs-replan` (skipping one already so labeled, to avoid
   re-commenting every run while the cycle persists, and skipping one the
   proposal already targets).
3. Evaluates evidence-driven completion closure for `assignment-active`
   issues: when every requirement ID parsed from an issue's body has
   `passing` status in the latest complete main evidence report, and the
   issue is settled (no open pull request or live run linked to it, or when
   settledness cannot be confirmed from the staged snapshot), and no
   unverified source-ask is attributed to it in the staged source-ask
   inventory, it
   becomes a closure candidate (`reason: "completion"`), deferring an
   unsettled candidate; excludes `repair-assignment` issues, cyclic issues,
   `needs-replan` issues, `superseded` issues, and issues targeted by this
   run's validated proposal (proposal-skipped; an issue the run validated
   proposal targets is never a completion candidate), and an unusable
   inventory (malformed or unattributable) withholds every candidate. This
   pass runs before
   red-main repair and ordinary queued admission, independent of whether
   main is red elsewhere, and runs even when ordinary dispatch and red-main
   repair are halted fail-closed by an active assignment with unverifiable
   scope.
4. Evaluates source-issue closure from the staged `source-ask-inventory.json`
   (see "Source-ask requirement verification and source-issue closure"
   above): a source issue (open, non-pull-request, non-status, not also
   managed, not targeted by this run's validated proposal) whose every
   approved ask is verified becomes a closure candidate
   (`reason: "source-completion"`), deferring an unsettled candidate; an
   unverified ask keeps the issue open. A missing inventory disables this
   pass for the run (fail closed) while completion closure proceeds; a
   malformed or unattributable inventory additionally withholds every
   `completion` candidate, and an unverified ask attributed to a managed
   issue withholds that issue's completion closure.
5. If the latest main evidence report is complete and names failing
   requirement IDs, halts ordinary dispatch entirely and maintains one
   `repair-assignment`-labeled managed issue covering them: any existing
   `assignment-active` issue holding a now-failing requirement is paused
   `needs-replan` (keeping `assignment-active` as the scope reservation),
   and, once it is settled (no open pull request or live run linked to it),
   folded into the repair issue through the same `supersede` closure
   mechanics `scripts/coordinator_mutations.py` already applies to
   `closure_candidates`. The repair issue's own scope is rewritten only
   while it is still `queued`, never while it is itself `assignment-active`,
   and only when it carries the admission marker this module writes into its
   own repair issues (a `repair-assignment`-labeled issue without the
   marker is reported as a conflict and left untouched). A repair issue the
   proposal already targets receives no admission mutations at all.
6. Otherwise (main evidence is green, or unknown/incomplete), admits
   eligible `queued` issues: an issue is skipped if it is cyclic, if a
   dependency is still open and managed (including one
   targeted by this run's proposal), or if any of its
   requirement IDs is already held by an existing `assignment-active`
   issue, whether or not that issue carries a coordination label
   (including one admitted earlier in the same pass, in ascending
   issue-number order) -- "at most one active assignment holds any
   requirement ID" from the architecture. An admitted issue receives both
   `assignment-active` and the coordination label `ready-to-code` in one
   `admit_issue` mutation, applied through the same restricted
   `gh_issue_api`/`set_coordination_label` helpers the rest of the
   post-script's issue mutations use; admission also initializes the
   issue's retry marker comment (zeroed `preflight_retry_count` and
   `no_pr_retry_count`, `scripts/coordinator_redispatch.py`) unless a
   trusted marker already exists, so the bounded re-dispatch and
   escalation pass reads a marker from the first run after admission.

Issue numbers this run's coordinator proposal already targets
(`managed_issue_proposals[].issue`/`.source_issues[]`) are kept in the
admission dependency graph (they still block dependents, lie on cycles,
and claim their active assignments' requirement IDs) but receive no
admission mutations -- cycle relabels, dispatch, fold, or repair-issue
rewrite or dispatch -- with one exception: the red-main pause
(`needs-replan`) is still applied to a skipped active assignment holding a
failing requirement. The skip list is read only after the proposal passes
schema validation, so a same-run race between ordinary dispatch and a
proposal-driven rewrite, relabel, or supersede of the same issue cannot
happen, and a schema-invalid proposal cannot suppress admission.

Four scope decisions this module makes, not covered by
`Architecture.md`:

1. The single serialized repair assignment is identified by a dedicated
   `repair-assignment` label _and_ an admission marker this module writes
   into its own repair issues; it is not a `Architecture.md`
   coordination label. A `repair-assignment`-labeled issue without the
   marker is reported as a conflict and never rewritten, dispatched, or
   folded into. If more than one open issue carries both (which correct
   operation never produces), the lowest-numbered one is treated as _the_
   repair issue and the rest are left for a human or a later run, not
   resolved automatically. A stale repair issue the run notices once main
   evidence is green or unknown is reported in the run's notes and is
   never auto-closed; retirement is a human decision (close it as
   superseded by the merged fix, or let the ordinary supersede flow close
   it).
2. While a repair issue is `assignment-active`, newly-failing requirement
   IDs that appear are not folded into its live scope -- the same
   queued-only rewrite rule applies here as everywhere else. They remain
   uncovered by any assignment until the active repair settles; ordinary
   dispatch stays halted in the meantime because main is still red, so this
   never admits conflicting work.
3. Evidence-driven completion closure (evaluating whether all scoped
   requirements pass on main and emitting `reason: "completion"` closure
   candidates for settled issues) considers only `assignment-active` issues,
   excluding `repair-assignment` issues (retirement is a human decision),
   deferring to the staged source-ask inventory (an unverified ask
   attributed to the issue, or an unusable inventory, withholds the
   candidate; see "Source-ask requirement verification and source-issue
   closure"), cyclic issues, `needs-replan` issues, `superseded` issues
   (already
   flagged for replanning or superseded; auto-closing as completed would
   conflict with or bypass that review), and issues targeted by this run's
   validated proposal (proposal-skipped, never a completion candidate);
   requires verifiable, non-empty requirement scope (an unparseable or empty
   scope is never a candidate); and defers unsettled candidates (open pull
   request or live run linked, or when settledness cannot be confirmed from
   the staged snapshot), while a `queued` issue is ordinary dispatch work,
   never a closure candidate. It runs even when dispatch or red-main repair
   is fail-closed halted.
4. Source-issue closure (evaluating whether every approved ask of a source
   issue is verified and emitting `reason: "source-completion"` closure
   candidates) decides from the staged source-ask inventory alone and
   treats unverifiable state as keep-open: a missing inventory disables
   the pass while completion closure proceeds, a malformed or
   unattributable inventory withholds every adequacy-asserting candidate
   (`completion` included), any unverified ask keeps the issue open
   regardless of the coordinator agent's assertions, an unsettled issue
   defers, a managed issue is left to managed closure rules, an issue this
   run's proposal targets is never source-closed, and an all-verified issue
   closes as `completed` (the post-script applies `source-completion`
   exactly like `completion`). The inventory deliberately stages unverified
   asks (unlike the agent-facing verified lists) so this decision fails
   closed.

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
`FULLSEND_COORDINATOR_STATUS_ISSUE`. `scripts/pre-protobot-coordinator.sh`
(see "Coordinator preflight" above) and
`scripts/post-protobot-coordinator.sh` read and enforce it live against the
GitHub API, failing closed when it is missing, malformed, or does not resolve
to an open issue in this repository. The status issue guard reads the same
name only from the runner environment (see "Status issue guard"). The native
caller (`.github/workflows/protobot-coordinator.yaml`) also reads it, requires
an open issue in this repository, and passes `status_number` and
`event_payload.issue.number` in the dispatch payload. The harness maps the
runner's `ISSUE_NUMBER` export to `FULLSEND_COORDINATOR_STATUS_ISSUE` under
`env.runner`, so the scripts read the number the caller validated. Do not
hard-code the number in workflows or scripts.

### Native caller rollout

The caller runs nothing unless the repository variable
`PROTOBOT_COORDINATOR_ENABLED` is `true`, so enabling the coordinator is a
deliberate step taken for the smoke test. The caller triggers on completion
of `CI Workflow` on main and of the `fullsend` shim (which covers coder runs
and unmerged pull request closes, same-repository directly and fork pull
requests through the `fullsend-fork-pr` hand-off), on closed or reopened
issues, on `assignment-active`, `ready-to-code`, and `needs-replan` label
changes, on manual `workflow_dispatch` on main, and on a fixed
15-minute `schedule` (#1274). It has no pull request trigger. The
`prepare` job authorizes the triggering actor (write permission or higher
through the collaborator permission API, a trusted bot (Fullsend bots or
`github-merge-queue[bot]`), or — on `schedule` events only —
`github-actions[bot]` and the standard policy for any other actor) and
fails closed; preflight does not check the trigger. Runs are serialized in one
non-cancelling group: a burst of events does not cancel the running
coordinator, and a newer pending event replaces an older pending event.

### Exclusions

| Exclusion | Status today | Owner |
| --- | --- | --- |
| Triage | Enforced. `TRIAGE_AUTO_CODE: off` stops promotion for every issue; the skip labels stop automatic triage. The triage harness guard also skips a human `/fs-triage`. | this configuration |
| Backlog and prioritization | No in-repo guard. Project #35 auto-add cannot exclude a label, so the issue can reappear in the backlog. Treat it as non-delivery. | accepted limitation |
| `ready-to-code` dispatch | Enforced. The code harness guard skips the issue for a direct label or `/fs-code`, and stops dispatch of a managed issue that fails the assignment scope check (see "Assignment scope guard"). | this configuration |
| `assignment-active` | Enforced by `scripts/coordinator_admission.py` ("Coordinator admission and red-main repair" above): applied only by admission's `admit_issue` mutation, gated on dependency-cycle and requirement-overlap checks; the excluded coordinator status issue is never a candidate. The code harness guard also stops dispatch of a managed issue that fails the assignment scope check at run time (see "Assignment scope guard"). | this configuration |
| Source-issue closure | Enforced: source-issue closure (gated on the staged source-ask inventory covering every approved ask -- each requirement-mapped ask's IDs passing in the complete latest-main evidence report, each exclusion ask human-approved and verified by trusted preflight -- live main-HEAD recheck, and settled state; `scripts/coordinator_admission.py`, `scripts/verify_source_requirements.py`, `scripts/verify_source_exclusions.py`, `.fullsend/scripts/pre-protobot-coordinator.sh`, and `.fullsend/scripts/post-protobot-coordinator.sh`). The caller never closes an issue. It names only the coordinator status issue, as the status target and as `event_payload.issue`. | this configuration |
| Managed-implementation-issue closure | Enforced: `supersede` closure (gated on live main-HEAD recheck, replacement-issue existence, and settled state; `.fullsend/scripts/post-protobot-coordinator.sh`, #369) and evidence-driven completion closure for `assignment-active` issues (gated on verifiable scope, all scoped requirements passing on main, live main-HEAD recheck, settled state, and no unverified source-ask attributed to the issue in the staged source-ask inventory; `scripts/coordinator_admission.py` and `.fullsend/scripts/post-protobot-coordinator.sh`). The caller never closes an issue. It names only the coordinator status issue, as the status target and as `event_payload.issue`. | this configuration |

### Status issue guard

Upstream lets a human `/fs-triage` override the skip labels, and the code
harness has no skip concept. `scripts/pre-coordinator-guard.sh` closes both
gaps. `harness/triage.yaml` and `harness/code.yaml` set it as `pre_script`,
and `COORDINATOR_GUARD_UPSTREAM` in `env.runner` selects `triage` or `code`.
A local `pre_script` replaces the base value, so the guard runs the upstream
`pre-triage.sh` or `pre-code.sh` itself, downloaded from the pinned tag and
checked against a SHA-256 in the script, as `pre-fix-branch-sync.sh` does.
Update `UPSTREAM_TAG` and both digests by hand when the `base:` tag changes.
`scripts/check_harness_integrity.py` compares the tag with both harness `base:`
tags and the digests with the `pre_script` digests in `.fullsend/lock.yaml`,
and with `--online` with the upstream scripts at that tag; the guard is in the
`harness-integrity` hook file pattern. The guard accepts only GitHub issue URLs,
matching the GitHub-only forge in `.fullsend/config.yaml`; a Jira or GitLab
tracker needs the guard extended first, because the local `pre_script` also
replaces the Jira code overlay's.

The guard treats an issue as the status issue when it carries the
`coordinator-status` label, or when its number equals
`FULLSEND_COORDINATOR_STATUS_ISSUE` and the runner environment has it. The
shim does not forward `FULLSEND_COORDINATOR_STATUS_ISSUE` to the runner
today, so the label is the working signal; apply it when you create the
status issue. For a status issue the guard writes `skipped=true` through the
pre-script output protocol before any label change or sandbox creation, so
the run changes no labels and closes nothing. The Fullsend status notifier
still posts one `⏭️ Skipped` completion comment on the issue. The guard fails
closed when the label lookup fails after three attempts, or when it must skip
and the CLI lacks that protocol. The guard needs no `.github/workflows/`
change. The scaffold holds no harness files and no script with the guard's
name, so a scaffold reinstall cannot overwrite the guard or its wiring.

Test it on a scratch issue, never on #705: label the issue
`coordinator-status`, then comment `/fs-triage`, add `ready-to-code`, and
comment `/fs-code`. Each run must end as skipped with no label change, no
closure, and one `⏭️ Skipped` comment. These harness files apply only after
merge, so run this check after the merge and close #710 once it records
skipped runs for `/fs-triage`, `ready-to-code`, and `/fs-code`.

`TRIAGE_SKIP_LABELS` replaces the base value. Re-read the base value when you
upgrade the Fullsend pin.

The remaining pending exclusions are tracked in #371 and #710.

## Assignment scope guard

`scripts/pre-coordinator-guard.sh` also verifies the managed assignment
before a coder sandbox starts (issue #372). The check runs only for
`COORDINATOR_GUARD_UPSTREAM=code` (the code harness), and it runs _before_
the pinned upstream `pre-code.sh`, so a stop never reaches the upstream
script or the sandbox. A stop is a failed run (non-zero) with a reason, not
a `skipped=true` defer. The triage harness never runs these checks. The
upstream script is unchanged, so its input, existing-pull-request, and
sub-issue guards stay in force for every dispatch that passes assignment.
`/fs-code --force` does not bypass the assignment checks; upstream may still
honor `--force` for its own checks.

At the runner an issue is _managed_ when its labels include any of `queued`,
`ready-to-code`, `needs-replan`, `superseded`, or `assignment-active`. An
issue with no such label keeps the current behavior and receives no
assignment checks. A managed issue stops dispatch (exit non-zero, with the
reason in the log) when any of these is true:

- it does not carry `assignment-active`;
- it carries `needs-replan` or `superseded`, even when it still carries
  `assignment-active` (a paused assignment keeps its scope reservation but
  must not receive new dispatch);
- its body does not have exactly one `Requirements:` line, or that line's
  IDs are missing or outside `REQUIREMENT_ID_PATTERN` (parsed with status
  `ok` required, via `scripts/parse_managed_issue_scope.py`; the guard does
  not reimplement the pattern);
- an open pull request or a live (`in_progress` or `queued`) workflow run
  exists whose head branch matches `^(agent|issue)/<issue-number>-` and
  whose head repository is this repository (compared case-insensitively; a
  fork PR, a fork run, or an entry with a null head repository does not
  link). The run that executes the guard itself (`GITHUB_RUN_ID`) is
  ignored, so a run on the same branch does not stop itself.

Every GitHub API read in these checks (labels, body, pull requests, runs)
fails closed after `GH_API_ATTEMPTS` attempts (retry pause `LABEL_LOOKUP_DELAY`,
default 2 seconds, applied to all API reads),
with a clear reason in the log; the labels read is cross-checked
against the issue's label count (the returned names must account for
every label the issue reports, for the empty and the non-empty read
alike) and fails closed on a mismatch. The guard
does not log issue bodies, tokens,
or raw unbounded values. No `.github/workflows/` change is needed; the
pre-script is repository-owned and runs on the Fullsend runner. Fullsend may
materialize or copy the pre-script outside the checkout, so the guard
resolves `scripts/parse_managed_issue_scope.py` from the first existing
candidate: `$REPO_DIR/scripts/`, then the target checkout
(`${CI_PROJECT_DIR:-${GITHUB_WORKSPACE}}/target-repo/scripts/`), the path
relative to the guard script, `${CI_PROJECT_DIR:-${GITHUB_WORKSPACE}}/scripts/`,
then the working directory; if none exists, or `python3` is not available,
the dispatch stops.

**Trust assumption.** The gate trusts label writes. The coordinator (App
token) is the intended writer of the managed label set, and the gate cannot
distinguish a coordinator-applied `assignment-active` from one applied by
another actor with issue-write permission on the repository.

**Deliberate difference from admission.** The coordinator's
`check_settled_status` does not apply the same-repo fork filter, so a fork
PR can keep an issue unsettled for closure while not blocking dispatch;
this guard's filter prevents outsider denial of service (a fork branch named
`agent/<N>-` or `issue/<N>-` cannot stop all dispatch for issue N).

**Operational prerequisite:** the repository must have the `assignment-active`
label. Admission (`scripts/coordinator_admission.py`) cannot hold the scope
reservation and this guard stops every managed dispatch until it exists. A
fresh template instance must also create the `queued`, `needs-replan`, and
`superseded` coordination labels before managed dispatch.

**Post-merge verification (required before #372 closes).** On a scratch
issue, never on the coordinator status issue:

1. Stop case: label the issue `queued` (no `assignment-active`) and comment
   `/fs-code`. Create `queued` first if the repository does not have it. The
   run must fail before the coder sandbox starts and report why (the missing
   `assignment-active` label).
2. Pass case: first add a valid `Requirements:` line to the issue body
   (for example `Requirements: REQ-FOO-00001`), then add the
   `assignment-active` label, then comment `/fs-code` again. The run must
   pass the pre-script and reach the coder sandbox. Keep this order:
   admission can apply `needs-replan` when it runs while the label exists
   but the body is still invalid, so the label must go on only after the
   `Requirements:` line is valid.
3. Cleanup: after the pass run and any linked PR or run settle, remove
   the scratch issue's assignment labels (`assignment-active`, `queued`,
   `ready-to-code`) or close the scratch issue, so its fake requirement
   ID no longer reserves scope.

Record the two run results and the cleanup on #372, as #710 required
for the status issue guard. These harness files apply only after merge,
so run this check after the merge.

**Deliberate limitation.** Issue-triggered Fullsend runs have
`head_branch: main`, so live-run detection uses the branch convention only.
A coder's opened pull request is the durable link; the runner does not
attribute a run to an issue by any other means (decided with the user;
branch pattern only).
