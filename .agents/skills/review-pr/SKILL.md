---
name: "review-pr"
description: >
  Provides a structured process and comment format for reviewing pull
  requests: check CI with `gh pr checks`, verify PR base freshness with
  `check_spec_validator.py` (an unresolved base is a blocking freshness
  finding), run `check_adr_amendments.py` on `docs/decisions/` changes,
  check `.feature` diffs against the requirement evidence adequacy
  standards, check `baseline_mode: "ceiling"` files with
  `check_baseline_ratchet.py`, check sibling-entry terminology on CLI flags,
  READMEs, docstrings, and governed-scope diffs, check skill frontmatter
  completeness on `.agents/skills/*/SKILL.md` diffs, check split-gate
  workflow validity on procedural-workflow diffs, and write the review to
  `review-<PR number>.md`. Use when asked to "review a PR", "review PR
  #N", or "give me a review".

---

# Reviewing a Pull Request

When asked to "review a PR", follow this process. The output is a local
review document, not comments on GitHub. Post to GitHub only when asked to.

## Process

- Fetch the PR with `gh pr view` and `gh pr diff`. Record the head SHA, the
  base branch, and the merge base. Every line number in the review refers to
  the head SHA.
- Check CI status on the PR head with `gh pr checks`. A successful
  `V2 specification validator` check is corroborating freshness evidence,
  not a substitute for the local check. If the check is pending or missing,
  wait for it or rerun it; do not report an author-actionable finding
  solely for that state. A completed failure belongs in the review
  verdict, with the local check used to identify the actual diagnostic.
