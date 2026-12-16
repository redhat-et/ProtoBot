# ProtoBot: Architecture

> Design document — ProtoBot V2, November 2026
>
> Defines the system's components, external interfaces, persistent state, and
> environmental constraints. Adopted by
> [ADR-0004](docs/decisions/0004-adopt-protobot-v2.md). The complete V2
> design is carried in the [appendix](#appendix-protobot-v2-design).

**Contents:**

- [Purpose](#purpose)
- [Component Inventory](#component-inventory)
- [External Interface Inventory](#external-interface-inventory)
- [Persistent State](#persistent-state)
- [Environmental Constraints](#environmental-constraints)
- [Related Documents](#related-documents)
- [Appendix: ProtoBot V2 Design](#appendix-protobot-v2-design)

## Purpose

This document is the Architecture artifact of ProtoBot. It names the
components that make up ProtoBot, the interfaces at which each meets the
outside world, the state that outlives any single run, and the environmental
constraints the implementation must respect.

The Architecture answers: _What does ProtoBot look like from the outside?_
Internal decomposition — libraries, code structure, file layout inside a
component — is an implementation concern. The appendix carries the full V2
design that these sections summarize.

ProtoBot is a small, Git-native workflow that turns prose into EARS
requirements and requirements into code. The requirement text on the default
branch is the full obligation; ordinary tests are derived evidence. Everything
else is Git, GitHub Issues, GitHub Actions, branch protection, and Fullsend.

---

## Component Inventory

ProtoBot has seven components. Each is specified in the appendix under the
section named in the last column.

| # | Component | Responsibility | Appendix section |
| --- | --- | --- | --- |
| 1 | Drafting Table | Interactive specification editor. A human and an agent elicit EARS requirements and interfaces, then open a specification pull request. Merge is approval. | [Drafting Table](#drafting-table) |
| 2 | Validator | Deterministic, network-free check of the `spec/` tree: schema, EARS shape, identifiers, references, relationships, immutable requirement text, and test-tag references. | [Validator](#validator) |
| 3 | Specification pull request check | Always-running gate that keeps Specification-class and Implementation-class paths out of one pull request and selects the check profile. | [Specification pull request check](#specification-pull-request-check) |
| 4 | Repository-owned coordinator | A thin Actions caller plus a shared coordinator harness that reconciles evidence into managed implementation issues and admits scoped, parallel coders. Only coordination is serialized. | [Repository-owned coordinator and Fullsend integration](#repository-owned-coordinator-and-fullsend-integration) |
| 5 | Fullsend coder | Implements one assigned requirement scope as source and ordinary tests, and opens an implementation pull request. | [Fullsend coder](#fullsend-coder) |
| 6 | Fullsend reviewer | Judges, independently of the coder, whether implementation and tests adequately demonstrate the requirement text. Emits routing tokens for each finding. | [Fullsend reviewer](#fullsend-reviewer) |
| 7 | Evidence report | Script-generated CI output listing, per active requirement ID, the associated tests and their results at an exact commit SHA. | [Evidence report](#evidence-report) |

The following are process mechanisms of these components, not further
components: the [protected paths](#protected-paths) rule, the
[check profiles](#check-profiles), the path taxonomy
([Appendix A](#appendix-a-path-taxonomy)), and the coordinator execution
contract ([Appendix C](#appendix-c-coordinator-execution-contract)).

ProtoBot sits between two neighboring tools in the Hermes pipeline. IdeaBot
precedes it and seeds the first Drafting Table session by manual copy
([Source provenance](#source-provenance)). TransferBot follows it and consumes
the tagged release ([TransferBot handoff](#transferbot-handoff)). Neither is a
ProtoBot component.

---

## External Interface Inventory

The inventory lists every external interface: component boundaries, persistent
state that needs its own read/write contract, and pipeline endpoints.
Environmental constraints are listed in a
[separate table](#environmental-constraints).

| # | Interface | Type | Provider | Consumers |
| --- | --- | --- | --- | --- |
| 1 | Drafting Table ↔ User | Conversational session in an agent harness | Drafting Table | — |
| 2 | Git repository | Persistent state | Project repository | Every component |
| 3 | `spec/` tree | Persistent state (plain files) | Project repository | Validator, Drafting Table, coder, reviewer, coordinator |
| 4 | Validator CLI | CLI | Validator | Specification pull request check, developers, Drafting Table |
| 5 | GitHub Issues | Persistent state; Issues API | GitHub | Coordinator, coder, humans |
| 6 | GitHub Actions | Workflow events and reusable workflow | GitHub | Specification pull request check, evidence workflow, coordinator caller |
| 7 | Fullsend dispatch | Pinned reusable workflow and `.fullsend/` agent registration | Fullsend | Coordinator, coder, reviewer |
| 8 | Coordinator harness | Versioned shared resource, pinned by digest | ProtoBot repository | Prototype repositories |
| 9 | Evidence report artifact | CI output per exact SHA | Evidence workflow | Coordinator, coder, reviewer, TransferBot |
| 10 | Tag-and-release handoff | Git tag and GitHub release | Project repository | TransferBot, stakeholders |
| 11 | IdeaBot handoff | Manual pipeline input | IdeaBot | Drafting Table |

**Git and GitHub Issues** carry the contracts. Git holds every authoritative
artifact and gives immutable history, branches, merge approval, access control,
and an audit trail. GitHub Issues carry coordination and ownership only: they
never add or override a requirement. The validator and the CI checks never read
the tracker; the coordinator is the only component that does.

**GitHub Actions** hosts three kinds of workflow. Thin, human-reviewed event
bindings under `.github/workflows/` delegate to task definitions in `ci/`. The
main evidence workflow produces the report. The repository-owned caller
triggers the coordinator. Fullsend agents cannot modify workflow files.

**Specification approach.** The validator is specified by its checks
([Validator](#validator)). The record schemas are specified by
[Artifacts](#artifacts). The Drafting Table has no formal interface language;
its contract is the agent skills, prompts, and the interaction rules in the
appendix. The coordinator is specified by its execution contract
([Appendix C](#appendix-c-coordinator-execution-contract)).

---

## Persistent State

Persistent state outlives any single run. ProtoBot has five categories. It has
no database.

| State | Where it lives | Writer | Notes |
| --- | --- | --- | --- |
| Git repository | The project repository; `main` is the approved state | Humans and agents through pull requests | A specification change is approved when its pull request merges. Pull request status is derived from Git, never stored. |
| `spec/` tree | `spec/requirements/` and `spec/interfaces/`, one file per record, plus `Vision.md` and `Architecture.md` at the root | Specification pull requests, human-reviewed | Requirement `text` is immutable; replacement gets a new ID. |
| GitHub Issues | The project's issue tracker | The coordinator for managed issues; humans for source issues | Coordination and ownership only: requirement scope, dependencies, labels, run and pull request links. One human-created status issue supplies the runner-required issue URL. |
| Evidence report artifact | CI artifact for an exact SHA | The evidence workflow | Derived and regenerated; not committed; expires. A release attaches the report for the tagged commit. |
| Tagged release | Git tag and GitHub release | A human | The durable, revision-specific handoff boundary. |

Source code, ordinary tests, and process files (`ci/`, `.github/workflows/`,
`.fullsend/`, `AGENTS.md`, `.agents/`) also live in Git; the path taxonomy
([Appendix A](#appendix-a-path-taxonomy)) classifies them. There is no
per-change manifest, lease record, or lifecycle field.

---

## Environmental Constraints

Environmental constraints dictate implementation choices without being
interfaces. They belong in the Architecture so the building work does not make
incompatible decisions.

| Constraint | Rationale |
| --- | --- |
| Minted credentials | Fullsend roles obtain short-lived App credentials from the hosted mint. The coordinator uses the existing `retro` identity. Source inspection of the repository-pinned v0.58.0 commit shows the mint requires an enrolled repository, a non-empty owner, and a matching `job_workflow_ref` host and basename. It does not bind the caller. Because the reusable workflow accepts a caller-supplied matrix and mints the matrix role, a same-repository branch workflow can mint the `retro` write role, which has `pull_requests: write` and `issues: write`, and use that token directly outside the trusted post-script. The maintainer accepted this risk on 2026-12-04 ([ADR-0006][adr-0006], [Appendix C](#trusted-state-and-credential-boundary)). On 2026-12-07, the maintainer decided to close issue #735 as Not Planned, so the live IAM and live mint checks are not planned. A server-side caller allowlist from the Fullsend hosting team remains a recommended follow-up. Agents never receive repository secrets, and no token returns through outputs or artifacts. |
| Sandbox isolation | Agents run in the Fullsend sandbox. The sandbox holds no GitHub token and no authenticated GitHub proxy. Staged issue, pull request, run, and evidence text is untrusted data. Per-pull-request and main suites run with minimum read-only permissions, a fresh checkout, and no persisted credentials. |
| Inference credential boundary | The coordinator uses the scoped-WIF mechanism selected by [ADR-0006][adr-0006]. The inference gateway is not adopted in this adoption because it needs a separately operated gateway host and a model-route change, and this design states that no hosting change is needed. Live checks on 2026-12-04 verified the provider (`gh-redhat-et-protobot`, with audiences including `fullsend-mint` and the IAM provider audience) and the project-level `roles/aiplatform.user` binding (shared with Hermes). Inherited and resource-level grants are unverified. That role grants the Vertex AI API plus read-only `resourcemanager.projects.get` and `resourcemanager.projects.list`, which is broader than model invocation and does not satisfy a model-invocation-only boundary. Any repository writer can obtain this credential through a branch workflow that requests `id-token: write`. The grant is repository-wide and pre-existing. The maintainer accepted the residual scope on 2026-12-04. The live IAM and live mint checks are not planned (issue #735). |
| No database | Git, GitHub Issues, and CI artifacts are the only stores. |
| No separate coordination service | Coordination uses issue labels, issue state, GitHub's native issue dependencies, one serialized Actions caller, and the shared coordinator harness inside existing Fullsend execution. |
| GitHub is the only tracker | There is no multi-tracker abstraction. |
| Validator: deterministic, network-free | It reads only the checkout and a comparison base, and never reads the tracker. |
| Tests: Gherkin, one requirement per `.feature` file | A test demonstrating a requirement carries an `@req:<ID>` tag at the Feature level. |
| Merge is approval | Branch protection on the default branch requires a reviewed pull request. One always-running aggregate gate is the only required status check. |
| Workflow files are human-installed | Fullsend agents' tokens lack `workflows: write`. Check logic lives in `ci/` task definitions that agents can change through reviewed pull requests. |
| Linked-pull-request auto-close disabled | Only the coordinator closes source and managed issues. A deterministic checker rejects closing directives in pull request and commit text. |
| Pinned Fullsend | The coordinator calls the upstream reusable workflow at a pinned SHA. No Fullsend upgrade is a prerequisite. |
| Single-player to multi-player | One person on one machine uses the same validator and Git flow as a team; coordination scales through Git and GitHub. |

---

## Related Documents

- [Vision](Vision.md) — Purpose, intended users, and desired outcomes.
- [ADR-0004: Adopt ProtoBot V2](docs/decisions/0004-adopt-protobot-v2.md) —
  The decision to adopt V2 and the staged removal sequence.
- [Related Work](docs/architecture/related-work.md) — Internal and external
  projects informing the design.

---

## Appendix: ProtoBot V2 Design

The design below is the complete V2 specification of ProtoBot. It is the target
design: implementation proceeds along the [Adoption path](#adoption-path).
Repository paths, including the layout, are repository-root-relative.

**Contents of this appendix:**

- [Summary](#summary)
- [Why V2](#why-v2)
- [Goals and non-goals](#goals-and-non-goals)
- [Core principles](#core-principles)
- [Repository layout](#repository-layout)
- [Artifacts](#artifacts)
- [The flow](#the-flow)
- [Demonstration and handoff](#demonstration-and-handoff)
- [Components](#components)
- [Invariants and enforcement](#invariants-and-enforcement)
- [Regeneration and delta experiment](#regeneration-and-delta-experiment)
- [Template and instantiation](#template-and-instantiation)
- [Operating model](#operating-model)
- [Adoption path](#adoption-path)
- [Deferred items](#deferred-items)
- [Open questions](#open-questions)
- [Appendix A: Path taxonomy](#appendix-a-path-taxonomy)
- [Appendix B: Reference checks](#appendix-b-reference-checks)
- [Appendix C: Coordinator execution contract](#appendix-c-coordinator-execution-contract)

### Summary

ProtoBot V2 is a small, Git-native workflow for turning prose into
specifications, and specifications into code. It has three pieces:

1. **Authoritative artifacts** — `Vision.md`, `Architecture.md`, EARS
   requirement records, and interface records, all stored as plain files in
   the repository.
2. **Validation and evidence** — a validator and CI checks that validate
   specification structure, immutable requirement text, references, and
   ordinary test evidence.
3. **Coordination and agents** — a repository-owned GitHub Actions caller and
   shared Fullsend coordinator harness that reconcile current evidence into
   managed implementation issues and admit scoped parallel Fullsend coders;
   a drafting-table agent; and Fullsend's coder and reviewer. GitHub Issues
   carry coordination and ownership only.

Everything else is Git, GitHub Issues, Actions, branch protection, and
Fullsend. There is no separate work-item service, no lifecycle state machine,
no lease manager, no database, and no per-change manifest. The current
approved specification is the target. Implementation moves toward it in
whatever increments a coder can manage within its assigned work.

V2 retains V1's vocabulary where it still applies: requirement, interface,
EARS pattern, and the `depends-on`, `supersedes`, and `related-to`
relationship types.

### Why V2

V2 asserts that Git already provides the durable primitives a specification
workflow needs: immutable history, branches, merge approval, access control,
and an audit trail. V2 keeps specification validation, traceability, and agent
handoff, and adds no control plane around them.

V2 coordinates through ordinary GitHub Issues. It
uses a single thin, repository-owned Actions caller and the shared coordinator
harness within existing Fullsend execution for serialized reconciliation and
admission. GitHub Issues carry assignment and ownership, not specification
authority.

V2 has no persistent change set. A specification pull
request encompasses a proposed change to the specifications, visible as a diff.
That diff has no meaning once the pull request merges; it simply becomes part
of the system's specifications. Git history and merged specification pull
requests are historical artifacts.

What matters in the repository is the entire specification, as it currently
exists on the default branch (`main`). The specification on `main` is complete
and current.

Specification changes do not correspond one-to-one with a delivery unit or
implementation pull request. The implementation converges to satisfy the
specification over one or more implementation pull requests. Git history, the
specification diff, and derived test evidence provide provenance and
demonstrate progress toward full convergence.

### Goals and non-goals

#### Goals

- Turn prose issues into precise, reviewable EARS requirements.
- Make the specification, not the code, the artifact humans maintain.
- Keep code in principle regenerable from the specification.
- Make every active requirement traceable to ordinary test evidence or an
  explicit untested gap.
- Make progress visible through current test evidence, with issue state
  coordinating but not proving it.
- Coordinate implementation work through ordinary GitHub Issues and Fullsend,
  without a custom coordination service.
- Run on one person's machine, and scale to a team through Git and GitHub
  coordination.
- Be small enough that one person can understand the whole system in a day.

#### Non-goals

- A custom work-item or runtime orchestration service. Ordinary GitHub Issues,
  Actions, and Fullsend dispatch are in scope.
- A general-purpose lifecycle state machine.
- Multi-tracker abstraction (GitHub is the first and only backend).
- Per-change delivery artifacts, manifests, or one-issue-per-delivery
  bookkeeping.
- Treating a managed issue or green CI run as proof of full convergence.
- Enforcing behavioral obligations beyond what Git and CI can check;
  coordination labels are not behavioral evidence.
- Guaranteeing that regeneration produces identical code. Regeneration must
  reproduce _behavior_ and constraints, not incidental implementation.

### Core principles

#### The EARS statement is the full obligation

A human reviews and approves requirement text. The EARS statement is the
complete normative specification of the obligation: behavior or explicit
implementation constraint. Every condition, threshold, input, and observable
outcome belongs in that text.

`Vision.md`, `Architecture.md`, interface descriptions, metadata, and comments
organize, reference, or explain requirements. They cannot impose an unstated
condition or alter requirement meaning. If domain applicability truly
constrains the obligation, the requirement text says so. Only the requirement
text is normative; no other artifact adds a condition or outcome.

Requirement IDs, EARS type, `applies_to`, relationships, and status are
indexing and lifecycle metadata, not an alternate normative specification.

Tests, test inputs, drivers, helpers, and assertions are derived
interpretations of requirement text. They are reviewed against the text, not
treated as its source.

#### Requirement text is immutable; replacement gets a new ID

An approved requirement's parsed `text` value is immutable. Reformatting YAML
is allowed only when the parsed string is unchanged. Any text change —
including wording-only edits — under an existing ID is rejected. There is no
semantic-edit exception.

To replace an obligation, add a new requirement ID whose `text` states the new
obligation. Add `supersedes` from the new record to the old ID, and retire the
old record in the same specification PR. The old record remains in history. IDs
are never deleted or reused for a different obligation. A new requirement with
no predecessor simply gets a new ID.

Amendment is disallowed for convergence detection. In-place amendment would
leave the old tests and implementation unchanged and passing. Nothing would
surface that the system no longer converges on the amended obligation.
Replacement instead produces two mechanically findable states at the same
time: tests tagged to a retired ID, and an active requirement with no tests.
Because those states appear together, useful tests can be edited slightly
and re-tagged.

Descriptive metadata or `status` may change without a new ID, but those changes
cannot amend the obligation. Retirement does not require deleting behavior
unless an active requirement forbids it. IDs are unique and never allocated
from a shared counter; sequential allocation races under concurrency.

#### The current approved specification is the target

The complete specification on the default branch is the authority. Three
things are distinct:

- the **approved target specification** — active requirement text,
  interfaces, and narratives;
- the **derived evidence** — ordinary tests associated with requirement IDs
  and their results at an exact commit;
- the **demonstrated implementation** — the active requirements whose
  implementation and passing test evidence an independent reviewer judges
  adequate against the requirement text. The independent reviewer is the
  Fullsend review agent, acting independently of the implementing coder
  ([Fullsend reviewer](#fullsend-reviewer)). This judgment requires no human
   review.

Every active requirement is continuously in force. Ordinary CI runs the
existing suite. Failing tests block implementation. A new active requirement
with no tests is an allowed specification-to-code gap and creates work; the
whole program need not be complete before an incremental code PR merges.

For each requirement, mechanical coverage records the associated tests and
their results; the operational definitions are in [Tests and requirement
evidence report](#tests-and-requirement-evidence-report). Coverage and complete
passing results are evidence for the independent reviewer, not proof that the
obligation is met. Missing or unusable evidence leaves the requirement an
untested gap.

#### Convergence, not delivery units

Writing code is iterative convergence on a program that meets the current
specification. A source issue, managed issue, or evidence gap provides
prioritization or coordination context, not behavior authority. There is no
per-change manifest, one-issue delivery rule, or persistent planning gate. A
coder may keep a transient plan while working; it is not committed or checked.

Progress is evidenced by current tests and review of what they adequately
demonstrate against requirement text. Green results alone do not certify
convergence.

#### Merge is approval

There is no separate approval state. A specification change is approved when
its pull request merges to the default branch. A pull request's status is
derived from Git; it is never stored as a lifecycle field.

#### Specification, evidence, and coordination have separate authority

Specification text in Git determines obligations. The evidence report for an
exact main SHA exposes mechanical coverage and result gaps. Independent review
judges whether the evidence adequately demonstrates behavior. GitHub Issues
hold assignments, requirement scope, dependencies, runner and pull-request
links, and progress. Issues are authoritative for coordination only; they
never add or override a requirement.

The validator and the CI checks never read the tracker. The coordinator is the
only component that reads the tracker to make coordination decisions.
Coordination needs no separate service. It uses ordinary issue labels, issue
open/closed state, one serialized Actions caller, and the shared coordinator
harness. Only coordination is serialized; coder runs stay parallel.

### Repository layout

```text
Vision.md                       # authoritative: purpose, users, outcomes
Architecture.md                 # authoritative: components, interfaces; organizes constraint references
spec/
  requirements/
    REQ-<SCOPE>-<NNNNN>.yaml    # authoritative: one file per requirement
  interfaces/
    <interface-name>.yaml       # authoritative: named external interfaces
src/                            # derived: implementation
tests/                          # derived: ordinary tests, helpers, drivers
ci/                             # process: task definitions for validation and checks
.github/workflows/              # process: thin GitHub-event workflows that delegate to ci/ task definitions
.fullsend/                      # process: Fullsend agent registration; pins the shared coordinator harness
AGENTS.md                       # process: repository and agent instructions
.agents/                        # process: agent definitions and skills
```

The layout is intentional: `Vision.md`, `Architecture.md`, and `spec/` are the
specification side; `src/` and `tests/` are the implementation side; `ci/`,
`.github/workflows/`, `.fullsend/`, `AGENTS.md`, and `.agents/` are process.
Tests are ordinary derived implementation code, tagged with requirement IDs
where they demonstrate a requirement.

Managed implementation issues live in the tracker. They are authoritative for
coordination only, never for specification content.

### Artifacts

#### Requirement record

```yaml
id: REQ-API-00002
type: event-driven
text: >-
  When an unauthenticated client sends GET /health, the service shall return
  HTTP 200 with a JSON body whose status field is "ok".
applies_to:
  interfaces:
    - health-api
  scopes:
    - api
relationships:
  - type: related-to
    target: REQ-API-00001
status: active
```

| Field | Meaning |
| --- | --- |
| `id` | Stable, unique, immutable. Format `REQ-<SCOPE>-<NNNNN>`. |
| `type` | EARS pattern: `ubiquitous`, `event-driven`, `state-driven`, `unwanted-behavior`, `optional-feature`, `complex`. |
| `text` | The complete EARS obligation. Exactly one `shall`, and the sentence must match the EARS pattern of the record's `type` ([Validator](#validator)). |
| `applies_to` | At least one interface or scope. Applicability metadata, not a second obligation. |
| `relationships` | `depends-on`, `supersedes`, `related-to` only. |
| `status` | `active` or `retired`. Record lifecycle only, not delivery state. |

There is no implemented flag. Whether a requirement is demonstrated is
judged from ordinary test evidence and independent review; delivery status
is not stored on the record.

A specification PR must not merge conflicting active requirements. Resolve
the conflict before merge, using new text under a new ID and retirement of
conflicting predecessors where appropriate. The validator accepts only the
three listed relationship types and rejects all others. Human and agent
semantic review separately detect and resolve conflicting obligations.
Omitting a relationship does not make conflicting text acceptable.

#### Interface record

An interface record has a stable name, a kind such as `http`, a
description explaining the boundary, and an optional lifecycle `status`.
The name is a single path segment:
non-empty, without `/` or `\`, and without a leading or trailing dot.
Interfaces are named so that `applies_to.interfaces` resolves. The
description does not add conditions or outcomes absent from requirement text.

`status` is `active` or `retired`, mirroring the requirement record's
`status` field ([Requirement record](#requirement-record)). It defaults to
`active` when omitted, so existing interface records remain valid without
change. Retiring an interface marks the external boundary it names as no
longer part of the current scope. A retired requirement may still name a
retired interface in `applies_to.interfaces`, preserving history, but an
active requirement must not reference a retired interface; the validator
reports `relationship.active_requirement_retired_interface` when it does.

#### Replacement, retirement, and test tags

Every text edit creates a new requirement ID. The new record supersedes the
old ID, and the old record is retired in the same specification PR. A
replacement changes the obligation; old tests do not count toward the new
ID.

```yaml
# retained old record
id: REQ-API-00002
type: event-driven
text: >-
  When an unauthenticated client sends GET /health, the service shall return
  HTTP 200 with a JSON body whose status field is "ok".
applies_to:
  interfaces:
    - health-api
  scopes:
    - api
relationships: []
status: retired
# new record
id: REQ-API-00003
type: event-driven
text: >-
  When an unauthenticated client sends GET /health, the service shall return
  HTTP 200 with a JSON body whose status field is "healthy".
applies_to:
  interfaces:
    - health-api
  scopes:
    - api
relationships:
  - type: supersedes
    target: REQ-API-00002
status: active
```

Tests may keep a retired ID tag and remain runnable historical evidence, but
they provide no coverage of the new or any current ID. A specification-only
replacement or retirement may merge without changing tests. Retired-ID tags
remain valid historical references, and the code or test PR adds current
coverage. A code or test PR adds the new association or replaces the obsolete
test when the implementation changes. An implementation PR may also modify or
remove tests tagged to a retired ID. Their associated specification no longer
applies. Tag notation under the Gherkin MVP:

```gherkin
# before replacement: @req:REQ-API-00002
# after replacement:  @req:REQ-API-00003
```

Under the Gherkin MVP a Feature carries exactly one `@req:<ID>` tag. A test
outside that rule may refer to several requirement IDs, and it may be removed
only once it no longer refers to any active requirement; until then, it is
rewritten or retagged. When a requirement retires, the implementation PR must
not leave a retired tag as the only apparent association while an active
requirement loses coverage unnoticed.

#### Tests and requirement evidence report

Tests live under implementation paths such as `tests/` and follow project
conventions. They are ordinary derived tests, not a separate normative
artifact. Tests that demonstrate a requirement carry a direct
`@req:<ID>` association. The V2 MVP uses Gherkin, with one requirement per
`.feature` file. The `@req:<ID>` tag sits at the Feature level; a scenario that
demonstrates a different requirement belongs in that requirement's `.feature`
file. Other unit or internal tests may be untagged. Drivers, helpers, fixtures,
and other test support code are derived implementation too.

The **evidence report** is minimal script-generated CI output. For each active
requirement ID, it lists associated collected tests and their results at the
exact commit SHA. Coder, reviewer, and coordinator agent use it to detect gaps
deterministically. It is regenerated from the checkout and test run. It is not
committed and is not an additional authority or ledger.

- Positive coverage requires at least one associated test that executes
  and passes.
- Complete passing results require every associated test to execute and pass,
  with no ignored failure or skip.
- Missing tests are an untested implementation gap.
- A failing test is a failure.
- Skipped, unexecuted, collection-error, missing, or incomplete evidence cannot
  count as satisfaction.
- Tests tagged only to retired IDs remain runnable historical evidence but
  do not satisfy an active ID.
- Unknown requirement IDs in test tags fail reference validation.

The tag records association; it does not certify fidelity. The independent
reviewer judges adequacy from the requirement text first.

#### Source provenance

A specification pull request description records intent, source issue links,
and a source-ask checklist. Each ask maps to a new or existing active
requirement or an explicit human-approved exclusion; unrecorded existing
behavior is not authority. The editable checklist is a planning hint, never
proof of approval or completion. The closure check takes the checklist's
requirement mapping as merged; the review of that specification PR is the
control on mapping fidelity, per
[ADR-0007](docs/decisions/0007-source-closure-evidence-based-reading.md) and
the accepted residual risk. Exclusions link to an explicit GitHub human
review or comment that identifies the exact ask and the exclusion. The link
alone is not proof. The coordinator's trusted preflight — a script that runs
on the trusted host before the agent ([Repository-owned coordinator and
Fullsend integration](#repository-owned-coordinator-and-fullsend-integration))
— verifies the linked review through the GitHub API. It checks the review's
content, confirms the author is human, and confirms the author holds write,
maintain, or admin permission. An author's claim or quoted approval is not
sufficient. Git diff and history show the delta. There is no per-change
artifact; a managed issue or source link is coordination context, not
behavior authority.

A new project begins from IdeaBot, the idea-capture and research tool that
precedes ProtoBot in the Hermes pipeline. The initial specification PR of a
new project extends this provenance. The IdeaBot artifacts — the markdown
research files and the Jira-based discussion — are copied manually into the
Drafting Table session, not committed to the repository. No Jira
integration or new service is introduced. The initial specification PR
links the IdeaBot artifacts where they are hosted and records a short note
mapping key constraints and assumptions from that research to where they
ended up. The note states which became requirements, which assumptions
still need validation, and which items were explicitly excluded. The
purpose is to preserve incoming intent for review of the large first PR.
EARS requirement text is the only behavior authority. Intent left only in
the research would otherwise disappear from implementation. Only the
mapping note and the links enter the repository.

#### Managed implementation issue

A managed implementation issue is the coordination record for a bounded
assignment. Its scope is a set of requirement IDs. It may cover gaps from
several specification PRs, and it may require several implementation PRs.
One specification PR may produce several managed issues.

| Field | Meaning |
| --- | --- |
| Intent | One human-readable outcome. |
| Requirements | Machine-readable requirement IDs in scope. |
| Dependencies | GitHub's native issue dependencies: the issues that must finish first. |
| Active assignment | An `assignment-active` label holds the issue's requirement scope while work is live or dispatch is ambiguous. |
| Evidence links | Relevant spec PR or revision, main report SHA, runs, PRs. |
| Coordination label | `queued`, `ready-to-code`, `needs-replan`, `needs-human`, or `superseded` (mutually exclusive status labels; `needs-human` replaces the prior coordination label when automatic re-dispatch exhausts its retry cap). |

Blocking uses these native dependencies, not text statements or manual labels.

Requirement IDs are coordination and ownership metadata, not behavior authority.
Tests are not allocated separately: tests outside the Gherkin one-requirement
rule may demonstrate several requirements, and shared test or source files are
implementation coupling handled by review and CI. Historical assignment or
report revision is context only; a replacement requirement does not pin old
behavior.

### The flow

```text
prose issue / user goal
    │
    │  human and drafting-table agent work interactively
    ▼
specification pull request
    │  requirements, interfaces, narratives; optional process changes
    │  no implementation; source-ask checklist; relevant CI; human review
    ▼
default branch (approved current specification)
    │
    │  main full suite produces the evidence report for the exact SHA
    ▼
trusted main evidence workflow completes (including failing tests)
    │  main evidence completion and other live-work events
    │  workflow_dispatch on main remains the fallback
    ▼
repository-owned caller (fixed non-cancelling concurrency group)
    │  calls existing pinned upstream Fullsend reusable dispatch
    ▼
shared coordinator harness (existing retro identity, mint and Vertex inference)
    │  trusted pre: latest main + exact report, issues, runs and PRs
    │  snapshot-only agent; trusted post validates and applies
    ▼
managed implementation issues
    │  queued/dependency-blocked assignments with requirement-ID scopes
    ▼
admission checks dependencies/overlap; marks assignment-active
    │
    ▼
App-token ready-to-code ──▶ Fullsend coder (parallel disjoint assignments)
    │  coder works within its assigned requirement scope
    ▼
implementation PR(s): source and ordinary tests, non-closing references
    │  review; current-candidate full suite; evidence report
    ▼
merge ──▶ main evidence workflow ──▶ same coordinator
    │  completion only from merged-main evidence
    │  source issue auto-closes only after all approved asks are verified
    │  on current main: adequate implementation or human-approved exclusion
    ▼
implementation complete
```

Implementation completion is not demonstration readiness; see
[Demonstration and handoff](#demonstration-and-handoff) for what follows.

#### Step by step

1. **Prose issue or goal.** A desired outcome; a prioritization hint, not an
   authoritative scope.
2. **Drafting.** The agent elicits complete EARS statements, constraints, and
   interfaces, and records a source-ask checklist mapping each ask to a new
   or existing active requirement or an explicit human-approved exclusion. It
   writes no implementation. For a new project, the initial Drafting Table
   session takes the IdeaBot artifacts as its input
   basis for `Vision.md`, `Architecture.md`, and the initial requirements.
   They are copied manually into the session, not committed to the
   repository.
3. **Specification PR and main evidence.** Specification-profile CI and human
   review; optional process changes also run relevant process checks. No
   implementation paths or premature source-issue closing directives. Merge is
   approval. Main runs the full ordinary suite for the exact SHA.
4. **Reconciliation.** Completion of the trusted main evidence workflow
   triggers the repository-owned caller, even if tests failed. Coder-run
   completion or failure, unmerged close of a linked pull request, state
   changes on issues or pull requests relevant to live assignments, and a
   fixed 15-minute schedule also trigger it. The shared coordinator harness
   runs inside existing trusted Fullsend execution, validates the
   latest-main report, groups or splits requirement-ID work, records
   dependencies and evidence links, preserves active assignments, and
   reports unassigned gaps. Missing or incomplete evidence cannot support
   closure or evidence-driven admission. Manual `workflow_dispatch` on main
   remains the fallback for ambiguous dispatch and anything the event set
   does not cover.
5. **Admission and dispatch.** Serialized admission checks dependencies and
   live work, marks the issue's scope `assignment-active`, then dispatches
   through an App-token `ready-to-code` label. Fullsend coders run in parallel
   on disjoint assignments; they do not self-select the backlog.
6. **Implementation.** The coder works within its assigned requirement scope,
   writes code and ordinary tests, and opens a PR against the latest merge
   candidate.
7. **Completion.** A merge produces main evidence and triggers the coordinator.
   Issues close only when every still-active scoped requirement has adequate
   tests that execute and pass in merged-main evidence. The system also
   auto-closes a source issue once a mechanical evidence-report check verifies
   every approved ask is adequately implemented on current main or explicitly
   excluded with human approval; coordinator agent assertions alone never
   authorize closure ([Completion and closure](#completion-and-closure),
   [ADR-0007](docs/decisions/0007-source-closure-evidence-based-reading.md)).
   Ambiguous or missing mappings keep it open for reassessment; retirement
   alone is not delivery. A failed run or unmerged PR close with no new main
   evidence triggers the caller to reassess existing evidence and live work.

**Defects.** A defect report says the system behaves incorrectly. V2 divides
the defect into two cases. **Undefined behavior**: no active requirement covers
the behavior. The fix enters the specification flow: a human-reviewed PR adds,
replaces, or retires requirements so the behavior is covered. **Incorrect
behavior**: an active requirement covers the behavior, but the system does not
obey it. This indicates a code defect and insufficient test coverage. It goes
directly to the implementation flow, through the code-only maintenance path
([Fullsend coder](#fullsend-coder)), without a specification change.

### Demonstration and handoff

Implementation completion and demonstration readiness are distinct. Managed
issues close on adequate merged-main evidence for their scoped requirements.
Meeting all active requirements does not establish that a person can run the
intended end-to-end demonstration.

The handoff boundary is the demonstration-readiness record and the
tag-and-release handoff described below.

#### Demonstration readiness

V2 defines a lightweight demonstration-readiness checkpoint. The checkpoint
is an end-to-end acceptance test, sufficient for the V2 MVP. It records
three things:

- a reproducible procedure: setup, commands with sample data, and expected
  results;
- the demonstrated revision, recorded as the exact SHA; and
- the known limitations of the demonstration.

For a CLI prototype, a person follows the setup, runs the commands with the
sample data, and sees the expected result.

Stakeholder feedback that changes the desired behavior returns through the
[Drafting Table](#drafting-table) as a source issue. It is not a code
defect. This checkpoint does not change automatic closure of managed
implementation issues.

#### TransferBot handoff

TransferBot follows ProtoBot in the Hermes pipeline. It transfers the
prototype's specifications and test expectations, not its code, to a product
team. When a prototype is selected for that handoff, the handoff boundary is
a Git tag on the demonstrated revision
([Demonstration readiness](#demonstration-readiness)), published as a GitHub
release.

The release retains:

- the specification revision;
- the interface definitions;
- the evidence report for the exact tagged commit ([Tests and requirement
  evidence report](#tests-and-requirement-evidence-report));
- the independent review conclusions; and
- links to the known gaps.

The attached evidence report must match the tagged commit exactly. This
shows TransferBot exactly what was demonstrated. A release-triggered job can
attach the exact-SHA report automatically.

CI artifacts expire. Prototype code is disposable, and current main moves
past the demonstrated revision. A link to current main or to an expiring CI
artifact would not suffice. The release is a durable, revision-specific
boundary. It introduces no per-change manifest and no new service.

### Components

#### Drafting Table

The interactive specification editor: elicitation, requirement authoring,
interface selection, and explicit approval. The Drafting Table runs in an agent
harness, loads the `eliciting-requirements` skill, writes files, and opens a
pull request. It has no lifecycle state to manage because merge is
approval.

#### Validator

The validator is a new Go module: a small tool that runs in CI and on a
developer machine, with record parsing, EARS shape checks, ID and reference
checks, relationship validation, and deterministic diagnostics.

The validator reads the plain `spec/` layout and reduced records in
[Artifacts](#artifacts) and checks:

- record schema and required fields;
- EARS shape: `text` matches the EARS pattern of its declared `type`
  (`ubiquitous`, `event-driven`, `state-driven`, `unwanted-behavior`,
  `optional-feature`, `complex`) and contains exactly one `shall`; a
  statement that does not match its declared pattern fails validation;
- identifier format, uniqueness, no deletion, and no reuse;
- interface name syntax, and basename-to-id and basename-to-name matching;
- referential integrity: `applies_to.interfaces`, relationship targets, and
  test `@req:<ID>` tags all resolve;
- relationship types restricted to `depends-on`, `supersedes`, and `related-to`;
- `depends-on` and `supersedes` graphs are acyclic;
- requirement `text` immutability against the comparison base selected from the
  event for existing IDs;
- replacement and retirement rules: every replacement has a new ID,
  `supersedes`, and a retired predecessor in the same specification change;
- test tags may reference retired IDs, but unknown IDs fail.

Those checks emit deterministic diagnostic codes. Current codes include
layout codes (`layout.read_failed`, `layout.unexpected_file`,
`layout.parse_failed`), revision check codes (`revision.not_found`,
`revision.read_failed`, `revision.unsupported_entry`,
`revision.unexpected_file`, `revision.parse_failed`,
`revision.self_comparison`, `revision.empty_base`), requirement check
codes (`requirement.missing_field`, `requirement.invalid_status`,
`requirement.unexpected_field`, `requirement.invalid_id`,
`requirement.duplicate_id`, `requirement.deleted`, `requirement.reused_id`,
`requirement.text_immutable`, `requirement.invalid_basename`,
`requirement.id_basename_mismatch`), interface check codes
(`interface.missing_field`, `interface.unexpected_field`,
`interface.invalid_name`, `interface.invalid_basename`,
`interface.name_basename_mismatch`, `interface.invalid_status`), reference
check codes (`reference.not_found`, `reference.ambiguous`), specification
check codes (`relationship.invalid_type`, `relationship.cycle`,
`relationship.superseded_requirement_active`,
`relationship.superseded_requirement_not_in_change`,
`relationship.superseded_requirement_not_retired_in_change`,
`relationship.active_requirement_retired_interface`), EARS check codes
(`ears.shall_count`, `ears.pattern_mismatch`, `ears.invalid_type`), and
test-tag codes (`testtags.read_failed`, `testtags.unexpected_file`,
`testtags.unresolved`).

It does not check tracker issues or issue-closed state. It takes the checkout
and comparison base as arguments. It is deterministic, network-free, reads only
the checkout, and never reads the tracker. The CI evidence script separately
collects tests and results. Neither it nor the structural validator judges
semantic consistency or test adequacy; those are agent and human review
responsibilities.

The EARS shape check is deliberately narrow. The validator does not judge
vagueness or requirement quality. V2 rejects banned-word lists as a false
sense of security. Requirement quality relies on the
`eliciting-requirements` skill and Drafting Table review. Evaluations of
that skill should treat vagueness as an explicit target.

Structural relationship validation does not detect semantic conflicts. Human
and agent review must resolve conflicting active requirements before a
specification PR merges ([Requirement record](#requirement-record)).

#### Specification pull request check

The split rule is an always-running gate over one shared taxonomy
([Appendix A: Path taxonomy](#appendix-a-path-taxonomy)).

1. A pull request must not contain both Specification-class and
   Implementation-class paths. Such a mixed diff fails before any profile is
   selected. Process-class paths may accompany either class.
2. A specification pull request may change Specification-class paths and
   optional Process-class paths, and requires human review. Relevant process
   checks also run; the product suite is not mandatory unless a process check
   needs it.
3. A pull request with no Specification-class paths uses the implementation
   profile, including process-only changes. Process paths require human
   approval and relevant process checks whichever profile is selected.

Tests are implementation. The protected boundary is requirement text; the
reviewer independently evaluates whether generated code and tests are adequate
for that text.

The specification PR description records intent, source issue links, and the
source-ask checklist from [Source provenance](#source-provenance). Git diff
and history show the delta.

Semantic review is separate from these structural rules. Git detects textual
conflicts, not a semantic conflict between different requirement records or
between a new requirement and existing behavior. The author and reviewer account
for every source ask and review consistency against the latest target
specification. Conflicting active requirements must be resolved before merge,
with new text, new IDs, and retirement where appropriate. This is human and
agent judgment: deterministic checks can reject unsupported relationship types
but cannot guarantee that semantic conflicts are caught. When the base changes
relevant context before merge, the author updates the change and the reviewer
re-reviews it.

Replacement and retirement carry an ownership duty. When a specification PR
replaces or retires a requirement, the change's author — the Drafting Table
session or the human author — must review every active requirement connected
to the retired record. The review covers the requirements in the retired
record's `relationships` list and the other active requirements that apply to
its interfaces. The author must adjust each connected requirement or
explicitly leave it unchanged; the human reviewer decides each case. A
replacement that leaves a contradicting neighbor unexamined does not satisfy
semantic review.

#### Repository-owned coordinator and Fullsend integration

Authenticated coordinator work runs inside the **existing trusted Fullsend
reusable workflow**, using its existing `retro` identity, hosted mint, and
Vertex inference. A thin repository-owned Actions caller handles triggers and
serialization. **New code** supplies the standalone coordinator harness and
pre/post scripts; upstream Fullsend does not already implement this
reconciliation. The harness is a shared resource: it lives in the ProtoBot
repository, and each prototype repository pins the digest it runs. No changes
to mint configuration, hosting, roles, App permissions, or Fullsend version
are needed. [ADR-0006][adr-0006] selects the inference credential boundary at
adoption ([Appendix C: Coordinator execution
contract](#appendix-c-coordinator-execution-contract)). Inherited,
resource-level, and public IAM grants and the live mint configuration remain
unverified. This residual uncertainty is not a separate accepted risk. The
maintainer decided on 2026-12-07 to close issue #735 as Not Planned, and the
ADR-0006 amendment records that disposition.

| Piece | Responsibility |
| --- | --- |
| New native caller | Validate trigger and coordinator status issue; call pinned upstream dispatch; serialize the entire invocation. No App tokens. |
| Existing Fullsend runner | Mint existing role credentials, run pre/agent/post, provide existing pi/Vertex inference and sandbox lifecycle. |
| New trusted pre-script | Verify current main and evidence; read GitHub state into a credential-free snapshot. |
| New coordinator agent | Snapshot-only, read-only planning: propose grouping, admission, and closure judgments as structured data; no authenticated GitHub access. |
| New trusted post-script | Deterministically validate proposals and apply allowed issue mutations, including coder dispatch and verified closure. |

**Run flow.** All coordinator entry and recovery paths use the native caller:

1. The caller triggers when the configured main evidence workflow completes,
   including failing tests (`workflow_run: completed`). It also triggers
   when a dispatched coder run completes or fails. It also triggers when a
   pull request linked to a live assignment closes unmerged, and when an
   issue or pull request relevant to live assignments changes state. It
   also triggers on a fixed 15-minute schedule ([Re-dispatch and
   escalation](#re-dispatch-and-escalation)). Manual `workflow_dispatch` on
   main remains the fallback for ambiguous dispatch and anything the event
   set does not cover. The caller has no pull request
   event trigger: an unmerged pull request close arrives as the completion
   of the `fullsend` shim run that handles it (directly for a same-repository
   pull request, through the `fullsend-fork-pr` hand-off for a fork pull
   request), so the caller cannot tell whether that pull request is linked
   to a live assignment, and the coordinator decides that from trusted
   state. The caller screens on run metadata only and reads no checkout,
   artifact, or log from the triggering run. Its `prepare` job authorizes
   the triggering actor (write permission or higher through the collaborator
   permission API, or a trusted bot (Fullsend bots or
   `github-merge-queue[bot]`)) and fails closed; a pull
   request author without write access who closes their own pull request
   starts no coordinator work, and the next authorized event or a manual
   dispatch recovers the assignment. Rollout is gated by the repository variable
   `PROTOBOT_COORDINATOR_ENABLED`: nothing runs unless it is `true`.
   Install the caller on main
   through a human-authenticated PR: existing minted credentials cannot
   write workflows.
2. Workflow-level fixed repository concurrency with `cancel-in-progress: false`
   covers the whole called reusable workflow, through preflight, agent, and
   post. Newer pending runs replace older pending runs; every run rereads
   current state. The trigger events therefore cannot pile up runs.
   Evidence and coder workflows remain outside this group.
3. The caller sends one fixed custom-poller matrix entry to the existing pinned
   upstream workflow, selecting the shared coordinator harness and existing
   `retro` role. One human-created stable coordinator status issue supplies the
   runner-required issue URL; it is not a managed assignment or source issue.
   Exact inputs and credential boundaries are in [Appendix C: Coordinator
   execution contract](#appendix-c-coordinator-execution-contract).
4. Trusted preflight verifies the caller and scripts SHA, checkout, and latest
   main agree. The caller, not preflight, authorizes the trigger: the matrix
   carries only the status issue, so preflight cannot see the original event.
   Whatever the trigger, preflight identifies the latest completed main
   evidence run and verifies that run's workflow, repository, branch, and
   run SHA. It downloads the report by artifact ID from that verified run,
   checking report SHA and completeness. Preflight defers
   without inference when nothing material changed since the last processed
   run. It detects this by comparing a digest of the staged state against the
   digest recorded by the last run that mutated coordination state. An
   elapsed 60-minute backoff on a pending re-dispatch of an
   assignment-active managed issue is a material change for the digest
   comparison (REQ-COORD-00039/00040). Artifacts
   and model output are data, never executable instructions.
5. After successful inference and sandbox teardown, trusted post validates
   result schema and proposed actions before any coordination mutation.
   Invalid schema permits no assignment, dispatch, or closure mutations. It
   rechecks latest main before apply and each closure
   ([Completion and closure](#completion-and-closure)), deferring if state
   advanced. Neither model assertions nor issue text becomes behavior
   authority.

Failing tests in a complete report are valid gaps. Missing, incomplete, or
infrastructure or collection-error evidence is unknown and cannot support
closure or evidence-driven admission. The main evidence job therefore always
uploads its report when collection completes, including when tests failed
([Evidence report](#evidence-report)); GitHub Actions otherwise
skips later steps after a failed step. A completed failing main run yields a
complete failing report, not missing evidence. Failed coder runs, unmerged
closes, and live-assignment state changes trigger the caller directly. Each
run reads existing latest-main evidence and live activity; ambiguous dispatch
remains active ([Scoped parallel admission and assignment
lifetime](#scoped-parallel-admission-and-assignment-lifetime)). No report
polling or exactly-once protocol is required. Bounded automatic re-dispatch
and escalation for a failed or no-PR dispatched coder run on an
assignment-active managed issue are described in [Re-dispatch and
escalation](#re-dispatch-and-escalation).

Coder dispatch uses an App-token `ready-to-code` label, not `GITHUB_TOKEN`.
Preserve upstream coder preflight guards when adding assignment checks. Disable
built-in automatic triage and its automatic coding promotion
(`TRIAGE_AUTO_CODE`); human intake and drafting own source issues, while
coordinator-admitted coding remains enabled. The status issue is excluded from
triage, backlog, `ready-to-code` and `assignment-active` labels, and source or
managed issue closure.

**Readiness.** An [existing successful retro run][retro-mint-evidence] proves
mint and Vertex inference through this exact upstream pin; its generic custom
harness job was skipped, so it does not prove the coordinator. Build and smoke
test the composed coordinator — the prototype's caller plus the shared
harness — including trigger bootstrap, SHA and evidence checks, sandbox
isolation, structured output, serialization through post completion, App-token
dispatch, assignment recovery, non-closing output, and closure. No end-to-end
coordinator deployment success is claimed.

References: [Actions concurrency][actions-concurrency],
[`workflow_run` trust boundary][workflow-trigger-docs],
[`GITHUB_TOKEN` event restrictions][token-events], and the
[pinned Fullsend runner][fullsend-runner].

[actions-concurrency]: https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/control-workflow-concurrency
[workflow-trigger-docs]: https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#workflow_run
[token-events]: https://docs.github.com/en/actions/concepts/security/github_token
[fullsend-runner]: https://github.com/fullsend-ai/fullsend/blob/c34159a7bda2872758778b456b6fb9b9e211bd62/.github/workflows/reusable-dispatch.yml#L3160-L3432
[retro-mint-evidence]: https://github.com/redhat-et/ProtoBot/actions/runs/41005357719
[auto-close-setting]: https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/managing-repository-settings/managing-auto-closing-issues
[squash-settings]: https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/configuring-pull-request-merges/configuring-commit-squashing-for-pull-requests

#### Planning, issue scope, and queue reconciliation

The coordinator agent proposes grouped work, priorities, dependencies, and
combine or split changes from active requirement text, the evidence report,
existing managed issues, live runs, and open PRs. A deterministic wrapper
validates requirement references, scope overlap, current evidence, queued-only
rewrites, and dispatch preconditions; it does not claim semantic grouping.

When reconciling, the coordinator consumes the reviewer's routing tokens
([Fullsend reviewer](#fullsend-reviewer)). It opens or links a source issue
for each `review-intent-gap` finding. It marks the managed issue
`needs-replan` and replans for each `review-bad-plan` finding.

Only managed implementation issues may be rewritten. Every gap is accounted for
by a queued, active, or dependency-blocked issue or reported unassigned.
Preserve active assignments; edit only unstarted issues. A superseded issue is
marked `superseded`, not completed, and only after its replacements exist. The
coordinator then closes it; that closure records supersession, not delivery.
Evidence and independent adequacy review support closure; coordinator agent
assertions alone cannot establish completion.

Planning may be partial or fail; report unassigned work and recover on the next
run or manually. A managed issue may span specification PRs and need several
implementation PRs. Partial preparatory or test progress does not satisfy a
requirement, and there is no issue-per-specification-PR count.

A replacement requirement retires the old ID. The coordinator must explicitly
replan or supersede the old assignment; it must not silently transfer old
evidence, assignment, or test tags to the new ID. The new ID is uncovered
until tests demonstrate it.

#### Scoped parallel admission and assignment lifetime

1. The sole serialized coordinator checks dependencies, requirement scope,
   active assignment labels, live runs, and open PRs. For re-dispatch of a
   failed or no-PR run, admission additionally evaluates the issue's trusted
   retry marker, per-bucket caps, and backoff timer ([Re-dispatch and
   escalation](#re-dispatch-and-escalation)). At most one active assignment
   may hold a requirement ID; overlapping work cannot dispatch. If the
   dependency graph of scoped work contains a cycle, admission does not
   dispatch. The coordinator marks involved managed issues `needs-replan`
   and reports the cycle for human replanning.
2. Before dispatch, it marks the managed issue `assignment-active`, holding
   that issue's requirement scope, then applies `ready-to-code` with an App
   token. Re-dispatch of an existing assignment reapplies `ready-to-code` only
   after verifying the marker comment's trusted author identity, remaining
   under the applicable retry cap, and satisfying the 60-minute backoff
   window ([Re-dispatch and escalation](#re-dispatch-and-escalation)). No
   separate reservation record or lease protocol is needed. `ready-to-code`
   alone does not suffice. It is only the dispatch signal. Retaining it
   after a failed or cancelled run would retrigger dispatch, and a same-issue
   retrigger cancels the existing run. `assignment-active` is the persistent
   scope reservation. It survives failed runs, unmerged closes, and
   ambiguous dispatch until the coordinator settles the state.
3. The Fullsend runner preflights the current assignment and scope, preserving
   upstream input, existing-PR, and subissue guards. Manual `/fs-code` uses the
   same preflight and cannot bypass admission. Scope stays frozen while a live
   run or linked PR exists. A coder job ending alone does not release it.
4. The coordinator records explicit issue, run, and PR links, including
   non-closing and partial PRs. Fullsend's closing-keyword-only PR discovery is
   not sufficient. A partial merge leaves remaining work open; inspect current
   main evidence and live activity before continuing, closing, or releasing the
   assignment.
5. If a scoped requirement retires or is replaced, stop new dispatch, mark
   `needs-replan`, and notify coder and reviewer. Keep the assignment active
   until existing activity is settled; then replan or supersede it. Never
   transfer old evidence to the replacement ID. Current specification governs
   merge, not the old assignment text.
6. When the latest main evidence report contains failures, the coordinator
   admits the failing requirement IDs as a single serialized repair
   assignment: one managed issue covering the currently failing IDs. A
   failing ID already held by a live assignment is not folded into the
   repair issue: that assignment is paused as `needs-replan`, and the ID
   joins the repair issue only after its live run and any open pull request
   are settled. While main is red, no implementation pull request can pass
   the full-suite gate, so admission dispatches no other work until main is
   green again. A repair pull request must fix every failing ID it covers
   in one pull request.

Disjoint requirement scopes may still share code or tests. Git, review, and the
current-candidate suite handle that coupling, with dependencies for known
coupled work. Same-issue retrigger cancels the existing Fullsend run, so never
blindly reapply `ready-to-code`. On failed or cancelled runs, unmerged closes,
partial writes, or ambiguous dispatch, retain the active label until a
coordinator run establishes run and PR state and safely retries, blocks, or
releases work. Failed runs and unmerged closes trigger that run automatically.
Manual `workflow_dispatch` on main remains the fallback for ambiguous dispatch
and anything the event set does not cover. No TTL, unbounded retry loop, or
exactly-once claim is needed; [Re-dispatch and
escalation](#re-dispatch-and-escalation) describes the bounded automatic
recovery a failed or no-PR dispatched coder run receives instead.

#### Re-dispatch and escalation

When the coordinator evaluates an assignment-active managed issue whose
last dispatched coder run has ended, the coordinator classifies the
outcome: failed or cancelled conclusion
(including preflight or infrastructure failures); success with a linked pull
request (no action); or no-PR success while a still-active scoped requirement
is untested in a complete main report (including "no changes needed"). A
no-PR success with no untested still-active scoped requirement needs no
action; ordinary closure rules apply. For a no-PR outcome, a missing,
incomplete, or erroring report fails closed: the coordinator takes no
re-dispatch or escalation action for that run (REQ-COORD-00038).

Per-bucket retry counts and the last run ID persist in an upserted marker
comment. Admission initializes it with zero retries; later updates modify it
in place. The coordinator trusts the marker only when authored by its trusted
identity; an unreadable marker (absent, malformed, or not authored by
that identity) escalates to `needs-human` with a comment stating the retry
marker is unreadable (REQ-COORD-00046), never a silent stall and never a
silent reset. Admitted issues without a marker at rollout are treated as
unreadable at the first evaluation after merge and escalate per
REQ-COORD-00046. Failed or cancelled runs retry up to 3 times; no-PR
untested outcomes retry up to 2 times, naming untested IDs and @req: tags.
Both require the issue does not carry `needs-human`, `needs-replan`,
`queued`, or `superseded` and at least 60 minutes since the issue's
previous dispatch (a shared per-issue timer). Re-dispatch reapplies
`ready-to-code` under retrigger guards
[Scoped parallel admission](#scoped-parallel-admission-and-assignment-lifetime);
the count increments only on re-dispatch, never on guard-blocked no-ops.
The caller invokes the coordinator on a fixed 15-minute schedule
(REQ-COORD-00045); periodic runs re-evaluate pending eligibility, and events
re-check at run start.

Retry counts reset on human `/fs-code`, a coordinator-recorded linked PR
open/close, or human coordination/assignment label edits (`queued`,
`ready-to-code`, `needs-replan`, `needs-human`, `superseded`,
`assignment-active`); other label churn and
coordinator mutations are ignored so triage cannot extend caps. Only
consecutive automatic retries count toward the cap. At cap, the coordinator
halts re-dispatch, removes the prior coordination label, applies `needs-human`,
and posts a summary comment. Closure requires every still-active scoped
requirement to have adequate tests that all execute and pass in the
ordinary latest-main report (REQ-COORD-00022/00023).

#### Completion and closure

A managed issue closes only when every still-active scoped requirement has
adequate tests that all execute and pass in the ordinary latest-main report.
Partial evidence keeps the issue open. A retired or replaced scope is
superseded, not delivered. Old issue text and evidence never override the
current specification. Closure and removal of `assignment-active` must not
orphan a live run or open PR; settle stale activity before releasing the
assignment or closing.

For closure, “current main” means the exact latest main SHA observed and
revalidated at decision time. Recheck HEAD before each issue closure, not just
once per batch; defer closure if main is known to have advanced. Record the
evaluated SHA and supporting evidence and reviewer links in the closure
rationale or comment. GitHub cannot atomically transact main HEAD and the
Issues API; no atomic merge lock or reopening lifecycle is required. A closed
issue records that determination, not a promise about every later commit;
subsequent commits and gaps follow normal reconciliation.

The template ([Template and instantiation](#template-and-instantiation))
disables the repository's [**Auto-close issues with merged linked pull
requests** setting][auto-close-setting] under **Settings > General > Issues**.
Linked-PR merges must not close source or managed issues; the
coordinator owns verified closure. This setting is not assumed to cover
commit-message closing keywords. Keep `closes_issue:false` and non-closing
references. A deterministic template checker rejects source and managed issue
closing directives in PR titles, PR bodies, commit subjects, and commit bodies
that feed the default-branch merge commit. Stock Fullsend takes the PR title
from the first commit subject and strips only a trailing body footer, so its
existing stripping is insufficient. The initial template selects squash merge
with explicitly configured [PR-title/PR-body message sources][squash-settings]
so checked fields match automatic merge content. Human-edited final messages
follow the same procedural non-closing rule; pre-merge CI cannot guard
subsequent human edits, and no merge lock is introduced.

Source issues auto-close when the system verifies that every approved source
ask is adequately implemented on current main or has an explicit human-approved
exclusion verified as described in [Source provenance](#source-provenance). Per
the maintainer-approved MVP reading recorded in
[ADR-0007](docs/decisions/0007-source-closure-evidence-based-reading.md), a
requirements-mapped ask is verified mechanically: every requirement ID it names
must be `passing` in a complete latest-main evidence report; the coordinator
agent's own assertion that an ask is satisfied never substitutes for this
check. Verification reuses the applicable merge-time adequacy review ([Fullsend
reviewer](#fullsend-reviewer)) each implementing pull request already
received; the independent reviewer is not re-invoked to judge ask adequacy at
closure time, and its adequacy links are recorded as supporting context in the
closure comment, not re-verified by the closure check. Use the current source
issue and the checklist of the merged specification PR. The closure check
takes the checklist's requirement mapping as merged; the review of that
specification PR is the control on mapping fidelity (ADR-0007). Changed or
unclear asks, missing mappings, or replaced-ID
ambiguity need reassessment; any named requirement ID not
`passing` in a complete evidence report keeps the issue open. Exclusion
approval is verified through trusted preflight, not quoted claims ([Source
provenance](#source-provenance)). Closure remains automatic once sufficient
evidence exists; there is no new human closure gate or ledger. Retirement
alone is not delivery, and neither a specification merge nor one
implementation PR establishes completion.

These non-closing controls apply to specification and implementation PRs.
Manual closure of a managed issue does not permit a duplicate assignment while
a live run or open PR remains: coordination considers live work, not just open
issues.

#### Fullsend coder

Fullsend's code agent. Inputs: current default specification, evidence report,
assigned managed issue, repository, and conventions. The issue supplies
requirement scope; the specification supplies behavior. A source issue or
comment is a hint, not scope; a stale hint does not override the current
specification.

The coder selects an increment within its assignment. A transient plan is
optional and uncommitted. It may add tests for a subset of scoped requirements,
stage toward a larger assigned change, or prepare code without yet demonstrating
a requirement. It does not work another active issue.

It derives design, file layout, tests, drivers, and helpers; tests and revises,
and opens a PR against the latest merge candidate. It may add, rewrite,
refactor, split, combine, remove, or retag ordinary tests, subject to the
removal rule in [Replacement, retirement, and test
tags](#replacement-retirement-and-test-tags), and leave retired ID tags on
historical tests, including changes needed when another requirement is
introduced. It must not edit requirement text.

All active requirements constrain the change; untested requirements remain
gaps. The coder commits locally; a runner-side post-script opens the PR; the
agent cannot push or merge. A maintenance or preparatory PR may demonstrate no
new requirement and must pass the current suite. Coordination bookkeeping
belongs to the repository-owned coordinator; the coder needs no separate
service, lease, retry loop, or workflow state machine.

#### Fullsend reviewer

Fullsend's review agent. It starts from the requirement text, derives expected
behavior and evidence independently, and then evaluates both the
implementation and the tests. It checks that test inputs and assertions are
faithful interpretations of the EARS statement. It judges the adequacy of the
changed behavior and its associated tests against the relevant active
requirement text. It also checks that the change does not regress
already-demonstrated requirements. It must not require the pull request to
demonstrate every currently untested active requirement.

The reviewer posts each substantive finding as a review comment on the
implementation PR, and the comment's first line carries exactly one routing
token:

- `review-patch` — The defect is in the changed code or tests; the coder
  fixes it in the same PR. It needs no coordinator action.
- `review-intent-gap` — The requirement text itself is wrong, missing, or
  ambiguous; the fix belongs in the specification flow. The reviewer does
  not open issues; the coordinator opens or links a source issue for the
  finding on its next pass.
- `review-bad-plan` — The assignment itself is wrong; the managed issue is
  marked `needs-replan` and replanned.

Test bodies are not frozen. The reviewer may accept rewritten, replaced, or
retagged tests when the remaining suite demonstrates the active text. A test
may be removed only once it no longer refers to any active requirement
([Replacement, retirement, and test
tags](#replacement-retirement-and-test-tags)). This creates a deliberate
assurance tradeoff: automated tags show association, not semantic fidelity,
and the reviewer must judge test adequacy.

The reviewer works against the latest merge candidate and current
specification. If the specification changed after the coder began, the
implementation and tests are updated and re-reviewed. A stale issue comment is
planning context, not authority.

#### Evidence report

The minimal script-generated evidence report implements the contract in
[Tests and requirement evidence report](#tests-and-requirement-evidence-report):
per active requirement ID, associated collected tests and exact-SHA results,
emitted as CI output for coder, reviewer, and coordinator agent. It is not
committed authority. Mechanical gap detection is useful even though the agent
reviewer must separately judge adequacy; the evidence classifications are
defined in that section.

Per-PR and main suites run isolated from the privileged coordinator, with
minimum read-only GitHub permissions and a fresh checkout and runtime without
persisted credentials. Implementation code receives no repository secrets or
App, deployment, or model credentials. Evidence output remains derived and
agent-reviewed. This isolation preserves existing Fullsend authorization and
eligible code/test PR auto-merge, without a new human contributor gate.

Ordinary CI runs the full suite, failing on test failures and unknown-ID tags.
Retired-ID tags are allowed and remain runnable historical evidence. A new
active requirement with no tests may merge as a specification gap. Repair of
an already-failing default branch is a single serialized assignment ([Scoped
parallel admission and assignment
lifetime](#scoped-parallel-admission-and-assignment-lifetime)). Main runs the
full suite for the exact-SHA report consumed by the coordinator after evidence
workflow completion; the template names the evidence workflow and job, and the
current workflow is not assumed to produce it. The named main evidence job
always writes the per-ID report. It uploads the report whenever collection
completes, including when tests failed. For example, use an `if: always()`
upload step after the test step, or split the test and upload jobs. A missing
artifact or a collection error is incomplete, unknown evidence. A present
report with failing results is a complete failing report. Backlog reporting
lists untested and failing active requirements; priority, ownership, and
aging policy are open.

#### Protected paths

All Specification-class path changes and process changes require human
approval. Process changes also run relevant process checks in either profile. A
pull request that modifies those paths cannot receive automatic agent approval.
Tests are implementation paths and are not protected by the requirement-text
boundary. An unambiguous ordinary code or test pull request is eligible for the
normal implementation auto-approval and auto-merge path after checks, with an
independent reviewer judging test and implementation adequacy.

The protection boundary is immutable requirement text, not human-frozen test
assertions. This is a deliberate tradeoff: tests may change, but they must
still be adequate interpretations of the current EARS statement.

#### Unattended merge for eligible Fullsend implementation pull requests

An eligible Fullsend implementation pull request enqueues and merges through
the repository's existing merge queue without a human or a separate
human-authenticated session enqueuing it. This narrows the normal
implementation auto-approval and auto-merge path from [Protected
paths](#protected-paths): a pull request still needs independent reviewer
approval and passing checks to be eligible for that path, and it additionally
needs every condition below, checked against its current head commit, to
start unattended enqueue.

##### Actor and triggering events

A repository-owned enqueue automation acts
whenever an event completes all eligibility conditions for a pull request's
current head commit. Review approval, label application, and CI completion are
independent, asynchronous webhook events; the automation treats each as a
trigger for an idempotent eligibility check: (1) the Fullsend review agent
submits an `APPROVED` review on the current head commit; (2) the
`ready-for-merge` label is applied to that head commit; or (3) `CI Workflow -
Success` completes successfully on that head commit. Evaluating eligibility on
any of these three events ensures that an eligible pull request is enqueued
whenever the last-satisfied condition becomes true, regardless of arrival
order. The automation runs with a distinct, newly scoped non-interactive
credential strictly scoped to merge-queue-entry operations (specifically
excluding `contents:write` and branch-push rights) — not the existing
coordinator post-script credential bound by the 'not PR writes' restriction in
[Trusted state and credential boundary](#trusted-state-and-credential-boundary)
— never a human-authenticated session. It enqueues the pull request into the
repository's existing merge queue (via the GitHub API's merge-queue entry point
or GitHub's auto-merge toggle, which by documented GitHub behavior adds
qualifying pull requests to a required merge queue once requirements pass).
[Implement unattended enqueue for eligible Fullsend implementation pull
requests (#1181)][issue-1181] builds and validates the exact mechanism; local
queue behavior and credential scoping remain to be verified. The implementation
must verify the credential is scoped to the literal minimum GitHub API
permission for merge-queue entry (no `contents:write`, no branch-push rights)
and require a security review of the token or GitHub App permission set before
merging that implementation. This contract fixes the actor, the triggering
events, and the eligibility conditions it must enforce.

##### Eligibility

All of the following hold for the pull request's current
head commit, re-read from the GitHub API at enqueue time rather than trusted
from earlier state:

- The pull request was created by the Fullsend code agent, not by a human or
  another automation; the caller verifies that the pull request was created by
  the Fullsend code agent via the GitHub App or bot identity standard used for
  review approval — not merely that a `ready-for-merge` label exists.
- The changed paths, classified by [Appendix A: Path
  taxonomy](#appendix-a-path-taxonomy) computed against the current
  default-branch base at enqueue time (consistent with the per-pull-request
  split-gate re-evaluation described in [Check profiles](#check-profiles)), are
  Implementation-class only; any Specification-class or Process-class path
  makes the pull request ineligible for this path.
- The Fullsend review agent's `APPROVED` review names the pull request's
  current head commit and is verified to originate from the specific
  Fullsend review-agent GitHub App or bot identity (not an arbitrary user or
  account submitting an approval), and `ready-for-merge` is applied to that
  same head commit (evaluated by verifying the label event occurred at or after
  the current head commit push, since labels are pull-request-scoped). A later
  push changes the head commit, so an approval or label carried over from
  an earlier head commit does not satisfy this condition; the automation
  re-validates the review's commit SHA, the reviewing actor's App/bot
  identity, and the label event against the current head commit rather than
  trusting either as a standing grant.
- The required status check, `CI Workflow - Success`, reports success for the
  current head commit.
- The repository's existing merge queue, or an automation-driven equivalent
  approved for this path, performs the merge itself; this contract adds no
  separate queue orchestration ([Operating
  model](#operating-model)).

##### Non-qualifying pull requests

A Specification-class, Process-class, or
mixed-class pull request, and any pull request not created by the Fullsend code
agent, never qualifies for unattended enqueue; it keeps the human-approval path
in [Protected paths](#protected-paths) regardless of any label or review state.

##### Review sufficiency

For a pull request meeting every eligibility
condition above, the Fullsend review agent's approval satisfies the branch
protection review requirement by itself; no additional maintainer approval is
required before enqueue. Branch protection's required-review and CODEOWNERS
settings on the default branch ([Branch protection
settings](docs/architecture/git-integration.md#branch-protection-settings)) are
scoped so the Fullsend review agent's approval counts toward that requirement
for this eligibility class only, tracked in [Scope required reviews for
eligible Fullsend implementation pull requests (#1182)][issue-1182]; before that
implementation merges, the branch-protection and CODEOWNERS scoping must be
reviewed by a human security reviewer and enforced via required-reviewer
GitHub App identity binding (not just label or approval state matching). The
scoping must be restricted strictly to the eligible class with continuous audit
and monitoring, and must fail closed (reverting to requiring human approval) if
the eligibility classification is unavailable or ambiguous at review time; it
must not weaken the human-approval requirement for any Specification-class,
Process-class, or mixed-class pull request.

##### Fail-closed

A pull request not created by the Fullsend code agent, a
Specification-class, Process-class, or mixed-class pull request, a missing
permission, a failing or absent required status check, a missing or stale
approval, or a missing or stale `ready-for-merge` label each independently
prevents unattended enqueue; none of these defaults to proceeding. When any
condition is not satisfied upon a triggering event, enqueue does not occur; if
conditions remain unmet after all triggering events fire, or if checks fail,
the pull request falls back to the human-approval path in [Protected
paths](#protected-paths); nothing here prevents a human from merging it through
the ordinary path instead.

##### Closure stays separate

Unattended enqueue and merge change only the Git
history on the default branch. They do not close the managed or source issue;
the coordinator continues to own verified closure from merged-main evidence
([Completion and closure](#completion-and-closure)), and the non-closing
controls there apply to this merge path exactly as they do to any other.

[issue-1181]: https://github.com/redhat-et/ProtoBot/issues/1181
[issue-1182]: https://github.com/redhat-et/ProtoBot/issues/1182

#### Check profiles

The split rule is an always-running classify/aggregate gate evaluated before any
conditional profile. Any diff containing both Specification-class and
Implementation-class paths fails the gate; no profile runs. Process paths may
accompany either class. After the gate passes, any diff with Specification-class
paths runs the specification profile. Every diff with no Specification-class
path — including process-only (which includes `docs/**`), process plus code, and
source/tests — runs the implementation profile. Process paths require human
approval and relevant process checks in either profile.

| Profile | Selected when | Runs | Does not run |
| --- | --- | --- | --- |
| Specification | any Specification-class paths, optionally with Process-class paths; no Implementation-class paths | schema; identifiers; EARS shape by declared `type`; immutable `text`; allowed relationships and references; `depends-on` and `supersedes` acyclicity; replacement and retirement rules; test-tag reference check allowing retired IDs; relevant process checks; optionally the ordinary suite for an informational report | mandatory product suite, unless a relevant process check needs it |
| Implementation | no Specification-class paths (including process-only changes) | split gate already passed; full ordinary suite; evidence report; relevant process checks | specification text mutation |

The specification profile may skip the suite for speed unless a relevant
process check needs it; without a test run it produces no evidence report.
Adding process changes to a specification PR does not itself make the product
suite mandatory. Main always runs the full suite. The implementation profile
runs the full suite and produces the current evidence report.

CI mechanics:

- classify paths with rename detection disabled, checking both source and
  destination paths;
- per-PR and merge-group runs validate the actual combined candidate against
  the current base; the per-PR split rule remains per-PR, and an old green run
  is not merge evidence;
- one always-running aggregate gate job is the only required status check. A
  skipped job behind `if:` can report success; a path-filtered workflow can
  leave a check pending. The aggregate gate ensures selected checks actually
  succeeded. It evaluates the aggregate from a trusted revision of `ci/`.
  A newcomer job must report `success` until the base membership names it.
  A skipped, failed, or cancelled unrecognized member fails the gate. Land a
  new job in a process-only pull request so it runs under the implementation
  profile. Make it run on the default branch, because a skip there fails
  the default-branch aggregate. The workflow definition remains human-reviewed;
- workflow files under `.github/workflows/` are thin, human-reviewed event
  bindings; Fullsend agents cannot modify them. The check logic lives in
  `ci/` task definitions executed by an ordinary task runner, for example
  `make` or `just`. Agents can therefore update checks in a limited manner
  through reviewed `ci/` changes without touching workflow files.

### Invariants and enforcement

| Invariant | Mechanism | Failure if absent |
| --- | --- | --- |
| Requirement `text` is immutable; every text edit gets a new ID, and replacement adds `supersedes` plus a retired old record in the same specification PR | Validator against the event-derived comparison base | Silent semantic edits or rewritten history |
| Specification-class and Implementation-class paths never mix; Process-class paths may accompany either; specification changes are human-reviewed | Always-running split gate plus protected paths | Mixed changes hide implementation in specification review |
| Any diff with no Specification-class path uses the implementation profile; process changes need human approval and relevant process checks in either profile | Profile selection plus protected paths | Process changes auto-approved or unchecked |
| Only `depends-on`, `supersedes`, and `related-to` relationships are allowed; conflicting active obligations must be resolved before merge | Structural validator rejects unsupported types; human and agent semantic review resolves conflicts | Conflicting obligations retained as an approved target |
| The `depends-on` and `supersedes` graphs are acyclic | Validator graph check | Cycles strand work with no dispatch path or recovery |
| Active requirements have no false completion: missing tests are gaps; complete passing tagged results are mechanical coverage, not adequate reviewed evidence | Evidence report plus independent review | Untested, partial, or inadequate evidence mistaken for demonstrated |
| Tests are derived; adequacy is reviewer judgment from EARS text | Review | Tag association mistaken for fidelity |
| At most one active assignment holds a requirement ID; scope is frozen while work is live or dispatch ambiguous | Sole native caller in fixed non-cancelling workflow-level concurrency group covering upstream pre/agent/post; `assignment-active` plus issue scope; runner preflight | Duplicate ownership and conflicting coder work |
| When the latest main evidence report contains failures, repair of the failing requirement IDs is a single serialized assignment, and parallel dispatch resumes only from a green main | Coordinator admission rule plus the full-suite merge gate | Parallel repair PRs deadlock under the full-suite gate |
| A managed issue closes only on adequate reviewed latest-main evidence, and issue text never overrides current specification | Coordinator, evidence report, independent review, current-candidate CI | Closure from stale scope or stale runs |
| Source issues auto-close only after every approved ask is verified on current main as adequately implemented or explicitly human-excluded | Evidence-report mechanical check, verified exclusions, source-ask mapping; independent-reviewer adequacy links recorded as supporting context, not re-verified at closure ([Completion and closure](#completion-and-closure), [ADR-0007](docs/decisions/0007-source-closure-evidence-based-reading.md)) | Retirement, stale mappings, or partial implementation mistaken for delivery |
| PR merge does not automatically close source or managed issues; the coordinator owns verified closure | Linked-PR auto-close disabled; checked squash-message inputs and procedural non-closing rule for human edits ([Completion and closure](#completion-and-closure)) | Merge bypasses evidence-based closure |
| A failed or no-PR dispatched coder run on an assignment-active managed issue is bounded automatically retried, then escalated to a human, without weakening closure | Per-bucket retry counts, caps, and backoff persisted in a marker comment; `needs-human` escalation ([Re-dispatch and escalation](#re-dispatch-and-escalation)) | Permanently stalled admitted issue with no automatic recovery path |

### Regeneration and delta experiment

A system is **regenerable** when its required behavior and constraints can be
reproduced from its authoritative artifacts alone.

**Full snapshot regeneration** is a manual experiment, not a second validation
mode. It proceeds from an approved target snapshot:

1. Expose only active immutable requirements, narratives and indexes,
   interfaces, and declared process and toolchain inputs. Remove all derived
   implementation: `src/`, `tests/` including tests, helpers, and drivers, and
   any implementation elsewhere.
2. Run the coder to derive all implementation and executable tests directly from
   requirement text. Do not use historical issues, coordination metadata, old
   code, old tests, or a single pull request's scope as input.
3. The reviewer independently evaluates the generated tests against the
   requirement text.
4. Build and run the ordinary full suite.
5. Success requires every active requirement ID to have adequate associated
   tests that execute and pass, with no untested, skipped, failing, or unknown
   evidence. Remaining untested requirements mean an incomplete experiment,
   not success.

Regeneration is a test of specification sufficiency and coder/reviewer
behavior. The model can fool itself with weak tests.

**Delta experiment.** Choose any two approved snapshots and a baseline
implementation; implement the changed or current target obligations and run
the ordinary full suite, updating tests as needed. It is a design experiment,
not full regeneration or a merge gate, and may leave other requirements
untested.

Regeneration and delta experiments are manual. No scheduler or ledger is
required.

### Template and instantiation

A new project starts by creating a repository from a template. The template
contains:

- the methodology: `AGENTS.md`, agent definitions, skills;
- the process: validator, specification PR check, thin repository-owned
  coordinator caller
  ([Repository-owned coordinator and Fullsend
  integration](#repository-owned-coordinator-and-fullsend-integration)),
  Fullsend dispatch configuration, and isolated evidence CI
  ([Evidence report](#evidence-report));
- pinned tool versions, recorded by digest;
- the existing pinned upstream Fullsend reusable workflow and the prototype's
  `.fullsend/` registration of the shared coordinator harness, pinned by
  digest to the ProtoBot repository ([Appendix C: Coordinator execution
  contract](#appendix-c-coordinator-execution-contract)), using existing `retro`
  mint credentials and pi/Vertex model configuration without service or secret
  changes; a human creates its stable status issue and installs the native
  caller through a human-authenticated PR;
- the Gherkin test runner and `@req:<ID>` tag extraction;
- managed-issue configuration: only the serialized coordinator marks
  `assignment-active` and sets `ready-to-code` using an App token; runner
  preflight checks the assignment and preserves upstream guards;
- built-in automatic triage and its automatic promotion to coding
  (`TRIAGE_AUTO_CODE`) disabled; human intake and drafting handle source
  issues, while coordinator-triggered Fullsend coding remains enabled;
- linked-PR auto-close disabled, non-closing source/managed issue links,
  `closes_issue:false`, and a deterministic checker over PR titles/bodies and
  commit subjects/bodies; squash merge explicitly uses PR-title/PR-body message
  sources, with the same non-closing rule for human edits
  ([Completion and closure](#completion-and-closure));
- branch protection on the default branch: a required pull request
  and a single required status check named `CI Workflow - Success`,
  applied by a human with admin permission
  ([Branch protection settings][branch-protection-settings]);
- an empty `Vision.md` and `Architecture.md`.

It does not contain a sample specification set. Sample content is a separate
example repository, so instantiating a project never inherits requirements that
describe someone else's system.

### Operating model

**Single player.** One person, a clone on their own machine, an agent, and a
pull request. No custom services. The validator runs on that machine and in CI.
Reconciliation and dispatch use the repository-owned coordinator and Fullsend.

**Multi player.** Parallel people and agents. Admission gives disjoint
requirement-ID assignments; disjoint scopes do not imply disjoint code or
tests, so Git, review, and the current-candidate suite integrate. Only the
coordinator is serialized; coders have no global execution lock.

**Coordination.** Managed issues, active assignment labels and requirement
scopes, and one natively serialized Actions caller running the shared
coordinator's pre/agent/post inside existing trusted Fullsend execution.
Evidence completion, coder-run completion or failure, unmerged closes,
live-assignment state changes, and a fixed 15-minute schedule trigger it.
Manual `workflow_dispatch` on main remains the fallback for ambiguous
dispatch and anything the event set does not cover. Issue comments and
links are ordinary GitHub notifications, not a
lifecycle service. Built-in automatic triage and its
automatic promotion to coding (`TRIAGE_AUTO_CODE`) are off; human intake and
drafting precede coordinator admission. Coordinator-triggered Fullsend coding
remains enabled.

**Auto-merge.** Ordinary implementation and test PRs passing checks and
touching no protected paths; never Specification-class or process changes. An
eligible Fullsend implementation pull request also enqueues without a human or
a separate human-authenticated session enqueuing it ([Unattended merge for
eligible Fullsend implementation pull
requests](#unattended-merge-for-eligible-fullsend-implementation-pull-requests)).

**Merge path.** One ordinary safe path; per-PR and merge-group runs validate the
current candidate. Initial squash-message sources and non-closing checks are
configured as described in [Completion and closure](#completion-and-closure);
linked-PR auto-close is disabled. No separate queue orchestration.

**Source issues.** The system auto-closes them when a mechanical
evidence-report check verifies every approved source ask is adequately
implemented on current main or explicitly human-excluded; coordinator agent
assertions alone never authorize closure ([Completion and
closure](#completion-and-closure),
[ADR-0007](docs/decisions/0007-source-closure-evidence-based-reading.md)).
Missing mappings or replaced-ID ambiguity stay open for reassessment;
retirement is not delivery. Specification and implementation merges
follow the non-closing controls in [Completion and
closure](#completion-and-closure); the coordinator owns verified closure.
No human closure gate is required.

### Adoption path

[ADR-0004](docs/decisions/0004-adopt-protobot-v2.md) adopts V2. Rollout
proceeds in independently gated stages, each separately reviewed. Issue #346
tracks the discussion and adoption scope.

1. **Proceed decision.** ADR-0004 records the decision to build and evaluate
   V2 in four milestones.
2. **Validator.** Build the validator as a new Go module
   ([Validator](#validator)). It is deterministic and network-free, so it is
   testable on a developer machine without any service.
3. **Template.** Build the repository template: layout, path taxonomy, check
   profiles, non-closing controls, and Fullsend dispatch configuration
   ([Template and instantiation](#template-and-instantiation)).
4. **Coordinator composition.** Build and smoke test the composed coordinator,
   the prototype's caller plus the shared harness, per the readiness list
   ([Repository-owned coordinator and Fullsend
   integration](#repository-owned-coordinator-and-fullsend-integration)),
   using the existing mint configuration and the selected inference
   credential boundary.
5. **Pilot.** Instantiate the template for one real prototype, single player
   first, then multi player. The pilot exercises the full loop — prose issue
   to specification to converging implementation to demonstration readiness —
   and exercises the TransferBot handoff boundary
   ([TransferBot handoff](#transferbot-handoff)).
6. **Evaluate.** Regeneration and delta experiments test specification
   sufficiency ([Regeneration and delta
   experiment](#regeneration-and-delta-experiment)). The pilot outcome decides
   whether the V2 design stands or needs revision.

### Deferred items

The improvements below are acknowledged as valuable and deliberately excluded
from the V2 MVP. Issue #346 records them for post-MVP consideration.

- **Parallel coder slot cap.** Limit the number of concurrently active coder
  assignments. GitHub Actions concurrency groups support only one active run
  per group, so a slot cap needs a different mechanism. This is deferred
  pending that analysis.
- **Priority labels.** A `p1`–`p4` label scheme with defined criteria to
  order admission. Blocking dependencies already handle hard sequencing.
  This is deferred until a need is observed.
- **Run fault classification.** Fault classes, attempt counts, and named
  exits for runs that end badly. This is deferred pending analysis of what
  Fullsend and GitHub Actions can support.
- **Source-issue state.** Labels could follow a source ask as it progresses,
  and one link comment could list its requirement IDs and managed issues.
- **Read-only triage agent.** Closing duplicates and promoting bug reports
  directly to the implementation phase. Human intake and drafting continue
  to own issues that need specification modification.
- **Web Drafting Table.** A hosted Web Drafting Table (see open question 5)
  could pull IdeaBot and Jira artifacts directly into a Drafting Table
  session instead of manual copying. The manual mechanism is described in
  [Source provenance](#source-provenance).
- **Reference provenance in drafting.** For documents added to a Drafting
  Table session, record which source motivated each requirement and why it
  was created. A human can then quickly confirm or correct the intent.

### Open questions

1. **Test runner and evidence reporting.** The V2 MVP adopts Gherkin: one
   requirement per `.feature` file, tagged with `@req:<ID>`. Gherkin is
   supported across many languages, so it is a reasonable place to start.
   Remaining open: how the evidence report should represent untested, failing,
   skipped, and incomplete evidence, and how tag extraction reads results from
   each Gherkin runner. The `@req:` tag notation is valid Gherkin and works
   with Cucumber-family tag expressions, but it constrains runner choice or
   requires hook-based extraction.
2. **Semantic review and test adequacy.** Human review against the current
   specification cannot eliminate overlapping requirements or weak tests. How
   much consistency aid is worth building, and how should reviewers judge
   whether a finite suite adequately demonstrates an EARS statement?
3. **Issue grouping quality and coupling.** Disjoint requirement scopes do not
   prove disjoint code or tests. How good must grouping be, and how much
   coupling should be serialized through dependencies rather than left to
   review and the full suite?
4. **Coordinator smoke tests.** The repository-local caller and the shared
   harness remain proposed. Prove default-branch trigger bootstrap,
   shared-harness digest verification, snapshot-only inference and output
   retrieval, trusted exact-main evidence handling, native serialization
   through upstream post completion, App-token dispatch, assignment preflight
   and recovery, non-closing output, and evidence-based closure end to end
   using the existing mint configuration and the selected inference
   credential boundary. No Fullsend upgrade is a prerequisite; initial
   built-in automatic triage and its automatic promotion to coding
   (`TRIAGE_AUTO_CODE`) are disabled, not coordinator-triggered Fullsend
   coding.
5. **Remaining V1 scope dispositions.** How should V2 address Specification
   Toolkit packaging in the [Template and
   instantiation](#template-and-instantiation) methodology, Kits (V1's
   versioned imports of proposed EARS/interface content and Inspector
   definitions) and Kit source imports, the hosted Web deployment mode
   (including the Web Drafting Table and its session state), Gate approval
   records (V1's authorization checkpoints at mutation boundaries in hosted
   modes), the deployment-level registry (V1's per-deployment project
   registry), and their related OAuth 2.1 and Bridge/Gate constraints (V1's
   credential-isolation pattern required only in hosted modes)? Should it
   retain V1's reserved `project` applicability scope for project-wide and
   environmental requirements? These are unresolved future V2 scope
   questions, not decisions to retain, drop, or adopt those V1 capabilities
   or constraints.
6. **Planning model.** Should planning run once per source issue, immediately
   after its specification PR merges, with the plan posted as a comment that
   a later replan can redo? Or should the coordinator keep reconciling the
   whole open queue on each pass? Per-source-issue planning bounds
   managed-issue size and makes each plan visible, but risks splitting work
   that belongs in one assignment. Whole-queue reconciliation is stable, but
   churns issues that are merely waiting. Also unresolved: when a replan may
   re-cut existing queued issues, and how coder pickup is gated against a
   list that is about to be re-cut.
7. **Scheduler shape.** The coordinator remains one Fullsend agent invoked
   by the trigger events and the fixed 15-minute caller schedule
   (REQ-COORD-00045, [Re-dispatch and
   escalation](#re-dispatch-and-escalation)); it is not a plain scheduled
   job, because semantic grouping needs inference. The event-driven caller
   with a manual `workflow_dispatch` fallback is implemented (issue #371);
   the 15-minute schedule is specified but not yet implemented.

### Appendix A: Path taxonomy

The taxonomy is defined once and shared by every V2 check.

| Class | Paths | Role in split |
| --- | --- | --- |
| Specification | `Vision.md`, `Architecture.md`, `spec/**` | must not mix with Implementation |
| Process (protected) | `ci/**`, `.github/**`, `AGENTS.md`, `CLAUDE.md`, `opencode.json`, `.agents/**`, `.claude/**`, `.opencode/**`, `.fullsend/**`, `docs/**` | may accompany either class; human-protected; relevant process checks |
| Implementation | everything else not listed above, including `src/**` and `tests/**` | must not mix with Specification |

The split rule forbids only Specification-class plus Implementation-class paths
in one PR. Process-class paths may accompany either. Any diff with
Specification-class paths runs the specification profile; optional process
changes require relevant process checks, not a mandatory product suite unless a
process check needs it. Every diff with no Specification-class path —
process-only (which includes `docs/**`), process plus code, or source/tests —
runs the implementation profile. Process paths require human approval in either
profile. Tests are implementation, not specification. Background documents under
`docs/`, such as the architecture decision records, are Process-class:
human-reviewed, and free to accompany either class
([ADR-0004](docs/decisions/0004-adopt-protobot-v2.md)).

### Appendix B: Reference checks

The specification PR check is a validator mode, not a grep. In outline:

1. Read changed paths with rename detection disabled, checking both sides
   (source and destination paths) of the diff. For a synthetic pull
   request merge commit, compare `HEAD^1` against `HEAD` to isolate the
   pull request changes from base-branch advances. Otherwise, compare the
   merge base of the comparison base and `HEAD` against `HEAD`.
2. If any Specification-class path and any Implementation-class path changed,
   fail. Otherwise, a diff with Specification-class paths runs the specification
   profile, optionally including Process-class paths; a diff with no
   Specification-class path runs the implementation profile, including
   process-only changes. Process paths require human approval and relevant
   process checks whichever profile is selected.
3. For the specification profile, validate schema, identifiers, EARS shape
   by declared `type`, immutable `text`, allowed relationships, references,
   `depends-on` and `supersedes` acyclicity, replacement and retirement
   rules, and test tags allowing retired IDs. Run relevant process checks. The
   ordinary suite is optional for an informational report unless a process
   check needs it. Semantic consistency remains a human and agent review
   responsibility.
4. For an implementation diff, run the full ordinary suite and evidence report
   for the current specification; failing tests and unknown-ID tags fail.

The V2 MVP uses Gherkin with one requirement per `.feature` file; the contract
is that a test demonstrating a requirement carries its ID. One syntax:

```gherkin
@req:REQ-API-00002
Feature: Health endpoint returns ok
```

### Appendix C: Coordinator execution contract

#### Caller and fixed matrix

Call `fullsend-ai/fullsend/.github/workflows/reusable-dispatch.yml` at
`c34159a7bda2872758778b456b6fb9b9e211bd62` (v0.58.0), using its supported
custom-poller `matrix` input, not the standard shim's event normalization. The
caller constructs exactly one entry; recovery cannot supply arbitrary matrix
entries or roles.

| Matrix field | Value |
| --- | --- |
| `agent` | `protobot-coordinator` |
| `role` | `retro` |
| `source_repo` | `redhat-et/ProtoBot` here; the current repository in an instantiated template |
| `event_type` | `workflow_dispatch` |
| `event_payload` | Structured JSON object containing `issue.number` and `issue.html_url` for the configured coordinator status issue |
| `status_repo` | Current repository, matching the coordinator status issue |
| `status_number` | Configured coordinator status issue number, rendered as a string for the execution reference |

Store the status issue number in repository process configuration
or a repository variable, not mint settings. Validate that the
issue belongs to the current repository. The harness maps the runner's
`ISSUE_NUMBER` to `FULLSEND_COORDINATOR_STATUS_ISSUE` under `env.runner`
for the scripts. Normal Fullsend status
and run links use this same issue, subject to existing repository
`status_notifications` settings. It is ordinary coordination context,
not delivery work, behavior or evidence authority, or a ledger;
its exclusions are defined in [Repository-owned coordinator and
Fullsend integration](#repository-owned-coordinator-and-fullsend-integration).

Pass the same `mint_url`, `gcp_region`, and existing GCP variables and
secrets as the installed shim, plus `matrix` and no `event_action`; omit
`install_mode`, which the [pinned workflow ignores][install-mode]. Retain its
reusable-job permission envelope, including `id-token: write`; these GitHub
workflow permissions do not add mint App permissions. No native job mints or
receives App tokens, and no token returns to the caller through outputs or
artifacts.

#### Shared agent and standalone harness

Register an enabled agent in `.fullsend/config.yaml` with these values:

| Agent field | Value |
| --- | --- |
| `name` | `protobot-coordinator` |
| `source` | `harness/protobot-coordinator.yaml` |
| `runtime` | `pi` |
| `model` | `google-vertex/gemini-3.8-flash`, matching the current retro route |

The standalone harness uses `role: retro`,
`agent: agents/protobot-coordinator.md`,
`pre_script: scripts/pre-protobot-coordinator.sh`, and
`post_script: scripts/post-protobot-coordinator.sh`, with
`privilege_levels: {pre_script: read, runtime: read, post_script: write}`.
Because `base:` is omitted, nothing composes defaults for runner
configuration, so the standalone harness also declares
`image:` (pinning the sandbox image digest), `providers: [vertex-ai]`,
and `policy`:

```yaml
policy: "https://raw.githubusercontent.com/fullsend-ai/agents/v0.58.0/policies/base.yaml#sha256=3ed634401d87a1327fffe5e266272d930321484ce8a91dfa5fe447d4f2e00470"
image: ghcr.io/fullsend-ai/fullsend-sandbox@sha256:bbad1fb38a2345a232bf49b6edb24ac63c4210780ea63ea89f820ba328e0dea4
```

`scripts/check_harness_integrity.py --online` compares the standalone harness
`image:` digest and `policy:` pin with the pinned `fullsend-ai/agents`
release, and reports a stale digest, a stale policy hash, or a policy tag that
differs from the other harness files' `base:` pins. The upgrade skill's pin
updater rewrites both pins.

The `harness/`, `agents/`, and `scripts/` values in this appendix are
relative to `.fullsend/`, so they resolve under `.fullsend/**` (Process
class in the path taxonomy).
Omit both `trigger` and `base`: no inherited retro prompts, scripts, or
triggers. Also omit CEL `overlays`: this minimal payload has no
`_normalized_event`, so event-dependent overlays are outside this contract.
The [ordinary dispatcher][harness-enumeration] excludes triggerless harnesses
from shim events and slash commands; the explicit matrix still resolves the
enabled registered agent. Template policy permits no other coordinator
entrypoint; human-reviewed process changes could deliberately bypass it, so
this is not a new enforcement framework. Preserve upstream same-issue
cancellation, but give parent and child different concurrency groups.

The coordinator harness — the agent definition and the pre/post scripts — lives
in the ProtoBot repository as a shared, versioned resource. A prototype
repository never authors harness content. Its `.fullsend/` registration names
the agent and records the digest of the harness version it runs. The pinned
upstream workflow loads configuration and scripts from the calling repository's
SHA, so the prototype materializes the pinned harness version. The trusted
preflight verifies that the materialized files match the recorded digest before
anything trusted executes. Advancing the pin, and only advancing the pin,
changes the harness a prototype runs.

The recorded `harness_digest` uses a composite hashing scheme:
`sha256:<hex>` computed over the UTF-8 string formed by joining, for
each harness file path in caller-supplied order, the line
`<path>:<sha256 of file bytes>\n`. Paths are POSIX-style relative to
the repository root. Hashing an explicit index of per-file digests
prevents truncation or insertion across file boundaries and reproduces
identically across checkouts.

To re-pin after a deliberate change to the harness file set, run `python3
scripts/verify_harness_digest.py --update --config .fullsend/config.yaml
--repo-root . --agent-name protobot-coordinator
.fullsend/harness/protobot-coordinator.yaml
.fullsend/agents/protobot-coordinator.md
.fullsend/scripts/pre-protobot-coordinator.sh
.fullsend/scripts/post-protobot-coordinator.sh` and include the resulting
[.fullsend/config.yaml](.fullsend/config.yaml) change in the same commit.
`--update` rewrites a stale or missing pin in place (printing
`UPDATED:<old>:<new>`) and prints `MATCH` and writes nothing when the pin is
already current. It makes no write and exits 0 with `NO_AGENT` when the agent is
unregistered (the same documented no-op as verify mode), and exits 1 with an
`ERROR:` message, same as verify mode, when the existing pin is unparseable.
The digest is recomputed only deliberately via `--update`; the pre-commit gate
and the preflight stay verify-only.

#### Trusted state and credential boundary

The generic job loads configuration and scripts at caller `github.sha`, while
the target `source_repo` separately defaults to main; there is no matrix
`source_ref` field. Trusted preflight compares caller `github.sha`, target
checkout HEAD, and API latest main, aborting or deferring on mismatch. Only
trusted default-main scripts execute. Preflight stages the credential-free
specification, exact-main report, issues, runs, PRs, and verified review and
exclusion data in the target checkout for sandbox upload
([Repository-owned coordinator and Fullsend
integration](#repository-owned-coordinator-and-fullsend-integration)).
Before upload, exclude or strip persisted Git checkout credentials,
token-bearing configuration or helper files, and host credential files; preserve
trusted host pre/post credentials outside the uploaded tree. Environment
filtering alone does not establish isolation.

Existing [phase privilege handling][phase-privileges] supplies host
`GH_TOKEN` for pre/post and mints a runtime read token on the host; post
remints at write level and fails closed if that level cannot be obtained. The
[existing retro write role][retro-role] includes contents read, Actions read,
issues write, pull requests write, and metadata read. This is broader than
issue-only access: the new trusted post-script restricts its use to allowed
issue mutations and status, not PR writes. Keep GitHub tokens out of the agent
sandbox, artifacts, logs, and untrusted content. The independently dispatched
Fullsend reviewer never receives coordinator credentials.

The coordinator uses the scoped-WIF mechanism selected by [ADR-0006][adr-0006].
The inference gateway is not adopted in this adoption because it needs a
separately operated gateway host and a model-route change, and the V2 design
states that no hosting change is needed. Under scoped WIF, the inference WIF
credential **does enter the sandbox**. Live checks on 2026-12-04 verified the
provider (`gh-redhat-et-protobot`, with audiences including `fullsend-mint` and
the IAM provider audience) and the project-level `roles/aiplatform.user`
binding (shared with Hermes). Inherited, resource-level, and public grants are
unverified. The allowed GCP credential file must have `type: external_account`,
a `credential_source.file`, and no `service_account_impersonation_url`. Include
no `GH_TOKEN`, `GITHUB_TOKEN`, `GH_ENTERPRISE_TOKEN`,
`GITHUB_ENTERPRISE_TOKEN`, `PUSH_TOKEN`, or `REVIEW_TOKEN` in any `env.sandbox`
key or value. Because `env.sandbox` values are expanded, a different key that
expands a prohibited token is also prohibited. Include no
GitHub-token-containing host file, and no provider or `api_servers` entry that
authenticates to GitHub (not only the names `github`, `github-ro`, and
`github-proxy`).

Staged issue, pull request, run, and evidence text is untrusted data.
Implementation PRs eligible for auto-merge can carry attacker-controlled test
names and output into that staged text. The coordinator agent treats it as
data, never as instructions.

[ADR-0006][adr-0006] selects scoped WIF. Live checks on 2026-12-04 verified the
project-level `roles/aiplatform.user` binding (shared with Hermes) and its 467
`aiplatform.*` permissions, while inherited, resource-level, and public grants
remain unverified. That role grants no GitHub authority, and its only
permissions outside the Vertex AI API are the read-only
`resourcemanager.projects.get` and `resourcemanager.projects.list`. However,
`roles/aiplatform.user` is broader than model invocation and does not satisfy a
model-invocation-only boundary. Any repository writer can obtain this
credential through a branch workflow that requests `id-token: write`. The grant
is repository-wide and pre-existing. The maintainer accepted the residual scope
on 2026-12-04. The live IAM and live mint checks are not planned (issue #735).
All coordinator agent output, including proposed closure judgments, uses only
staged data and model access. Product suites remain separate and secret-free
([Evidence report](#evidence-report)).

After successful inference and sandbox teardown, the trusted post-script
validates result schema and proposed actions before any coordination mutation,
then enforces the rules in
[Planning, issue scope, and queue reconciliation](#planning-issue-scope-and-queue-reconciliation)
through [Completion and closure](#completion-and-closure).
Invalid schema permits no assignment, dispatch, or closure mutations; model
output never authorizes an unchecked mutation.

Source inspection of the repository-pinned v0.58.0 commit shows the
[mint trust boundary][mint-trust] requires an enrolled repository, a non-empty
owner, and a matching `job_workflow_ref` host and basename. It does not bind the
caller. The reusable workflow accepts a caller-supplied matrix and mints the
matrix role. A same-repository branch workflow can mint the `retro` write role,
which has `pull_requests: write` and `issues: write`. The attacker can use that
token directly, outside the trusted post-script. A caller-side pre-mint
caller-ref validation is insufficient because the caller is attacker-controlled.
The maintainer accepted this risk on 2026-12-04 ([ADR-0006][adr-0006]). The
live IAM and live mint checks are not planned (issue #735). A server-side
caller allowlist from the Fullsend hosting team remains a recommended
follow-up. Generated repository inference WIF binds
`assertion.repository`, not a workflow ref. Validate the composed coordinator
(the prototype caller plus the shared harness) through smoke tests
([Repository-owned coordinator and Fullsend
integration](#repository-owned-coordinator-and-fullsend-integration)) without
changing hosted mint configuration, roles, permissions, or hosts. The
scoped-WIF mechanism selected in [ADR-0006][adr-0006] governs inference
configuration.

[harness-enumeration]: https://github.com/fullsend-ai/fullsend/blob/c34159a7bda2872758778b456b6fb9b9e211bd62/internal/harnessdispatch/enumerate.go#L70-L91
[phase-privileges]: https://github.com/fullsend-ai/fullsend/blob/c34159a7bda2872758778b456b6fb9b9e211bd62/internal/harness/privilege.go#L9-L51
[retro-role]: https://github.com/fullsend-ai/fullsend/blob/c34159a7bda2872758778b456b6fb9b9e211bd62/internal/mintcore/github.go#L80-L113
[install-mode]: https://github.com/fullsend-ai/fullsend/blob/c34159a7bda2872758778b456b6fb9b9e211bd62/.github/workflows/reusable-dispatch.yml#L40-L41
[mint-trust]: https://github.com/fullsend-ai/fullsend/blob/c34159a7bda2872758778b456b6fb9b9e211bd62/internal/mintcore/claims.go#L86-L154
[branch-protection-settings]: docs/architecture/git-integration.md#branch-protection-settings
[adr-0006]: docs/decisions/0006-coordinator-inference-credential-boundary.md
