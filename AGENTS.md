# AGENTS

- All gate checks must pass before committing. Run
  `pre-commit run --files FILE [FILE ...]` against
  `.pre-commit-config.yaml`, the default gate configuration. This run
  needs no VCS access. [scripts/lint.py](scripts/lint.py) runs on both
  configurations with `--all-files`, `--files`, or `--check-parity`.
  `--online-if-ci` allows network when CI=true. Go checks, cloned
  hooks, `adr-amendments`,
  `baseline-ratchet`, and the validator run at merge time in CI.
- After creating, modifying, or moving a `.pre-commit-config.yaml`
  hook, run `python3 scripts/rehearse_gate.py` before pushing, since
  `pre-commit run --files` on configuration files skips newly gated
  hooks. Report and never hide a failed rehearsal.
- Pull requests target the `redhat-et/protobot` upstream repository.
- Agent skills live in `.agents/skills/`, and `.claude/skills`
  symlinks there. Do not add them under `.claude/` directly.
- Never claim merge-time-only checks passed after a gate pass (they
  commonly need network or Go toolchain access). A CI-configuration run covers
  only hooks that ran. Never hand-format files on gate failure. Never
  claim gate checks passed if `pre-commit run --files FILE [FILE ...]`
  cannot run, or CI configuration passed if
  [scripts/lint.py](scripts/lint.py) cannot run, even if the gate did.
  If either cannot run, list the failing command, reason, and each
  skipped check in the pull request body.

## Workflow files and CI boundaries

1. **Workflow file restrictions.** Fullsend agents in GitHub
   workflows must not create or modify files under
   `.github/workflows/`. Local coding agents may create or modify
   them when required and user-authorized, except per Rule 2.

2. **New Go modules receive shared checks.** When
   introducing a new Go module, implement code, local tests, and
   module configs (`go.mod`, `.golangci.yml`); discovery adds it to
   the shared Go module checks. Do not create or modify
   [`.github/workflows/ci-workflow.yaml`][ci-workflow] — reserved
   for manual human pull requests.

3. **Protect Specification-class and Process-class paths.**
   [.fullsend/harness/review.yaml](.fullsend/harness/review.yaml) must
   list required `REVIEW_PROTECTED_PATHS` including `docs/`. Never protect
   Implementation-class directories `scripts/`, `validator/`, `tests/`.
   See [protected-paths skill](.agents/skills/protected-paths/SKILL.md).

[ci-workflow]: .github/workflows/ci-workflow.yaml

## Context budget and prompt efficiency

`.skillsaw.yaml` (`context-budget`, `agents-md` warn limit) triggers
the finding.
[`scripts/check_baseline_ratchet.py`](scripts/check_baseline_ratchet.py)
rejects `.skillsaw-baseline.json` ceiling increases.

1. **Respect the prompt context budget.** Never raise or delete an
   existing file's `.skillsaw-baseline.json` ceiling row. After a
   genuine prose shrink, lower the `agents-md` warn limit and run
   `skillsaw baseline`.
2. **Consolidate or extract when adding prose.** Offset new rules by
   consolidating prose or moving detail to an on-demand `.agents/skills/`
   skill.
3. **Review agents must recognize budget consolidation.** Treat
   offsetting `AGENTS.md` consolidation as budget compliance, not scope
   creep, when it preserves every governance requirement, defined
   keyword, and diagnostic name without undeclared aliases or
   terminology drift. Sibling-entry and intra-entry terminology rules
   still apply.

## Rules for creating or modifying sibling entries

A governed scope's list or collection defines the sibling set. A
**module README** is a directory's top-level `README.md` with a
`go.mod`. These rules govern numbered rules in `AGENTS.md`, `docs/`
specification documents, `.agents/skills/` skills, module READMEs, and
future governed-scope entries. Review agents enforce them reflexively on
`AGENTS.md` PRs creating, modifying, or consolidating entries.

1. **Read all sibling entries first.** Read every other entry
   before drafting or revising one.

2. **Reuse established terminology.** Match sibling entries' terms for
   the same concepts. An undeclared alias for a term used in the
   same list or governed collection is a defect.