- Before detailed specification analysis, refresh the recorded PR base and run
  the validator on a clean checkout or a fresh worktree of the recorded PR
  head, with no uncommitted changes
  ([#547](https://github.com/redhat-et/ProtoBot/issues/547)). Run
  `git fetch <remote> <base-branch>` first, because `gh pr view` does not
  update local refs, then run
  `PROTOBOT_VALIDATOR_BASE="$(git merge-base FETCH_HEAD HEAD)" python3 scripts/check_spec_validator.py`.
  An unresolved PR base or merge base is a blocking freshness finding that
  stops detailed specification analysis. Do not accept the script's `HEAD`
  fallback, or a passing result that skipped the base-relative checks, as a
  freshness pass.
- Read the full diff. Then read every file the diff cites or depends on. For
  design documents, read the sibling documents end to end. Contradictions
  live in the parts that nobody cites.
- Check every claim against its source and every link against its target.
  Record what you checked and what you did not.
- Write the review to `review-<PR number>.md` in the repository root. Do not
  commit it, do not post it, do not push.

<!-- skillsaw-disable-next-line content-section-length -->
### Diff-specific checks

- For a diff touching `docs/decisions/`, run
  `python3 scripts/check_adr_amendments.py <path-to-adr>` against the
  local merge base, per the
  [supersession skill](../adr-supersession/SKILL.md); a non-zero exit
  is a blocking finding, never advisory.
- For a diff adding or modifying a `.feature` file under `tests/gherkin/`,
  check it against the Requirement Evidence Adequacy Standards in
  [`tests/gherkin/README.md`](../../../tests/gherkin/README.md). A
  violation is a blocking finding, never advisory.
- For a diff modifying a file carrying a `baseline_mode: "ceiling"`
  entry in `.skillsaw-baseline.json` (currently only `AGENTS.md`), run
  `python3 scripts/check_baseline_ratchet.py` against the base branch,
  then run `skillsaw lint` to compare the file's current estimated token
  count against the ceiling recorded in `.skillsaw-baseline.json` for its
  `context-budget` entry; the difference is its remaining token headroom.
  If headroom cannot absorb a prose-adding finding without breaching the
  ceiling, post it non-blocking or with an offsetting consolidation, never
  `issue (blocking)`.
- For diffs modifying CLI flag descriptions, module READMEs, docstrings, or
  governed-scope entries, verify they reuse established sibling terminology
  rather than introducing undeclared aliases (AGENTS.md Rule 2 and Rule 3).
  Check drift between neighboring paragraphs, between a CLI flag and its
  description, and against established terms in sibling modules or configs
  (e.g. "the CI configuration (.github/pre-commit-ci.yaml)" vs "CI-only
  configurations"). Report terminology drift as an actionable finding.
- For a diff adding or modifying `.agents/skills/*/SKILL.md`, verify the [skill-authoring skill](../skill-authoring/SKILL.md) Rule 3 and Rule 5: the frontmatter description enumerates every added or modified skill-body operation, lifecycle transition, and diagnostic or hook rejection trigger; verify that `REQUIRED_DESCRIPTION_TERMS` in `scripts/check_skill_frontmatter.py` and its test `scripts/test_check_skill_frontmatter.py` carry the matching term; report an omission as an actionable blocking finding.
- For diffs adding or modifying procedural workflows, contributor instructions,
  or specification lifecycle rules (under `docs/architecture/`, `AGENTS.md`,
  or `.agents/skills/`), verify split-gate workflow validity: that a multi-step
  procedure spanning Specification-class (`spec/**`, `Architecture.md`,
  `Vision.md`) and Implementation-class (e.g. `tests/**`, `src/**`,
  `validator/`, `scripts/**`) paths explicitly mandates separate PRs (e.g., a
  Specification-class PR and an Implementation-class PR; Process-class paths
  may accompany either) rather than instructing single-PR execution that
  violates the split gate (`scripts/lint.py --diff-profile`). When the diff also
  adds or modifies an accompanying review-agent verification rule, verify it
  explicitly instructs review agents not to reject the Specification-class PR
  for omitting the Implementation-class steps. Report a single-PR instruction
  as an actionable blocking finding, never advisory.

## Review document

1. Header: PR link, head and base SHAs, author, review date, files touched.
2. Verdict: approve or request changes, then the blocking comments as a
   list, one line each: ID and title. Failing CI checks, including
   `V2 specification validator`, belong in the review verdict with the
   blocking comments or as `chore`. Then any `chore`, then praise, then
   any `thought`. Nothing else.
3. Comments, grouped in this order: blocking; non-blocking issues and
   suggestions; todos, nitpicks, and questions; other files. Inside a group,
   keep file order.
4. What was checked, and what was not.

## Comment format

Each comment is a heading, a location, and a
[Conventional Comment](https://conventionalcomments.org):

```markdown
### B5 · Deleted tools still registered

`.opencode/agents/drafting-table.md:21-32`

**issue (non-blocking):** The Drafting Table binding still registers
`wms_*` tools. Removal R4
([#391](https://github.com/redhat-et/ProtoBot/issues/391)) deleted the
`wms` module that served them.

**suggestion:** Remove the `wms_*` tool permissions until
[#428](https://github.com/redhat-et/ProtoBot/issues/428) reworks the
Drafting Table wiring.
```

- **Heading:** an ID and a title. The ID (group letter + number) is for
  cross-reference only. The title is how a reader remembers the comment:
  3 to 7 words that name the problem, not the location and not the fix.
  Titles are unique inside one review.
- **Location:** `path:line` or `path:start-end` at the head SHA, on its own
  line. Separate several ranges with commas.
- **Subject line:** `**label (decoration):** subject`. The subject is one
  sentence that states the claim. Inline comment text includes the full subject
  line and discussion, including any `**suggestion:**` line, but excludes the
  heading and location. For a finding posted inline, the main review body
  includes its full local comment entry.
- **Discussion:** evidence with `path:line` citations, two to five lines,
  then the fix. An `issue` is always paired with a `**suggestion:**` line.
- **Labels:** `issue` for a concrete defect, `suggestion` for an improvement
  with its reason, `todo` for a small required change, `question` for a
  concern you cannot settle, `nitpick` for a preference, `praise` for what
  is right, `chore` for a task that must happen before merge and has no
  line to anchor to (it blocks, like an `issue (blocking)`), `thought` and
  `note` for non-blocking context.
- **Decorations:** always decorate `issue` with `(blocking)` or
  `(non-blocking)`. `(blocking)` means the PR must not merge until the
  comment is resolved. A `suggestion` without a decoration is non-blocking.

## Rules for the content

- Post only what the author can act on. Keep praise, `thought`, `note`, and
  context-only comments in the local document, not in the GitHub review body
  or comments. A check that found nothing (the branch is up to date with
  `main`, the merge is clean, and no stale wording is left) goes in the "What
  was checked" section of the local document, never in the posted review or
  its comments. An unresolved PR base or merge base, or a validator result
  that skipped the base-relative checks, is a blocking freshness finding, not
  a check that found nothing. A `check_adr_amendments.py` failure on a
  `docs/decisions/` change is likewise blocking, never advisory. Do not
  create a GitHub review when
  no actionable comments are selected; preserve the required local verdict
  and "What was checked" sections.
- Duplicate each finding posted inline once in the main GitHub review body, in
  posted order, as its full existing local comment entry (heading, Location,
  subject line, discussion, and suggestion); retain its corresponding inline
  comments. That entry already carries the file and line/ranges, severity,
  problem, evidence, and fix, so there is no second field layout. Do not
  invent Critical/Major/Minor severity labels.
- For disjoint ranges, post one inline comment per contiguous range; one body
  entry carries all ranges. Keep the local verdict and other local-only material
  out of the GitHub review body and comments; the GitHub review event carries
  the verdict.
- Problem first, then evidence, then fix. Say what is wrong before why.
- Every fix must make the design or the code simpler or more complete. Drop
  a proposal that adds more than it removes.
- Cite sources, not memory. A claim about another file carries its
  `path:line`.
- Short sentences, one idea each. If a comment needs more than about ten
  lines, split it or cut it.
- Mark uncertainty. "As far as I know" is allowed. A guess presented as a
  fact is not.
