# ProtoBot: Open Design Questions

> Design document — draft, July 2026

**Contents:**

- [Interactive phase](#interactive-phase)
- [Building phase](#building-phase)
- [Inspecting phase](#inspecting-phase)
- [Compliance](#compliance)
- [Resolved questions](#resolved-questions)
- [Related Documents](#related-documents)

Questions that are not yet resolved, and resolved questions with
pointers to their decisions. Updated as decisions are made.

---

## Interactive phase

### Q2: Async requirement suggestion delivery

When the autonomous
   phase discovers unspecified behavior, it blocks the work item and
   escalates to the user (decided). The TUI MVP pulls blocked work on
   session start or resume and lets the user resolve an item or continue
   unrelated work ([Drafting Table UX][dt-blocked]). The remaining question
   is which push or external notification channels (web, email, Slack, or
   webhook) later hosted deployments require.

### Q4: IdeaBot handoff format

The handoff mechanism is decided
   (manual: IdeaBot artifacts seed the initial Sketching session;
   automated integration later). Remaining question: how much of the
    Vision/Architecture can be pre-populated from IdeaBot's output?

### Q5: Kit package and future capabilities

Kits are versioned imports;
   their currently understood contents are proposed EARS/interfaces and
   Inspector definitions. Exact package/signature/dependency format and
   whether experience justifies skills, build/test conventions, projection
   defaults, mutation operators, or internal test controls remain open.
   See [Kits](components.md#kits).

### Q22: Initial Vision and Architecture files

`ears-manager project init` registers Vision and Architecture files
   that already exist and are committed on the default branch, and it
   refuses a selected file that is not committed at `HEAD` or has
   uncommitted changes
   ([`project init`](ears-manager-cli.md#project-init)). A new
   project has neither file before its first Sketch. Today the user
   commits them, for example as placeholders
   ([Starting a new project](drafting-table-ux.md#starting-a-new-project)).
   Open: should the Drafting Table create and commit them from the
   initial description or IdeaBot output before initialization, and
   through which governed write, given that `ears-manager` owns
   registered artifact content only after registration?

## Building phase

### Q8: Building merge infrastructure

Worker B must produce a
   runnable artifact (container, listening API, executable CLI) before
   Worker A's tests can run. The merge step needs build/start
   orchestration, not just file concatenation. See
    [Phase 3](user-interaction-flow.md#phase-3-building-autonomous).

### Q9: Isolated vs. implementation-aware tests

A three-category
    taxonomy is established: (1) isolated interface tests (default,
    dual-model isolation holds), (2) implementation-aware tests generated
    by a separate read-only-code/test-only Worker, and (3) mutation
    testing (hidden audit). Requirement metadata records the mode and
    rationale; implementation-aware tests require isolated coverage where
    possible plus independent Test Completeness, Spec Conformance, and
    mutation gates. Remaining questions: what fraction of requirements
    require category 2, and which project types need standard internal
    test-control interfaces? See
   [Phase 3](user-interaction-flow.md#phase-3-building-autonomous).

### Q10: Mutation scale and operator policy

Inspector-only disposition
    is decided: `test-gap` must be killed, `spec-gap` blocks for
    Dimensioning, and `equivalent`/`tooling-invalid` require independent
    confirmation; no score or accepted-risk bypass exists. Remaining
    questions: which operators run per language, how are expensive
    mutants sampled or scheduled, what are Inspector retry budgets, and
    when is an operator version globally quarantined? See
    [Phase 3](user-interaction-flow.md#phase-3-building-autonomous).

### Q15: Phase 3 triage mechanism

When tests fail after merging
    Worker A's tests with Worker B's code, who or what decides
    whether the fault is in the tests, the code, or both? Options
    identified: another agent, a heuristic, or a hybrid. Forge's
    pattern (self-review 2 passes → CI fix loop 5 retries → AI
    review → human gate) is a concrete reference. The triage
    mechanism has access to both Workers' outputs inside the private
    integration environment, but a decided sanitizer restricts Worker
    feedback to status, fault class, requirement-level reasons, and
    recipient-owned diagnostics. The remaining question is how the
    triage decision itself is made. See
    [Phase 3](user-interaction-flow.md#phase-3-building-autonomous)
    and [Forge](related-work.md#forge-red-hat-israel--openstackshift-on-stack).

### Q19: Applicability metadata and semantic impact coverage

The scope-selector model and relationship storage rules are
    resolved by
    [ADR-0002](../decisions/0002-ears-specification-record-schema.md).
    Scopes are free-form project-defined strings with a reserved
    `project` value for project-wide requirements. The minimum
    relationship vocabulary (`depends-on`, `conflicts-with`,
    `supersedes`, `related-to`) was established in the architecture
    docs; ADR-0002 decided how those relationships are stored
    (directionality and symmetry validation).
    Remaining questions: what controlled vocabulary or selector model
    expresses capability/resource scope beyond the reserved `project`
    value, which additional domain-specific relationships prove
    necessary, and how do evals measure obligations missed by semantic
    impact analysis?
    See
    [ongoing obligations](user-interaction-flow.md#ongoing-obligations).

### Q20: Latest-conformance derived view

Evidence fields and storage
    boundaries are decided: repo-resident artifacts bind requirement,
    specification, tested candidate, and supporting evidence; the WMS
    completion envelope adds the resulting merge commit. How should a
    convenient "latest known conformance" index be derived, cached, and
    invalidated without turning it back into mutable requirement state?

### Q21: Source Control Manager Job Site face

The core of the Source Control Manager, its Drafting Table face, and its
approved-state read face are decided
([Source Control Manager](source-control-manager.md)). Open for the Job
Site: does the Integration/Merge service reach Git through a Job Site
face of the SCM, or keep its own Git code? Which operations would that
face have: create a `wi/` branch from the recorded source commit, apply
validated patch bundles, commit attestations, merge the default branch
in, and merge `wi/` to the default branch or open a PR under
[Q13](#q13-hu-02-compliance)? How do leases and fencing tokens bind
those operations? Which bot or app identity does it act as
([bot account model](components.md#multi-player-workflow))? Should the
Projector read canonical source through it, instead of with its own
read-only access? Fullsend's pre-script, sandbox, and post-script
mutation model is an input
([Fullsend](related-work.md#fullsend-pnt-devops)).

## Inspecting phase

### Q11: Test Completeness Inspector placement

Should test
    completeness checking happen in Phase 3 (Building, so gaps are
    caught and filled earlier in the loop) or Phase 4 (Inspecting,
    as an independent review)? Placing it in Phase 3 means faster
    feedback but the checker is no longer independent of the Workers.
    See [Phase 4](user-interaction-flow.md#phase-4-inspecting-autonomous).

### Q12: Inspector roster per project type

Not every Inspector is
    relevant for every prototype. A CLI tool doesn't need an
    Accessibility Inspector; a library doesn't need a Security
    Inspector scanning for OWASP web vulnerabilities. Architecture-
    derived defaults, Kit-proposed Inspectors, and explicit reviewed
    project policy are established inputs. The remaining question is
    precedence/conflict handling when those inputs disagree. See
    [Phase 4](user-interaction-flow.md#phase-4-inspecting-autonomous)
    and [Swarm Forge](related-work.md#swarm-forge-robert-c-martin).

### Q14: Finding Ledger backend and retention

The required finding
    schema, append-only event model, atomic idempotent writes, stable IDs,
    JSONL snapshot, rendered report view, and sanitized routing are
    decided. Remaining questions: which WMS backends can map this natively,
    when is an external coordinator required, and how long are raw
    content-addressed evidence blobs retained? See
    [Phase 4](user-interaction-flow.md#phase-4-inspecting-autonomous).

## Compliance

### Q13: HU-02 compliance

The multi-player workflow places the
    human checkpoint at PR merge time (when specs land on main).
    Everything after is autonomous execution of approved intent.
    This may satisfy HU-02, since the human explicitly approved the
    specifications that drive all subsequent autonomous action.
    However, this needs confirmation — ProtoBot's autonomous code
    generation likely rates "High risk" on the AI Agent Risk
    Evaluator, which may make an additional checkpoint unavoidable.

## Resolved questions

### Q1: Spec gap surfacing UX

Resolved → [Drafting Table UX][dt-gaps].
Critical gaps appear inline, and every interface ends with a complete gap
checkpoint. Each gap adds or revises a requirement, receives an explicit
out-of-scope disposition, or remains unresolved and blocks approval.

### Q3: Multi-interface orchestration

Resolved for the MVP → [Drafting Table UX][dt-ordering].
Dimensioning handles one affected interface at a time with explicit
navigation back to earlier interfaces. A required dependency-graph
subsystem is deferred.

### Q6: Drafting Table session continuity

Resolved for the TUI MVP → [Drafting Table UX][dt-resume].
Conversation history is non-authoritative and is not required to resume;
Git specification/change-set state and WMS links/state are sufficient.
Transfer of optional conversation context between TUI and web
implementations remains future work.

### Q7: Requirements storage format

Resolved → [ADR-0001](../decisions/0001-requirements-storage-format.md).
One-file-per-record YAML.

### Q16: EARS template strictness

Resolved → [ADR-0002](../decisions/0002-ears-specification-record-schema.md).
Full EARS text stored as a free-form string tagged with a pattern
`type` enum; `ears-manager` validates via keyword-based regex.

### Q18: CLI interface spec evaluation

Resolved for the first implementation →
[`ears-manager` CLI Integration Contract](ears-manager-cli.md).
The stable interface is the command grammar, typed request fields, JSON
result envelope, human diagnostic form, and exit-status table. No third-party
CLI IDL is a runtime dependency; `usage` (jdx.dev), docopt, and `wasi:cli`
remain optional implementation or documentation aids.

### Q19: Scope-selector model and relationship storage (partial)

Resolved → [ADR-0002](../decisions/0002-ears-specification-record-schema.md).
Scopes are free-form project-defined strings with a reserved
`project` value. Relationship storage: `conflicts-with` and
`related-to` are bidirectional (both files, symmetry validated);
`depends-on` and `supersedes` are directional (source file only).
The vocabulary itself was established in the architecture docs.
Remaining sub-questions (controlled vocabulary, domain-specific
relationships, eval coverage) stay open above.

---

## Related Documents

- [Vision](../../Vision.md) — Purpose, intended users, desired
  outcomes, prototype scope, and non-goals
- [Overview](overview.md) — What ProtoBot is, guiding principles,
  and workflow summary
- [Architecture](../../Architecture.md) — External interface inventory,
  pluggable boundaries, persistent state, and environmental
  constraints
- [User Interaction Flow](user-interaction-flow.md) — Phase details
  and sequence diagrams
- [Drafting Table UX](drafting-table-ux.md) — Stable interaction
  contract for the first local Drafting Table
- [System Components](components.md) — Component architecture,
  interfaces, and cross-cutting concerns
- [Git and Project-Repository Integration](git-integration.md) —
  Project identification, branches, commits, PR preparation, and
  approved specification state
- [Source Control Manager](source-control-manager.md) — The Git and Git
  host boundary, and the Job Site face that Q21 leaves open
- [Job Site Sandbox Contract](jobsite-sandbox.md) — Backend-neutral
  sandbox contract; Q21 leaves the Job Site face open
- [Agent Harness Adapter Contract](agent-harness/adapter-contract.md) —
  Harness-neutral adapter core, the guard, and harness obligations
- [OpenCode Harness Binding](agent-harness/opencode.md) — The first
  harness binding
- [Claude Code Harness Binding](agent-harness/claude-code.md) — The
  second harness binding
- [Codex Harness Binding](agent-harness/codex.md) — The third harness
  binding
- [Evaluation Corpus Schema and Result Contract](evaluation-corpus.md)
  — Versioned fixtures, holdout isolation, and stage-attributed
  results
- [Related Work](related-work.md) — Red Hat internal projects,
  external factory projects, and lessons learned

[dt-blocked]: drafting-table-ux.md#blocked-work-resolution
[dt-gaps]: drafting-table-ux.md#hybrid-gap-surfacing-ux
[dt-ordering]: drafting-table-ux.md#interface-ordering
[dt-resume]: drafting-table-ux.md#resuming-an-existing-session
