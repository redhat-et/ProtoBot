# ADR-0005: Commit Hook Framework and Execution Environments

> Status: **Accepted** — November 2026

**Contents:**

- [Context](#context)
- [Decision](#decision)
- [Consequences](#consequences)
- [Related Documents](#related-documents)

## Context

### Observed failures

Four Fullsend runs for issues #442, #512, and #520 ended with
`FAIL: pre-commit-blocked` on `spec-validator`. Failures split between
toolchain version skew and module lookups that `spec-validator` disables with
`GOPROXY=off`.

| Issue | Run | Error message |
| --- | --- | --- |
| #442 | 44587146936 | `go: go.mod requires go >= 1.25.12 (running go 1.24.13; GOTOOLCHAIN=local)` |
| #512 | 44589278831 | `go: downloading gopkg.in/yaml.v3 v3.0.1 / module lookup disabled by GOPROXY=off` |
| #520 | 44617568693 | Version skew error (`requires go >= 1.25.12`) |
| #520 | 44755416843 | Network disabled error (`module lookup disabled by GOPROXY=off`) |

### The gate cannot work while it clones

Pre-commit initializes every remote repository in its configuration before it
evaluates any `files:` pattern. In a test with an empty cache and no network
access, `pre-commit run --files foo.md` failed immediately:

```text
[INFO] Initializing environment for https://github.com/pre-commit/pre-commit-hooks
CalledProcessError: ('git', 'fetch', 'origin', '--tags')
fatal: unable to access ... Could not connect to server
```

The local Markdown hook never ran. The gate fails because a VCS clone is
required, not because the sandbox has no network. Consequently, while
`.pre-commit-config.yaml` contains remote repositories, a direct
`pre-commit` run fails unless a restored cache is present. Marking remote
hooks with `stages: [manual]` does not avoid the clone. Pre-commit still
cloned the repository during default execution. Therefore, this split requires
two distinct configuration files.

### The merged cache bootstrap

Main now seeds `PRE_COMMIT_HOME` before the sandbox starts, and restores the
archive inside `scripts/lint.py`. That makes `python scripts/lint.py` work
offline. It does not make upstream skill step 9b work, because step 9b calls
`pre-commit` directly and never restores the archive. The archive is built
before the agent edits the hook configuration, so it cannot cover a hook
added during the run. The bootstrap makes the wrapper work, but it does not
make the forced path work.

### The sandbox is partially online

The Fullsend `fullsend-package-registries` profile allows `pip`, `pip3`,
`python`, `python3`, `python3.*`, `uv`, `uvx`, `go`, and `pre-commit`.
The profile also allows network access to `pypi.org`, `files.pythonhosted.org`,
`proxy.golang.org`, `sum.golang.org`, `storage.googleapis.com`,
`registry.npmjs.org`, and `registry.yarnpkg.com`. VCS clones still fail
because of the git TLS defect tracked in `fullsend#9694` and `agents#2105`.
Consequently, an invariant of no network access is incorrect.
The correct invariant is no VCS access, because forbidding PyPI access would
exile 21 working hooks.

### The toolchain inversion

The sandbox provides Go 1.26.0, but failing runner runs reported `go 1.24.13`.
The authoritative gate runs on `ubuntu-24.04` without `actions/setup-go`.
All five modules in `go.work` declare `go 1.25.12`. Version skew is not limited
to Go. CI pins `pre-commit` 4.6.2 through `PRE_COMMIT_VERSION` in
`scripts/lint.py`, while Fullsend ships 4.5.1 in the sandbox and installs 4.5.1
on the runner.

### Vendoring does not supply a toolchain

Pull request #555 added `validator/vendor/` in commit `2e93904`. Subsequent run
`44622772546` failed with `go: download go1.25.12: toolchain not available`.
Vendoring resolved module lookups, but it did not provide the Go toolchain.

### Why the gate is kept

ProtoBot rejected an empty or absent root configuration. Fullsend work in this
repository frequently changes hook scripts, and the gate self-tests catch those
defects before a pull request opens. A pre-materialized artifact is permitted
only where CI verifies it by regeneration, and the gate uses none.

### Why husky and lefthook were rejected

The Fullsend gate runs only `pre-commit`. Husky sets `core.hooksPath` and
conflicts with the commit path (`agents#577`). Lefthook would replace
`validation_loop.script`. The framework choice is orthogonal to every observed
failure.

## Decision

1. ProtoBot keeps `pre-commit`, and the hook set splits at one boundary.
   `.pre-commit-config.yaml` is the gate configuration. It contains no
   VCS-cloned repository. Every entry is `repo: local`. A hook may use
   `language: python` with pinned `additional_dependencies`, or
   `language: system` with a standard-library `python3` entry. A
   `language: system` hook imports only the standard library.
   `.github/pre-commit-ci.yaml` contains every hook that needs a VCS clone,
   the Go toolchain, or a default-branch ref. Two commands cover four
   environments. The sandbox and the runner gate run `pre-commit run --files
   <changed>` against the gate configuration, which is also what upstream skill
   step 9b does. CI and developers run `scripts/lint.py`, which runs both
   configurations. `AGENTS.md` must point agents at the direct `pre-commit run`
   invocation, because the wrapper is not the sandbox path.
2. The gate invariant: `pre-commit run --all-files` against
   `.pre-commit-config.yaml` passes with a fresh `PRE_COMMIT_HOME` when VCS
   access is denied and `pypi.org`, `files.pythonhosted.org`,
   `proxy.golang.org`, and `sum.golang.org` are reachable. The gate provides
   `python3`, `git`, and the `pre-commit` version Fullsend installs. A fresh
   cache proves that no pre-materialized VCS clone is required.
3. A `gate-rehearsal` job in `ci-success` enforces the invariant. It runs on
   `ubuntu-24.04`, the `runner_image` from `.github/workflows/fullsend.yaml`. It
   runs no toolchain setup step. It installs the `pre-commit` version Fullsend
   installs, which one repository constant records. It first fails on any
   `.pre-commit-config.yaml` entry that breaks item 1, and it names that entry.
   It then runs `pre-commit run --all-files` directly, twice: once in the job
   environment, and once under `env -i` to catch hooks that read environment
   variables. Before each run it denies VCS access, and it fails unless these
   probes confirm the conditions: a `git ls-remote` against `github.com` fails;
   `git rev-parse --verify refs/heads/main` and `git rev-parse --verify
   refs/remotes/origin/main` both fail; `go`, `gofmt`, `node`, `npm` and `uvx`
   do not resolve; and `PRE_COMMIT_HOME` is empty. It fails on any skipped hook
   or any skipped test. It requires each checker to fail its negative fixture
   with the expected diagnostic. CI runs the same rehearsal on `ubuntu-latest`
   with the same probes. A hook leaves the gate only for one of three causes: a
   VCS clone, the Go toolchain, or a default-branch ref. Each hook that left the
   gate keeps an equivalent check in a job in `ci-success`. The rehearsal
   invokes `pre-commit` directly, as the Fullsend gate does, and
   `scripts/test_lint.py` permits that single invocation.
4. Every `repo: local` hook stays in the gate unless this table names it. The
   table lists only the exceptions.

   | Hook | Placement | Cause |
   | --- | --- | --- |
   | `markdownlint-cli2`, `hadolint`, `renovate-config-validator` | CI | Clones a VCS repository |
   | `gofmt`, `go-vet`, `spec-validator`, `test-spec-validator` | CI | Needs the Go toolchain |
   | `adr-amendments` | CI | Needs a default-branch ref |
   | `baseline-ratchet` | CI | Needs a default-branch ref |
   | `harness-integrity` with `--online-if-ci` | CI | Uses the network when `CI` is set |
   | `zizmor` | CI | Uses the network when `GH_TOKEN` is set |
   | `eval-corpus-schema`, `test-pre-commit-cache`, `test-select-comparison-base` | CI | Imports a module outside the standard library without declaring it |

   The gate keeps `harness-integrity` without `--online-if-ci`. A rehearsal
   result overrides the table.
5. Go checks run in CI. The `pre-commit` job runs `scripts/lint.py`, so it must
   install Go with `actions/setup-go` from `validator/go.mod` before that run.
   The existing `validator` job does not cover it, because each job runs on its
   own runner. Two obligations remain. `gofmt` and `go vet` must cover every
   module in `go.work`. Today's CI checks exclude `drafting-table`. The CI
   replacement for `spec-validator` must resolve an explicit default-branch ref
   and fail when it cannot.
6. No hook depends on the pre-seeded cache. The bootstrap merged in pull
   request #532 stays as an optimisation for explicit `scripts/lint.py` runs.
   It is not load-bearing, and retiring it is a follow-up. No pre-materialized
   artifact is required for the gate.

### Scope and non-goals

In scope is the gate configuration, the sandbox hook set, and the CI merge gate.
Out of scope is developer use of the validator, `docs/architecture.md`, the
Vision artifact, and any Toolkit capability. No registered specification
artifact changes, so no `ears-manager artifact put` is required.

## Consequences

### Accepted risk

The gate keeps the formatters, linters, and scanners. It loses markdownlint,
hadolint, renovate validation, `zizmor`, and the Go checks. An agent can open
a pull request with defects from those excluded checks, and CI blocks merge.
Secret scanning remains covered by the Fullsend post-script gitleaks step.
Issue #524 records that pull request #523 was committed with hooks not run.
Pull request #496 reached open state and failed CI on `ruff-format`.

### AGENTS.md reconciliation

`AGENTS.md:3-12` requires pre-commit and `go vet` before commit. Only `go vet`
leaves the agent path. The cutover must amend `AGENTS.md` to describe the gate
configuration, point Go checks at CI, and point agents at direct `pre-commit
run`. In addition, `adr-amendments` and `baseline-ratchet` move to CI, so
`AGENTS.md` Rule 7 and the context-budget rule are then enforced at merge, not
before the pull request.

### Cutover order

Cutover ships as one atomic change across five steps: create
`.github/pre-commit-ci.yaml`, teach `scripts/lint.py` to run both
configurations, move the three VCS hooks and the four Go hooks out of the gate
configuration, update `scripts/test_lint.py` to permit the single direct
`pre-commit` invocation in `gate-rehearsal`, and add the `gate-rehearsal`
job and wire it into `ci-success`, while amending `AGENTS.md` and the sandbox
instruction. Then prove the rehearsal on the resulting tree. Rollback reverts
the cutover commit as a whole. A hook returns to the gate only when it passes
`gate-rehearsal`.

### Follow-ups

| Follow-up | Rationale | Owner surface |
| --- | --- | --- |
| Base-aware CI validator | Resolves an explicit default-branch ref and fails when it cannot, so deletions are checked. | CI workflow, scripts |
| Renovate and CI cache keys | Add `managerFilePatterns` for `.github/pre-commit-ci.yaml`, and hash both configurations for the CI cache key. | `.github/` |
| Convert the three `language: system` hooks | Give `eval-corpus-schema`, `test-pre-commit-cache`, and `test-select-comparison-base` `language: python` with pinned `pyyaml` and `jsonschema`, then return them to the gate. | `.pre-commit-config.yaml` |
| Retire the cache bootstrap | The gate no longer depends on the archive, and removing it deletes the runner warm step and the restore path. | `.fullsend/`, `scripts/` |

### What would change this decision

ProtoBot will re-evaluate this decision if Fullsend pins the gate environment,
sandbox git egress works reliably, or Fullsend supports a non-pre-commit gate.
A path combining the bootstrap with `agents#2091`, where Fullsend lets a
repository name its own offline lint command, is rejected because it depends on
an upstream change and keeps a per-run archive build in the critical path.

## Amendment (November 2026)

**[Amended November 2026, #585]**

On 2026-11-23, an independent peer review gave this record a "Major revisions"
rating. The decision direction stands, but the enforcement text must change.
Issue #585 tracks this amendment to resolve review defects D1 through D23.

### Resolution map

| Defect | Resolution |
| --- | --- |
| D1 | Skipped-hook definition, `### Rehearsal` |
| D2 | Negative-fixture rule, `### Rehearsal` |
| D3 | `### Cutover order` |
| D4 | Five-cause rule, `### Placement rule` |
| D5 | `pygrep` language, `### Placement rule` |
| D6 | Deny rule and probes, `### Rehearsal` |
| D7 | Run environment, `### Rehearsal` |
| D8 | Endpoint list, `### Gate invariant` |
| D9 | `gofmt` and `go vet`, `### Base-aware validation` |
| D10 | `drafting-table` coverage, `### Base-aware validation` |
| D11 | Base resolution, `### Base-aware validation` |
| D12 | Bootstrap scope, `### Bootstrap` |
| D13 | Version constants, `### Rehearsal` |
| D14 | Install conditions and clone trace, `### Gate invariant` |
| D15 | Accepted risk, `### Accepted risk` |
| D16 | Matrix labels and test allowlist, `### Rehearsal` |
| D17 | Terminology and scope, `### Terminology, scope, and prose corrections` |
| D18 | Pinned upstream facts, `### Gate invariant` |
| D19 | Hook count, `### Placement rule` |
| D20 | `CLAUDE.md` symlink, `### Terminology, scope, and prose corrections` |
| D21 | Prose corrections, `### Terminology, scope, and prose corrections` |
| D22 | Follow-up links, `### Follow-ups` |
| D23 | IdeaBot qualifier, `docs/architecture/related-work.md:111` |

### Placement rule (extends items 1, 3, and 4)

It extends Decision items 1, 3, and 4.
One rule governs every hook:

- A hook stays in the gate configuration when it meets none of the five causes.
- A hook moves to the CI configuration only for one of five causes:
  1. It needs a VCS clone.
  2. It needs the Go toolchain.
  3. It needs a default-branch ref.
  4. It uses the network when an environment variable enables the network.
  5. It imports a module outside the Python standard library and does not
     declare the dependency.

A hook that needs a secret token has cause 4.
A pass without the token is not evidence that the hook works.
Permitted gate languages are `python` with pinned `additional_dependencies`,
`system` with a standard-library `python3` entry, and `pygrep` with an inline
pattern entry and no dependency.
The `pygrep` language is built into `pre-commit`.
The gate configuration permits `text-unicode-replacement-char`
(`.pre-commit-config.yaml:158-161`).

The predicate for cause 4 is `CI=true`, not "`CI` is set".
`CI=false` and an unset `CI` environment variable select offline mode
(`scripts/check_harness_integrity.py:298-300`).

The sentence "A rehearsal result overrides the table" means that a failed
rehearsal is a reason to investigate.
It does not by itself move a hook out of the gate configuration.
A hook moves out only when it meets one of the five causes and a named job in
`ci-success` keeps an equivalent check.

The statement in Context that forbidding PyPI access would exile 21 working
hooks is superseded by this amendment.
At commit `eb021b7`, `.pre-commit-config.yaml` has 44 hook entries: 20 using
`language: python`, 20 using `language: system`, 1 using `language: pygrep`,
and 3 remote entries.
It has 20 Python hooks, not 21.
At commit `4269c68`, `.pre-commit-config.yaml` has 44 hook entries: 22 using
`language: python`, 18 using `language: system`, 1 using `language: pygrep`,
and 3 remote entries. After cutover, the gate configuration keeps 31 local
hooks: 20 python, 1 pygrep, and 10 system.

The following table supersedes the table in Decision item 4:

| Hook | Placement | Cause |
| --- | --- | --- |
| `markdownlint-cli2` | CI | Needs a VCS clone |
| `hadolint` | CI | Needs a VCS clone |
| `renovate-config-validator` | CI | Needs a VCS clone |
| `gofmt` | CI | Needs the Go toolchain |
| `go-vet` | CI | Needs the Go toolchain |
| `spec-validator` | CI | Needs the Go toolchain |
| `test-spec-validator` | CI | Needs the Go toolchain |
| `adr-amendments` | CI | Needs a default-branch ref |
| `baseline-ratchet` | CI | Needs a default-branch ref |
| `harness-integrity` with `--online-if-ci` | CI | Uses the network when an environment variable enables the network |
| `harness-integrity` without `--online-if-ci` | Gate | No cause applies |
| `zizmor` | CI | Uses the network when an environment variable enables the network |
| `eval-corpus-schema` | CI | Imports a module outside the Python standard library and does not declare the dependency |
| `test-pre-commit-cache` | CI | Imports a module outside the Python standard library and does not declare the dependency |
| `test-select-comparison-base` | CI | Imports a module outside the Python standard library and does not declare the dependency |
| `text-unicode-replacement-char` | Gate | No cause applies |

Every CI row names one of the five causes. The two Gate rows name no cause.
This amendment supersedes the item 4 rule. With this amendment, the rule reads:
every `repo: local` hook stays in the gate configuration unless this table or a
later amendment gives it the placement CI.
For `harness-integrity`, the variable is `CI` and the value is `true`.
For `zizmor`, the variable is `GH_TOKEN` and any set value enables the online
audits.

### Gate invariant (extends item 2)

It extends Decision item 2.
Decision item 2 required `proxy.golang.org` and `sum.golang.org` to be
reachable.
No gate hook invokes Go, and the rehearsal requires that `go` does not resolve.
Therefore, `proxy.golang.org` and `sum.golang.org` are removed from the
reachable list.
The gate invariant keeps `pypi.org` and `files.pythonhosted.org`.
The invariant is narrower than the sandbox profile because the profile list is
permissive, whereas the gate invariant lists only endpoints that gate hooks
need.

The clone trace in Context under "The gate cannot work while it clones" names
`pre-commit/pre-commit-hooks`. PR #550 converted that repository to
`repo: local` entries (`.pre-commit-config.yaml:67-258`).
The trace records a historical observation.

The upstream facts are pinned to verified revisions:

- The registry profile is at `fullsend-ai/fullsend@v0.56.1` in
  `internal/scaffold/fullsend-repo/profiles/fullsend-package-registries.yaml:19-25`.
  The profile allows `pypi.org` and `files.pythonhosted.org`. Lines 7-43 also
  allow Go and npm registries.
- Upstream skill step 9b is defined in `fullsend-ai/agents@v0.56.1` at
  `skills/code-implementation/SKILL.md:596-827`. Line 658 executes
  `pre-commit run --files <all-your-changed-files>`.
- In `fullsend-ai/agents@v0.56.1` at `scripts/post-code.sh:1286-1292`, the
  runner installs `pre-commit==4.5.1` only when `pre-commit` is absent from
  PATH. When that install fails, lines 1294-1297 emit a warning and skip the
  authoritative check without failing the Fullsend pre-commit step.
- The Fullsend sandbox image at `fullsend-ai/fullsend@v0.56.1` in
  `images/sandbox/Containerfile:465-478` unconditionally installs
  `pre-commit==4.5.1` during image build.
- In Fullsend, `validation_loop.script` names the runner-side validation
  script. The script is the per-iteration success gate and runs after the agent
  exits. The pinned base harness `agents@v0.56.1` `harness/code.yaml:80-85`
  names `scripts/validate-code-output.sh`. That script checks the output schema
  and then runs the Fullsend pre-commit step. The local files
  `.fullsend/harness/code.yaml` and `.fullsend/harness/fix.yaml` do not set
  `validation_loop`. Both inherit it from the pinned base.

### Rehearsal (extends item 3)

It extends Decision item 3.
In Decision item 3, the five-cause rule supersedes the three-cause sentence:

- A hook stays in the gate configuration when it meets none of the five causes.
- A hook moves to the CI configuration only for one of five causes:
  1. It needs a VCS clone.
  2. It needs the Go toolchain.
  3. It needs a default-branch ref.
  4. It uses the network when an environment variable enables the network.
  5. It imports a module outside the Python standard library and does not
     declare the dependency.

A skipped hook is defined as a hook that reports `(no files to check)Skipped`,
or that reports a skip for any other reason.
At commit `4269c68`, no tracked `*.toml` or `*.xml` files exist.
The rehearsal fails on a skipped hook, except for `check-toml` and `check-xml`
when they report no matching files.
This exception list is closed.
A new hook requires a tracked matching file or an amendment.
The rehearsal does not rely on process exit codes for skips because
`pre-commit` exits 0 when hooks skip.
The job records each skipped hook with its skip reason.
The rehearsal fails unless every skipped hook is `check-toml` or `check-xml` and
reports `(no files to check)Skipped`.

Negative fixture rules apply exclusively to repository-owned checkers.
These checkers are hooks whose entry runs `scripts/check_*.py` or a
`scripts/test_*.py` module.
Each repository-owned checker that has a `test-*` hook has one negative
fixture.
The fixture must produce a nonzero exit and a named diagnostic.
The `test-*` hook that covers the checker must assert that diagnostic.
A hook that runs a repository-owned test module provides its own negative
fixture.
The verified checker table at commit `4269c68` is:

| Hook | Test hook | Negative test | Expected diagnostic |
| --- | --- | --- | --- |
| `adr-amendments` | `test-adr-amendments` | `scripts/test_check_adr_amendments.py:1071` | `rewritten or replaced in place` |
| `baseline-ratchet` | `test-baseline-ratchet` | `scripts/test_check_baseline_ratchet.py:57` | `ceiling for AGENTS.md increased` |
| `harness-integrity` (offline) | `test-harness-integrity` | `scripts/test_check_harness_integrity.py:154` | `missing top-level base entry` |
| `check-portable-null-device` | `test-check-portable-null-device` | `scripts/test_check_portable_null_device.py:279` | `os.DevNull` |
| `validator-spec-parity` | `test-validator-spec-parity` | `scripts/test_check_validator_spec_parity.py:557` | `sample.error` |
| `validator-fixtures` | `test-validator-fixtures` | `scripts/test_check_validator_fixtures.py:602` | `prohibited` |
| `spec-validator` | `test-spec-validator` | `scripts/test_check_spec_validator.py:102` | `spec validator failed` |
| `test-pre-commit-cache` | itself | `scripts/test_pre_commit_cache.py:294` | `cannot run the pinned upstream pre-script` |
| `test-select-comparison-base` | itself | `scripts/test_select_comparison_base.py:244` | `is not present in this checkout` |
| `test-lint-wrapper` | itself | `scripts/test_lint.py:3321` | `pre-commit install-hooks` |

`scripts/test_select_comparison_base.py:244` asserts only the `::error::`
prefix. Cutover step 12 extends that assertion to the message.

At commit `4269c68`, `eval-corpus-schema` has no test hook.
Issue #580 requires a negative fixture for `eval-corpus-schema` when it converts
the hook to `language: python`.
Until issue #580 lands, the gate configuration does not claim negative-fixture
coverage for `eval-corpus-schema`.
The `gofmt` and `go-vet` hooks run `scripts/check_gofmt.py` and
`scripts/check_govet.py`.
They have no `test-*` hook and they leave the gate configuration, so the
negative-fixture rule does not cover them.
A formatter that changes a file is a failure, not a skip.
The rehearsal runs on a clean checkout and fails when a hook modifies any file.
A formatter must not run on the working tree.
The clause "any skipped test" requires that every `test-*` hook matches at
least one tracked file.
A `test-*` hook that reports a skip fails the rehearsal.
A `test-*` hook passes only when its output reports no skipped test.
The job reads the summary line.
The unittest summary form is "OK (skipped=N)".
The pytest summary form is "N skipped".
The rehearsal fails when N is greater than zero.
For example, `scripts/test_check_spec_validator.py` skips its end-to-end tests
when `go` is absent (:81, :200-201), and that run does not count as a pass.

The rehearsal executes two runs on each runner label: one in the job
environment, and one under `env -i`.
Each run receives:

- `PATH` set to a job-created directory holding only commands the gate
  configuration needs: `git`, `python3`, `pre-commit`, and POSIX utilities.
- `HOME` set to a job-created empty directory.
- `PRE_COMMIT_HOME` set to a job-created empty directory. The job asserts that
  the directory exists and holds no entries. An unset variable is not evidence.
- `GIT_ALLOW_PROTOCOL=file`. This setting denies `https` and `ssh` transports
  independently of any probe.

Before each run, the job executes deny steps:

- Check out a detached HEAD.
- Remove `refs/heads/main` and `refs/remotes/origin/main`.
- Set `GIT_ALLOW_PROTOCOL=file`.

Before each run, the job executes probes with stated expectations:

- `git ls-remote https://github.com/pre-commit/pre-commit-hooks` fails with a
  transport-denied error. The `git ls-remote` probe does not distinguish VCS
  denial from an invalid repository. The deny rule establishes the condition.
  The probe only confirms that the deny rule is active.
- `git rev-parse --verify refs/heads/main` fails.
- `git rev-parse --verify refs/remotes/origin/main` fails.
- `go`, `gofmt`, `node`, `npm`, and `uvx` do not resolve under the restricted
  `PATH`.
- Positive control: `git clone file://<tmp>/seed` succeeds. This proves that
  local Git operates and denial covers only network transports.
- Positive control: `python3 -m pip download --no-deps --dest <tmp> iniconfig`
  succeeds. This proves that PyPI access operates.

The rehearsal does not probe `https://raw.githubusercontent.com` or
`https://api.github.com`.
The deny rule covers Git transports only, so an HTTPS request to either host
can succeed.
Neither host is part of the invariant.
A hook that needs either host has cause 4.
No container or firewall step is required.

After cutover, `scripts/lint.py` holds two named constants:

- `PRE_COMMIT_VERSION = "4.6.2"`, the wrapper and CI version.
- `FULLSEND_PRE_COMMIT_VERSION = "4.5.1"`, the version that the sandbox image
  ships and the runner post-script installs when no executable resolves.

The cutover adds `gate-rehearsal`, which installs
`FULLSEND_PRE_COMMIT_VERSION`.
`PRECOMMIT_VERSION` in `scripts/pre_commit_cache.py:76` is deleted when
issue #581 retires the bootstrap.
Until then, it must equal `FULLSEND_PRE_COMMIT_VERSION`.
The two pins are intentional.
The rehearsal tests the version that the Fullsend pre-commit step runs.
The wrapper tests the version that CI pins.

The rehearsal runs as a matrix job named `gate-rehearsal` with labels
`ubuntu-24.04` and `ubuntu-latest`.
`ubuntu-24.04` matches the Fullsend `runner_image` from
`.github/workflows/fullsend.yaml:73`.
`ubuntu-latest` matches the image that the CI `pre-commit` job uses
(`.github/workflows/ci-workflow.yaml:24`).
Each matrix job executes both run environments.
The cutover adds `gate-rehearsal` to the `needs` list
(`.github/workflows/ci-workflow.yaml:421-427`).
`scripts/test_lint.py:3747-3750` changes from forbidding every direct run to
permitting direct `pre-commit run` invocations exclusively in the
`gate-rehearsal` job.
The test names the job and exact commands.

### Base-aware validation (extends item 5)

It extends Decision item 5.

In Consequences, the AGENTS.md reconciliation subsection stated that only
`go vet` leaves the agent path. This amendment supersedes that sentence.
`AGENTS.md:11-12` requires both `gofmt` and `go vet` before committing.
The `gofmt` and `go-vet` hooks leave the agent path and move to the CI
configuration.

Decision item 5 stated that today's CI checks exclude `drafting-table`.
That statement is true of dedicated module jobs in
`.github/workflows/ci-workflow.yaml`.
However, all-files `gofmt` and `go-vet` hooks match `\.go$` files across the
repository (`.pre-commit-config.yaml:259-270`).
`scripts/check_govet.py:30-49` maps `drafting-table/guard.go` to its module
directory.
The cutover must preserve that all-files coverage.
Issue #560 owns standardizing Go module CI checks and adding a dedicated module
job for `drafting-table`.

Base-aware validation is resolved across CI jobs:

- The `validator` job already resolves an event-specific base and fails closed
  (`scripts/select_comparison_base.py:125-155`). It requires no change.
- The cutover ships base resolution for the `pre-commit` job.
  The job runs `scripts/select_comparison_base.py` with `DEFAULT_BRANCH`,
  `PULL_REQUEST_BASE_SHA`, `MERGE_GROUP_BASE_SHA`, and `PUSH_BEFORE_SHA`, and
  records `merge_base` and `exact_base`.
  It exports `GITHUB_BASE_SHA` from `merge_base` and `PROTOBOT_VALIDATOR_BASE`
  from `exact_base`.
  It exports `BASELINE_RATCHET_BASE_REF` and `PRE_COMMIT_FROM_REF` from
  `exact_base` when `exact_base` is set, and from `merge_base` otherwise.
  A pull request or merge group uses `merge_base`.
  A default-branch push uses `exact_base`.
  A push to another branch uses `merge_base` against the default branch.
  The job checks out enough history to contain the base commit.
- Issue #578 removes the `HEAD` fallback in `scripts/check_spec_validator.py`
  and makes a missing base fail. Until issue #578 lands, the cutover passes an
  explicit base, so the fallback is not used.
- On a pull request, the `pre-commit` job fails when it cannot resolve a base.
  On a push, `scripts/check_baseline_ratchet.py:641-643` may skip with exit
  code 0 on a shallow checkout. The job reports the skip and does not claim
  ratchet coverage. A skip is not a pass.

### Bootstrap (extends item 6)

It extends Decision item 6.

The pre-commit cache archive covers the gate configuration only
(`scripts/pre_commit_cache.py:611-614`).
It cannot supply the 3 remote repository revisions that the CI configuration
needs (`.pre-commit-config.yaml:31-52`).
An offline `scripts/lint.py` run covers the gate configuration only.
The CI configuration requires network access or its own warm cache.
After cutover, when `.github/pre-commit-ci.yaml` is absent on a branch, the
wrapper treats it as an empty configuration and skips it.
After cutover, a deletion-only change runs no hooks for deleted files.
The wrapper reports a zero-file run and exits 0.
After cutover, the wrapper executes `pre-commit validate-config` and
hook-environment preflight on each present configuration.
After cutover, the `--check-parity` flag validates each present configuration.
The cutover does not seed the CI configuration in the archive.
Issue #581 retires the pre-commit cache bootstrap.

### Accepted risk (extends Consequences)

It extends Consequences.

The accepted risk list in Consequences is extended to name every hook and mode
that leaves the gate configuration:

- `markdownlint-cli2`
- `hadolint`
- `renovate-config-validator`
- `gofmt`
- `go-vet`
- `spec-validator`
- `test-spec-validator`
- `adr-amendments`
- `baseline-ratchet`
- `harness-integrity` with `--online-if-ci`
- `zizmor`
- `eval-corpus-schema`
- `test-pre-commit-cache`
- `test-select-comparison-base`

The cutover does not keep `zizmor` in the gate configuration.
It does not keep an offline mode either.
While `scripts/lint.py:19-20` and `:1710` set `ZIZMOR_NO_ONLINE_AUDITS=true`
for offline runs, offline mode disables 5 online audits (`ref-confusion`,
`ref-version-mismatch`, `known-vulnerable-actions`, `impostor-commit`, and
`stale-action-refs`) and degrades 2 others (`artipacked` and `typosquat-uses`).
The gate configuration does not keep a weaker duplicate check.
The cutover exports `GH_TOKEN` to the `pre-commit` job.
With that token the online audits execute at merge time.
Without the token, 5 audits skip even in online mode.
For each excluded check, a defect can reach an open pull request.
The `ci-success` merge check blocks merge until defects are resolved.

### Cutover order (supersedes the Cutover order subsection)

It supersedes the Cutover order subsection in Consequences.
The cutover executes as one atomic change across 15 steps:

1. Create `.github/pre-commit-ci.yaml` with these 14 placements:
   `markdownlint-cli2`, `hadolint`, `renovate-config-validator`, `gofmt`,
   `go-vet`, `spec-validator`, `test-spec-validator`, `adr-amendments`,
   `baseline-ratchet`, the `--online-if-ci` mode of `harness-integrity`,
   `zizmor`, `eval-corpus-schema`, `test-pre-commit-cache`, and
   `test-select-comparison-base`. The 3 remote entries at
   `.pre-commit-config.yaml:31-52` move to the new file.
2. Remove the 13 placements that leave the gate configuration from
   `.pre-commit-config.yaml`. Remove the `--online-if-ci` mode from the
   `harness-integrity` entry. The offline mode of `harness-integrity` stays in
   the gate configuration.
3. In `.github/pre-commit-ci.yaml`, extend the `zizmor` `files:` regex to
   match `.github/pre-commit-ci.yaml`.
4. Teach `scripts/lint.py` to read both configuration files and run one
   preflight per configuration.
5. Add `actions/setup-go` to the `pre-commit` job in
   `.github/workflows/ci-workflow.yaml`, using the Go version from
   `validator/go.mod`, before the `scripts/lint.py` step.
6. Export `GH_TOKEN: ${{ github.token }}` to the `pre-commit` job before the
   `scripts/lint.py` step.
7. Install `pyyaml` and `jsonschema` for `python3` in the `pre-commit` job
   before the `scripts/lint.py` step. Pin both versions in
   `.github/workflows/ci-workflow.yaml`.
8. Add `fetch-depth: 0` to the `pre-commit` job checkout, or fetch the selected
   base commit.
9. Bind `DEFAULT_BRANCH`, `PULL_REQUEST_BASE_SHA`, `MERGE_GROUP_BASE_SHA`, and
   `PUSH_BEFORE_SHA` to `scripts/select_comparison_base.py`, and export
   `GITHUB_BASE_SHA`, `PROTOBOT_VALIDATOR_BASE`, `BASELINE_RATCHET_BASE_REF`,
   and `PRE_COMMIT_FROM_REF` as the Base-aware validation subsection states.
10. Update `scripts/test_lint.py:3747-3750` to permit direct `pre-commit run`
    invocations exclusively in the `gate-rehearsal` job.
11. Add the `gate-rehearsal` job to `.github/workflows/ci-workflow.yaml` and
    add it to the `ci-success` `needs` list at lines 421-427.
12. Extend the `test-select-comparison-base` negative fixture to assert the
    message `is not present in this checkout`
    (`scripts/select_comparison_base.py:141`).
13. Amend `AGENTS.md:3-12` to describe the gate configuration, point agents at
    direct `pre-commit run --files <changed>`, and send `gofmt` and `go-vet` to
    CI. Correct `.fullsend/README.md:11` (the no-egress claim) and
    `.fullsend/README.md:76-78` (the `scripts/lint.py` claim). Verify that the
    `CLAUDE.md` symlink remains intact.
14. Prove the rehearsal passes on the resulting tree across both runner labels.
15. Roll back the cutover commit as a whole on failure. A hook returns to the
    gate configuration only after it passes `gate-rehearsal`.

`CLAUDE.md` is a tracked symlink to `AGENTS.md`.
See the `CLAUDE.md` parity item in the terminology subsection.

The cutover implementation is tracked in issue #582.
The cutover depends on issue #579 for two configuration updates.
Issue #579 adds a `pre-commit` manager block for `.github/pre-commit-ci.yaml`
in `.github/renovate.json5`, joining the skillsaw manager at lines 23-25.
Issue #579 also hashes both configuration files in the CI cache key at
`.github/workflows/ci-workflow.yaml:54`.
Until issue #579 lands, Renovate does not validate `.github/pre-commit-ci.yaml`,
and the CI cache key hashes one file.

### Follow-ups (supersedes the Follow-ups table)

This subsection supersedes the Follow-ups table in Consequences with linked
issue tracking:

| Follow-up | Rationale | Owner surface | Issue |
| --- | --- | --- | --- |
| Base-aware CI validator | Resolves an explicit default-branch ref and fails when it cannot, so deletions are checked. | CI workflow, scripts | #578 |
| Renovate and CI cache keys | Add a `pre-commit` manager block for `.github/pre-commit-ci.yaml` (joining the skillsaw manager at `.github/renovate.json5:23-25`), and hash both configurations for the CI cache key. | `.github/` | #579 |
| Convert the three `language: system` hooks | Give `eval-corpus-schema`, `test-pre-commit-cache`, and `test-select-comparison-base` `language: python` with pinned `pyyaml` and `jsonschema`, then return them to the gate configuration. | `.pre-commit-config.yaml` | #580 |
| Retire the cache bootstrap | The gate no longer depends on the archive, and removing it deletes the runner warm step and the restore path. | `.fullsend/`, `scripts/` | #581 |
| Standardize Go module CI checks | Add dedicated module CI jobs for `drafting-table` and unify module checks. | CI workflow | #560 |
| Implement the cutover | Implement the atomic 15-step cutover order. | Repository | #582 |

Issues #442, #512, and #520 in Related Documents record Fullsend runs in which
the Fullsend pre-commit step failed (see the Observed failures table in
Context).
Related Documents: [PR #532](https://github.com/redhat-et/ProtoBot/pull/532)
introduced the cache bootstrap described in Context. This amendment records
the link here because the ADR-immutability checker permits insertions only
inside a dated amendment block.

### Terminology, scope, and prose corrections

This subsection clarifies terminology, scope, and prose across Context,
Decision item 1, and Consequences.
It extends Decision item 1 and Consequences:

- Three distinct terms name three distinct concepts:
  1. "gate configuration" refers to `.pre-commit-config.yaml`.
  2. "Fullsend pre-commit step" refers to the runner step executing
     `pre-commit run --files`.
  3. "`ci-success` merge check" refers to the GitHub Actions merge gate defined
     in `.github/workflows/ci-workflow.yaml:417-440`.
- Scope boundary: This ADR governs repository process for the ProtoBot
  repository. It does not govern the product
  [Job Site Sandbox Contract](../architecture/jobsite-sandbox.md).
- Execution environments: The 4 execution environments referenced in Decision
  item 1 are the contributor sandbox, the Fullsend runner gate, CI, and the
  developer workstation.
- Forced path: The forced path is the direct
  `pre-commit run --files <changed>` invocation that upstream skill step 9b
  runs without `scripts/lint.py`.
- Punctuation and spelling: Procedural sentences contain no semicolons. The
  amendment uses US spelling, including "optimization". Accepted text keeps its
  original spelling because accepted text is immutable.
- `CLAUDE.md` parity: `CLAUDE.md` is a tracked symlink to `AGENTS.md` with mode
  120000. Changes to `AGENTS.md` automatically apply to `CLAUDE.md`. Cutover
  step 13 verifies that the symlink remains intact.
- IdeaBot reference: This amendment updates the bare reference at
  `docs/architecture/related-work.md:111` to `IdeaBot ADR-0005/0006`. This
  distinguishes IdeaBot architecture records from ProtoBot ADR-0005.

## Amendment (November 2026, #560)

**[Amended November 2026, #560]**

On 2026-11-24, the pull request for issue #560 replaced duplicated per-module
CI jobs with a shared composite action. The change also added the
`drafting-table` CI job.

The composite action at `.github/actions/check-go-module/action.yaml` runs
standard Go checks. It sets up Go and checks `gofmt` formatting. The
`go mod download`, `golangci-lint`, `go vet ./...`, and `go test -v ./...`
steps run with `GOWORK: "off"`. This setting isolates each module from the
root `go.work` workspace, so a module cannot use a workspace sibling that
its `go.mod` does not require.

The `scm`, `wms`, `validator`, and `drafting-table` jobs now call
this composite action. The `ci-success` job lists `drafting-table` in its
`needs` list. Pull request #599 removed the `ears-manager` module and its
`go` and `spec` jobs before this change merged, so those jobs no longer
call the action.

This amendment explicitly supersedes the statement in Decision item 5 that
"Today's CI checks exclude `drafting-table`." This change closes the follow-up
work that this record assigned to issue #560.

One shared action definition removes per-job configuration drift. That drift
caused repeated review cycles on PR #542. The new `drafting-table` job closes
the silent test coverage gap for that module. A prerequisite commit in the
same pull request cleared pre-existing `golangci-lint` findings in
`drafting-table` so the new job passes.

No architecture document changes accompany this amendment.

## Amendment (November 2026, #582)

**[Amended November 2026, #582]**

The cutover rehearsal proved two hook placements that the #585 placement table
does not name:

- `test-adr-amendments` moves to CI under Cause 3. It tests
  `scripts/check_adr_amendments.py`, which resolves and fetches a
  default-branch ref from `origin`. In the gate, with VCS denied and the
  default-branch refs removed, it fails with
  `ERROR: cannot resolve default-branch baseline ref to check against`.
  A named job in `ci-success` (the `pre-commit` job) keeps the equivalent
  check.
- `test-check-gate-invariant` runs in CI under Cause 5. It imports PyYAML, a
  module outside the Python standard library, without declaring it. It tests
  `scripts/check_gate_invariant.py`, which enforces this decision.

The gate keeps 30 local hooks: 19 `language: python`, 1 `language: pygrep`,
and 10 `language: system`. The default branch added `test-git-base` and removed
the change-set secrets hook with the `.protobot` store after #585.
`test-adr-amendments` moves to CI under this amendment, so the system
composition differs from the #585 table.

`check-toml` and `check-xml` remain in the gate configuration under the #585
closed skip exception. The rehearsal records each skipped hook and allows only
their `(no files to check)Skipped` result.

The following placement table records these two hooks:

| Hook | Placement | Cause |
| --- | --- | --- |
| `test-adr-amendments` | CI | Cause 3: Needs a default-branch ref |
| `test-check-gate-invariant` | CI | Cause 5: Imports a module outside the Python standard library and does not declare the dependency |

This amendment references `.pre-commit-config.yaml`,
`.github/pre-commit-ci.yaml`, `scripts/check_gate_invariant.py`, and
`.github/workflows/ci-workflow.yaml`.

## Amendment (December 2026, #580)

**[Amended December 2026, #580]**

The pull request for issue #580 converts `eval-corpus-schema` and
`test-select-comparison-base` from `language: system` hooks in
`.github/pre-commit-ci.yaml` to `language: python` hooks with pinned
`additional_dependencies` (`jsonschema==4.25.1` and `pyyaml==6.0.4` for
`eval-corpus-schema`; `pyyaml==6.0.4` for `test-select-comparison-base`)
in `.pre-commit-config.yaml`. Both hooks now declare every
non-standard-library import they make, so neither meets cause 5 of the
Placement rule, and both move back to the gate configuration.

This amendment supersedes the November 2026 (#585) placement table's
rows for `eval-corpus-schema` and `test-select-comparison-base`:
neither names a CI cause as of this commit. It also supersedes that
table's `test-pre-commit-cache` row: issue #581 already deleted the
`test-pre-commit-cache` hook and `scripts/test_pre_commit_cache.py`
before this change, so that row no longer names an existing hook.

`eval-corpus-schema` gains a companion `test-eval-corpus-schema` hook
that runs the existing `eval/corpus/test_contract.py` module,
supplying the negative-fixture coverage that the Negative fixture
subsection recorded as missing. The new
`test_cli_fails_with_diagnostic_on_empty_corpus` test is
`eval-corpus-schema`'s negative fixture: it runs `validate.main()`
against an empty corpus root and asserts a nonzero exit and the named
diagnostic. The following row extends the verified checker table:

| Hook | Test hook | Negative test | Expected diagnostic |
| --- | --- | --- | --- |
| `eval-corpus-schema` | `test-eval-corpus-schema` | `eval/corpus/test_contract.py:122` | `no example fixtures found` |

After this amendment, the gate configuration keeps 34 local hooks: 22
`language: python`, 1 `language: pygrep`, and 11 `language: system`.
`.github/pre-commit-ci.yaml` keeps 10 local hooks plus the 3 remote
entries.

This amendment references `.pre-commit-config.yaml`,
`.github/pre-commit-ci.yaml`, and `eval/corpus/test_contract.py`.

## Amendment (December 2026, #628)

**[Amended December 2026, #628]**

On 2026-12-01, module discovery replaced the static Go module job list
in `.github/workflows/ci-workflow.yaml` (issue #628), because the
static list left `tests/gherkin` without the shared module checks. The
`discover-go-modules` job runs `scripts/discover_go_modules.py`, and
the `go-module-checks` matrix job runs the shared composite action for
each discovered module. The `scm` and `wms` jobs keep only their
module-specific build steps, and the `drafting-table` job is removed.
The `validator` job keeps `Set up Go`, `Select the comparison base`,
and its build, because the validator build uses `-mod=vendor`.
`test-discover-go-modules` stays in the gate configuration, because no
CI-placement cause applies; `scripts/check_gate_invariant.py` reports the
resulting hook count. This amendment supersedes the #560
statement that the `scm`, `wms`, `validator`, and `drafting-table` jobs
call the composite action and that `ci-success` lists `drafting-table`.

## Amendment (December 2026, #538)

**[Amended December 2026, #538]**

Issue #538 replaces the regex parser in `scripts/check_portable_null_device.py`
with a Go standard library AST checker in `scripts/nulldevice/`. The verified
checker table at commit `4269c68` records the Python negative fixture
`scripts/test_check_portable_null_device.py:279`. That file now holds only
tests for the Python wrapper, and the line number no longer identifies the
negative fixture. The table stays as the historical record. The current
negative fixture and placement are:

| Hook | Test hook | Negative test | Expected diagnostic |
| --- | --- | --- | --- |
| `check-portable-null-device` | `test-check-portable-null-device` | `scripts/nulldevice/main_test.go:108` | `os.DevNull` |
| `test-check-portable-null-device-wrapper` | itself | `scripts/test_check_portable_null_device.py:100` | `os.DevNull` |

The checker runs the Go toolchain, so `check-portable-null-device` and
`test-check-portable-null-device` move from the gate configuration to the CI
configuration under Cause 2 of the placement rule. The new
`test-check-portable-null-device-wrapper` hook starts in the CI configuration
under the same cause:

| Hook | Placement | Cause |
| --- | --- | --- |
| `check-portable-null-device` | CI | Cause 2: Needs the Go toolchain |
| `test-check-portable-null-device` | CI | Cause 2: Needs the Go toolchain |
| `test-check-portable-null-device-wrapper` | CI | Cause 2: Needs the Go toolchain |

The `test-check-portable-null-device-wrapper` hook runs
`scripts/test_check_portable_null_device.py`, which also runs the checker
end to end. This amendment references `.pre-commit-config.yaml`,
`.github/pre-commit-ci.yaml`, `scripts/check_portable_null_device.py`,
`scripts/test_check_portable_null_device.py`, and
`scripts/nulldevice/main_test.go`.

## Related Documents

- [ADR-0001: One-File-Per-Record YAML Storage Format](0001-requirements-storage-format.md)
- [ADR-0002: EARS Specification Record Schema](0002-ears-specification-record-schema.md)
- [ADR-0003: EARS Manager Storage Layout and Schema Version Keys](0003-ears-manager-storage-layout.md)
- [ADR-0004: Adopt ProtoBot V2](0004-adopt-protobot-v2.md)
- [Issue #442: Define ADR supersession, rename, and deletion lifecycle in AGENTS.md Rule 7 and check_adr_amendments.py](https://github.com/redhat-et/ProtoBot/issues/442)
- [Issue #512: Govern module-level README files under AGENTS.md sibling entry and terminology rules](https://github.com/redhat-et/ProtoBot/issues/512)
- [Issue #520: Enforce baseline ceiling retention and warn-threshold parity in check_baseline_ratchet.py](https://github.com/redhat-et/ProtoBot/issues/520)
- [Issue #524: Bootstrap pre-commit hook cache for sandboxed agent runs](https://github.com/redhat-et/ProtoBot/issues/524)
- [Issue #544: Vendor validator dependencies or scope spec-validator hook to prevent offline build failures in pre-commit](https://github.com/redhat-et/ProtoBot/issues/544)
- [Issue #550: Convert the PyPI-capable cloned pre-commit hooks to repo: local](https://github.com/redhat-et/ProtoBot/issues/550)
- [PR #496: fix(#442): define ADR supersession, rename, and deletion lifecycle](https://github.com/redhat-et/ProtoBot/pull/496)
- [PR #523: docs(#512): govern module README files under AGENTS.md sibling rules](https://github.com/redhat-et/ProtoBot/pull/523)
- [PR #555: fix(#550): convert GitHub-cloning pre-commit hooks to repo: local](https://github.com/redhat-et/ProtoBot/pull/555)
- [fullsend#9694: Sandbox TLS environment dropping](https://github.com/fullsend-ai/fullsend/issues/9694)
- [agents#2105: Sandbox git TLS configuration](https://github.com/fullsend-ai/agents/issues/2105)
- [agents#577: Husky hook conflict in commit path](https://github.com/fullsend-ai/agents/issues/577)
- [agents#2091: AGENTS.md offline lint runner configuration](https://github.com/fullsend-ai/agents/issues/2091)

## Amendment (December 2026, #671)

**[Amended December 2026, #671]**

On 2026-12-01, issue #671 moved the `gate-rehearsal` environment out of inline
bash in `.github/workflows/ci-workflow.yaml` into one standard-library script,
`scripts/rehearse_gate.py`. The `gate-rehearsal` job now invokes
`scripts/rehearse_gate.py`, so local developer runs and CI runs use identical
logic.

Local callers run `python3 scripts/rehearse_gate.py` to rehearse the current
working tree, or `python3 scripts/rehearse_gate.py --rev REV` to rehearse a
committed revision. The script copies the repository into a temporary directory
and runs the rehearsal on that copy. It never changes the caller's refs or
working tree.

The rehearsal rules in `### Rehearsal` remain unchanged except for the
restricted `PATH` tool set. This amendment supersedes the words "and POSIX
utilities" in the `### Rehearsal` bullet that lists the restricted `PATH`
contents. The authoritative restricted-`PATH` tool set is `git`, `python3`, and
`pre-commit` only. No other command resolves under that `PATH`, and any hook
that needs another command fails the rehearsal. The earlier wording described
utilities that the CI job never linked into the restricted directory.
Consequently, a hook that needed `bash` passed locally and failed in CI.

`scripts/rehearse_gate.py` verifies that the `pre-commit` executable it runs
matches the Fullsend pin (`FULLSEND_PRE_COMMIT_VERSION`) in `scripts/lint.py`.
This check ensures the rehearsal continues to prove the Fullsend `pre-commit`
version.

A new hook in the gate configuration, `test-rehearse-gate`, runs
`scripts/test_rehearse_gate.py` to cover `scripts/rehearse_gate.py`. Because
`test-rehearse-gate` runs a `scripts/test_*.py` module, it is a
repository-owned checker hook under `### Rehearsal` and provides its own
negative fixture. `SkipPredicateTests.test_rejects_a_disallowed_hook`
(`scripts/test_rehearse_gate.py:210`) supplies that negative fixture. It passes
`ruff-check....(no files to check)Skipped` to `fail_on_skip`, expects
`RehearsalError`, and asserts that the diagnostic contains `ruff-check` (from
`Hook ruff-check was skipped`). `scripts/rehearse_gate.py` maps `RehearsalError`
to exit 1. The following row extends the verified checker table:

| Hook | Test hook | Negative test | Expected diagnostic |
| --- | --- | --- | --- |
| `test-rehearse-gate` | itself | `scripts/test_rehearse_gate.py:210` | `ruff-check` |

The test module covers the rehearsal contract: the skip predicate, environment
constructors and probes, the two-run loop, positive-control commands,
repository-redirect isolation, copy configuration, and cleanup.

When issue #380 (thin workflows) lands, `scripts/rehearse_gate.py` is
expected to move to the `ci/` location that issue #380 selects.

Rationale: Moving ~200 lines of inline workflow bash into one reusable script
eliminates CI-versus-local drift. It lets developers and sandboxed agents
verify the minimal-`PATH` gate invariant locally before pushing.

Affected files are `AGENTS.md` (local rehearsal requirement when editing
`.pre-commit-config.yaml`), `.pre-commit-config.yaml` (`test-rehearse-gate`),
`.github/workflows/ci-workflow.yaml` (`gate-rehearsal` delegation),
`scripts/rehearse_gate.py`, and `scripts/test_rehearse_gate.py`. No document
under `docs/architecture/`, `docs/architecture.md`, or `docs/vision.md`
describes the gate rehearsal or the rehearsal `PATH`. Therefore, no
architecture document changes accompany this amendment.

## Amendment (December 2026, #380)

**[Amended December 2026, #380]**

Issue #380 establishes thin GitHub workflow bindings and selects `ci/Makefile`
as the task runner and `ci/run.py` as the task entry point.

The December 2026 (#671) amendment expected `scripts/rehearse_gate.py` to move
to the `ci/` location when issue #380 landed. Instead,
`scripts/rehearse_gate.py` and `scripts/test_rehearse_gate.py` stay in
`scripts/`. The `rehearse-gate` task in `ci/Makefile` and `ci/run.py` runs
`scripts/check_gate_invariant.py`, then `scripts/rehearse_gate.py`. That design
keeps the rehearsal code path identical for CI and developers.

In `.github/workflows/ci-workflow.yaml`, the `gate-rehearsal` job now calls
`make -f ci/Makefile rehearse-gate` instead of running the scripts directly. The
`pre-commit`, `validator`, and `evidence` jobs also call `ci/` tasks (`lint`,
`validate`, and `evidence`). The `split-gate` job calls `make -f ci/Makefile
profile`.

Rationale: Keeping the rehearsal script in `scripts/` avoids moving an existing
gate-checked module and its tests while delegating workflow execution to `ci/`.
The task reference is `ci/README.md`.

No document under `docs/architecture/`, `docs/architecture.md`, or
`docs/vision.md` changes, because this amendment only records the selected
task-runner location.

## Amendment (December 2026, #380 job list)

**[Amended December 2026]**

The job list in the December 2026 (#380) amendment also includes
`go-module-checks`, which calls the `go-module` task. The `ci-success` job
calls the `aggregate` task and accepts the expected specification-profile
skips.

## Amendment (December 2026, #679)

**[Amended December 2026, #679]**

Issue #679 makes every merge-gate check derive its comparison base from
the GitHub event. This amendment updates `### Base-aware validation` and
the December 2026 #380 job list amendment.

`scripts/select_comparison_base.py` now dispatches on
`GITHUB_EVENT_NAME`:

- A push to a non-default branch uses `push.before`, reduced to its
  merge base with `HEAD`.
- A `workflow_dispatch` run uses the required `base_sha` input, reduced
  to its merge base with `HEAD`. A `workflow_dispatch` run on a tag ref
  still runs the gate.
- Base selection fails closed on a tag push or a new-branch push.

In `.github/workflows/ci-workflow.yaml`, the `pre-commit`, `validator`,
and `split-gate` jobs skip a tag push and a push that creates a
non-default branch. A push that creates a non-default branch has no
comparison base, so the comparison-based gate does not run.
`ci/aggregate.py` accepts those skips. On a tag push, the build,
evidence, and gate-rehearsal jobs still run. A release tag must point at
a commit that passed the gate on the default branch.

`scripts/check_baseline_ratchet.py` now resolves its comparison base
from the event in CI. It no longer fetches the base baseline over HTTP.
It also no longer skips a shallow push checkout. A missing base fails
closed. This amendment supersedes the "Needs a default-branch ref" rows
for `baseline-ratchet` (Decision item 4 and #585), because the ratchet
now resolves an event-derived comparison base.

The `pre-commit` lint step forwards `push.before` (`PUSH_BEFORE_SHA`),
so a default-branch push still resolves a base. The workflow no longer
exports `BASELINE_RATCHET_BASE_REF`. The ratchet now reads
`GITHUB_BASE_SHA` and the event base variables.

Rationale: The old selector resolved mutable default-branch refs, so a
concurrent push could change the comparison base. Event-derived bases
make the comparison deterministic. The tag and new-branch policies
remove cases with no comparison base.

Affected documents are `docs/architecture/git-integration.md`,
`ci/README.md`, and this ADR. See
[Git and Project-Repository Integration](../architecture/git-integration.md)
for the updated gate and tag policy.

## Amendment (December 2026, #694)

**[Amended December 2026, #694]**

Issue #694 updates the tag-push policy in the December 2026 (#679) amendment.
The comparison-based gate (`pre-commit` and `validator`) now runs on a tag
push. The policy for a push that creates a non-default branch stays unchanged.

For a release tag (`v<major>.<minor>.<patch>`),
`scripts/select_comparison_base.py` selects the highest ancestor release tag by
version order. Both the validator and the baseline ratchet use that commit as
the exact comparison base. When no previous release tag exists, or for a
non-release tag, base selection uses the default-branch bootstrap. That
bootstrap uses `HEAD^1` when the tagged commit is on the default branch, and
otherwise uses the merge base with the default branch. Base selection fails
closed when a previous release tag cannot resolve, or when release tags exist
but none is an ancestor of the tagged commit. It also fails closed when the
selected base equals the tagged commit, or when the bootstrap base cannot
resolve.

In `.github/workflows/ci-workflow.yaml`, `pre-commit` and `validator` skip only
a push that creates a non-default branch, and both checkouts set
`fetch-tags: true`. The `split-gate` job still skips a tag push, because a
release-to-release diff is a mixed diff by construction and the split gate
cannot classify it. `ci/aggregate.py` now expects only `split-gate` to skip on
a tag push. This supersedes the #679 statements that base selection fails
closed on a tag push and that `pre-commit` and `validator` skip tag pushes.

Rationale: The tag run now certifies approved text and baselines against the
prior release. CI no longer relies on the assumption that the tag points at a
commit that passed the gate on the default branch.

Updated documents are `docs/architecture/git-integration.md`
([Gates and labels](../architecture/git-integration.md#gates-and-labels)),
`ci/README.md`, `validator/README.md`, and this ADR.

## Amendment (December 2026, #687)

**[Amended December 2026, #687]**

On 2026-12-02, `scripts/check_gate_invariant.py` gained a hook
`files:` trigger invariant. The checker parses every hook whose entry
runs a `python` or `python3` script under `scripts/` and detects each
`Path.glob`, `Path.rglob`, `glob.glob`, or `glob.iglob` call whose
directory resolves under `scripts/`. It requires the hook's effective
trigger to select every file that glob matches.

The effective trigger follows pre-commit's file selection. A hook with
`always_run: true` runs without a file match, so it satisfies the
invariant. Otherwise a file is selected when it matches the hook's
`files:` regex and the top-level `files:` regex, and matches neither the
hook's `exclude:` regex nor the top-level `exclude:` regex. A hook
without a `files:` key matches every path. The checker applies each
regex with `re.search` against the repository-relative path.

A script can bind the same alias name in several functions, so the
checker keeps every binding of a name as a candidate and reports a scan
when any candidate resolves under `scripts/`.

The rule closes the bypass that issue #673 corrected by hand. The
`test-lint-wrapper` gate hook runs `scripts/test_lint.py`, which globs
`scripts/*.py` to prove that no script invokes a bare shell
interpreter. Its `files:` regex listed a hand-maintained subset of
script names, so a change to an unlisted script (for example
`scripts/test_select_comparison_base.py`) skipped the proof locally and
in agent sandboxes while the hook still passed. The regex lived in a
different file from the glob, so review could not keep them aligned;
the rehearsal now checks the alignment deterministically.

Detection is deliberately scoped to globs of directories under
`scripts/`. A repository-wide `rglob` (`scripts/test_rehearse_gate.py`
uses one to snapshot a worktree) and a glob of `docs/decisions/*.md`
(`scripts/test_check_adr_amendments.py` reads the decision records) do
not claim that the hook must run for every repository file, so the rule
ignores them. Only a constant glob pattern is evaluated; a computed
pattern is ignored rather than guessed at, and the hook `types:` and
`exclude_types:` filters are not evaluated.

The negative fixture is
`CheckConfigTests.test_hook_files_pattern_must_cover_globbed_scripts`
(`scripts/test_check_gate_invariant.py:1019`). It declares a hook whose
entry globs `scripts/*.py` while its `files:` regex names one script,
and asserts one diagnostic naming the hook and the mismatched files.
Further fixtures cover a hook-level and a top-level `exclude:`, a
top-level `files:`, `always_run: true`, an alias rebound in another
function, and the `glob.glob`, `glob.iglob`, and `from glob import glob`
forms.

Affected files are `scripts/check_gate_invariant.py`,
`scripts/test_check_gate_invariant.py`, and this record. No document
under `docs/architecture/`, `docs/architecture.md`, or `docs/vision.md`
describes the gate invariant's hook triggers. Therefore, no
architecture document changes accompany this amendment.

## Amendment (December 2026, #731)

**[Amended December 2026, #731]**

Issue #687 proposed two invariant rules. The #687 amendment above
implemented Rule 1 (a hook's trigger must cover every script its entry
globs). PR #690 explicitly deferred Rule 2 (a hook's trigger must not
name a script its entry neither imports nor exercises) to a follow-up,
because a naive reading of Rule 2 conflicted with `files:` patterns
already on `main`: `test-git-base` and `test-ci` list consumers of the
shared `scripts/git_base.py` and `scripts/ci.py` helpers, not scripts
those test modules import directly. When PR #690 merged, it closed
issue #687 and left Rule 2 untracked until issue #731 filed it as a
follow-up.

`scripts/check_gate_invariant.py` now implements Rule 2 for every hook
whose entry runs a `scripts/test_*.py` module and sets a hook-level
`files:` key. A listed `scripts/*.py` file is related, and so exempt
from the rule, when any of the following holds:

1. The entry script imports it, directly or transitively
   (`_scan_entry_imports`, the same module-scope import scan Rule 1
   already performs beyond the entry script itself).
2. A directory scan in the entry script requires it (Rule 1,
   `_scripts_scan_patterns`): `test-lint-wrapper` globs `scripts/*.py`,
   so every script stays a legitimate trigger for it regardless of
   import graph.
3. It belongs to a helper cluster reachable from the entry script:
   reaching any member of a helper cluster (the shared helper or any of
   its declared consumers in `HELPER_CONSUMERS`) exempts the helper and
   all of its declared consumers. A consumer that only imports the
   helper inside a function body -- guarded, per this ADR, because the
   import resolves differently when the module is reached as
   `scripts.<name>` rather than run directly -- is invisible to the
   module-scope scan in point 1, so `HELPER_CONSUMERS` groups them into
   clusters explicitly. The allowlist holds three entries today:
   `scripts/git_base.py` (consumers: `check_adr_amendments.py`,
   `check_spec_validator.py`, `check_baseline_ratchet.py`),
   `scripts/ci.py` (consumers: `check_harness_integrity.py`,
   `lint.py`, `check_spec_validator.py`), and
   `scripts/markdown_fence.py` (consumer: `check_validator_spec_parity.py`).
   Keep this allowlist small; a new entry needs an amendment here.
4. It is declared in the test module's module-level `COVERS` tuple,
   which explicitly names scripts the test exercises without importing
   (such as scripts copied into a test checkout or executed by a shell
   wrapper or subprocess).
5. It is the companion test script of a script already covered by
   points 1-4 (`_companion_test_script`), so a hook may trigger on a
   checker and its test together.

Rule 2 evaluates hook-level `files:` keys only. A hook with no
hook-level `files:` key names no specific script, matching every path
when no top-level `files:` key is present. Top-level `files:` keys are
left to Rule 1 because repository hooks narrow their triggers at the
hook level. Candidate checks inspect top-level `scripts/*.py` files,
matching Rule 1's non-recursive directory scan scope. Hooks with
`always_run: true` are exempt for the same reason Rule 1 exempts them.

Implementing Rule 2 against `main`'s actual configuration found one
stale trigger predicted by this exemption list:
`test-select-comparison-base` listed `scripts/host_tool.py`, added
when `scripts/test_select_comparison_base.py` called
`host_tool.require_host_binary` (commit `7fe17fa0`), but the
follow-up work for issue #380 (commit `12fc5cd6`) removed that call
without pruning the trigger. This amendment removes `host_tool` from
that hook's `files:` pattern, which is exactly the class of
regression issue #673 and this rule exist to catch.

The positive and negative fixtures are in
`scripts/test_check_gate_invariant.py`'s `CheckConfigTests`, named
`test_trigger_precision_*`: a directly imported script passes, a
declared `COVERS` script passes for a script exercised through a
copied path, a declared `HELPER_CONSUMERS` consumer passes alongside a
genuinely unrelated script added to the same `files:` pattern, which
fails, and a scan-required script, a hook with no `files:` key, an
`always_run: true` hook, and a non-test entry script are all exempt.

Affected files are `scripts/check_gate_invariant.py`,
`scripts/test_check_gate_invariant.py`, `.pre-commit-config.yaml`, and
this record. No document under `docs/architecture/`,
`docs/architecture.md`, or `docs/vision.md` describes the gate
invariant's hook triggers. Therefore, no architecture document changes
accompany this amendment.

## Amendment (December 2026, #698)

**[Amended December 2026, #698]**

Issue #698 evaluates the `ci-success` aggregate gate from a trusted
revision instead of the pull request checkout. In
`.github/workflows/ci-workflow.yaml`, the `ci-success` job checks out a
trusted revision into a separate path and runs `make -f ci/Makefile
aggregate` from that checkout. It resolves the trusted revision in
order: the `pull_request` base SHA, the `merge_group` base SHA, or the
`workflow_dispatch` `base_sha` input. For a `push` event, including a
tag push, it uses `github.sha`. The job fails closed with an error
annotation when no trusted revision resolves. It also fails closed when
the trusted checkout or the aggregate task cannot run.

The trusted copy of `ci/aggregate.py` enforces its own `ALL_JOBS`
membership through a membership handshake. An unrecognized job in
`NEEDS_JSON` must report `success`. A skipped, failed, or cancelled
unrecognized member fails the gate, and any `ALL_JOBS` member missing
from `NEEDS_JSON` is an error. To add a job, land both `needs` and
`ci/aggregate.py` edits in a process-only pull request so it runs under
the implementation profile. The base evaluator requires the newcomer to
report `success` until a later base revision names it. The new job must
also run on the default branch, because a skip there fails the
default-branch aggregate, as `discover-go-modules` does.

The change keeps existing check profile, tag-push, new-branch-push, and
default-branch skip rules. The `test-ci-workflow-trusted-source` hook in
`.github/pre-commit-ci.yaml` statically checks the workflow wiring.

Three limits remain outside the trusted-revision checkout. First, the
trusted evaluator consumes the `split-gate` job's `profile` output.
Profile selection uses `ci/run.py`, the split-gate classifier under
`validator/`, and base selection under `scripts/`. The `validator/` and
`scripts/` paths are implementation-class and are not protected paths,
so this change does not mechanically protect them. Second, the trusted
checkout does not cover `.github/workflows/ci-workflow.yaml`, because a
`pull_request` run uses the workflow definition from the pull request's
merge commit. Human review of `.github/workflows/` changes remains the
control for that surface.

Third, for a `push` event, the trusted revision is the pushed commit
(`github.sha`). A push that changes `ci/aggregate.py` therefore runs its
own aggregate logic. The merge gate runs on `pull_request` and
`merge_group` runs, which use the base revision. A push requires
repository write access, and the gate cannot block a commit that is
already on the branch or tagged.

Rationale: Running the aggregate from the pull request checkout allowed
a pull request to change the `ci/` gate logic that judged it.
Comparison-base selection in the gate jobs already anchored their
comparison data to an event-derived base. Evaluating `ci/aggregate.py`
from the trusted revision enforces existing gate rules against new
changes while the membership handshake supports adding new jobs safely.

Affected documents are `docs/architecture/git-integration.md`,
`docs/architecture/ProtoBotV2.md`, `docs/architecture.md`,
`ci/README.md`, and this ADR. See
[Git and Project-Repository Integration](../architecture/git-integration.md)
for the branch-protection contract and [CI tasks](../../ci/README.md) for
the task reference.

## Amendment (December 2026, #758)

**[Amended December 2026, #758]**

The December 2026 (#687) amendment above describes the `test-lint-wrapper`
proof as showing only "no script invokes a bare shell interpreter." PR #738
(closing #711) extended that proof later, so the sentence became stale.
As of issue #754, fixed by PR #775, `scripts/test_lint.py` proves two things
for every `scripts/*.py` file (excluding `scripts/host_tool.py` and its test,
which exist to be the resolution path other scripts route through): no file
invokes a bare shell interpreter (`_BARE_SHELL_INTERPRETERS`: `bash`, `sh`,
`zsh`, `ksh`, `dash`), and no file invokes a bare host utility absent from the
gate rehearsal's minimal PATH (`_BARE_HOST_UTILITIES`: `sleep`, `cat`, `grep`,
`sed`, `awk`, `head`, `tail`, `curl`, `wget`, `kill`, `timeout`, `ls`; distinct
from `scripts/rehearse_gate.py`'s `MINIMAL_PATH_TOOLS`, issue #711).

Both scanners share one AST traversal (`_bare_argv_program_violations` plus
`_nested_body_violations`, unified by PR #775): each inspects direct
`subprocess.run`/`call`/`check_call`/`check_output`/`Popen` call sites, and
also parses static string and f-string bodies (such as a generated test
wrapper script's embedded source, the PR #701 failure mode) as nested
Python source and re-runs the same call-site scan over them. A wrapper body
built dynamically at run time, rather than as a static string or f-string
literal, still escapes both passes; this limit is unchanged by PR #775's
unification.

The `test-lint-wrapper` hook's `files:` trigger
(`^(scripts/[^/]+\.py|\.github/workflows/ci-workflow\.yaml|\.fullsend/harness/[^/]+\.ya?ml)$`)
already matches every `scripts/*.py` file that
`BareSubprocessInvocationTests._scanned_scripts` globs, so the hook satisfies
`scripts/check_gate_invariant.py`'s trigger-coverage rule (the December 2026
`#687` amendment above) without a module-level `COVERS` declaration: the glob
and the trigger share the same wildcard scope rather than a hand-maintained
subset.

Negative fixtures proving the proof's current scope are
`BareSubprocessInvocationTests.test_no_script_invokes_a_bare_shell_interpreter`
and `test_no_script_invokes_a_bare_host_utility` (`scripts/test_lint.py`);
positive fixtures proving the scanners still detect each failure mode include
`test_scan_detects_bare_host_utility_fixture`,
`test_scan_detects_bare_host_utility_in_fake_wrapper_body`, and
`test_scan_detects_bare_shell_interpreter_in_fake_wrapper_body`.

Affected files are `scripts/test_lint.py` and this record. No document under
`docs/architecture/`, `docs/architecture.md`, or `docs/vision.md` describes
the `test-lint-wrapper` proof's scope, so no architecture document changes
accompany this amendment.

## Amendment (December 2026, #760)

**[Amended December 2026, #760]**

PR #746 merged the review fixes for issue #731 and closed it, so the
"Amendment (December 2026, #731)" section above is now accepted
history and is corrected here rather than rewritten in place. Two
gaps remain in that section.

First, review feedback on PR #746 added a module-level `COVERS`
declaration to `scripts/test_pre_protobot_coordinator.py`
(`COVERS = ("scripts/verify_evidence_artifact.py",)`) so that script's
test hook stays a legitimate trigger under Rule 2 point 4. That file
should have been listed alongside `scripts/check_gate_invariant.py`,
`scripts/test_check_gate_invariant.py`, and `.pre-commit-config.yaml`
in the #731 amendment's "Affected files" paragraph. It is an affected
file of that amendment and is noted here for the historical record.

Second, the #731 amendment's Rule 2 point 4 says `COVERS` "explicitly
names scripts" a test exercises without importing them, but does not
state that the declared names must be string literals. The parser,
`_module_covers` in `scripts/check_gate_invariant.py`
(`scripts/check_gate_invariant.py:1585-1610`), walks a module-level
`COVERS` tuple, list, or set and collects only elements that are an
`ast.Constant` holding a `str` value; it applies the same check to a
bare (non-sequence) `COVERS` assignment. A computed value, such as
`COVERS = (str(PATH),)`, parses to an `ast.Call` node rather than an
`ast.Constant`, so `_module_covers` silently excludes it: the script
stays untracked for Rule 2 with no diagnostic identifying why.
`COVERS` entries must be written as string literals for the parser to
recognize them.

This amendment changes only this record. The #731 amendment's affected
files also include `scripts/check_gate_invariant.py` and
`scripts/test_pre_protobot_coordinator.py`. No document under
`docs/architecture/`, `docs/architecture.md`, or `docs/vision.md`
describes the gate invariant's hook triggers. Therefore, no architecture
document changes accompany this amendment.

## Amendment (December 2026, #801)

**[Amended December 2026, #801]**

Issue #801 added `scripts/check_markdown_atx_headings.py`, an offline
gate check for the MD018 (no-missing-space-atx) failure mode, and its
companion test hook. The check imports `scripts/markdown_fence.py`'s
`fenced_code_mask` inside a function body (guarded, per this ADR,
because the import resolves differently when the module is reached as
`scripts.<name>` rather than run directly), so the module-scope import
scan does not see it. PR #818 therefore declares
`scripts/check_markdown_atx_headings.py` as a `scripts/markdown_fence.py`
consumer in `HELPER_CONSUMERS`
(`scripts/check_gate_invariant.py`), alongside
`scripts/check_validator_spec_parity.py`; the `test-markdown-atx-headings`
hook's `files:` pattern may name both `markdown_fence.py` and
`check_markdown_atx_headings.py`. The `HELPER_CONSUMERS` allowlist entry
added by PR #818 is documented here as this amendment requires.

The check itself does not change the rules of this record. It is an
offline, standard-library-only equivalent for exactly the MD018 failure
mode; `markdownlint-cli2` remains in `.github/pre-commit-ci.yaml` under
this ADR.

Affected files are `scripts/check_gate_invariant.py`,
`scripts/check_markdown_atx_headings.py`,
`scripts/test_check_markdown_atx_headings.py`, `.pre-commit-config.yaml`,
and this record. No document under `docs/architecture/`,
`docs/architecture.md`, or `docs/vision.md` describes the gate
invariant's hook triggers. Therefore, no architecture document changes
accompany this amendment.

## Amendment (December 2026, #830)

**[Amended December 2026, #830]**

The December 2026 (#380) amendment above states that `ci/Makefile`'s
`rehearse-gate` task runs `scripts/check_gate_invariant.py`, then
`scripts/rehearse_gate.py`, "to keep the rehearsal code path identical
for CI and developers." That identity held only through the `ci/` task:
a caller that ran `python3 scripts/rehearse_gate.py` directly -- the
command `AGENTS.md` names for pre-push rehearsal when a developer or
agent creates, modifies, or moves a `.pre-commit-config.yaml` hook --
never invoked `scripts/check_gate_invariant.py` at all. PR #778's gate
configuration change rehearsed clean under direct local invocation and
failed the `check_gate_invariant` diagnostic as soon as CI ran it
through the `ci/` task, which issue #830 reports.

`scripts/rehearse_gate.py` now runs the gate invariant check itself, as
a preflight step, before it copies the repository or builds a toolchain:
`main` calls the new `check_gate_invariant_preflight` function
immediately after argument validation and returns 1 without creating a
temporary rehearsal directory when the check fails.
`check_gate_invariant_preflight` imports
`scripts/check_gate_invariant.py` lazily, inside the function body, the
same way `fullsend_pre_commit_version` imports `scripts/lint.py`: a
function-scope import is not scanned for a repository file this script
only reaches (Decision item 1 of this record limits a `language: system`
hook to standard-library imports, and the `scripts/check_gate_invariant.py`
docstring states that function and method bodies are not scanned, because
they do not execute at import time). A new `--no-invariant` flag skips the
preflight for isolated debugging of the rehearsal itself.

This closes the parity gap `ci/Makefile`'s `rehearse-gate` task could
not: `python3 scripts/rehearse_gate.py`, run directly, now proves the
same invariant the `ci/` task proves, in both the job and isolated
environments described under `### Rehearsal`. `ci/Makefile`'s
`rehearse-gate` task is unchanged and still runs
`scripts/check_gate_invariant.py` as a separate step ahead of
`scripts/rehearse_gate.py`; the two checks now agree because they check
the same unmodified checkout, so the CI task's own step is a harmless,
redundant repeat rather than a second code path.

Because `GateInvariantPreflightTests` executes
`check_gate_invariant_preflight`, which reaches
`scripts/check_gate_invariant.py`'s `import yaml`, the
`test-rehearse-gate` hook in `.pre-commit-config.yaml` is converted from
`language: system` to `entry: python scripts/test_rehearse_gate.py`,
`language: python`, with `additional_dependencies: [pyyaml==6.0.4]`,
matching `test-lint-wrapper`. `scripts/test_rehearse_gate.py` covers the
preflight: `GateInvariantPreflightTests` tests that
`check_gate_invariant_preflight` passes on the real gate configuration
and fails on a violating configuration with a diagnostic naming the
hook, and `RehearsePreflightTests` mocks `check_gate_invariant_preflight`
to prove `main` halts before any temporary directory on a failing check,
proceeds to rehearsal on a passing one, and skips the check entirely
under `--no-invariant`. The test module imports neither
`scripts/check_gate_invariant` nor PyYAML at module scope; the preflight
imports the checker lazily, at run time.

Rationale: A preflight check that only the CI task path exercises is not
a rehearsal; it is a second, divergent implementation of "rehearse the
gate," and the `### Rehearsal` name's whole purpose is one
implementation both callers share. Moving the check into
`scripts/rehearse_gate.py` itself, rather than relying on every caller
to chain it first, makes the script responsible for its own documented
invariant.

Affected files are `.pre-commit-config.yaml` (the `test-rehearse-gate`
hook became `language: python` with `pyyaml==6.0.4` in
`additional_dependencies`), `scripts/rehearse_gate.py`,
`scripts/test_rehearse_gate.py`, and this record. No document under
`docs/architecture/`, `docs/architecture.md`, or `docs/vision.md`
describes the gate rehearsal or the rehearsal invariant check.
Therefore, no architecture document changes accompany this amendment.

## Amendment (December 2026, #767)

**[Amended December 2026, #767]**

Issue #767 changes the `push` trigger in
`.github/workflows/ci-workflow.yaml`. The workflow now runs the `push`
trigger only on the default branch (`branches: [main]`) and on tags
(`tags: ["*"]`). The trigger replaces
`branches-ignore: ["gh-readonly-queue/**", "agent/**"]` with a
positive branch list.

A push to a non-default branch now starts no CI run. A `pull_request`
into `main` validates the branch, and the merge queue validates a
queued commit. The #679 and #694 statements about a push to another
branch no longer describe an event that reaches CI.

`scripts/select_comparison_base.py` and `ci/aggregate.py` keep their
non-default-branch push paths as defense in depth. A future trigger
change that admits a new non-default branch push would skip the
comparison-based gate jobs, because `push.before` is the zero SHA, and
the aggregate accepts those skips. A push to an existing non-default
branch would run `pre-commit`, `validator`, and `split-gate`. The
selector fails closed only when it cannot resolve or fetch
`push.before`.

Rationale: A force-push can replace the previous tip, so `push.before`
can become unreachable. The redundant push run then failed, and the
required `CI Workflow - Success` check blocked the Renovate pull
requests #764 and #766. A positive branch list also covers new bot
prefixes such as `dependabot/**`.

Updated documents are `docs/architecture/git-integration.md`,
`docs/architecture/components.md`,
`docs/architecture/source-control-manager.md`, `ci/README.md`, and
`validator/README.md`.

## Amendment (December 2026, #854)

**[Amended December 2026, #854]**

The December 2026 (#830) amendment above added
`check_gate_invariant_preflight` to `scripts/rehearse_gate.py` and
deferred its `scripts/check_gate_invariant.py` import to function
scope specifically because, in its own words, "a function-scope import
is not scanned for a repository file this script only reaches." A
later pull request (#841, issue #830's own follow-up) applied that
same property to a different end: it moved an import into function
scope in a reached module specifically so the module-scope-only scan
would never see the third-party `yaml` import that import led to.
Human review on PR #841 flagged this as blocking finding B1: a
developer running `pre-commit run --files` without PyYAML in the
ambient `python3` failed with `ModuleNotFoundError`, which the gate
invariant exists to prevent (Decision item 1). Issue #854 tracks the
gap: the AST scanner's exemption for function and method bodies in a
reached repository file, not just the entry script, was a blind spot
that any future change could exploit the same way, not a defect
unique to PR #841.

`_scan_repository_file` now scans a reached file's imports at every
nesting depth -- function and method bodies included -- the same way
`_scan_entry_imports` always scanned the entry script itself; the
module-scope-only exemption for reached files is removed.
Unconditionally scanning every depth would reject the lazy-sibling-import
pattern several reached modules already relied on specifically because
module-scope-only scanning could not see it: `scripts/lint.py`'s
`_load_config` imports PyYAML inside the function body (the original
reason the module-scope exemption existed, per this record's earlier
amendments), and `scripts/ci.py`, `scripts/lint.py`,
`scripts/check_validator_spec_parity.py`, and
`scripts/check_markdown_atx_headings.py` each guard a bare sibling
import (for example `scripts/ci.py`'s `try: import git_base` /
`except ImportError: from scripts import git_base`) inside a function
body for the same documented reason. A new `ALLOWED_DEFERRED_IMPORTS`
dict, keyed by repository-relative file path to the non-standard-library
module names that file may import lazily, follows the
`HELPER_CONSUMERS` pattern (December 2026, #731 amendment) to keep
`scripts/lint.py`'s PyYAML import legitimate. A second entry,
`scripts/check_gate_invariant.py: {"yaml"}`, is required for the same
reason the #830 amendment's own exemption existed: once function
bodies are scanned, `check_gate_invariant_preflight`'s deferred import
correctly recurses into `scripts/check_gate_invariant.py`, whose
module-scope `import yaml` (Decision item 2's rehearsal dependency,
used only in CI) is now visible to any `language: system` hook that
transitively reaches `scripts/rehearse_gate.py`. Any import not
registered in `ALLOWED_DEFERRED_IMPORTS` is a Decision item 1
violation like any other, regardless of nesting depth or a `try`
handler that only swallows `ImportError` (already a violation per the
August 2026 scanner rules this record's earlier amendments describe).

Scanning every depth also requires resolving the lazy-sibling-import
pattern's bare branch correctly instead of merely tolerating it
through an allowlist, because the bare import genuinely resolves to a
repository file, not a third-party package; allowlisting it would hide
the target module from the scanner the same way the original loophole
did. The interpreter sets `sys.path[0]` once, to the entry script's
own directory, for the life of the process, because every gate hook
entry runs `python3` directly against one script under `scripts/` (or
`scripts/tools/`) (Decision item 1); a reached file's bare import can
therefore still resolve against the entry script's own base at
runtime even when the reached file's own base (the directory its
package was imported from) does not satisfy it. `_resolve_bare_import`
retries a reached file's unresolved bare import against the entry
script's base before treating it as third-party, which is what lets
`scripts/ci.py`'s `import git_base` branch resolve when `ci.py` itself
is reached through a `scripts.`-prefixed import.

The positive and negative fixtures are in
`scripts/test_check_gate_invariant.py`'s `CheckConfigTests`:
`test_repository_module_function_nested_import_fails` and
`test_repository_module_method_nested_import_fails` reject an
unallowlisted deferred import in a reached module, while
`test_repository_module_function_nested_import_allowlisted_passes`
accepts one registered in `ALLOWED_DEFERRED_IMPORTS`.
`test_reached_module_bare_sibling_import_falls_back_to_entry_base` and
`test_reached_module_bare_import_without_entry_base_match_fails` cover
the entry-base fallback without masking a genuine third-party import.
`test_function_scoped_import_recurses_into_the_reached_module` and its
allowlisted counterpart prove a deferred import still recurses into
the module it reaches, closing the exact two-hop path PR #841 used.
`RepositoryConfigTests.test_repository_gate_configuration_satisfies_the_invariant`
checks `main`'s actual `.pre-commit-config.yaml` and continues to pass
with no diagnostics.

Affected files are `scripts/check_gate_invariant.py`,
`scripts/test_check_gate_invariant.py`, and this record. No document
under `docs/architecture/`, `docs/architecture.md`, or `docs/vision.md`
describes the gate invariant's import scanner. Therefore, no
architecture document changes accompany this amendment.

## Amendment (December 2026, #819)

**[Amended December 2026, #819]**

Issue #819 added `scripts/check_markdown_line_length.py`, an offline
gate check for the MD013 (line-length) failure mode, and its companion
test hook. PR #790 hard-wrapped `.fullsend/README.md` to 81 characters
on line 220 and failed CI's `markdownlint-cli2` hook
(`.github/pre-commit-ci.yaml`) five consecutive times over two hours
before the fix landed, because the offline gate
(`.pre-commit-config.yaml`) had no MD013 equivalent. This mirrors the
`#801` amendment above for MD018: the check imports
`scripts/markdown_fence.py`'s `fenced_code_mask`,
`scripts/frontmatter.py`'s `split_frontmatter`, and the shared
`scripts/markdown_scan.py` module's `find_repo_markdown_files` and
`relative_posix_path` (extracted from a duplicated copy in each Markdown
checker so the unreachable symlink-cycle guard does not propagate)
inside function bodies rather than at module scope, so
`scripts/check_gate_invariant.py`'s `HELPER_CONSUMERS` gains
`scripts/check_markdown_atx_headings.py` and
`scripts/check_markdown_line_length.py` as declared consumers of
`scripts/markdown_scan.py`, `scripts/check_markdown_line_length.py` as a
declared consumer of both `scripts/markdown_fence.py` (alongside
`scripts/check_validator_spec_parity.py` and
`scripts/check_markdown_atx_headings.py`) and `scripts/frontmatter.py`.
The test hooks' `files:` patterns name `markdown_scan.py` alongside the
checks and their test modules, and a `test-markdown-scan` hook runs the
shared helper's tests.

The check approximates markdownlint's MD013 with the default 80-column
limit and `stern: true` (a long line is allowed only when it contains
no spaces), `code_blocks: false` (fenced code blocks and indented code
blocks that do not interrupt a paragraph), and `tables: false` (GFM
pipe tables: a header row followed by a delimiter row with the same
number of cells, and the body rows until a blank line or another
block-level element starts; a lone `| ... |` line is not exempt). It
also excludes a leading YAML frontmatter block (matching
markdownlint's default frontmatter handling), a line that is exactly
one single-line CommonMark link reference definition (a label, a colon,
a destination, an optional title, and nothing else), a line consisting
solely of a Markdown link, image, or autolink (including a bare
`https?://` or `www.` URL, optionally emphasis-wrapped as
`**[text](url)**`), and a line whose content matches markdownlint's
`notWrappableRe` (`^(?:[#>\s]*\s)?\S*$`; only `#`, `>`, and
whitespace may precede the final run of non-whitespace, so a long
token after a list marker is not exempt). The 80-column limit is hard-coded to
markdownlint's default and is not read from the configuration; the
remaining differences from markdownlint are documented in the module
docstring. Probing this check and `markdownlint-cli2` against the same
fixtures (lone and real table rows, valid and invalid reference
definitions, indented code, headings with unbreakable tokens, and
table termination at blank lines and block starts) shows the same
MD013 result for each probed case.

The check itself does not change the rules of this record. It is an
offline, standard-library-only approximation of markdownlint's MD013
line-length rule; `markdownlint-cli2` remains in
`.github/pre-commit-ci.yaml` under this ADR.

Affected files are `scripts/check_gate_invariant.py`,
`scripts/check_markdown_line_length.py`,
`scripts/test_check_markdown_line_length.py`,
`scripts/check_markdown_atx_headings.py`,
`scripts/test_check_markdown_atx_headings.py`,
`scripts/markdown_scan.py`, `scripts/test_markdown_scan.py`,
`.pre-commit-config.yaml`, and this record. No document under
`docs/architecture/`, `docs/architecture.md`, or `docs/vision.md`
describes the gate invariant's hook triggers. Therefore, no
architecture document changes accompany this amendment.

## Amendment (December 2026, #873)

**[Amended December 2026, #873]**

Issue #873 and PR #882 moved `scripts/check_gate_invariant.py`'s
`import yaml` out of module scope and into `_load_config`'s function
body, eliminating the module-scope import that the #854 amendment
above cited when it added `scripts/check_gate_invariant.py: {"yaml"}`
to `ALLOWED_DEFERRED_IMPORTS`. That allowlist entry now names a
genuinely deferred import -- one `_load_config` performs only when
gate configuration is actively parsed -- rather than the unconditional
module-scope import the #854 amendment described. Deferring the
import this way also means `scripts/check_gate_invariant.py` no
longer raises `ModuleNotFoundError` at import time in an environment
that lacks PyYAML, since the import does not execute until a caller
invokes `_load_config`.

`scripts/rehearse_gate.py`'s `check_gate_invariant_preflight` wraps
the call to `check_gate_invariant_main` inside the same `try` block as
the import of `check_gate_invariant` itself, not only the import
statement, so it still catches the `ImportError` a missing PyYAML now
raises from inside `_load_config` -- instead of at module import
time -- and returns exit code 2, the same configuration-error code the
rest of that module uses for a missing prerequisite.

Affected files are `scripts/check_gate_invariant.py` (already amended
by PR #882) and this record. No document under `docs/architecture/`,
`docs/architecture.md`, or `docs/vision.md` describes the gate
invariant's deferred-import mechanics. Therefore, no architecture
document changes accompany this amendment.

## Amendment (December 2026, #856)

**[Amended December 2026, #856]**

Issue #856 added `scripts/check_markdown_emphasis_style.py`, an
offline gate check for the MD049 (emphasis-style) failure mode, and
its companion test hook. PR #846 introduced single-asterisk emphasis
(`*proposal*`, `*the*`) in `.fullsend/README.md`; review added a third
instance (`*and*`); `pre-commit run --files` passed cleanly and
`scripts/lint.py --files` failed only on the expected network-clone
error, so neither caught the defect before CI's `markdownlint-cli2`
hook (`.github/pre-commit-ci.yaml`) blocked the already-approved PR
with six MD049 errors. This mirrors the `#801` and `#819` amendments
above: the check imports `scripts/markdown_fence.py`'s
`fenced_code_mask`, `scripts/frontmatter.py`'s `split_frontmatter`,
and `scripts/markdown_scan.py`'s `find_repo_markdown_files` and
`relative_posix_path` inside function bodies rather than at module
scope, so `scripts/check_gate_invariant.py`'s `HELPER_CONSUMERS` gains
`scripts/check_markdown_emphasis_style.py` as a declared consumer of
all three shared helpers, alongside the existing consumers each
helper already lists. The `check-markdown-emphasis-style` and
`test-markdown-emphasis-style` hooks' `files:` patterns name the new
script, its test module, and the shared helpers it reaches.

The check approximates markdownlint's MD049 with `style: underscore`
(`.github/markdownlint-cli2.yaml`): a CommonMark emphasis span (not a
strong-emphasis span; `MD050/strong-style` is configured
`style: asterisk` and is untouched) opened and closed by a single,
unescaped `*` delimiter is flagged. Detection follows CommonMark's
left-flanking and right-flanking delimiter-run rules applied to runs
of exactly one literal `*`, scoped to a single line, with an inline
code span (matched by backtick run length, mirroring
`scripts/markdown_fence.py`'s same-length fence matching but scoped to
one line) and a fenced code block masked out. A span touching a word
character immediately outside either delimiter is exempted from
reporting, mirroring markdownlint's own exemption for a
`style: underscore` target (converting such a span to underscore would
stop being emphasis in CommonMark). A leading YAML frontmatter block
is excluded entirely, matching `scripts/check_markdown_line_length.py`.
Unlike that check, table rows, blockquotes, and headings are not
masked here, because markdownlint still parses their content as
inline Markdown. A combined strong+emphasis triple-asterisk run
(`***text***`) and an emphasis span that opens on one line and closes
on another are documented, fixture-excluded known differences; the
remaining differences from markdownlint are documented in the module
docstring. The fixture corpus gained
`tests/fixtures/markdownlint_parity/md049.md` and `md049.json`, and
`scripts/test_markdown_gate_parity.py` registers `MD049` in its
`_CASES` list, verified against a live `markdownlint-cli2` v0.24.2.

The check itself does not change the rules of this record. It is an
offline, standard-library-only approximation of markdownlint's MD049
emphasis-style rule; `markdownlint-cli2` remains in
`.github/pre-commit-ci.yaml` under this ADR.

Affected files are `scripts/check_gate_invariant.py`,
`scripts/check_markdown_emphasis_style.py`,
`scripts/test_check_markdown_emphasis_style.py`,
`scripts/test_markdown_gate_parity.py`,
`tests/fixtures/markdownlint_parity/md049.md`,
`tests/fixtures/markdownlint_parity/md049.json`,
`tests/fixtures/markdownlint_parity/README.md`,
`.pre-commit-config.yaml`, `.github/pre-commit-ci.yaml`, and this
record. No document under `docs/architecture/`, `docs/architecture.md`,
or `docs/vision.md` describes the gate invariant's hook triggers.
Therefore, no architecture document changes accompany this amendment.

## Amendment (December 2026)

**[Amended December 2026]**

This corrects the #856 amendment above, which states that `HELPER_CONSUMERS`
gains `scripts/check_markdown_emphasis_style.py` "as a declared consumer of all
three shared helpers, alongside the existing consumers each helper already
lists." The parser `scripts/test_check_gate_invariant.py:2168`
(`_adr_0005_documented_helper_consumer_pairs`) requires an explicit
`HELPER_CONSUMERS gains X as declared consumers of Y` clause per helper for
verification. The collective phrasing above is not parseable for the three
helper-consumer pairs this amendment documents.

The allowlist `HELPER_CONSUMERS` gains
`scripts/check_markdown_emphasis_style.py` as declared consumers of
`scripts/markdown_fence.py`, `HELPER_CONSUMERS` gains
`scripts/check_markdown_emphasis_style.py` as declared consumers of
`scripts/frontmatter.py`, and `HELPER_CONSUMERS` gains
`scripts/check_markdown_emphasis_style.py` as declared consumers of
`scripts/markdown_scan.py`.

This corrects the documentation added by PR #919. Affected files are
this record alone.

## Amendment (December 2026, #845)

**[Amended December 2026, #845]**

Issue #845 replaced `scripts/test_check_agents_governance.py`'s
`PreCommitConfigTests` regex navigation of `.pre-commit-config.yaml`
with structured parsing. Before this amendment,
`_get_hook_files_pattern` located the `agents-governance` hook and
its `files:` value with a regex lacking a negative-lookahead bound,
and `test_agents_governance_hook_has_always_run` (added by PR #835
for issue #829) used a second, divergent regex with a
negative-lookahead bound for the same hook's `always_run:` key.
Maintainer review on PR #835 noted both the fragility of regex
navigation and the duplication between the two patterns.

`PreCommitConfigTests` now has one shared helper,
`_get_agents_governance_hook`, that loads `.pre-commit-config.yaml`
with `yaml.safe_load` and returns the `agents-governance` hook's own
mapping. `_get_hook_files_pattern` and
`test_agents_governance_hook_has_always_run` both read from that
mapping (`hook.get("files")` and `hook.get("always_run")`) instead
of navigating hook boundaries with regular expressions, closing the
gap where a missing `files:` key could let `_get_hook_files_pattern`
match into a subsequent hook. The PyYAML import is deferred into
`_get_agents_governance_hook`'s own body, the same pattern
`scripts/lint.py`'s and `scripts/check_gate_invariant.py`'s own
`_load_config` functions use. A third `ALLOWED_DEFERRED_IMPORTS`
entry, `scripts/test_check_agents_governance.py: {"yaml"}`, is
required for that deferred import, per the #854 amendment's
documentation requirement above.

Affected files are `scripts/test_check_agents_governance.py`,
`scripts/check_gate_invariant.py`, and this record. No document
under `docs/architecture/`, `docs/architecture.md`, or
`docs/vision.md` describes `PreCommitConfigTests`' internal parsing
strategy. Therefore, no architecture document changes accompany this
amendment.

## Amendment (December 2026, #1074)

**[Amended December 2026, #1074]**

Issue #1074 added `scripts/check_markdown_links.py`, an offline gate
check that flags a Markdown inline link or image whose relative
destination does not resolve to an existing file. PR #996 (ADR-0004
Removal R2) renamed `docs/vision.md` to `Vision.md` and
`docs/architecture.md` to `Architecture.md` and broke relative links
in more than ten documentation, skill, and harness files; neither
this gate nor `.github/pre-commit-ci.yaml` validated a relative link
target against the filesystem, so the breakage surfaced only across
eight iterative review rounds over two days. This mirrors the `#801`,
`#819`, and `#856` amendments above: the check imports
`scripts/markdown_fence.py`'s `fenced_code_mask` and
`scripts/markdown_scan.py`'s `find_repo_markdown_files` and
`relative_posix_path` inside function bodies rather than at module
scope. The `check-markdown-links` and `test-markdown-links` hooks'
`files:` patterns name the new script, its test module, and the
shared helpers it reaches.

The allowlist `HELPER_CONSUMERS` gains
`scripts/check_markdown_links.py` as declared consumers of
`scripts/markdown_fence.py`, and `HELPER_CONSUMERS` gains
`scripts/check_markdown_links.py` as declared consumers of
`scripts/markdown_scan.py`, per the #856 amendment's correction above
requiring an explicit clause per helper.

The check matches an inline link or image destination
(`[text](destination)` / `![alt](destination)`), skips an in-page
anchor-only destination (`#section`), any URI scheme prefix (a
superset of the `http:`/`https:`/`mailto:`/`ftp:` schemes issue #1074
names explicitly), and a repository-root-relative destination (a
leading `/`), then resolves the remainder against the source file's
own directory and reports a violation when the resolved path does not
exist. A fenced code block is masked via `fenced_code_mask`, and an
inline code span is masked per line by the check's own
`_strip_inline_code_spans`, so a literal link-syntax example quoted in
prose (for instance, `` `[text](url)` `` in this record's own
"Known differences" style of notation) is not mistaken for a live
link. Reference-style links (`[text][label]` with a separate
`[label]: target` definition) and HTML `<a href="...">` tags are not
parsed; this is a documented limitation, not a defect, matching the
narrower scope issue #1074 requested. The check also does not verify
that an in-page heading anchor (`file.md#section`) exists in the
target file, only that the file itself exists.

Fixing the hook's own motivating regression, this amendment also
corrects the dangling `../vision.md` and `../architecture.md` links
the new check found still broken in nine files under
`docs/architecture/` to `../../Vision.md` and `../../Architecture.md`,
so `pre-commit run check-markdown-links --all-files` passes cleanly
against the repository's current documentation tree, per the
validation criteria of issue #1074.

The same broken-link pattern also remains in
`docs/decisions/0002-ears-specification-record-schema.md` (line 75)
and `docs/decisions/0006-coordinator-inference-credential-boundary.md`
(lines 488, 490, 621-622, 624, 643), both Accepted ADRs. Per Rule 5
above, that body text is immutable and cannot be corrected in place,
so `scripts/check_markdown_links.py`'s `_DEFAULT_EXCLUDE` excludes
`docs/decisions/` from its default repository-wide scan, alongside the
vendored and agent paths this gate's other Markdown checks already
exclude; an explicit `docs/decisions/` path passed on the command line
is still checked. A reference-style link definition
(`[label]: ../architecture.md#...`), which the check does not parse
regardless of directory, is also left unchanged in both files,
consistent with the documented scope above.

The check itself does not change the rules of this record. It is an
offline, standard-library-only Markdown relative-link existence check;
`markdownlint-cli2` has no equivalent rule and remains in
`.github/pre-commit-ci.yaml` under this ADR for its own rules.

Affected files are `scripts/check_gate_invariant.py`,
`scripts/check_markdown_links.py`,
`scripts/test_check_markdown_links.py`, `.pre-commit-config.yaml`,
the nine corrected documentation files under `docs/architecture/`,
and this record. No document under `docs/architecture/`,
`docs/architecture.md`, or `docs/vision.md` describes the gate
invariant's hook triggers. Therefore, no architecture document changes
accompany this amendment beyond the link corrections above.

## Amendment (December 2026, #1237)

**[Amended December 2026, #1237]**

Issue #1237 added `scripts/check_markdown_ol_prefix.py`, an offline
gate check that flags an invalid ordered list item prefix
(`MD029/ol-prefix`). PR #1210's Fix Round 2 (commit `c47c774`) split
the specification rollback protocol in
`docs/architecture/ProtoBotV2.md` into a specification pull request
portion (steps 1-3) and a companion implementation pull request
portion, inserting an intervening paragraph before step 4 without
restarting its prefix at `1.`; `pre-commit run --files` passed
cleanly (23 of 23 hooks), and the mistake surfaced only at
merge-time CI's `markdownlint-cli2`, costing an extra fix/review
round. This mirrors the `#801`, `#819`, `#856`, and `#1074`
amendments above: the check imports `scripts/markdown_fence.py`'s
`fenced_code_mask` and `scripts/markdown_scan.py`'s
`find_repo_markdown_files` and `relative_posix_path` inside function
bodies rather than at module scope. The `check-markdown-ol-prefix`
and `test-markdown-ol-prefix` hooks' `files:` patterns name the new
script, its test module, and the shared helpers it reaches.

The allowlist `HELPER_CONSUMERS` gains
`scripts/check_markdown_ol_prefix.py` as a declared consumer of
`scripts/markdown_fence.py`, `HELPER_CONSUMERS` gains
`scripts/check_markdown_ol_prefix.py` as a declared consumer of
`scripts/markdown_scan.py`, and `HELPER_CONSUMERS` gains
`scripts/check_markdown_ol_prefix.py` as a declared consumer of
`scripts/frontmatter.py`, per the #856 amendment's correction
above requiring an explicit clause per helper.

The check emulates `.github/markdownlint-cli2.yaml`'s unconfigured
(so default) `MD029` rule, whose default style is `one_or_ordered`:
the first item of every ordered list must use the prefix `1`, except
that a list of two or more items may start at `0` and count up
(`0, 1, 2, ...`); the
second item's actual value resolves the style for the rest of that
list (`1` locks `one`, every item must be `1`; `2` locks `ordered`,
items must increase by one; any other value falls back to
`ordered`), verified against a live markdownlint-cli2 v0.24.2 oracle
(`scripts/test_markdown_gate_parity.py`'s new `MD029`/`md029` case,
mirroring issue #884's parity corpus). A "list" is a maximal run of
ordered-list item lines at one indentation column not separated by
an interrupting block: a deeper item line starts an
independently-numbered nested list, and a heading, blockquote
marker, or thematic break always closes an open list, even with no
blank line before it. CommonMark lets an ordered-list item interrupt
an immediately preceding open paragraph (no blank line, and the
paragraph not already closed by one of those three constructs) only
when its own prefix is `1`; a bullet item has no such restriction.
The check models this with ordered and bullet items sharing one
indentation stack, which is why a bullet item's own wrapped
continuation text, immediately followed by a number other than `1`
with no blank line (for example,
`docs/decisions/0005-commit-hook-framework.md:728-730`'s file-mode
prose, `120000. Changes to ...`), is correctly left as plain text
rather than treated as a spurious new list.

Two choices differ from the issue text's proposal, both following the
sibling checkers: violations are reported with a line number and no
column, and the hook is registered only in `.pre-commit-config.yaml`
(CI already runs `markdownlint-cli2` for `MD029`; `.github/pre-commit-ci.yaml`
gains only the parity hook's trigger pattern).

Known, documented limitations (not defects): an ordered-list
delimiter change (`.` vs `)`) at one indentation column does not
start a new list; a four-or-more-space indented code block is not
specially recognized (this repository uses fenced blocks
throughout); a blockquote's own internal continuation lines are not
tracked as a nested container; tab characters in leading
indentation are not expanded or counted; and markdownlint inline
configuration directives (`<!-- markdownlint-disable-next-line MD029 -->`)
are not parsed or honored. `markdownlint-cli2` has no
narrower equivalent and remains in `.github/pre-commit-ci.yaml`
under this ADR for its own rules; the check itself does not change
the rules of this record.

Affected files are `scripts/check_gate_invariant.py`,
`scripts/check_markdown_ol_prefix.py`,
`scripts/test_check_markdown_ol_prefix.py`,
`scripts/test_markdown_gate_parity.py`,
`tests/fixtures/markdownlint_parity/md029.md`,
`tests/fixtures/markdownlint_parity/md029.json`,
`tests/fixtures/markdownlint_parity/README.md`,
`.pre-commit-config.yaml`, `.github/pre-commit-ci.yaml`, and this
record. No document under `docs/architecture/`,
`docs/architecture.md`, or `docs/vision.md` describes the gate
invariant's hook triggers. Therefore, no architecture document
changes accompany this amendment.
