# ADR-0007: Mechanical Reading of Source-Issue Closure Review

> Status: **Accepted** — December 2026

**Contents:**

- [Context](#context)
- [Decision](#decision)
- [Rationale](#rationale)
- [Consequences](#consequences)
- [Related Documents](#related-documents)

## Context

`REQ-COORD-00024` and `REQ-COORD-00034` gate source-issue closure on every
approved ask being "verified as adequately implemented on current main by
the independent reviewer" (or covered by a human-approved exclusion
verified by trusted preflight). PR #1025 implemented source-issue closure
for `scripts/coordinator_admission.py` and the requirement-verification
module that the trusted preflight runs
(`scripts/verify_source_requirements.py`): a requirements-mapped ask is
judged solely from a complete latest-main evidence report — every
requirement ID the ask names must be `passing` — with no step in the
closure path re-consulting the independent reviewer for a separate
adequacy judgment. The reviewer's adequacy links — staged pull request
review comments that name the source issue, or that name the ask ID on the
pull request that carries the ask (from the ordinary merge-time review each
implementing pull request already receives, per
[Fullsend reviewer](../../Architecture.md#fullsend-reviewer)) — are recorded
in the closure comment's "Reviewer links" field as supporting context, not
re-verified by the closure check itself. The maintainer approved this
mechanical reading as the MVP interpretation on 2026-12-10, during review
of PR #1025.

Reviewer feedback on PR #1025 (finding N1, non-blocking) observed that the
requirement text still reads as naming a reviewer-adequacy gate at closure
time, so a reader of the specification could believe a step the
implementation does not perform is required. `requirement.text_immutable`
(enforced by `scripts/check_spec_validator.py`) blocks editing
`REQ-COORD-00024` or `REQ-COORD-00034`'s `text` field in place; retiring
them and adding superseding records is the heavier alternative. This
record takes the lighter path the maintainer and triage agreed on: record
the accepted interpretation here, without altering the requirement
records.

Issue #1028 tracks this record. Related: PR #1025 (source-issue closure
implementation; the N1 finding that opened this issue), issue #983
(verified source-issue completion closure), issue #1018 (open, tracks
`supersede` closing an unmanaged source issue without ask verification —
a pre-existing, separate gap this record does not address).

## Decision

For the MVP, "verified ... on current main by the independent reviewer"
in `REQ-COORD-00024` and `REQ-COORD-00034` is satisfied by the mechanical
check PR #1025 implemented, not by a closure-time reviewer re-adjudication:

1. A requirements-mapped ask in a merged pull request's checklist
   (`- [ ] ASK-N: ... — requirements: REQ-ID, ...`) is verified when every
   requirement ID it names has status `passing` in a `complete`
   latest-main evidence report. The mechanical check takes the checklist's
   ask-to-requirement mapping as given; the merge is the authorization for
   a claim's attribution (`scripts/verify_source_requirements.py:39-41`,
   `:321-330`); claims from an open PR are never verified. The coordinator
   agent's own assertion that an ask is satisfied is never consulted and
   never authorizes closure on its own.
2. The independent reviewer is not re-invoked at closure time to judge ask
   adequacy. Its adequacy links — staged pull request review comments that
   name the source issue, or that name the ask ID on the pull request that
   carries the ask (produced during the ordinary per-PR review each
   implementing pull request already receives) — are carried into the
   closure comment's "Reviewer links" field as supporting context.
   Authorship and content of those links are not independently re-verified
   by the closure check.
3. An ask mapping to no recognized requirement ID, or to a malformed or
   unknown one, is staged as an unverified inventory entry and withholds
   closure rather than being silently dropped.
4. A human-approved exclusion still requires the trusted-preflight
   verification described in
   [Source provenance](../../Architecture.md#source-provenance): an explicit
   GitHub review or comment from a human holding write, maintain, or admin
   permission, confirmed through the GitHub API, not a quoted claim.

`REQ-COORD-00024` and `REQ-COORD-00034`'s `text` fields are unchanged and
remain `active`; this record documents the accepted reading of the
"independent reviewer" clause without retiring or amending those
requirement records.

## Rationale

- **Consistency with managed-issue closure.** REQ-COORD-00022/00023
  already close managed issues from mechanical evidence-report results
  (associated tests passing in the ordinary latest-main report), with
  adequacy judged once, during ordinary per-PR review, not re-judged at
  closure time. Reading REQ-COORD-00024/00034 the same way keeps one
  adequacy-review model across managed and source closure instead of
  introducing a second, closure-time reviewer re-adjudication step that
  would need its own trigger, inputs, and failure mode.
- **Avoids an unspecified new coordinator capability.** A literal
  closure-time "independent reviewer re-verifies this ask" step requires
  dispatching a reviewer judgment outside the existing per-PR review flow,
  with no defined trigger, inputs, or adequacy criteria. The mechanical
  check reuses evidence the main suite already produces and reviewer links
  the existing per-PR review already generates.
- **Fail-closed on the inputs it does check.** The mechanical check still
  withholds closure on a missing or malformed inventory, an unrecognized
  ask, or any unverified requirement ID, so the MVP trade-off narrows to
  the "re-verify reviewer adequacy at closure time" step specifically, not
  to the surrounding verification path. Next to that closure-time reviewer
  step, the merged specification PR's checklist mapping is trusted as
  merged; the review of that specification PR is the remaining control on
  mapping fidelity (`.fullsend/README.md:727-735`, accepted by the
  maintainer 2026-12-11).

## Consequences

- `Architecture.md`'s "Completion and closure" section and
  invariants table describe this mechanical reading, citing this record,
  instead of describing a closure-time reviewer-adequacy gate that does
  not exist in the implementation. This record's companion change updates
  that architecture narrative and the matching `docs/architecture/ProtoBotV2.md`
  sections and invariants rows to match already-implemented behavior; no
  code or requirement record changes accompany it.
- A stricter reading — an explicit closure-time reviewer re-verification
  step — remains open for a future decision. Adopting it requires
  superseding this record. The requirement text already names the
  independent reviewer; new requirement records per
  [ADR-0002](0002-ears-specification-record-schema.md) are needed only if
  the closure-time step gets requirement text of its own.
- Reviewer adequacy links riding along unverified in the closure comment
  is an accepted trade-off, not a defect: the maintainer weighed it
  against the stricter alternative on 2026-12-10 and accepted the
  mechanical check for the MVP. Next to that closure-time reviewer step,
  the merged specification PR's checklist mapping is trusted as merged;
  the review of that specification PR is the remaining control on mapping
  fidelity (`.fullsend/README.md:727-735`, accepted by the maintainer
  2026-12-11).

## Related Documents

- [REQ-COORD-00024](../../spec/requirements/REQ-COORD-00024.yaml)
- [REQ-COORD-00034](../../spec/requirements/REQ-COORD-00034.yaml)
- [ADR-0002: EARS Specification Record Schema](0002-ears-specification-record-schema.md)
- [GitHub Issue #1028: record the accepted mechanical reading](https://github.com/redhat-et/ProtoBot/issues/1028)
- [GitHub PR #1025: close verified source issues on current main](https://github.com/redhat-et/ProtoBot/pull/1025)
- [GitHub Issue #983: verified source issue completion closure](https://github.com/redhat-et/ProtoBot/issues/983)
- [GitHub Issue #1018: supersede closure path](https://github.com/redhat-et/ProtoBot/issues/1018)
