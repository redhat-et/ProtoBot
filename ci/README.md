# CI tasks

The `ci/` directory holds the repository check task definitions (`ci/Makefile`
and `ci/run.py`). The workflow files under `.github/workflows/` are thin event
bindings that delegate to these tasks. Run every target from the repository
root:

```text
make -f ci/Makefile TARGET
```

## Targets

| Target | Purpose |
| --- | --- |
| `help` | List the targets and environment variables. This is the default target. |
| `classify` | Print changed paths grouped by taxonomy class. Exit 1 on a mixed diff. |
| `profile` | Print the check profile and write `GITHUB_OUTPUT` when set. Exit 1 on a mixed diff. |
| `lint` | Run `scripts/lint.py --all-files --online-if-ci`. |
| `validate` | Run `scripts/check_spec_validator.py`. |
| `test` | Run `scripts/run_gherkin_tests.py`. |
| `evidence` | Run `scripts/generate_evidence_report.py`. |
| `rehearse-gate` | Run `scripts/check_gate_invariant.py`, then `scripts/rehearse_gate.py`. |
| `discover` | Run `scripts/discover_go_modules.py` and publish the module matrix. |
| `go-module` | Run the shared checks for the module named by `PROTOBOT_GO_MODULE`. |
| `aggregate` | Evaluate the `ci-success` aggregate gate from a trusted checkout using `NEEDS_JSON`, the profile, and the event. |
| `non-closing` | Reject closing issue references in the pull-request title, body, and commit messages. See [Non-closing references](#non-closing-references) for exit codes. |
| `run-specification` | Run `lint` and `validate`. |
| `run-implementation` | Run `lint`, `validate`, and `evidence`. |

The `classify` and `profile` targets run the shared `split-gate` CLI
(`validator/cmd/split-gate`). That CLI uses `validator/internal/taxonomy` and
`validator/internal/splitgate` to group changed paths into Specification-class,
Process-class, and Implementation-class paths and select the check profile.

## Environment

| Variable | Targets | Purpose | Default |
| --- | --- | --- | --- |
| `PROTOBOT_SPLIT_GATE_BASE` | `classify`, `profile`, `non-closing` | Primary comparison base override. | Unset |
| `GITHUB_BASE_SHA` | `classify`, `profile`, `lint`, `validate`, `non-closing` | Fallback comparison base. | Unset |
| `GITHUB_EVENT_NAME` | `classify`, `profile`, `non-closing` | Event that determines pull-request merge-commit isolation on pull request / merge group events as well as batch evaluation (`--batch`) on push events (`classify`, `profile`) and, for `non-closing`, whether the run checks the pull request, requires `PR_TITLE`, or only prints a notice and exits 0. | Unset |
| `PR_TITLE` | `non-closing` | Pull-request title. Required for a `pull_request` run. | Unset |
| `PR_BODY` | `non-closing` | Pull-request body. May be absent; treated as empty. | Unset |
| `COMMIT_MESSAGES` | `non-closing` | JSON array of commit messages. Overrides the git range when set to a non-blank string. An empty JSON array is a configuration error (exit 2). | Unset |
| `GHERKIN_REPORT` | `test` | Output path for `--out`. | Unset (stdout) |
| `EVIDENCE_REPORT` | `evidence` | Output path for `--out`. | `evidence-report.json` |
| `GATE_PYTHON` | `rehearse-gate` | Python executable for the invariant check and the `--python` override. | Unset |
| `GATE_PRE_COMMIT` | `rehearse-gate` | `pre-commit` executable for the `--pre-commit` override. | Unset |
| `PROTOBOT_GO_MODULE` | `go-module` | Module directory for the shared Go checks. | Required |
| `PROFILE` | `aggregate` | Check profile from the `split-gate` job output. | Unset |
| `REF` | `aggregate` | Workflow ref, for the tag, new-branch, and default-branch checks. | Unset |
| `DEFAULT_BRANCH` | `aggregate` | Repository default branch name. | Unset |
| `EVENT_NAME` | `aggregate` | Name of the event that triggered the workflow. | Unset |
| `BEFORE` | `aggregate` | Previous tip for a push event. The zero SHA when the push creates the branch. | Unset |
| `NEEDS_JSON` | `aggregate` | JSON object from `${{ toJSON(needs) }}`. | Required |
| `PYTHON` | All except `help` | Python interpreter that runs `ci/run.py`. | `python3` |

`PROTOBOT_SPLIT_GATE_BASE` overrides `GITHUB_BASE_SHA` for `classify`,
`profile`, and `non-closing`. Outside CI, when both variables are unset,
`classify`, `profile`, and `non-closing` use `scripts/git_base.py` to
resolve a comparison base. When no comparison base resolves, they fail
closed with exit status 2. They never compare a tree with itself silently.
For `non-closing` this holds only when `COMMIT_MESSAGES` does not
supply the messages; that variable replaces the git range, and with it
the base resolution.

`GATE_PYTHON` and `GATE_PRE_COMMIT` are unset by default. The `rehearse-gate`
task then runs the invariant check with the resolved `python3` and lets
`scripts/rehearse_gate.py` build its pinned virtual environment. Set one or
both variables to use an existing toolchain.

## Non-closing references

The `non-closing` target runs the deterministic template checker from
ProtoBotV2.md ("Completion and closure"). It scans the pull-request
title, the pull-request body, and the commit messages that feed the
default-branch merge commit, and rejects any of GitHub's nine closing
keywords (`close`, `closes`, `closed`, `fix`, `fixes`, `fixed`,
`resolve`, `resolves`, `resolved`, any letter case, with or without a
colon, with optional surrounding whitespace — no whitespace at all is
also accepted, so `fixes#1` is rejected) followed by a reference
(`#12`, `GH-12`, `owner/repo#12`, or a GitHub issue or pull-request
URL on any host). There is no code-span or fenced-block exemption.
Before matching, every line ending becomes a line feed, every remaining
Unicode space becomes an ASCII space, and every invisible format
character (such as a zero-width space) is dropped. Each field is matched
across three passes: once on the raw normalized text, once on a
merge-preserving rendered approximation (Markdown inline links reduced to
their text, `<url>` autolinks reduced to the bare URL, HTML tags and comments
removed whole, entities unescaped, emphasis and code punctuation removed),
and once on a boundary-preserving rendered approximation that inserts
separators when removing tags. The rendered passes catch references hidden
behind markup or entities, which the raw pass cannot see. Non-closing
references, such as `related to #1`, `issue #1`, or `refs #1`, pass
cleanly, as does a keyword with no following reference.

On a `pull_request` or `merge_group` event the checker requires
`PR_TITLE` (for `pull_request`) and scans the fields; absent `PR_BODY`
is treated as empty. On any other event it prints a notice and exits 0.
When `GITHUB_EVENT_NAME` is unset the task behaves like a local run: it
still scans the git range. When `COMMIT_MESSAGES` is set to a
non-blank string it must be a non-empty JSON array of strings and
overrides the git range; an empty array is a configuration error (exit 2).
Otherwise the
task resolves the comparison base the same way
`classify` and `profile` do (pull-request merge-commit isolation
applies) and reads `git log --format=%B%x00 --end-of-options
BASE..HEAD`, using NUL as the commit-message delimiter. The checker
exits 0
when no closing reference is found, 1 when at least one is found (one
`::error::` line per violation, naming the field), and 2 on a
configuration or input error. It fails closed: an unresolvable base, or
a `git log` failure, is a 2, never a silent pass. The workflow runs it
on every event; it does real work on `pull_request` and `merge_group`
and exits 0 without pull-request context. Note the exit codes above
are `ci/run.py`'s; `make` maps any failed recipe to its own exit 2, so
scripts that need to tell a violation from a configuration error must
call `ci/run.py` directly.

## Profiles

The split gate evaluates changed paths before any check profile runs. A diff
with both Specification-class and Implementation-class paths fails the split
gate and selects no check profile. Process-class paths may accompany either
class and require human review.

| Check profile | Selected when | Jobs |
| --- | --- | --- |
| Specification | Diff has Specification-class and no Implementation-class paths. | `pre-commit`, `split-gate`, `validator`, `gate-rehearsal`, and `non-closing`; the no-op `scm` stub also runs; skips `discover-go-modules`, `go-module-checks`, and `evidence`. |
| Implementation | Diff has no Specification-class paths (including Process-class-only). | All jobs (including the no-op `scm` stub). |

The `validator` runs in both profiles because it checks test-tag references.
The no-op `scm` stub also runs in both profiles. `ALL_JOBS` no longer names
it, but as an unrecognized member it must still report `success`. The
split gate already prevents Specification-class paths in the implementation
profile. The specification profile skips the product suite. The implementation
profile runs the full suite and produces the evidence report. Issue #393
(Removal R5) deleted the `source-control-manager` module; its job remains as
a no-op stub so the
trusted base aggregate, which required `scm`, stayed satisfied on the removal
pull request. Issue #1146 tracks the human-executed pull request that deletes
the stub and its `ci-success` needs entry. Removal R4 (issue #391)
removed the `wms` module and its job. The
`non-closing` job also stays always-running; it exits 0 without
pull-request context.

The `evidence` task is the CI wiring for the Gherkin runner
(`scripts/run_gherkin_tests.py`) through `scripts/generate_evidence_report.py`.
No separate `test` job duplicates the suite.

The `ci-success` job runs the `aggregate` task from a trusted revision
checkout instead of the pull request checkout. It accepts the expected
profile skips, and it still fails on any failed, cancelled, or
unexpectedly skipped job. The default branch requires every job. Under
the membership handshake, the trusted copy of `ci/aggregate.py` requires
an unrecognized `NEEDS_JSON` job to report `success`. A skipped, failed,
or cancelled unrecognized member fails the gate, and any missing named
member causes an error.

A `push` to a non-default branch starts no CI run. Its `pull_request` run and
the merge queue validate the branch. The `pre-commit`, `validator`, and
`split-gate` skip conditions for a new non-default-branch push remain in the
job `if:` conditions as defense in depth. The `aggregate` task accepts those
skips and requires every other job. A failed gate job still fails. A
`workflow_dispatch` run, including a dispatch on a tag ref, always runs the
comparison-based gate, because the operator supplies `base_sha`. The selected
check profile then decides which implementation-only jobs run, and the default
branch requires every job.

A `push` to a tag runs the comparison-based gate (`pre-commit` and
`validator`), plus the build, `evidence`, `gate-rehearsal`, and
`non-closing` jobs. The
`split-gate` job still skips a tag push because a release-to-release diff is a
mixed diff by construction, and the split gate cannot classify it. The
`aggregate` task accepts only that `split-gate` skip on a tag push and requires
every other job.

For a release tag (`v<major>.<minor>.<patch>`), base selection picks the
highest ancestor release tag by version order. Both the validator and the
baseline ratchet use that commit as their exact comparison base. When no
previous release tag exists, or for a non-release tag, it uses the
default-branch bootstrap. That bootstrap uses `HEAD^1` when the tagged commit
is on the default branch, or the merge base with the default branch otherwise.
It fails closed when a previous release tag cannot resolve, or when release
tags exist but none is an ancestor of the tagged commit. It also fails closed
when the selected base equals the tagged commit, or when the bootstrap base
cannot resolve.

The tag run certifies approved text and baselines against the prior release. CI
no longer relies on the assumption that the tag points at a commit that passed
the gate on the default branch.

## Trusted evaluator

The `ci-success` job checks out a trusted revision into a separate path
and runs `make -f ci/Makefile aggregate` from that checkout. It resolves
the trusted revision in order:

1. The `pull_request` base SHA.
2. The `merge_group` base SHA.
3. The `workflow_dispatch` `base_sha` input.
4. The pushed commit (`github.sha`) for a `push` event, including a tag
   push.

The job fails closed with an error annotation when no trusted revision
resolves. It also fails closed when the trusted checkout or the
`aggregate` task cannot run.

The trusted copy of `ci/aggregate.py` enforces its own `ALL_JOBS`
membership. Under the membership handshake, an unrecognized `NEEDS_JSON`
job must report `success` until a later base revision names it. A
skipped, failed, or cancelled unrecognized member fails the gate, and any
`ALL_JOBS` member missing from `NEEDS_JSON` raises an error. To add a
job, land both `needs` and `ALL_JOBS` edits in a process-only pull
request so it runs under the implementation profile. The new job must
also run on the default branch, because a skip there fails the
default-branch aggregate, as `discover-go-modules` does.

Removing or renaming a member job in one pull request fails because the
trusted `ALL_JOBS` still requires it in `NEEDS_JSON`. To remove a
member, first drop it from `ALL_JOBS` on the base while the job still
reports `success`. Then remove it from `needs` in a later pull request.
To rename a member, first add the new job to `needs` and `ALL_JOBS`.
Next, drop the old name from `ALL_JOBS` while the old job still reports
`success`. Finally, remove the old job from `needs`.

Three limits remain outside the trusted checkout:

- **Profile output.** The trusted evaluator consumes the `split-gate`
  job's `profile` output. Profile selection uses `ci/run.py`, the
  split-gate classifier under `validator/`, and base selection under
  `scripts/`. The `validator/` and `scripts/` paths are
  implementation-class and are not protected paths, so this change does
  not mechanically protect them.
- **Workflow definition.** A `pull_request` run uses the workflow
  definition from the pull request's merge commit. Human review of
  `.github/workflows/` changes remains the control for
  `.github/workflows/ci-workflow.yaml`.
- **Push revision.** For a `push` event, the trusted revision is the
  pushed commit (`github.sha`). A push that changes `ci/aggregate.py`
  therefore runs its own aggregate logic. The merge gate runs on
  `pull_request` and `merge_group` runs, which use the base revision. A
  push requires repository write access, and the gate cannot block a
  commit that is already on the branch or tagged.

The `test-ci-workflow-trusted-source` hook in
`.github/pre-commit-ci.yaml` is a regression guard for this workflow
wiring. It cannot stop a pull request from editing
`.github/workflows/ci-workflow.yaml`, so human review of workflow
changes remains the control.

## Required status check

The `ci-success` aggregate gate uses the display name `CI Workflow - Success`.
Configure `CI Workflow - Success` as the single required status check on the
default branch. Do not configure any individual job as a required status check.
See [Branch protection settings][branch-protection] for the full settings. An
eligible Fullsend implementation pull request's unattended enqueue also
requires `CI Workflow - Success` to report success for the current head
commit; see [Unattended merge for eligible Fullsend implementation pull
requests][unattended-merge].

## Credential isolation

The workflow sets `permissions: contents: read` at the workflow level. It uses
no `secrets.*` references. Every checkout step sets
`persist-credentials: false`. The `evidence` task receives no token and no
secret. Only the `pre-commit` job receives `GH_TOKEN` (`github.token`) so
`zizmor` can run online audits.

## Adding or changing a task

1. Edit `ci/run.py` to implement the task and register it in `TASKS`.
2. Edit `ci/Makefile` to add or update the target and `.PHONY` list.
3. Add or update unit tests in `ci/test_run.py`.
4. Update `ci/README.md` to document any new target or environment variable.
5. Run `python3 ci/test_run.py`, `pre-commit run --files ...`, and
   `python3 scripts/lint.py --files ...`.

Any change to `.github/workflows/` requires human review.

[branch-protection]: ../docs/architecture/git-integration.md#branch-protection-settings
[unattended-merge]: ../docs/architecture/ProtoBotV2.md#unattended-merge-for-eligible-fullsend-implementation-pull-requests