3. **Review agents must check sibling-entry terminology.** When
   reviewing a PR creating or modifying a governed-scope entry, verify
   it reuses established sibling terminology, not an alias. In a module
   README, check for drift between neighboring paragraphs, and between
   each CLI flag and its description. Findings must include terminology
   drift in the same list or governed collection, not only
   specification-hierarchy checks. On `AGENTS.md` PRs, verify
   consolidations keep grammatical referents in requirement clauses and
   introduce no undeclared aliases for established terms.

4. **Match intra-entry restatement terminology.** If an entry restates
   a requirement's cases in an enforcement or consequence clause, both must
   use identical terminology. An undeclared alias or omitted term is a
   defect. Review agents must check this restatement. Findings must
   include intra-entry terminology drift, not only sibling-entry
   terminology matching.

### Examples of sibling entries

Siblings: rules in `AGENTS.md`, governed `docs/` files,
`.agents/skills/` files, module READMEs, and `docs/` specification
documents describing the module.

## Specification document hierarchy

Every `docs/` Markdown file is a governed hierarchy member; prefix
defines membership.

- `docs/vision.md` — Vision artifact (purpose, users, outcomes).
- `docs/architecture.md` — Architecture artifact (external interfaces,
  persistent state, environmental constraints).
- `docs/architecture/overview.md` — guiding principles, EARS
  format, workflow, and platform.
- `docs/architecture/components.md` — component architecture,
  interfaces, and cross-cutting concerns.
- [`docs/architecture/git-integration.md`][git-integration-doc] — Git
  integration.
- [`docs/architecture/validation-rules.md`][validation-rules-doc] —
  validation contract.
- [`docs/architecture/drafting-table-wms.md`][drafting-table-wms-doc] —
  WMS contract.
- [`docs/architecture/jobsite-sandbox.md`][jobsite-sandbox-doc] —
  Job Site sandbox contract.
- `docs/architecture/user-interaction-flow.md` — phase details,
  sequence diagrams, testing strategy.
- `docs/architecture/drafting-table-ux.md` — stable interaction
  contract for the first local Drafting Table.
- [`docs/architecture/agent-harness/`][agent-harness-doc] —
  Adapter Contract and bindings.
- [`docs/architecture/related-work.md`][related-work-doc] —
  related work.
- [`docs/architecture/evaluation-corpus.md`][evaluation-corpus-doc] —
  evaluation corpus contract.
- `docs/architecture/open-questions.md` — unresolved design questions
  across all areas.
- `docs/decisions/` — architecture decision records.

[git-integration-doc]: docs/architecture/git-integration.md
[validation-rules-doc]: docs/architecture/validation-rules.md
[agent-harness-doc]: docs/architecture/agent-harness/
[ears-and-review-doc]: .agents/skills/eliciting-requirements/references/ears-and-review.md
[drafting-table-wms-doc]: docs/architecture/drafting-table-wms.md
[related-work-doc]: docs/architecture/related-work.md
[evaluation-corpus-doc]: docs/architecture/evaluation-corpus.md
[jobsite-sandbox-doc]: docs/architecture/jobsite-sandbox.md

### Rules for creating or modifying specification documents

When creating or modifying documents under `docs/`:

1. **Account for all components, interfaces, and constraints.**
   Specification documents must account for every
   component, interface, and constraint in
   `docs/architecture/components.md` and
   `docs/architecture/overview.md`, and address, not silently
   omit, those relevant to their scope.

2. **Verify deployment topology, security posture, and
   persistent state coverage.** Cross-check
   `docs/architecture/overview.md` and `docs/architecture.md`:
   deployment topology (single-player, multi-player, web),
   security posture (credential isolation, sandbox
   constraints), and persistent state (all stores in the
   Architecture) where relevant.

3. **Review agents must check cross-document coverage.** When
   reviewing a PR creating or modifying a specification
   document, verify the document accounts for components,
   interfaces, and constraints from `components.md` and
   `overview.md`. Findings must include coverage gaps, not
   only formatting and cross-reference matching. Do not raise
   hierarchy-membership findings for unlisted `docs/` files.
   Beyond link freshness and heading alignment:
   register new capabilities where `components.md` enumerates
   them, avoid conflicting with principles in `overview.md`
   or `components.md` (e.g., the harness-agnostic
   Toolkit principle), and match defined ProtoBot
   keywords and relationship terms; an undeclared alias for a
   defined keyword is a defect.

