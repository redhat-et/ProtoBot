# Fullsend configuration

This directory holds the per-repo Fullsend configuration:
`config.yaml` and the local harness overlays in `harness/`. See the
[per-repo installation mode ADR](https://github.com/fullsend-ai/fullsend/blob/v0.56.1/docs/ADRs/0033-per-repo-installation-mode.md)
in the Fullsend repository.

## Offline lint runs

Agent sandboxes deny VCS access. The sandbox gate command is the direct
`pre-commit run --files <changed files>` invocation against the gate
configuration, `.pre-commit-config.yaml`. The gate holds only `repo: local`
hooks, so it needs no VCS clone.

The wrapper script `scripts/lint.py` runs every existing configuration. The CI
configuration, `.github/pre-commit-ci.yaml`, holds hooks that need a VCS clone.
Therefore a `scripts/lint.py` run needs network access (`--online`) or a warm
hook cache. When the cache is cold and network access is unavailable, run the
direct gate command instead of `scripts/lint.py`.

The harness overlays seed no hook cache. A developer who wants a warm cache
runs `pre-commit install-hooks` for each configuration with network access. The
`--check-parity` flag validates both configurations and needs no cache.

## Pre-script slot

The local harness overlays set no `pre_script`, so the pinned base harness
`pre_script` applies. The `pre_script` slot in `harness/fix.yaml` is available
for the branch-sync pre-script in issue #549.
