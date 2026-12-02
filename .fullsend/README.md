# Fullsend configuration

This directory holds the per-repo Fullsend configuration:
`config.yaml` and the local harness overlays in `harness/`. See the
[per-repo installation mode ADR](https://github.com/fullsend-ai/fullsend/blob/v0.57.1/docs/ADRs/0033-per-repo-installation-mode.md)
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
YAML only, not the script. Inherited base `pre_script`/`post_script`
dependencies are pinned via `.fullsend/lock.yaml` and verified by
`scripts/check_harness_integrity.py`.

## Version pin

`FULLSEND_PRE_COMMIT_VERSION` in `scripts/lint.py` must equal the
`PRECOMMIT_VERSION` in Fullsend's `images/sandbox/Containerfile`. Update the
constant when Fullsend changes the sandbox pre-commit version.
