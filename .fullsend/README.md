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

## Pre-script slot

The local harness overlays set no `pre_script`, so the pinned base harness
`pre_script` applies. The `pre_script` slot in `harness/fix.yaml` is available
for the branch-sync pre-script in issue #549.

A local `pre_script` replaces the base value instead of chaining, so a new
pre-script must run the base script itself. Fullsend fetches the base
`pre_script` from the pinned tag. The `#sha256=` fragment covers the harness
YAML only, not the script. Pinning the inherited script content is tracked in
[issue #646](https://github.com/redhat-et/ProtoBot/issues/646).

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