4. **Review agents must check for staleness introduced
   elsewhere.** When a PR changes a contract, lifecycle, or
   behavior description in a specification document, search
   every other governed `docs/` document for
   prose describing that behavior and flag any
   not updated to match.

5. **Preserve accepted and superseded architecture decision records.**
   Accepted and superseded records under `docs/decisions/` are
   immutable: never rewritten or replaced in place, never deleted or
   renamed, even after supersession or component retirement. To amend a
   record, append a dated amendment block citing the change,
   rationale, and updated architecture documents. The only authorized
   transition is a dated accepted-to-superseded status-line change per
   the [supersession
   skill](.agents/skills/adr-supersession/SKILL.md). Review agents must
   verify no in-place rewrite, deletion, or rename, and amendments and
   transitions match it.

## Agent skills

### Rules for creating or modifying skill files

For `.agents/skills/` skill files:

1. **Follow sibling formatting and structural conventions; keep
   behavioral fields independent.** Match sibling skills'
   backtick-quoted refs (e.g., `` `upstream/main` ``), command
   syntax, and structure. Inconsistent sibling formatting is a defect.
   Behavioral fields (like dispatch parameters) must follow the skill's
   requirements, not copied configuration.

2. **Link a GitHub issue or justify why none is needed.** Reversing
   or correcting a business rule requires a linked issue describing
   incorrect prior behavior and impact, or a substantive PR-description
   justification of why no issue was filed. Comments do not qualify.
   Omitting both or giving a vacuous justification is a defect.
   Gating-condition or gated-action diffs are in scope. Other edits
   are not (default in-scope if uncertain).

3. **Keep frontmatter descriptions complete.** `description` must
   enumerate skill-body operations, lifecycle transitions, and
   diagnostic or hook rejection triggers. An omission is a defect.

4. **Review agents must check for a linked issue or
   justification.** When reviewing a PR creating or modifying a skill
   file, verify Rule 2's issue-or-justification requirement. Reject
   comments, vacuous justifications, and non-substantive issues
   (default in-scope if uncertain). Findings must include missing or
   inadequate issues and justifications, not only formatting and
   specification-hierarchy checks.

5. **Review agents must check frontmatter descriptions.** When
   reviewing a PR creating or modifying a skill file, verify Rule 3's
   `description` requirement.

### Aligning skills with the specification hierarchy

A skill implementing or describing a ProtoBot or Specification
Toolkit capability must be consistent with every governed `docs/`
document. When creating, modifying, or reviewing one:

1. **Register new Toolkit capabilities.** Add them to `components.md`,
   distinct from repository process skills.

2. **Keep Toolkit frontmatter harness-agnostic.** Use `name` and
   `description` only, per the
   [Agent Harness Adapter Contract][agent-harness-doc]. Never add
   harness-specific fields or placeholders (e.g., `user-invocable`,
   `allowed-tools`, `$ARGUMENTS`).

3. **Use ProtoBot's defined vocabulary.** State-driven EARS uses
   `While`, not undeclared aliases. Skills persisting records use
   ADR-0002 relationships (`depends-on`, `conflicts-with`, `supersedes`,
   `related-to`). Host-independent skills use non-persisted
   companion-role labels for companions.

4. **Emit machine-separable fields.** Distinguish vocabulary by
   layer: host-independent elicitation skills emit portable-response
   fields in [`ears-and-review.md`][ears-and-review-doc] ("Portable
   Response", including `Responsible system`). Cite the [Adapter
   Contract][agent-harness-doc] only when mapping named fields (`Affected
   interfaces`, `Observable at the named boundary alone`) onto ADR-0002
   persistence fields (`applies_to`, `verification.mode`). Never
   demand persistence fields from host-independent skills. Emit
   required properties as fields, not only as prose.

5. **Review agents must check skill-to-spec alignment.** When
   reviewing a PR creating or modifying a skill file, verify it
   against the specification hierarchy, not only sibling skills.
   Findings must include capability-registration gaps, harness-specific
   frontmatter violating Toolkit skill rules, and terminology
   conflicting with `overview.md` or `components.md`.
