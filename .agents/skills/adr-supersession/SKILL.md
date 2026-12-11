---
name: "adr-supersession"
description: >
  Exact format for the authorized accepted-to-superseded status
  transition and ordinary amendments on architecture decision records
  under `docs/decisions/`. Use when superseding an accepted ADR,
  amending an accepted ADR, citing a supersession clause's subsection
  and items, superseding stale verification table evidence, or
  reviewing a supersession clause. Also use when the `adr-amendments`
  hook rejects a status change or unmarked insertion, when creating a
  PR that adds or modifies a `docs/decisions/` file (run
  `check_adr_amendments.py` locally before the PR), or when reviewing
  such a PR (run `check_adr_amendments.py` against the local merge
  base and escalate a non-zero exit to a blocking finding). States the
  affected-files convention for documentation-only amendments.
---

# ADR Supersession Format

The specification-hierarchy skill
(`.agents/skills/specification-hierarchy/SKILL.md` Rule 5) makes
accepted and superseded architecture decision records immutable: the
only authorized status transition is a dated accepted-to-superseded
status-line transition paired with an appended dated amendment block
(a formatting rewrap of prose is a separate, authorized exemption
recognized by Rule 5 and `scripts/check_adr_amendments.py`). The
`adr-amendments` hook (`scripts/check_adr_amendments.py`) enforces this
exact format; it runs in `.github/pre-commit-ci.yaml` at merge time in
CI, not as a local sandbox gate hook. A transition that does not match
every part below is rejected as an unauthorized rewrite. Separately,
every inserted range anywhere in an accepted or superseded ADR — not
only within a supersession transition — must contain a dated amendment
marker, and the marker must sit outside every hidden region, or the
insertion is rejected; a reviewer must confirm the prose citation.

## Running the check locally

Because `adr-amendments` runs only at merge time in CI, it does not
guard the local sandbox gate, so both coding and review agents must
run it themselves against the local merge base:

- **Coding agents:** before creating a PR that adds or modifies a file
  under `docs/decisions/`, run
  `python3 scripts/check_adr_amendments.py <path-to-adr>`. A non-zero
  exit means the change does not match an authorized transition or
  amendment; fix it before opening the PR per the format below.
- **Review agents:** per the [review-pr skill](../review-pr/SKILL.md),
  when a PR modifies or adds a file under `docs/decisions/`, run
  `python3 scripts/check_adr_amendments.py <path-to-adr>` against the
  local merge base. A non-zero exit is a blocking finding citing the
  script's mutation diagnostic, not a generic advisory comment.

## Status-line transition

Change the ADR's header status line from:

```text
> Status: **Accepted** — Month Year
```

to exactly:

```text
> Status: **Superseded by ADR-NNNN** — Month Year
```

`ADR-NNNN` is the superseding ADR's number, and the month/year date is
required — an undated `> Status: **Superseded by ADR-NNNN**` line is
rejected. Month names must be full English names. No other text may
follow the status line on that line.

## Appended amendment block

Immediately after the status-line edit, append a block after the
ADR's last pre-amendment line (not inserted earlier in the file, and
not merged into an existing paragraph):

```text
**[Amended Month Year]**
<Prose citing the change, its rationale, and updated
architecture documents.>
```

