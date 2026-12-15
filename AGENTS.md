# AGENTS

- All gate checks must pass before committing. Run
  `pre-commit run --files FILE [FILE ...]` against the gate
  configuration (`.pre-commit-config.yaml`, default); needs no
  VCS access. CI runs [scripts/lint.py](scripts/lint.py) over both
  configurations with
  `--all-files`, `--files`, or `--check-parity`; `--online-if-ci`
  allows network when CI=true. Go checks, cloned hooks,
  `adr-amendments`, `baseline-ratchet`, and validator run at merge
  time in CI.
- When creating, modifying, or moving a `.pre-commit-config.yaml`
  hook, run `python3 scripts/rehearse_gate.py` before pushing;
  `pre-commit run --files` on configuration files skips newly gated
  hooks; report, never hide, a failed rehearsal.
- Pull requests target the `redhat-et/protobot` upstream repository.
- Agent skills live in `.agents/skills/` (`.claude/skills` symlinks
  there; never add directly under `.claude/`). Skill-file creation
  and modification rules:
  [skill-authoring skill](.agents/skills/skill-authoring/SKILL.md).
- Do not claim merge-time-only checks passed after a gate pass;
  gate- and CI-configuration runs cover only hooks that ran: report
  counts from `python3 scripts/lint.py --gate-only --files FILE
  [FILE ...]`, not "all hooks passed". If a gate check fails, do not
  hand-format files.
  If `pre-commit run --files` or [scripts/lint.py](scripts/lint.py)
  cannot run, do not claim gate or CI configuration checks passed,
  even if the other did; list the failing command, why, and each
  skipped check in the PR body.

## Workflow files and CI boundaries

1. **Workflow file restrictions.** Fullsend agents in GitHub
   workflows must not create or modify `.github/workflows/` files;
   local coding agents may, except per Rule 2, when required and
   user-authorized. Other `.github/` files, e.g.
   [`.github/pre-commit-ci.yaml`](.github/pre-commit-ci.yaml), are exempt;
   `REVIEW_PROTECTED_PATHS` governs them.

2. **Shared checks for Go modules and Python scripts.** When
   introducing a new Go module, implement code, tests, and configs
   (`go.mod`, `.golangci.yml`); discovery adds shared checks. Keep
   cyclomatic complexity at or below 10 (`gocyclo`; `python-complexity`
   for `scripts/`). Do not create or modify
   [`.github/workflows/ci-workflow.yaml`](.github/workflows/ci-workflow.yaml) —
   reserved for manual human pull requests.

3. **Protect Specification-class and Process-class paths.**
   `REVIEW_PROTECTED_PATHS` must include `docs/` but not the
   Implementation-class directories `scripts/`, `validator/`, `tests/`.
   [protected-paths skill](.agents/skills/protected-paths/SKILL.md).

## Context budget and prompt efficiency

The `.skillsaw.yaml` `agents-md` warn limit triggers
`context-budget`.

1. **Respect the prompt context budget.** Never raise or delete a
   `.skillsaw-baseline.json` ceiling row;
   [scripts/check_baseline_ratchet.py](scripts/check_baseline_ratchet.py)
   rejects increases. After shrinking, lower the `agents-md` warn limit
   and run `skillsaw baseline`.
2. **Consolidate or extract when adding prose.** Offset additions by
   consolidating prose, moving detail into a new on-demand skill,
   or splitting an oversized skill into siblings, each capped at
   3,000 tokens.
3. **Review agents must recognize budget consolidation.** Treat
   consolidation offsetting an `AGENTS.md` addition as budget compliance,
   not scope creep, if omitting no governance requirement, defined
   keyword, or diagnostic name and introducing no undeclared alias or
   terminology drift. No entry is exempt from sibling-entry or
   intra-entry terminology rules.

## Rules for creating or modifying sibling entries

A governed scope's list or collection defines the sibling set.
A **module README** is a directory's top-level `README.md` with `go.mod`.

When creating, modifying, or consolidating a numbered `AGENTS.md`
rule, `docs/` specification document, `.agents/skills/` file, module
README, or future governed-scope entry, these rules apply; review
agents enforce them.

1. **Read all sibling entries first.** Read every one
   before drafting or revising.

