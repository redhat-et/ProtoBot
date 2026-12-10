---
name: "protected-paths"
description: >
  Defines review-harness protected paths for `.fullsend/harness/review.yaml`
  (`REVIEW_PROTECTED_PATHS`). Use when deciding if a path belongs in
  `REVIEW_PROTECTED_PATHS` or editing `.fullsend/harness/review.yaml`. Also use
  when updating `validator/internal/taxonomy/taxonomy.go` (including
  forward-looking `Vision.md` and `Architecture.md`, issue #386). Use when
  running `scripts/check_harness_integrity.py` and its unit tests, or triaging
  `harness-integrity` pre-commit rejections. Covers missing
  `REVIEW_PROTECTED_PATHS`, missing required paths, "duplicates taxonomy.go
  path(s)" for an `ADDITIONAL_REQUIRED_PROTECTED_PATHS` overlap, and
  disallowed Implementation-class directories (`scripts/`, `validator/`,
  `tests/`).
---

# Review-Harness Protected Paths

The review harness protects governed paths in `REVIEW_PROTECTED_PATHS` so
automated agents do not auto-approve changes to them
([#689](https://github.com/redhat-et/ProtoBot/issues/689)).
[scripts/check_harness_integrity.py](../../../scripts/check_harness_integrity.py)
enforces these rules mechanically. Any missing or disallowed path fails the
`harness-integrity` pre-commit hook before human review. The hook runs when a
direct `.fullsend/agents/*.md` file, `.fullsend/harness/*.yml` or `*.yaml` file,
`.fullsend/config.yaml`, `.fullsend/lock.yaml`, or
`.fullsend/scripts/pre-fix-branch-sync.sh` changes, or when
`validator/internal/taxonomy/taxonomy.go` changes.

## Contract sources

- [validator/internal/taxonomy/taxonomy.go](../../../validator/internal/taxonomy/taxonomy.go):
  authoritative Go definitions for `ClassSpecification`, `ClassProcess`,
  `ClassImplementation`, and the exact and prefix sets (`specificationExact`,
  `specificationPrefixes`, `processExact`, `processPrefixes`), per
  [ADR-0004](../../../docs/decisions/0004-adopt-protobot-v2.md).
- [.fullsend/harness/review.yaml](../../../.fullsend/harness/review.yaml):
  harness configuration that sets `REVIEW_PROTECTED_PATHS` in `env.sandbox`
  and `env.runner`.
- [scripts/check_harness_integrity.py](../../../scripts/check_harness_integrity.py):
  defines `ADDITIONAL_REQUIRED_PROTECTED_PATHS` and
  `DISALLOWED_PROTECTED_PATHS`, and checks `REVIEW_PROTECTED_PATHS` against
  `taxonomy.go`.

## Required paths

**These tables are a snapshot for readers. [validator/internal/taxonomy/taxonomy.go](../../../validator/internal/taxonomy/taxonomy.go), `ADDITIONAL_REQUIRED_PROTECTED_PATHS`, and `DISALLOWED_PROTECTED_PATHS` are authoritative. A disagreement is a bug.**

The checker requires exact string-equal entries for every row below and rejects
any missing required path.

| Path | Class | Form |
| --- | --- | --- |
| `Vision.md` | Specification-class | Exact (root) |
| `Architecture.md` | Specification-class | Exact (root) |
| `spec/` | Specification-class | Prefix |
| `ci/` | Process-class | Prefix |
| `.github/` | Process-class | Prefix |
| `.agents/` | Process-class | Prefix |
| `.claude/` | Process-class | Prefix |
| `.opencode/` | Process-class | Prefix |
| `.fullsend/` | Process-class | Prefix |
| `docs/` | Process-class | Prefix |
| `AGENTS.md` | Process-class | Exact (root) |
| `CLAUDE.md` | Process-class | Exact (root) |
| `opencode.json` | Process-class | Exact (root) |

### Additional required paths (not yet classified)

| Path | Form |
| --- | --- |
| `.cursor/` | Prefix |
| `.pi/` | Prefix |
| `.codex/` | Prefix |
| `CODEOWNERS` | Exact (root) |
| `.gitattributes` | Exact (root) |
| `.pre-commit-config.yaml` | Exact (root) |

## Additional required and disallowed paths

Assistant-harness roots (`.cursor/`, `.pi/`, `.codex/`) and root files
(`CODEOWNERS`, `.gitattributes`, `.pre-commit-config.yaml`) belong in the
`REVIEW_PROTECTED_PATHS` list, but `taxonomy.go` does not classify them yet.
The checker treats `REVIEW_PROTECTED_PATHS` as a superset of
Specification-class and Process-class paths, and asserts that
`ADDITIONAL_REQUIRED_PROTECTED_PATHS` does not overlap the taxonomy sets in
`taxonomy.go`.

`scripts/`, `validator/`, and `tests/` are Implementation-class directories.
Protecting them would block routine PRs from automated review, so the checker
rejects them with a diagnostic. Implementation-class includes other trees, but
the checker rejects only this named three-directory set
(`DISALLOWED_PROTECTED_PATHS`) as disallowed.

## Matching and path notes

- **Matching rules:** Match entries by exact string equality. Keep the
  trailing slash on directory prefixes (`docs/`, not `docs`). Use root-only
  exact names without leading `./`. Do not use globs. Matching is
  case-sensitive.
- **Forward-looking paths:** `Vision.md` and `Architecture.md` do not exist at
  repository root yet. Issue
  [#386](https://github.com/redhat-et/ProtoBot/issues/386) adds them. Protect
  both now.
- **`CODEOWNERS` note:** The required entry is the exact root string
  `CODEOWNERS`. The current file is
  [.github/CODEOWNERS](../../../.github/CODEOWNERS), which the `.github/`
  prefix already covers. The literal entry provides defense in depth.

## Enforcement and diagnostics

- **Command:** `python3 scripts/check_harness_integrity.py`
- **Pre-commit hook:** `harness-integrity` in
  [.pre-commit-config.yaml](../../../.pre-commit-config.yaml), matching
  `^(\.fullsend/(agents/[^/]+\.md|config\.yaml|harness/[^/]+\.ya?ml|lock\.yaml|scripts/(pre-fix-branch-sync|pre-conflict-fix|pre-coordinator-guard)\.sh)|validator/internal/taxonomy/taxonomy\.go)$`.
- **Diagnostic shapes:**
  - `missing required REVIEW_PROTECTED_PATHS`
  - `missing required REVIEW_PROTECTED_PATHS in env.<context>`
  - `REVIEW_PROTECTED_PATHS must not be empty`
  - `REVIEW_PROTECTED_PATHS is missing required taxonomy path(s): ...`
  - `REVIEW_PROTECTED_PATHS must not include Implementation-class path(s): ...`
  - `ADDITIONAL_REQUIRED_PROTECTED_PATHS duplicates taxonomy.go path(s): ...`
- **Required key:** Review harnesses require `REVIEW_PROTECTED_PATHS`, and
  every declared `env` context must set it. If the key is absent or empty, the
  check fails closed.

## Safe change procedure

- **For a `review.yaml`-only change:** Edit
  [.fullsend/harness/review.yaml](../../../.fullsend/harness/review.yaml)
  using `&review_protected_paths` and `*review_protected_paths` so
  `env.sandbox` and `env.runner` match. Run
  `pre-commit run --files .fullsend/harness/review.yaml`, which runs
  `scripts/check_harness_integrity.py`.
- **For a taxonomy or checker change:** Edit
  [validator/internal/taxonomy/taxonomy.go](../../../validator/internal/taxonomy/taxonomy.go)
  or the checker constants and their tests. When the taxonomy or
  `ADDITIONAL_REQUIRED_PROTECTED_PATHS` adds a required path, add it to
  `REVIEW_PROTECTED_PATHS` in the review harness and to the snapshot
  table. Run
  `python3 scripts/check_harness_integrity.py` and
  `python3 -m unittest discover -s scripts -p 'test_check_harness_integrity.py'`.
  The Go checks run at merge time in CI.

## Related design documents

- [Protected paths](../../../docs/architecture.md#protected-paths) in
  `docs/architecture.md`: requirement-text policy.