The `**[Amended Month Year]**` marker must occupy its own line, with
nothing else on it. Month names must be full English names. The marker
line must not sit inside a fenced (` ``` `) code block, an HTML
comment, or a raw HTML preformatted block.

When the amendment modifies only the ADR record, with no accompanying
code change, the prose must follow the affected-files convention
below.

## Affected files

When an amendment modifies only the ADR record — documenting a prior
omission, correcting historical text, or clarifying architecture
without accompanying code changes — its prose must state that the
amendment changes only this record (for example, "This amendment
changes only this record"). It must not list unchanged code files as
affected files of the current amendment. Any code files affected by
an earlier amendment must be explicitly attributed to that amendment
by number (for example, "The #NNN amendment's affected files also
include ...").

## Supersession clauses in amendments

When an amendment's prose states that it supersedes earlier statements
elsewhere in the ADR, cite the exact verbatim heading of the specific
subsection containing those statements and the numbered items within
it (for example, "Mint trust and caller authorization, items 1 and
2"), not a parent or general section heading (for example, "Decision
items 1 and 2"). A citation naming a heading that does not contain the
statements being superseded is a defect even when the status-line
transition and amendment-marker format above are otherwise correct.

When an amendment records that an item previously marked unverified,
pending, or "not yet merged" in a verification table (see
[adr-risk-governance](../adr-risk-governance/SKILL.md) for the
table's format) has closed, merged, or been abandoned, the amendment
must explicitly supersede that row's Evidence column text and cite the
resolving PRs or commits, not only update claims elsewhere in the ADR
or the row's Status column. Leaving the Evidence column's stale
"not yet merged" or "pending" text unsuperseded contradicts the
amendment's own disposition.

`docs/decisions/0006-coordinator-inference-credential-boundary.md`'s
`#735` amendment demonstrates both requirements: it cites "Mint trust
and caller authorization, items 1 and 2" rather than the parent
"Decision" heading, and it supersedes the Verification results table's
"not yet merged" Evidence cell by citing PR #708 and PR #729's merge
commits (`3d654a2` and `f84b782`, 2026-12-04).

## Worked example

`docs/decisions/0003-ears-manager-storage-layout.md` demonstrates this
transition for ADR-0004's adoption of ProtoBot V2. Its header status
line was updated to:

```text
> Status: **Superseded by ADR-0004** — November 2026
```

and the following block was appended after the file's last line:

```text
**[Amended November 2026]**
ADR-0004 adopts ProtoBot V2 and deletes `ears-manager` and `.protobot/`
rather than reworking this storage layout (removal PR R1, tracked in
issue #406). This ADR's file stays in place per the supersession,
rename, and deletion lifecycle in `AGENTS.md` Rule 7; only its existing
text changes at the status line, and the amendment block is appended.
See [ADR-0004: Adopt ProtoBot V2](0004-adopt-protobot-v2.md) and the
[ProtoBot V2 design proposal](../architecture/ProtoBotV2.md) for the
replacement decision; removal step R6 retires the superseded V1
architecture documents under `docs/architecture/`.
```

Under the affected-files convention, this amendment states that it
changes only this record.

## Reviewing supersession clauses

When reviewing an amendment that claims to supersede earlier
statements, verify both directions, not just the amendment-marker
format above:

- Open the cited heading in the baseline ADR and confirm the
  superseded statements actually appear there. A citation naming the
  correct subsection title but the wrong statements, or a parent
  heading standing in for the specific subsection, is a defect.
- When the amendment notes that an item closed, merged, or abandoned,
  find that item's row in every verification table in the ADR and confirm
  the amendment explicitly supersedes the row's Evidence column if it
  previously asserted the item was unverified, pending, or "not yet merged".
  A row left asserting "not yet merged" or "pending" after the amendment
  records the opposite disposition is a defect, even when the amendment's
  own prose is internally consistent.

## What stays unauthorized

- Deleting or renaming an accepted or superseded ADR, including when a
  removal change retires the component it describes.
- Rewriting any other historical line, even alongside an otherwise
  valid status transition.
- A second, unrelated status-pattern line inserted anywhere else in
  the file.

Ordinary free-text amendments to an ADR that is not being superseded
(for example, the existing amendments in `docs/decisions/0001-*.md`)
follow the specification-hierarchy skill
(`.agents/skills/specification-hierarchy/SKILL.md` Rule 5): every
inserted range must contain a dated amendment marker
(`**[Amended Month Year]**` or `**[Amended Month Year, #NNN]**`), and
the marker must sit outside every hidden region, citing the change,
its rationale, and updated architecture documents; an inserted range
with no marker is rejected. Unlike the supersession marker above, the
marker must begin the line; prose may follow it, and it may sit before
trailing sections rather than only at the file's end.

A supersession transition is stricter: it accepts only the exact
`**[Amended Month Year]**` line, with nothing else on it, as a
standalone tail block appended at or after the file's last baseline
line, paired with the in-place status-line edit above. An ordinary
amendment's looser, prose-sharing marker does not satisfy the
supersession transition's standalone tail-block requirement.
