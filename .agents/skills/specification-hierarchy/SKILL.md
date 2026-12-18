---
name: "specification-hierarchy"
description: >
  Use when creating, reviewing, or modifying a specification document
  under `docs/` or an architecture decision record under
  `docs/decisions/`. Lists every governed `docs/` hierarchy member and
  states: the components, interfaces, and constraints rule;
  cross-document coverage and cross-document staleness rules;
  deployment-topology, security-posture, and persistent-state
  verification; ADR immutability, its accepted-to-superseded
  transition, and the required `check_adr_amendments.py`
  verification; accepted-risk and verification-table governance;
  rollback and reversion; and the
  `docs/architecture/ProtoBotV2.md`/`Architecture.md` mirror-parity
  rule enforced by `check_protobotv2_mirror_parity.py`. A dropped
  invariant phrase here trips the `agents-governance` hook, like a drop
  from `AGENTS.md` does.
---

# Specification Document Hierarchy

Every `docs/` Markdown file, plus root `Vision.md` and
`Architecture.md`, is a governed hierarchy member; prefix or root
placement defines membership.

- `Vision.md` — Vision artifact (purpose, users, outcomes).
- `Architecture.md` — Architecture artifact (external interfaces,
  persistent state, environmental constraints).
- `docs/architecture/overview.md` — guiding principles, EARS
  format, workflow, and platform.
- `docs/architecture/components.md` — components, interfaces, and
  cross-cutting concerns.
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
- `docs/architecture/drafting-table-ux.md` — contract for the first
  local Drafting Table.
- [`docs/architecture/agent-harness/`][agent-harness-doc] —
  Adapter Contract.
- [`docs/architecture/related-work.md`][related-work-doc] —
  related work.
- [`docs/architecture/evaluation-corpus.md`][evaluation-corpus-doc] —
  evaluation corpus contract.
- `docs/architecture/open-questions.md` — unresolved design questions
  across all areas.
- `docs/architecture/ProtoBotV2.md` — mirror.
- `docs/decisions/` — architecture decision records.

[git-integration-doc]: ../../../docs/architecture/git-integration.md
[validation-rules-doc]: ../../../docs/architecture/validation-rules.md
[agent-harness-doc]: ../../../docs/architecture/agent-harness/
[drafting-table-wms-doc]: ../../../docs/architecture/drafting-table-wms.md
[related-work-doc]: ../../../docs/architecture/related-work.md
[evaluation-corpus-doc]: ../../../docs/architecture/evaluation-corpus.md
[jobsite-sandbox-doc]: ../../../docs/architecture/jobsite-sandbox.md

## Rules for creating or modifying specification documents

For `docs/` documents:

1. **Account for all components, interfaces, and constraints.**
   Specification documents must account for every
   component, interface, and constraint in
   `docs/architecture/components.md` and
   `docs/architecture/overview.md`, and address, not silently
   omit, those relevant to their scope.

2. **Verify deployment topology, security posture, and
   persistent state coverage.** Cross-check
   `docs/architecture/overview.md` and `Architecture.md`:
   deployment topology (single-player, multi-player, web),
   security posture (credential isolation, sandbox
   constraints), and persistent state (all Architecture stores)
   where relevant.

3. **Review agents must check cross-document coverage.** When
   reviewing a specification-document PR, verify the document
   accounts for components, interfaces, and constraints from
   `components.md` and `overview.md`. Findings must include coverage
   gaps, not only formatting and cross-reference matching. Do not raise
   hierarchy-membership findings for unlisted `docs/` files.
   Beyond link freshness and heading alignment:
   register new capabilities where `components.md` enumerates
   them, avoid conflicting with `overview.md` or
   `components.md` principles (e.g., harness-agnostic
   Toolkit principle), and match defined ProtoBot
   keywords and relationship terms; an undeclared alias for a
   defined keyword is a defect.

4. **Review agents must check for staleness introduced
   elsewhere.** When a PR changes a contract, lifecycle, or
   behavior description in a specification document, search every other
   governed `docs/` document for prose describing that behavior
   and flag any not updated to match.

