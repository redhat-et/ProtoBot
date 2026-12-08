---
name: "adr-supersession"
description: >
  Exact format for the authorized accepted-to-superseded status
  transition and ordinary amendments on architecture decision records
  under `docs/decisions/`. Use when superseding an accepted ADR,
  amending an accepted ADR, or when the `adr-amendments` hook
  rejects a status change or unmarked insertion. States the
  affected-files convention for documentation-only amendments.
---

# ADR Supersession Format

The specification-hierarchy skill
(`.agents/skills/specification-hierarchy/SKILL.md` Rule 5) makes
accepted and superseded architecture decision records immutable, with
one authorized exception: a dated accepted-to-superseded status-line
transition paired with an appended dated amendment block. The
`adr-amendments` hook (`scripts/check_adr_amendments.py`) enforces this
exact format; it runs in `.github/pre-commit-ci.yaml` at merge time in
CI, not as a local sandbox gate hook. A transition that does not match
every part below is rejected as an unauthorized rewrite. Separately,
every inserted range anywhere in an accepted or superseded ADR — not
only within a supersession transition — must contain a dated amendment
marker, and the marker must sit outside every hidden region, or the
insertion is rejected; a reviewer must confirm the prose citation.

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
