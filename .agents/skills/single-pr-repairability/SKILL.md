---
name: "single-pr-repairability"
description: >
  Audits repository checks that consume a git comparison base or
  history for single-PR repairability: (a) diff/content-scoped, (b)
  base-anchored but single-PR repairable — even by a pull request
  that edits the check itself — or (c) not repairable. Use when
  adding a check that consumes a base or history (declare its class
  here and in the check's docstring), or when modifying
  `check_adr_amendments.py`, `check_baseline_ratchet.py`, or
  `check_spec_validator.py`. Points to the maintainer single-PR
  override path in `docs/architecture/git-integration.md` and the
  push-to-main (`PUSH_BEFORE_SHA` = previous tip) red-to-green
  rehearsal tests in `scripts/test_check_adr_amendments.py` and
  `scripts/test_check_spec_validator.py`.
---

# Single-PR Repairability

Issue [#972](https://github.com/redhat-et/ProtoBot/issues/972) requires
that every repository check allow any violated state to be fixed by
merging a single pull request — even one a maintainer merges with a
required check still failing. A check that makes this impossible is a
defect in the check, not a reason to accept a permanently red default
branch. The issue was filed after the ADR amendment re-wrap deadlock
(issue [#938](https://github.com/redhat-et/ProtoBot/issues/938), pull
requests [#942](https://github.com/redhat-et/ProtoBot/issues/942) and
[#947](https://github.com/redhat-et/ProtoBot/issues/947), issue
[#948](https://github.com/redhat-et/ProtoBot/issues/948)): an overlong
line in an accepted ADR had to be re-wrapped to satisfy MD013, but
`check_adr_amendments.py` at the time flagged any re-wrap as an illegal
in-place rewrite of accepted text, and the two checks could not both
pass on the same commit. A maintainer had to merge with a required
check failing, and the default branch stayed red until a second,
separate pull request changed the check.

## Classification scheme

Every check that consumes a git comparison base or git history falls
into exactly one class:

- **(a) Diff/content-scoped.** No comparison base, or a base used only
  to enumerate changed files. The working tree alone decides pass or
  fail, so any fix lands green in the commit that makes it.
- **(b) Base-anchored, single-PR repairable.** The check compares
  candidate content against a base or historical state by design, but
  a single pull request — including one that edits the check itself —
  always returns the default branch to green. This holds when (1) a
  bug in the check's own logic is fixed by the same commit that lands
  the content fix, because CI always runs the check script version
  checked out at the candidate commit, never the base commit's script,
  or (2) the system's lifecycle model never requires rewriting
  approved content in place — correcting it always goes through an
  authorized append-only transition (ADR supersession, or retiring and
  superseding a specification requirement) that the check already
  accepts.
- **(c) Base-anchored, not single-PR repairable.** No pull request —
  not even one that edits the check — can return the default branch to
  green for some violated state. This is a defect: rework the check to
  (a) or (b), or record an explicit, reviewed exemption with its
  justification here.

## Audit

Checks named in issue #972's initial audit list:

| Check | Base / history use | Class |
| --- | --- | --- |
| `check_adr_amendments.py` | Candidate vs merge-base, or `PUSH_BEFORE_SHA` (exact previous tip) on push-to-`main`; any `replace`/`delete` on accepted or superseded text is an illegal rewrite, except a token-identical rewrap (`_is_token_identical_rewrap`) that also preserves Markdown block structure | (b) |
| `check_baseline_ratchet.py` | Working-tree `.skillsaw-baseline.json` vs base; ceiling entries may only decrease or stay level | (b) |
| `check_protobotv2_mirror_parity.py` | Working-tree vs resolved comparison base (`ProtoBotV2.md` / `Architecture.md`) | (b) |
| `check_spec_validator.py` | Candidate vs merge-base, or `PUSH_BEFORE_SHA` on push-to-`main`; approved requirement text is immutable (`requirement.text_immutable`); deletion and unretired supersession are rejected | (b) |
| `git_base.py`, `select_comparison_base.py` | Shared base-selection primitives; fail closed when no base resolves | Infrastructure |
| `check_agents_governance.py`, `check_markdown_line_length.py`, `check_markdown_atx_headings.py`, `check_markdown_emphasis_style.py`, `check_harness_integrity.py`, `check_gate_invariant.py`, `check_skill_frontmatter.py`, `check_skill_variable_isolation.py` | Working tree or declared phrase/table only; a base, where used at all, only enumerates changed files | (a) |

No check named in the issue's audit list is (c): the deadlock that
issue #972 describes was already resolved for
`check_adr_amendments.py` by pull request #951, and
`check_spec_validator.py` was designed with the same append-only
supersession model from the start. No follow-up issue or further
rework is opened by this audit.

## Evidence for the (b) classifications

### `check_adr_amendments.py`

Pull request [#951](https://github.com/redhat-et/ProtoBot/issues/951)
(closing issue #948) added the token-identical rewrap allowance with
blank-line, ATX-heading, list-item, and blockquote block-structure
guards, closing the gap issue #954 tracked.
`scripts/test_check_adr_amendments.py`'s push-to-main rehearsal
(added for issue #972) proves a pure word-for-word MD013 rewrap
passes `adr-amendments` against the exact previous tip, and that a
disguised semantic edit in the same rewrap still fails. A genuine
content correction goes through the authorized
accepted-to-superseded transition
([adr-supersession skill](../adr-supersession/SKILL.md)), which
appends rather than rewrites, so it was never blocked by this check.

### `check_baseline_ratchet.py`

A ceiling can only be lowered or held, never raised, so no violated
state requires an increase to repair.
`scripts/test_check_baseline_ratchet.py`'s
`test_decrease_against_base_ref_passes`,
`test_dropped_ceiling_for_deleted_file_passes`, and
`test_removed_suppression_is_not_flagged` already exercise this
one-commit-ahead-of-base shape, the push-to-main shape (base =
previous tip) for a linear history.

### `check_protobotv2_mirror_parity.py`

When an unbalanced edit breaks mirror parity between
`docs/architecture/ProtoBotV2.md` and `Architecture.md`'s V2
appendix, updating the companion file in the same pull request restores
parity against `PUSH_BEFORE_SHA`.
`scripts/test_check_protobotv2_mirror_parity.py`'s
`PushToMainMirrorParityRepairTests` push-to-main rehearsal (added for
issue #1262) proves a same-push unbalanced-edit-then-repair passes
against `PUSH_BEFORE_SHA`, and that the unrepaired edit alone fails.

### `check_spec_validator.py`

A genuine wording correction must go through `supersedes`/`status: retired`
([ADR-0002](../../../docs/decisions/0002-ears-specification-record-schema.md)
relationships), never an in-place edit.
`scripts/test_check_spec_validator.py`'s supersession rehearsal
(added for issue #972) proves an in-place wording fix fails
`requirement.text_immutable`, while retiring the old requirement and
introducing the superseding one in the same commit passes against
the previous-tip base (`PROTOBOT_VALIDATOR_BASE`).

## Declaring a new check's class

Declare the class of a check added later in its own module docstring,
matching the base-resolution documentation convention already used by
`check_adr_amendments.py`, `check_baseline_ratchet.py`, and
`check_spec_validator.py`, and add a row to the table above. A (b)
check needs a rehearsal test proving the push-to-main
(`PUSH_BEFORE_SHA` = previous tip) red-to-green path, matching the
two rehearsals cited above. A (c) check needs an exemption recorded
here with its justification, or a tracked follow-up issue, before
merging.

## Maintainer single-PR override path

[docs/architecture/git-integration.md](../../../docs/architecture/git-integration.md)'s
branch-protection section documents that GitHub exempts administrators
and bypass-permission roles from required status checks by default.
That built-in exemption is the maintainer single-PR override this
skill's audit relies on for class (b): when a (b) check's normal
single-PR repair would otherwise need a required check to pass that
the repairing commit cannot pass on its own (for example, the
`check_adr_amendments.py` incident before pull request #951), a
maintainer may merge the repairing pull request with that check still
failing. See that document's "Maintainer single-PR override" note for
when this applies and what it does not authorize.