5. **Preserve accepted and superseded architecture decision records.**
   Accepted and superseded records under `docs/decisions/` are
   immutable: never rewritten or replaced in place (except the
   formatting rewrap exemption below), deleted, or renamed, even
   after supersession or component retirement. To amend a record,
   append a dated amendment block citing the change, rationale, and
   updated architecture documents. The only authorized status
   transition is a dated accepted-to-superseded status-line change
   per the [supersession skill](../adr-supersession/SKILL.md). A
   formatting rewrap of prose in an accepted or superseded record —
   for example, hard-wrapping a line to satisfy a line-length limit —
   is a separate, authorized exemption: it is permitted only when it
   preserves non-whitespace token ordering within a single Markdown
   block, does not alter a status line, a fenced code block, a
   heading, or a dated amendment block, does not merge or split list
   items (a list-item-start line inside the range must be its first
   line, by position and matching count), and does not change
   blockquote nesting depth or mix blockquoted and non-blockquoted
   lines within the replaced range. Review agents must verify no
   in-place rewrite or replacement, deletion, or rename beyond this
   rewrap exemption, and amendments and transitions match it,
   including an amendment's supersession-clause subsection citations
   and verification table evidence supersession per the supersession
   skill. Review agents verify this by running
   `python3 scripts/check_adr_amendments.py <path-to-adr>` against the
   local merge base, per the [supersession
   skill](../adr-supersession/SKILL.md); a non-zero exit is a blocking
   ADR-immutability finding citing the script's mutation diagnostic,
   not a generic advisory comment.

6. **Accepted risks require authorization; verification tables state
   executed methods only.** Flag an unauthorized risk or unverified
   live-validation claim as a blocking governance violation; see
   [adr-risk-governance skill](../adr-risk-governance/SKILL.md).

7. **Roll back a merged requirement supersession without deleting an
   ID.** A plain `git revert` of a merged specification PR cannot
   pass the validator: it deletes the successor's record file
   (`requirement.deleted`) and leaves any test tag referencing the
   successor ID unresolved (`testtags.unresolved`), while keeping the
   successor record with its edge and reactivating the predecessor
   trips `relationship.superseded_requirement_active`. A specification
   rollback PR carries steps 1–3: keep the successor's file, set the
   successor's `status` to `retired` and clear its `supersedes`
   relationship (`relationships: []`), and set the predecessor's
   `status` back to `active` leaving its parsed `text` value
   unchanged. The validator accepts a `retired`-to-`active`
   transition; no compensatory new successor ID is required. Because
   the split gate separates specification and implementation diffs,
   step 4 (retagging tests back to the predecessor's ID and restoring
   scenario content) lands in a companion implementation PR. See
   [Rollback and reversion](../../../docs/architecture/ProtoBotV2.md#rollback-and-reversion)
   for the full protocol.

8. **Review agents must check rollback PRs against the
   protocol.** When reviewing a specification PR that rolls back a
   merged supersession, verify it carries steps 1–3 — the successor
   record is retained and retired with its `supersedes` edge cleared,
   and the predecessor is reactivated with its parsed `text` value
   unchanged — rather than deleting the successor's file or leaving a
   `supersedes` edge pointing at a non-retired target
   (`relationship.superseded_requirement_active`). Do not reject the
   specification rollback PR for omitting test retags; verify test
   retags and restored scenario obligations in the companion
   implementation PR.

9. **Keep `docs/architecture/ProtoBotV2.md` and `Architecture.md`'s V2
   appendix in mirror parity.** Per ADR-0004, `Architecture.md`'s
   "Appendix: ProtoBot V2 Design" mirrors
   `docs/architecture/ProtoBotV2.md` until pending Removal R6 (#394)
   retires the standalone file. When a change touches either file,
   inspect and update the other to match, except the three
   `docs/architecture/ProtoBotV2.md` top-level sections with no
   appendix analog: "What V2 drops from V1", "Relationship to V1",
   and the document's own "Related Documents" list. The
   `protobotv2-mirror-parity` CI hook
   (`scripts/check_protobotv2_mirror_parity.py`) mechanically flags a
   diff that edits one file without the other; it does not verify the
   edits say the same thing, which stays a human and review-agent
   judgment.

10. **Review agents must check mirror parity.** When reviewing a PR
    that edits `docs/architecture/ProtoBotV2.md` or `Architecture.md`'s
    V2 appendix, verify the matching file received the corresponding
    edit (Rule 9's three exceptions aside) and that the two describe
    the same contract — not just that `protobotv2-mirror-parity`
    passed, since the hook only detects a one-sided edit, not a
    content mismatch between the two.
