# Eliciting Requirements Evaluation

This directory contains the Agent Eval Harness configuration for
`.agents/skills/eliciting-requirements/SKILL.md`.

It is not the project-level evaluation corpus defined by
[`docs/architecture/evaluation-corpus.md`](../../docs/architecture/evaluation-corpus.md).
That corpus measured Sketch, Schematic, and Job Site outcomes;
removal PR R7 (issue #396) deleted the `eval/corpus/` directory
from the repository. The contract document remains as design history
pending issue #346 scope.

## Corpus

- `dataset/cases/` contains visible development cases. Each case has an
  `input.yaml`, `annotations.yaml`, and property-based `reference.md`.
- `dataset/regression/` contains known regression cases. Run them with
  `eval-regression.yaml`; do not use them to tune the visible corpus. An
  independently curated held-out corpus is still pending calibration issue
  `#63`.
- The two semantic rubrics are inline in the configs so nested config paths
  resolve correctly from both the repository root and Agent Eval Harness.
  Structural EARS and readiness checks remain inline as deterministic judges.
- The CLI runner temporarily removes `reference.md` and `annotations.yaml`
  from each case workspace while the skill runs, then restores them for
  collection and scoring. It also generates an OpenCode permission config that
  denies read, grep, and glob access to those answer keys. This prevents the
  evaluated skill from reading them without relying on Agent Eval Harness
  permission forwarding. When available, the wrapper additionally runs
  OpenCode in a bubblewrap mount namespace with a private `/tmp`; the fallback
  retains the path-level OpenCode denies.

The references describe semantic properties and acceptable behavior. They do
not require one exact wording, because multiple EARS sentences can preserve
the same intent.

## OpenCode v2

`scripts/run-opencode.sh` requires an OpenCode v2 binary on `PATH`
(`opencode --version` reports `2.x`). It rejects a missing binary and any
1.x version before it writes config or invokes the CLI. Install v2 with
`npm i -g @opencode/cli` (or another v2 installer from the
[OpenCode repository](https://github.com/anomalyco/opencode)). Do not
install OpenCode 1.x. The wrapper uses v2 `run` flags (`--standalone`,
`--format json`, `--auto`, `--model`) from the case workspace; it does
not pass the v1 `--dir` flag.

Verify the version gate and CLI flags without a live model:

```sh
bash eval/eliciting-requirements/scripts/run-opencode_test.sh
```

## Harness Workflow

From the repository root, install or load Agent Eval Harness and run:

```text
/eval-setup
/eval-run --config eval/eliciting-requirements/eval.yaml --model google-vertex/claude-sonnet-4-6@default --run-id v2
/eval-review --config eval/eliciting-requirements/eval.yaml --run-id v1
/eval-run --config eval/eliciting-requirements/eval-regression.yaml --model google-vertex/claude-sonnet-4-6@default --run-id v1-regression
```

Use `/eval-dataset` only to add reviewed cases. A confirmed failure becomes a
new case in `dataset/regression/` before a skill change is accepted.

## Baselines

`baselines/v1/` records the corpus, harness revision, model settings, judge
thresholds, and the commands required to create the first live baseline. The
case-level semantic expectations are versioned in the corpus annotations. A
live run must save the harness `summary.yaml`, case outputs, findings, traces,
cost, latency, and human calibration artifacts without overwriting this
baseline. Later baselines are new directories.
