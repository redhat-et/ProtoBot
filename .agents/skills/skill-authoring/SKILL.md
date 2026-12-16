---
name: "skill-authoring"
description: >
  Rules for a `.agents/skills/` skill file: match sibling formatting
  conventions and keep behavioral fields independent; link a GitHub
  issue or justify why none is needed for a business-rule change; keep
  frontmatter descriptions complete; review agents verify linked issue
  or justification; and review agents verify frontmatter completeness.
  Also aligns a skill with the specification hierarchy (Toolkit
  capability registration, harness-agnostic frontmatter, ProtoBot
  vocabulary). Use when authoring or reviewing a skill file, or when
  `scripts/check_skill_frontmatter.py` rejects a missing
  `REQUIRED_DESCRIPTION_TERMS` entry, a harness-specific frontmatter
  key, or a rule-coverage mismatch.
---

# Skill Authoring

## Rules for creating or modifying skill files

For `.agents/skills/` skill files:

1. **Follow sibling formatting and structural conventions; keep
   behavioral fields independent.** Match sibling skills'
   backtick-quoting of refs, command syntax, and structure;
   inconsistent sibling formatting is a defect.
   Behavioral fields must follow the skill's requirements, not copied
   configuration.

2. **Link a GitHub issue or justify why none is needed.**
   When reversing or correcting a business rule, link an issue
   describing incorrect prior behavior and impact, or justify why none
   was filed in the PR description with that substance; comments do not
   qualify; omitting both or a vacuous justification is a defect.
   Gating-condition or gated-action diffs are in scope; other edits are
   not (default in-scope if uncertain).

3. **Keep frontmatter descriptions complete.** `description` must
   enumerate skill-body operations, lifecycle transitions, and
   diagnostic or hook rejection triggers; an omission is a defect.
   Adding or changing any of these also requires updating
   `REQUIRED_DESCRIPTION_TERMS` in `scripts/check_skill_frontmatter.py`
   and its covering test in `scripts/test_check_skill_frontmatter.py`
   (sweep test or dedicated case), in the same commit. That
   hand-maintained table is the frontmatter terms check's sole
   target: exit code 0 confirms declared terms match, not that a new
   operation gained a term in either place.

4. **Review agents must check for a linked issue or
   justification.** When reviewing a PR creating or modifying a skill
   file, verify the PR meets Rule 2's issue-or-justification requirement;
   reject comments, vacuous justifications, and
   non-substantive issues. Findings
   must include missing or inadequate issues and justifications, not
   only formatting and specification-hierarchy checks.

5. **Review agents must check frontmatter descriptions.** When
   reviewing a PR creating or modifying a skill file, verify Rule 3's
   `description` requirement.

## Aligning skills with the specification hierarchy

A skill implementing or describing a ProtoBot or Specification
Toolkit capability must be consistent with every governed `docs/`
document. When creating, modifying, or reviewing one:

1. **Register new Toolkit capabilities.** Add them to `components.md`,
   distinct from repository process skills.

2. **Keep Toolkit frontmatter harness-agnostic.** Use only `name`
   and `description`, per the [Adapter Contract][agent-harness-doc];
   do not add harness-specific fields or placeholders (e.g.,
   `user-invocable`, `allowed-tools`, `$ARGUMENTS`).

3. **Use ProtoBot's defined vocabulary.** State-driven EARS uses
   `While`, not undeclared aliases. Skills persisting
   records use ADR-0002 relationships (`depends-on`,
   `conflicts-with`, `supersedes`, `related-to`); host-independent
   skills use non-persisted companion-role labels.

4. **Emit machine-separable fields.** Distinguish vocabulary
   by layer: host-independent elicitation skills emit portable-response
   fields in
   [`ears-and-review.md`](../eliciting-requirements/references/ears-and-review.md)
   ("Portable Response", including `Responsible system`). Cite [Adapter
   Contract][agent-harness-doc] only when mapping named fields
   (`Affected interfaces`, `Observable at the named boundary alone`)
   onto ADR-0002 persistence fields (`applies_to`, `verification.mode`).
   Do not demand persistence fields from host-independent skills;
   emit required properties as fields, not only as prose.

5. **Review agents must check skill-to-spec alignment.** When
   reviewing a PR creating or modifying a skill file, verify it
   against the specification hierarchy, not only sibling skills.
   Findings must include capability-registration gaps, harness-specific
   frontmatter violating Toolkit skill rules, and terminology
   conflicting with `overview.md` or `components.md`.

[agent-harness-doc]: ../../../docs/architecture/agent-harness/