2. **Reuse established terminology.** Match sibling entries' terms for
   the same concepts. An undeclared alias for a term used in the
   same list or governed collection is a defect.

3. **Review agents must check sibling-entry terminology.** When reviewing
   a governed-scope entry, verify it reuses established sibling
   terminology, not an alias.
   In a module README, check drift between neighboring
   paragraphs and between a CLI flag and its description.
   Findings must include terminology drift in the same
   list or governed collection, not only specification-hierarchy
   checks. On `AGENTS.md` PRs, verify consolidations keep grammatical
   referents in requirement clauses and introduce no undeclared
   aliases for established terms.

4. **Match intra-entry restatement terminology.** When an entry
   restates a requirement's cases in an enforcement or
   consequence clause, both must use identical terminology.
   An undeclared alias or omitted term is a defect. Review agents must
   check this restatement; findings must include intra-entry
   terminology drift, not only sibling-entry terminology matching.

## Specification document hierarchy

Every `docs/` Markdown file, plus root `Vision.md` and
`Architecture.md`, is a governed hierarchy member; prefix or root
placement defines membership. See
[specification-hierarchy skill](.agents/skills/specification-hierarchy/SKILL.md)
for document listing, cross-document coverage,
deployment/security/persistent-state verification, ADR
immutability and its accepted-to-superseded status transition,
accepted-risk and verification-table governance, rollback and
reversion, and
[adr-supersession skill](.agents/skills/adr-supersession/SKILL.md)'s
pre-PR `check_adr_amendments.py` check.

## V2 path taxonomy, split gate, and check profiles

Every path is Specification-class (`Vision.md`, `Architecture.md`,
`spec/**`), Process-class (`ci/**`, `.github/**`, `AGENTS.md`,
`.agents/**`, `.fullsend/**`, and siblings — see
[protected-paths skill](.agents/skills/protected-paths/SKILL.md)), or
Implementation-class (everything else, including `src/**` and
`tests/**`). The split gate fails a diff mixing Specification-class and
Implementation-class paths; Process-class paths may accompany either.
Before committing or opening a PR touching a Specification-class path,
run `python3 scripts/lint.py --diff-profile [BASE]`; do not proceed
if it exits non-zero (mixed). A diff with a Specification-class path runs
the specification check profile (schema, EARS shape, immutability,
relationships; the product suite is optional); every other diff runs
the implementation profile (full suite plus evidence report).
Authoritative: [Appendix
A](docs/architecture/ProtoBotV2.md#appendix-a-path-taxonomy) and
[ci/README.md Profiles](ci/README.md#profiles).

## EARS and specification integrity

A requirement `text` contains exactly one `shall`, matching its
declared `type`'s EARS pattern; the validator's `requirement.*`
diagnostics enforce this
([Validator](docs/architecture/ProtoBotV2.md#validator)). An approved
requirement's parsed `text` is immutable — only a
whitespace-preserving YAML reformat is allowed. Replace an obligation
with a new ID carrying `supersedes`, retire the old record, and re-tag
its tests in the same specification PR
([Core principles](docs/architecture/ProtoBotV2.md#core-principles)).
The validator checks structure only; a replacement's semantic
correctness — retagged or removed tests, no active requirement losing
coverage unnoticed — is a human and independent Fullsend reviewer
duty, not a mechanical one.

## Non-closing issue references and worktree conventions

Never follow a GitHub closing keyword (`close`, `closes`, `closed`,
`fix`, `fixes`, `fixed`, `resolve`, `resolves`, `resolved`) with an
issue reference in a pull request title, body, or commit message; the
`non-closing` CI check rejects it
([ci/README.md](ci/README.md#non-closing-references)). Use `Related
to #<N>` instead; run `python3 scripts/lint.py --check-non-closing`.
An isolated checkout for rebasing or review validation
([rebase-pr](.agents/skills/rebase-pr/SKILL.md),
[review-pr](.agents/skills/review-pr/SKILL.md)) uses a local Git
worktree (`.worktrees/<name>` or Claude Code's
`.claude/worktrees/`), gitignored and excluded from `skillsaw` and
[`scripts/rehearse_gate.py`](scripts/rehearse_gate.py) copies;
remove it when done.
