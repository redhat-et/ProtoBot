---
name: "adr-risk-governance"
description: >
  Governs the `### Accepted risks` section and verification tables in
  architecture decision records under `docs/decisions/`. Use when
  drafting, amending, or reviewing an ADR's accepted-risk list or
  verification table, or when `scripts/check_adr_amendments.py`
  rejects an accepted-risk count mismatch. Covers the maintainer
  authorization requirement for accepted risks, the
  `Residual uncertainty` segregation for unverified state, the
  executed-methods-only rule for verification tables, and the
  `_check_accepted_risk_count_parity` structural check and its
  "preamble declares N accepted risks but ### Accepted risks lists M
  items" diagnostic.
---

# ADR Risk Governance

The specification-hierarchy skill
(`.agents/skills/specification-hierarchy/SKILL.md` Rule 6) requires
that an ADR's `### Accepted risks` section list only risks a maintainer
has actually accepted, and that its verification table claim only
methods that were actually executed. This skill gives the exact format
and the deterministic check that enforces the first requirement.

## Accepted risks require maintainer authorization

An ADR's status preamble is the authorization record. When it declares
a count (for example, "the maintainer accepted the two recorded
risks"), the `### Accepted risks` section must list exactly that many
top-level bullets (`- **...**`). Unverified state, residual
uncertainty, or an inherited/unconfirmed grant must never be added to
`### Accepted risks` to make a count match — it belongs under a
separate `Residual uncertainty` paragraph or heading, or a
follow-up issue.

`docs/decisions/0006-coordinator-inference-credential-boundary.md`
demonstrates this: two accepted risks under its preamble's
"accepted the two recorded risks," with unverified inherited,
organization, resource-level, public, and individual grants held
separately under `Residual uncertainty`.

Adding a bullet under `### Accepted risks` without also raising (and
getting a maintainer to raise) the preamble's declared count is a
blocking governance violation, not a cosmetic inconsistency — it
concedes security or scope authorization the maintainer never gave.

### The structural check

`scripts/check_adr_amendments.py`'s `_check_accepted_risk_count_parity`
function enforces this automatically, as part of the `adr-amendments`
hook, for every ADR in the current working tree (including a brand-new
ADR with no git baseline):

1. Search the document for `accepted the N recorded risks?` (`N` a
   cardinal word like "two" or a digit like "2").
2. If found, count the top-level bullets between the `### Accepted
   risks` heading and the next heading of any level.
3. A mismatch fails closed with:

   ```text
   <path>: preamble declares N accepted risks but ### Accepted risks
   lists M items; unverified state must be segregated under Residual
   uncertainty.
   ```

An ADR with no such preamble declaration is not checked by this rule.

## Verification tables state only executed methods

A verification table row's `Method` column must name only checks that
actually ran. When a live check was blocked, skipped, or not yet run,
the row must say so (for example, "Source inspection" alone, or
"Pending #NNN") rather than claiming "live policy check" or similar.
Reviewers verify a live-validation claim against recorded execution
evidence in the PR walkthrough — a claim with no cited evidence is a
blocking finding, not a style note.

## Review-agent checklist

- Trace every `### Accepted risks` bullet to the preamble's
  authorization; flag an added or reworded bullet the preamble does
  not cover.
- Confirm `### Accepted risks` never carries unverified or residual
  state; it belongs under `Residual uncertainty` or a follow-up issue.
- Confirm every verification-table "live" claim cites evidence the PR
  walkthrough actually shows was executed.
